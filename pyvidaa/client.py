"""Hisense TV MQTT client.

Provides control of Hisense/Vidaa TVs via MQTT over SSL/TLS.
Supports authentication, remote control, volume, sources, and apps.
"""

import json
import logging
import ssl
import threading
import time
import uuid
from functools import wraps
from typing import Any, Callable, Dict, Optional

import paho.mqtt.client as mqtt

_LOGGER = logging.getLogger(__name__)

from .config import (
    AUTH_MODE_DYNAMIC,
    AUTH_MODE_STATIC,
    DEFAULT_KEEPALIVE,
    DEFAULT_PORT,
    DEFAULT_MQTT_USERNAME,
    DEFAULT_MQTT_PASSWORD,
    DEFAULT_CLIENT_ID,
    TokenStorage,
    get_storage,
)
from .certs import (
    MISSING_CERT_HELP,
    bundled_ca_path,
    outdated_cert_hint,
    resolve_client_certs,
)
from .credentials import generate_credentials
from .keys import key_code
from .protocol import AuthMethod, detect_protocol, get_auth_method, get_auth_method_order
from .topics import (
    TOPIC_APP_ICONS_RESPONSE,
    TOPIC_APPS_CHANGE,
    TOPIC_GET_APP_ICONS,
    TOPIC_KEYBOARD,
    TOPIC_KEYBOARD_TEXT,
    TOPIC_KEYBOARD_TEXT_UI,
    TOPIC_SOURCE_CHANGE,
    TOPIC_SOURCE_INSERT,
    TOPIC_STOP_CASTING,
    APPS,
    CLIENT_ID,
    SOURCE_MAP,
    TOPIC_AUTH,
    TOPIC_AUTH_CLOSE,
    TOPIC_GET_TOKEN,
    TOPIC_VIDAA_CONNECT,
    TOPIC_VIDAA_CONNECT_RESPONSE,
    TOPIC_HOTEL_MODE,
    TOPIC_GET_APPS,
    TOPIC_GET_SOURCES,
    TOPIC_GET_STATE,
    TOPIC_GET_VOLUME,
    TOPIC_GET_TV_INFO,
    TOPIC_GET_DEVICE_INFO,
    TOPIC_GET_CAPABILITY,
    TOPIC_LAUNCH_APP,
    TOPIC_SEND_KEY,
    TOPIC_SEND_TEXT,
    TOPIC_SET_SOURCE,
    TOPIC_SET_VOLUME,
    TOPIC_APPS_RESPONSE,
    TOPIC_SOURCES_RESPONSE,
    TOPIC_STATE_DIRECT,
    TOPIC_STATE_RESPONSE,
    TOPIC_TV_SLEEP,
    TOPIC_VOLUME_RESPONSE,
    TOPIC_AUTH_RESPONSE,
    TOPIC_AUTH_CODE_RESPONSE,
    TOPIC_TOKEN_RESPONSE,
    TOPIC_TV_INFO_RESPONSE,
    TOPIC_DEVICE_INFO_RESPONSE,
    TOPIC_CAPABILITY_RESPONSE,
    get_topic,
)


# The statetype a TV reports while in standby. The trailing digit is NOT a
# sleep depth and must not be matched as a prefix - it is closer to a
# direction. Captured from a real TV:
#
#   press power  -> {"statetype": "fake_sleep_0"}   going to standby
#   press power  -> {"statetype": "fake_sleep_1"}   waking up, immediately
#                   followed by {"statetype": "remote_launcher"}
#
# So fake_sleep_1 means the TV is coming ON. Treating "fake_sleep*" as asleep
# would report it off at the exact moment it is being switched on.
SLEEP_STATE = "fake_sleep_0"


def is_sleeping(state: Optional[dict]) -> bool:
    """Whether a state payload describes a TV that is asleep."""
    if not state:
        return False
    return state.get("statetype") == SLEEP_STATE


def _serialized(method):
    """Serialize blocking operations, never MQTT callbacks."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._operation_lock:
            return method(self, *args, **kwargs)
    return wrapped


class AppListTimeoutError(RuntimeError):
    """The connected TV did not return its application list."""


class AppNotFoundError(ValueError):
    """The requested app is absent from the TV's returned list."""


class VidaaTV:
    """Client to control Hisense TV via MQTT."""

    _SOURCE_RETRY_INTERVAL_SECONDS = 60.0

    # volume_type values: the TV's speakers, and an external amplifier such as
    # a soundbar on ARC/eARC. The TV reports whichever is in use.
    _VOLUME_TYPES = (0, 1)
    _VOLUME_TYPE_MUTE = 2

    _KEYBOARD_TOPICS = (TOPIC_KEYBOARD, TOPIC_KEYBOARD_TEXT, TOPIC_KEYBOARD_TEXT_UI)
    _LIST_CHANGE_TOPICS = (TOPIC_SOURCE_INSERT, TOPIC_SOURCE_CHANGE, TOPIC_APPS_CHANGE)

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        username: str = DEFAULT_MQTT_USERNAME,
        password: str = DEFAULT_MQTT_PASSWORD,
        client_id: str = DEFAULT_CLIENT_ID,
        use_ssl: bool = True,
        verify_ssl: bool = False,
        certfile: Optional[str] = None,
        keyfile: Optional[str] = None,
        enable_persistence: bool = True,
        storage: Optional[TokenStorage] = None,
        on_state_change: Optional[Callable[[dict], None]] = None,
        on_auth_required: Optional[Callable[[], None]] = None,
        mac_address: Optional[str] = None,
        use_dynamic_auth: bool = False,
        brand: str = "his",
        auth_method: Optional[AuthMethod] = None,
        auto_detect_protocol: bool = True,
        allow_static_auth: bool = True,
    ):
        """Initialize the Hisense TV client.

        Args:
            host: TV IP address
            port: MQTT port (default 36669)
            username: MQTT username (default 'hisenseservice')
            password: MQTT password (default 'multimqttservice')
            client_id: Client identifier for MQTT topics
            use_ssl: Enable SSL/TLS connection
            verify_ssl: When True, validate the TV's server certificate against
                the bundled RemoteCA root (hostname check is always skipped, as
                the cert CN is "RemoteCA"). Default False keeps the historic
                no-verification behavior for these self-signed, on-LAN certs.
            certfile: Path to client certificate file (PEM format)
            keyfile: Path to client private key file (PKCS8 format)
            enable_persistence: Save/load auth tokens for automatic reconnection
            storage: Custom TokenStorage instance (uses default if None)
            on_state_change: Callback for state updates
            on_auth_required: Callback when TV requires PIN authentication
            mac_address: Device MAC address (required for dynamic auth)
            use_dynamic_auth: Use dynamic credential generation algorithm
            brand: TV brand identifier (default 'his' for Hisense)
            auth_method: Authentication method (LEGACY, MIDDLE, MODERN).
                        If None and auto_detect_protocol is True, will auto-detect.
            auto_detect_protocol: Automatically detect protocol version from TV.
                                 Only used when auth_method is None.
            allow_static_auth: Whether STATIC (the fixed pre-dynamic firmware
                              login) may be selected by detection or fallback.
                              Set False to force the dynamic algorithm.
        """
        self.host = host
        self.port = port
        self.client_id = client_id
        # The client_id as supplied, before any auth method overwrote
        # self.client_id with a generated one.
        self._base_client_id = client_id
        # The topic client id for static auth - the identity the TV authorizes
        # after a PIN, so it must survive restarts. Distinct from the MQTT
        # client id, which only has to be unique on the TV's broker.
        self._topic_client_id = client_id
        self.use_ssl = use_ssl
        self.verify_ssl = verify_ssl
        self.enable_persistence = enable_persistence
        self.on_state_change = on_state_change
        self.on_auth_required = on_auth_required
        # Assign after construction if you care about hotel mode; adding it to
        # the constructor would change the signature for every caller.
        self.on_hotel_mode_change: Optional[Callable[[Optional[str]], None]] = None
        # Likewise. These run on the MQTT thread, so they must not call back
        # into this client: a request would wait for a reply only that thread
        # can deliver. on_keyboard_change gets (is_open, text).
        self.on_keyboard_change: Optional[Callable[[bool, str], None]] = None
        self.on_sources_change: Optional[Callable[[], None]] = None
        self.on_apps_change: Optional[Callable[[], None]] = None
        self.mac_address = mac_address
        self.use_dynamic_auth = use_dynamic_auth
        self.brand = brand
        # True once credentials came from storage: a failure then means the TV
        # dropped the pairing, so retrying other auth methods is pointless (and
        # would discard the client_id the TV authorized).
        self._using_saved_creds = False
        self._warned_missing_certs = False

        # Protocol detection and auth method
        self._auth_method = auth_method
        self._protocol_version: Optional[int] = None
        self._auto_detect_protocol = auto_detect_protocol
        self._allow_static_auth = allow_static_auth

        # Token storage
        self._storage = storage or (get_storage() if enable_persistence else None)
        self._access_token: Optional[str] = None
        self._authenticated = False
        self._auth_required = False

        self._connected = False
        # Last CONNACK return code seen. Only an authorization rejection (4/5)
        # means the credentials were wrong; a TCP/TLS failure or timeout means
        # the TV is off or unreachable, and retrying other auth methods there
        # would just multiply the connect timeout.
        self._last_connack_rc: Optional[int] = None
        self._login_rejected = False
        self._response_event = threading.Event()
        self._operation_lock = threading.RLock()
        self._response_lock = threading.Lock()
        self._expected_response_topics = set()
        self._auth_event = threading.Event()
        # Set when the TV confirms the PIN dialog is on screen, so pairing can
        # wait for that instead of assuming it worked.
        self._pin_event = threading.Event()
        # Set when the TV acknowledges vidaa_app_connect. Weaker than
        # _pin_event: it means the request was accepted, not that a PIN is
        # showing. Firmware that never sends the authentication push has this
        # as the only evidence pairing was even received.
        self._connect_ack_event = threading.Event()
        # Last hotel_mode the TV broadcast, or None if it never has. In hotel
        # mode source switching and app launches can be silently ignored.
        self._hotel_mode: Optional[str] = None
        # Set whenever a state broadcast arrives, so get_state() can tell "the
        # TV answered" from "the state happens to be unchanged" - a distinction
        # the payload alone cannot make.
        self._state_event = threading.Event()
        # Consecutive gettvstate requests this TV has ignored. Some firmware
        # only broadcasts state when it CHANGES and never answers the request,
        # in which case waiting the full timeout every poll is pure waste.
        self._state_unanswered = 0
        # Set once the access token has actually been received and saved, so
        # pairing can wait for persistence instead of returning on PIN-accept.
        self._token_event = threading.Event()
        self._last_response: Optional[dict] = None
        self._state: dict = {}
        # On-screen keyboard: None until the TV reports it
        self._keyboard_open: Optional[bool] = None
        self._keyboard_text = ""
        self._cached_volume: Optional[int] = None  # Cache volume from broadcasts
        # Mute status from broadcasts, or None until the TV reports one
        self._cached_muted: Optional[bool] = None
        self._source_ids: Dict[str, str] = {}
        self._source_ids_last_requested_at: Optional[float] = None

        # Track if we need to refresh token after connecting
        self._pending_token_refresh = False
        self._refresh_token: Optional[str] = None

        # Resolve the client certificate/key pair once, so the initial connect
        # and any later reconnect use the same source (explicit args, env var,
        # ~/.config/pyvidaa/certs, or a repo-local ./certs).
        self._certs = resolve_client_certs(certfile, keyfile)

        # Check for saved credentials first (after successful pairing)
        saved_creds = self._load_saved_credentials()
        if saved_creds:
            if saved_creds.get("auth_method") == AuthMethod.STATIC.value:
                # Pre-dynamic firmware issues no token: the TV authorizes the
                # client_id itself once the PIN is accepted. Rebuild the fixed
                # login rather than reading a password back off disk.
                self._auth_method = AuthMethod.STATIC
                # Restore the authorized topic id; the MQTT id is per-connection
                # and deliberately not reused.
                self._topic_client_id = saved_creds["client_id"]
                self.client_id = saved_creds["client_id"]
                self._mqtt_client_id = self._static_mqtt_client_id()
                self._username = DEFAULT_MQTT_USERNAME
                self._password = DEFAULT_MQTT_PASSWORD
                self._authenticated = True
                self._using_saved_creds = True
                if saved_creds.get("protocol_version"):
                    self._protocol_version = saved_creds["protocol_version"]
                _LOGGER.debug(
                    "Using saved static-auth pairing: client_id=%s",
                    self.client_id,
                )

            elif saved_creds.get("needs_reauth"):
                # Both tokens expired - need fresh pairing
                _LOGGER.info("Stored tokens expired. Need to re-authenticate.")
                if use_dynamic_auth and mac_address:
                    # Fall through to generate fresh credentials
                    saved_creds = None
                else:
                    _LOGGER.warning("Cannot generate fresh credentials without mac_address")

            elif saved_creds.get("needs_refresh"):
                # Access token expired but refresh token valid
                # Connect with refresh token, then refresh
                self._mqtt_client_id = saved_creds["client_id"]
                self._username = saved_creds["mqtt_username"]
                # Use refresh token as password for initial connection
                self._password = saved_creds["refresh_token"]
                self._refresh_token = saved_creds["refresh_token"]
                self._pending_token_refresh = True
                self.client_id = saved_creds["client_id"]
                self._using_saved_creds = True
                # Restore auth method from saved credentials
                if saved_creds.get("auth_method"):
                    self._auth_method = AuthMethod(saved_creds["auth_method"])
                if saved_creds.get("protocol_version"):
                    self._protocol_version = saved_creds["protocol_version"]
                hours_left = saved_creds.get("refresh_expires_in", 0) // 3600
                _LOGGER.info("Access token expired. Will refresh (refresh token valid for %dh)...", hours_left)

            elif saved_creds.get("access_token"):
                # Valid access token - use it
                self._mqtt_client_id = saved_creds["client_id"]
                self._username = saved_creds["mqtt_username"]
                self._password = saved_creds["access_token"]  # KEY: accesstoken as password!
                self._access_token = saved_creds["access_token"]
                self._refresh_token = saved_creds.get("refresh_token")
                self._authenticated = True
                self.client_id = saved_creds["client_id"]
                self._using_saved_creds = True
                # Restore auth method from saved credentials
                if saved_creds.get("auth_method"):
                    self._auth_method = AuthMethod(saved_creds["auth_method"])
                if saved_creds.get("protocol_version"):
                    self._protocol_version = saved_creds["protocol_version"]
                hours_left = saved_creds.get("access_expires_in", 0) // 3600
                _LOGGER.debug("Using saved credentials (valid for %dh): client_id=%s...", hours_left, self._mqtt_client_id[:30])

        # A paired TV already has the credentials and protocol we need.
        # Restore them before considering UPnP: sleeping TVs cannot answer
        # discovery, and retrying it on every reconnect wastes ~30 seconds.
        if not saved_creds:
            # Auto-detect protocol if needed and dynamic auth is enabled
            if use_dynamic_auth and auth_method is None and auto_detect_protocol:
                self._protocol_version = detect_protocol(host)
                self._auth_method = get_auth_method(self._protocol_version)
                if self._auth_method == AuthMethod.STATIC and not allow_static_auth:
                    # Dynamic auth was forced; use the oldest dynamic method.
                    self._auth_method = AuthMethod.LEGACY
                if self._protocol_version is not None:
                    _LOGGER.info("Detected protocol version: %s -> %s", self._protocol_version, self._auth_method.value)
                else:
                    _LOGGER.warning("Could not detect protocol. Using %s auth (will try fallback if fails)", self._auth_method.value)

            method = self._auth_method
            if method is None:
                method = AuthMethod.MODERN if use_dynamic_auth else AuthMethod.STATIC
            if method != AuthMethod.STATIC and not mac_address:
                _LOGGER.warning(
                    "%s auth needs a MAC address to build a client_id, and none "
                    "is available; falling back to static credentials. Provide "
                    "the TV's MAC to use dynamic auth.", method.value
                )
                method = AuthMethod.STATIC

            if method == AuthMethod.STATIC:
                # Fixed credentials (the pre-dynamic firmware path). The
                # client_id must stay stable across runs: the TV authorizes the
                # id itself rather than issuing a token. Honour any
                # username/password the caller supplied.
                self._auth_method = AuthMethod.STATIC
                self.client_id = self._topic_client_id
                self._mqtt_client_id = self._static_mqtt_client_id()
                self._username = username
                self._password = password
                self._build_mqtt_client()
            else:
                self._apply_auth_method(method)
        else:
            self._build_mqtt_client()

    def _build_mqtt_client(self) -> None:
        """Create the paho client for the current credentials and configure TLS.

        Called for the initial connection and again for each auth-method
        fallback attempt, so the two paths can never drift apart.
        """
        self._client = mqtt.Client(
            client_id=self._mqtt_client_id,
            clean_session=True,
            protocol=mqtt.MQTTv311,
            transport="tcp"
        )
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.username_pw_set(self._username, self._password)

        if not self.use_ssl:
            return

        if self._certs:
            cert, key = self._certs
            ca_certs, cert_reqs = self._server_verify_args()
            self._client.tls_set(
                ca_certs=ca_certs,
                certfile=cert,
                keyfile=key,
                cert_reqs=cert_reqs,
                tls_version=ssl.PROTOCOL_TLS,
            )
            # Always skip hostname checking: the TV's cert CN is "RemoteCA",
            # not its IP. When verifying, the chain is still validated.
            self._client.tls_insecure_set(True)
        else:
            # No client cert found. Mutual TLS is required by some protocol
            # versions, so warn (with guidance) and fall back to plain TLS.
            # Warn once, not once per fallback attempt.
            if not self._warned_missing_certs:
                _LOGGER.warning("%s", MISSING_CERT_HELP)
                self._warned_missing_certs = True
            context = ssl.create_default_context()
            if not self.verify_ssl:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            self._client.tls_set_context(context)

    def _static_mqtt_client_id(self) -> str:
        """A unique MQTT client id for a static-auth connection.

        The TV authorizes the *topic* client id (self.client_id), not this one -
        which is how a Mosquitto bridge pairs while using a fixed MQTT clientid
        for every install. This id only has to be unique on the TV's broker:
        two live connections sharing one client id make the broker kick each in
        turn (MQTT 3.1.1 s3.1.4), producing an endless reconnect loop.
        """
        return f"{self._base_client_id}_{uuid.uuid4().hex[:8]}"

    def _apply_auth_method(self, method: AuthMethod) -> None:
        """Generate credentials for `method` and rebuild the paho client."""
        creds = generate_credentials(
            mac_address=self.mac_address,
            brand=self.brand,
            auth_method=method,
            client_id=self._topic_client_id,
        )
        self._auth_method = method
        self._username = creds.username
        self._password = creds.password
        self.client_id = creds.client_id

        if method == AuthMethod.STATIC:
            # Topic id stays put (the TV authorized it); MQTT id must not clash.
            self._mqtt_client_id = self._static_mqtt_client_id()
        else:
            # Dynamic auth hashes the client_id, and the TV recomputes it, so
            # the MQTT id has to be exactly the generated one.
            self._mqtt_client_id = creds.client_id

        _LOGGER.debug(
            "Using %s auth: client_id=%s (mqtt id %s)",
            method.value, self.client_id[:30], self._mqtt_client_id[:40],
        )
        self._build_mqtt_client()

    def _server_verify_args(self):
        """Return (ca_certs, cert_reqs) for the mutual-TLS handshake.

        When verify_ssl is set, validate the TV's server certificate against the
        bundled RemoteCA root; otherwise skip server verification (the historic
        default, since these certs are self-signed and on the local network).
        """
        if self.verify_ssl:
            ca = bundled_ca_path()
            if ca:
                return ca, ssl.CERT_REQUIRED
            _LOGGER.warning(
                "verify_ssl=True but bundled RemoteCA was not found; "
                "falling back to no server verification."
            )
        return None, ssl.CERT_NONE

    def _load_saved_credentials(self) -> Optional[dict]:
        """Load saved credentials from storage for reconnection.

        Returns:
            Dict with client_id, mqtt_username, access_token, and status info
            if valid creds exist, None otherwise
        """
        if not self._storage:
            return None

        token_data = self._storage.get_token(host=self.host, port=self.port)
        if not token_data:
            return None

        # Need all three to use saved credentials
        client_id = token_data.get("client_id")
        mqtt_username = token_data.get("mqtt_username")
        access_token = token_data.get("access_token")
        refresh_token = token_data.get("refresh_token")

        if not (client_id and mqtt_username):
            return None

        # Get token status
        status = self._storage.get_token_status(host=self.host, port=self.port)

        return {
            "client_id": client_id,
            "mqtt_username": mqtt_username,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "uuid": token_data.get("uuid"),
            "needs_refresh": status.get("needs_refresh", False),
            "needs_reauth": status.get("needs_reauth", False),
            "access_expires_in": status.get("access_expires_in", 0),
            "refresh_expires_in": status.get("refresh_expires_in", 0),
            "auth_method": token_data.get("auth_method"),
            "protocol_version": token_data.get("protocol_version"),
        }

    def _load_saved_token(self) -> bool:
        """Load saved token from storage.

        Returns:
            True if valid token was loaded
        """
        if not self._storage:
            return False

        token_data = self._storage.get_token(host=self.host, port=self.port)
        if token_data and not token_data.get("needs_refresh"):
            self._access_token = token_data.get("access_token")
            self._authenticated = True
            return True

        return False

    @_serialized
    def connect(self, timeout: float = 10.0, auto_auth: bool = True, auto_refresh: bool = True, try_fallback: bool = True) -> bool:
        """Connect to the TV.

        Args:
            timeout: Connection timeout in seconds
            auto_auth: Automatically use saved auth token if available
            auto_refresh: Automatically refresh expired access token
            try_fallback: If the TV rejects the credentials, try the remaining
                         auth methods sequentially

        Returns:
            True if connected successfully
        """
        try:
            # Clean up any existing connection first
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:
                pass
            self._connected = False
            self._last_connack_rc = None
            self._login_rejected = False

            # Paho's TCP timeout is separate from our CONNACK wait below.
            self._client.connect_timeout = timeout
            self._client.connect(self.host, self.port, keepalive=DEFAULT_KEEPALIVE)
            self._client.loop_start()

            # Wait for connection
            start = time.time()
            while not self._connected and (time.time() - start) < timeout:
                time.sleep(0.1)

            if not self._connected:
                # Connection failed - stop loop and try fallback if enabled
                self._client.loop_stop()
                if try_fallback and self._should_try_fallback():
                    return self._connect_with_fallback(timeout=timeout, auto_refresh=auto_refresh)
                return False

            # If we have a pending token refresh, do it now
            if auto_refresh and self._pending_token_refresh:
                if not self.refresh_token(timeout=timeout):
                    _LOGGER.warning("Token refresh failed, connection may not work")
                    # Don't disconnect - let caller decide what to do

            return self._connected
        except Exception as e:
            _LOGGER.debug("Connection failed: %s", e)
            # Stop loop on failure
            try:
                self._client.loop_stop()
            except Exception:
                pass
            # Try fallback on exception too
            if try_fallback and self._should_try_fallback():
                return self._connect_with_fallback(timeout=timeout, auto_refresh=auto_refresh)
            return False

    def _should_try_fallback(self) -> bool:
        """Whether a failed connect is worth retrying with other auth methods.

        Only an authorization rejection means the credentials were wrong. A
        refused/timed-out connection means the TV is off or unreachable, and
        walking the whole method chain there would just multiply the connect
        timeout on every poll.
        """
        if self._last_connack_rc not in (4, 5):
            return False

        # Credentials that came from storage were accepted by the TV once. A
        # rejection now means the pairing was dropped (or the token expired
        # server-side), which re-pairing fixes and a different algorithm does
        # not - and switching would discard the client_id the TV authorized.
        if self._using_saved_creds:
            return False

        return True

    def _connect_with_fallback(self, timeout: float = 10.0, auto_refresh: bool = True) -> bool:
        """Try connecting with different auth methods until one works.

        Called when the TV rejected the credentials from the first attempt.

        Args:
            timeout: Connection timeout in seconds per attempt
            auto_refresh: Automatically refresh expired access token

        Returns:
            True if connected successfully with any auth method
        """
        auth_methods = [
            m
            for m in get_auth_method_order(self._protocol_version)
            if m != self._auth_method
        ]

        if not self._allow_static_auth:
            auth_methods = [m for m in auth_methods if m != AuthMethod.STATIC]

        # Every method except STATIC derives its client_id from the MAC.
        if not self.mac_address:
            auth_methods = [m for m in auth_methods if m == AuthMethod.STATIC]

        for method in auth_methods:
            _LOGGER.info("Trying %s authentication...", method.value)
            self._apply_auth_method(method)
            self._last_connack_rc = None

            # Try connecting
            try:
                self._client.connect_timeout = timeout
                self._client.connect(self.host, self.port, keepalive=DEFAULT_KEEPALIVE)
                self._client.loop_start()

                start = time.time()
                while not self._connected and (time.time() - start) < timeout:
                    time.sleep(0.1)

                if self._connected:
                    _LOGGER.info("Connected successfully with %s authentication!", method.value)
                    if auto_refresh and self._pending_token_refresh:
                        if not self.refresh_token(timeout=timeout):
                            _LOGGER.warning("Token refresh failed")
                    return True
                else:
                    self._client.loop_stop()
                    self._client.disconnect()
            except Exception as e:
                _LOGGER.debug("  %s auth failed: %s", method.value, e)
                try:
                    self._client.loop_stop()
                    self._client.disconnect()
                except Exception:
                    pass

        _LOGGER.error("All authentication methods failed")
        return False

    @_serialized
    def disconnect(self):
        """Disconnect from the TV."""
        self._client.loop_stop()
        self._client.disconnect()
        self._connected = False

    def _on_connect(self, client, userdata, flags, rc):
        """Handle connection callback."""
        self._last_connack_rc = rc
        first_rejection = rc in (4, 5) and not self._login_rejected
        # Not reset between fallback attempts, so a rejection stays visible
        # even if a later attempt fails for another reason.
        self._login_rejected = rc in (4, 5) or (self._login_rejected and rc != 0)
        if rc == 0:
            self._connected = True
            _LOGGER.info("Connected to TV at %s:%s", self.host, self.port)
            # Subscribe to response topics
            self._client.subscribe(TOPIC_STATE_RESPONSE)
            # Some firmware answers gettvstate to the asking client rather than
            # re-broadcasting it, in which case this is the only place the
            # answer appears.
            self._client.subscribe(get_topic(TOPIC_STATE_DIRECT, self.client_id))
            # The TV's standby announcement. Without this the only evidence it
            # has gone is that it stops answering, which takes a poll to notice.
            self._client.subscribe(TOPIC_TV_SLEEP)
            self._client.subscribe(TOPIC_VOLUME_RESPONSE)
            # Volume change broadcasts (platform_service path)
            self._client.subscribe("/remoteapp/mobile/broadcast/platform_service/actions/volumechange")
            self._client.subscribe(get_topic(TOPIC_SOURCES_RESPONSE, self.client_id))
            self._client.subscribe(get_topic(TOPIC_APPS_RESPONSE, self.client_id))

            # Subscribe to authentication and token topics
            self._client.subscribe(get_topic(TOPIC_AUTH_RESPONSE, self.client_id))
            self._client.subscribe(get_topic(TOPIC_AUTH_CODE_RESPONSE, self.client_id))
            self._client.subscribe(get_topic(TOPIC_TOKEN_RESPONSE, self.client_id))

            # Subscribe to device info topics
            self._client.subscribe(get_topic(TOPIC_TV_INFO_RESPONSE, self.client_id))
            self._client.subscribe(get_topic(TOPIC_DEVICE_INFO_RESPONSE, self.client_id))
            self._client.subscribe(get_topic(TOPIC_CAPABILITY_RESPONSE, self.client_id))

            # The TV's reply to vidaa_app_connect, and hotel mode changes. Both
            # are routed explicitly in _on_message - see the warning on the
            # state branch about broadcasts falling through to it.
            self._client.subscribe(
                get_topic(TOPIC_VIDAA_CONNECT_RESPONSE, self.client_id)
            )
            self._client.subscribe(TOPIC_HOTEL_MODE)
            self._client.subscribe(get_topic(TOPIC_APP_ICONS_RESPONSE, self.client_id))
            for topic in self._KEYBOARD_TOPICS + self._LIST_CHANGE_TOPICS:
                self._client.subscribe(topic)

            # If we have a saved token, we're already authenticated
            if self._access_token:
                self._authenticated = True
        else:
            # Map common MQTT CONNACK codes to actionable messages.
            reasons = {
                1: "unacceptable protocol version",
                2: "client_id rejected",
                3: "server unavailable",
                4: "bad username or password",
                5: "not authorized - older firmware needs static credentials "
                   "(try auth mode 'static'); otherwise check the TV clock "
                   "(date/time, timezone, DST), since time-based credentials "
                   "are rejected when clocks disagree, and stale saved tokens "
                   "can also cause this (try 'tv auth clear')",
            }
            detail = reasons.get(rc, "unknown error")
            _LOGGER.error("Connection to %s:%s failed with code %s (%s)",
                          self.host, self.port, rc, detail)
            # Once per connect, not once per login method tried.
            hint = outdated_cert_hint(self._certs[0]) if first_rejection and self._certs else None
            if hint:
                _LOGGER.warning("%s", hint)
            # The TV rejected us; paho would otherwise keep reconnecting with
            # the same (already-rejected, and for dynamic auth already-stale)
            # credentials, logging the same error every couple of seconds.
            # Safe from this callback: loop_stop() skips joining its own thread.
            try:
                self._client.loop_stop()
            except Exception:  # pragma: no cover - defensive
                pass

    # paho MQTT_ERR_* codes worth explaining when a session drops unexpectedly.
    _DISCONNECT_REASONS = {
        1: "protocol error",
        4: "no connection",
        7: "connection lost - the TV closed the socket. If this repeats every "
           "few seconds, another client is probably using the same MQTT "
           "client id",
        14: "socket error",
        16: "keepalive timeout - the TV stopped responding, which is what "
            "happens when it is switched off without closing the connection",
    }

    def _on_disconnect(self, client, userdata, rc):
        """Handle disconnection callback."""
        was_connected = self._connected
        self._connected = False
        self._state_event.clear()
        # Everything we knew was learned before the TV went away, so do not let
        # a reconnect resurrect a stale "on HDMI2". The same goes for what we
        # learned about its manners: a reboot or a firmware update may change
        # whether it answers.
        self._state = {}
        self._keyboard_open, self._keyboard_text = None, ""
        self._state_unanswered = 0
        if rc == 0 or not was_connected:
            return
        # Sleep commonly closes the socket or lets keepalive expire. Retain
        # the event in the informational log without treating standby as an
        # error. Protocol/other failures still warrant a warning.
        log = _LOGGER.info if rc in (7, 16) else _LOGGER.warning
        log(
            "Disconnected from %s:%s (code %s: %s)",
            self.host, self.port, rc,
            self._DISCONNECT_REASONS.get(rc, "unexpected disconnect"),
        )

    def _on_message(self, client, userdata, msg):
        """Handle incoming messages."""
        # A push to .../ui_service/data/authentication means the TV has put the
        # PIN dialog on screen. It carries an empty payload, so this has to be
        # handled before any JSON parsing - otherwise the one signal that
        # pairing actually started is silently dropped.
        # The TV telling us it is going to standby, on the topic the
        # bridge-based integrations key their OFF state off. Not every model
        # uses it - one captured TV announces standby purely as a fake_sleep_0
        # state on the broadcast topic and never sends this at all - so treat
        # it as an accelerator, not the only route. Synthesising a sleep state
        # keeps every existing consumer working unchanged.
        if msg.topic.endswith("/platform_service/actions/tvsleep"):
            _LOGGER.info("TV announced standby")
            self._state = {"statetype": "fake_sleep_0"}
            self._state_event.set()
            if self.on_state_change:
                self.on_state_change(self._state)
            return

        if msg.topic.endswith("/ui_service/data/authentication"):
            _LOGGER.info("TV is displaying the pairing PIN")
            self._auth_required = True
            self._pin_event.set()
            if self.on_auth_required:
                self.on_auth_required()
            if not msg.payload:
                return

        # Hotel mode is a broadcast, so it MUST be handled before anything that
        # keys off the topic being a broadcast, and must not fall through to the
        # generic branch - that would set _response_event and unblock whichever
        # unrelated command happened to be waiting.
        if msg.topic == TOPIC_HOTEL_MODE:
            try:
                mode = json.loads(msg.payload.decode()).get("hotel_mode")
            except (ValueError, AttributeError):
                mode = None
            self._hotel_mode = mode
            _LOGGER.info("TV reported hotel mode: %s", mode)
            if self.on_hotel_mode_change:
                self.on_hotel_mode_change(mode)
            return

        # Broadcasts too, so they return early for the same reason.
        if msg.topic in self._KEYBOARD_TOPICS:
            self._handle_keyboard(msg)
            return
        if msg.topic in self._LIST_CHANGE_TOPICS:
            if msg.topic == TOPIC_APPS_CHANGE:
                callback = self.on_apps_change
            else:
                # Ask for the list again the next time an input is selected.
                self._source_ids = {}
                self._source_ids_last_requested_at = None
                callback = self.on_sources_change
            if callback:
                callback()
            return

        # The TV acknowledging vidaa_app_connect. This confirms the request was
        # accepted, which is NOT the same as a PIN being on screen - an already
        # authorized client gets connect_result 1 with no dialog. Tracked
        # separately from _pin_event so start_pairing can tell them apart.
        if msg.topic.endswith("/ui_service/data/vidaa_app_connect"):
            try:
                result = json.loads(msg.payload.decode()).get("connect_result")
            except (ValueError, AttributeError):
                result = None
            _LOGGER.debug("TV acknowledged vidaa_app_connect: %s", result)
            self._connect_ack_event.set()
            return

        try:
            payload = json.loads(msg.payload.decode())
            self._capture_response(msg.topic, payload)

            # The TV occasionally publishes bare JSON scalars (e.g. a string)
            # instead of an object. Only unblock the matching waiter; never
            # pass it to the dict-expecting handlers below (they call .get()).
            if not isinstance(payload, dict):
                _LOGGER.debug("Non-dict payload on %s: %r", msg.topic, payload)
                return

            # Handle token issuance response
            if "tokenissuance" in msg.topic:
                self._handle_token_response(payload)
            # Handle authentication responses (PIN verification)
            elif "authentication" in msg.topic:
                self._handle_auth_response(payload)
            # Handle volume response (broadcast topic but needs response event)
            elif "/volume" in msg.topic or "volumechange" in msg.topic:
                _LOGGER.debug("Volume response on %s: %s", msg.topic, payload)
                volume_type = payload.get("volume_type", 0)
                if volume_type in self._VOLUME_TYPES:
                    for field in ["volume_value", "volume", "value"]:
                        if field in payload:
                            try:
                                self._cached_volume = int(payload[field])
                                break
                            except (ValueError, TypeError):
                                pass
                elif volume_type == self._VOLUME_TYPE_MUTE:  # 0=unmuted, 1=muted
                    mute_val = payload.get("volume_value", 0)
                    self._cached_muted = (mute_val == 1)
            # A state answer, whether broadcast to everyone or addressed to us
            # directly. Matched exactly: testing for "broadcast" anywhere in the
            # topic meant ANY future broadcast subscription - hotelmodechange,
            # bwsinputdata - would land here and overwrite the power state with
            # an unrelated payload. With statetype then absent the TV reads as
            # on, with its source and app silently cleared. Route new topics
            # explicitly instead, as tvsleep and the auth push already are.
            # Note this branch deliberately does NOT set _response_event.
            elif msg.topic in (
                TOPIC_STATE_RESPONSE,
                get_topic(TOPIC_STATE_DIRECT, self.client_id),
            ):
                self._state = payload
                # Record that the TV answered, even if the payload is identical
                # to the last one - that is what proves it is still alive.
                self._state_event.set()
                # It talks. Go back to waiting properly for its replies.
                self._state_unanswered = 0
                # Check if auth is required from state
                if payload.get("statetype") == "authentication":
                    self._auth_required = True
                    if self.on_auth_required:
                        self.on_auth_required()
                if self.on_state_change:
                    self.on_state_change(payload)
        except ValueError:  # Bad JSON, or not UTF-8
            _LOGGER.debug("Ignoring malformed payload on %s", msg.topic)

    def _handle_keyboard(self, msg):
        """Record whether the on-screen keyboard is open, and its text."""
        # On connecting, the broker replays the last message it stored. That can
        # be old: it said "open" with the TV on its home screen.
        if getattr(msg, "retain", False):
            return
        raw = msg.payload.decode("utf-8", errors="replace")
        if msg.topic == TOPIC_KEYBOARD:
            # The app only tests whether the message contains a 1.
            is_open = "1" in raw
            text = self._keyboard_text if is_open else ""
        else:
            try:
                payload = json.loads(raw)
                status = payload.get("vkbstatus", payload.get("vkb_status"))
                text = payload.get("inputdata", payload.get("input_data"))
            except (ValueError, AttributeError):
                _LOGGER.debug("Ignoring malformed payload on %s", msg.topic)
                return
            is_open = str(status) == "1"
            text = str(text or "")
        if (is_open, text) == (self._keyboard_open, self._keyboard_text):
            return
        self._keyboard_open, self._keyboard_text = is_open, text
        if self.on_keyboard_change:
            self.on_keyboard_change(is_open, text)

    def _handle_auth_response(self, payload: dict):
        """Handle authentication response from TV.

        Args:
            payload: Authentication response payload
        """
        if not isinstance(payload, dict):
            return
        # Check for PIN accepted (result: 1 from authenticationcode)
        if payload.get("result") == 1:
            # PIN was accepted, mark as authenticated
            # Token will come separately on tokenissuance topic
            self._authenticated = True
            self._auth_required = False
            self._auth_event.set()

        # Check if auth is required
        elif payload.get("statetype") == "authenticationcode":
            self._auth_required = True
            if self.on_auth_required:
                self.on_auth_required()

    def _handle_token_response(self, payload: dict):
        """Handle token issuance response from TV.

        Args:
            payload: Token response payload with accesstoken/refreshtoken
        """
        if not isinstance(payload, dict):
            return
        access_token = payload.get("accesstoken")
        refresh_token = payload.get("refreshtoken")

        if access_token:
            self._access_token = access_token
            self._refresh_token = refresh_token or self._refresh_token
            self._password = access_token
            self._client.username_pw_set(self._username, access_token)
            self._authenticated = True
            self._auth_required = False

            # Save full credentials if persistence enabled
            # Important: mqtt_username and client_id are needed for reconnection
            if self._storage:
                self._storage.save_token(
                    # Key by host:port to match the legacy format the CLI
                    # lookups fall back to (storage matches by key, not by the
                    # host field inside entries).
                    device_id=f"{self.host}:{self.port}",
                    host=self.host,
                    port=self.port,
                    access_token=access_token,
                    refresh_token=self._refresh_token,
                    access_token_duration_days=payload.get("accesstoken_duration_day", 7),
                    refresh_token_duration_days=payload.get("refreshtoken_duration_day", 30),
                    client_id=self._mqtt_client_id,  # Full MQTT client ID
                    mqtt_username=self._username,    # MQTT username for reconnection
                    uuid=self.mac_address,           # Store UUID for reference
                    auth_method=self._auth_method.value if self._auth_method else None,
                    protocol_version=self._protocol_version,
                )

            _LOGGER.info("Token received and saved!")
            self._auth_event.set()
            self._token_event.set()

    def _save_static_pairing(self) -> None:
        """Persist a tokenless (pre-dynamic firmware) pairing.

        These TVs issue no token - they authorize the client_id itself - so the
        record exists purely to reuse the same client_id and username on the
        next connect. The password is never written: it is the fixed constant.
        """
        if not self._storage:
            return

        self._storage.save_token(
            device_id=f"{self.host}:{self.port}",
            host=self.host,
            port=self.port,
            access_token=None,
            refresh_token=None,
            # The topic id, which is what the TV authorized - NOT the
            # per-connection MQTT id.
            client_id=self.client_id,
            mqtt_username=self._username,
            uuid=self.mac_address,
            auth_method=AuthMethod.STATIC.value,
            protocol_version=self._protocol_version,
        )
        _LOGGER.info("Pairing saved (static auth, no token issued by this TV)")

    def _publish(self, topic: str, payload: Any = "") -> bool:
        """Publish a message to the TV.

        Args:
            topic: MQTT topic
            payload: Message payload (JSON encoded if a dict or list)

        Returns:
            True if published successfully
        """
        if not self._connected:
            _LOGGER.warning("Not connected to TV")
            return False

        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload)

        result = self._client.publish(topic, payload)
        return result.rc == mqtt.MQTT_ERR_SUCCESS

    def _capture_response(self, topic, payload):
        # Called by the MQTT thread: never acquire the operation lock here.
        # Mute changes share the volume topic, and TVs send one alongside the
        # volume. It must not be taken as the answer to getvolume.
        if isinstance(payload, dict) and payload.get("volume_type") == self._VOLUME_TYPE_MUTE:
            return
        with self._response_lock:
            if topic in self._expected_response_topics and not self._response_event.is_set():
                self._last_response = payload
                self._response_event.set()

    @_serialized
    def _request(self, topic: str, payload: Any = "", timeout: float = 5.0):
        """Wait only for this request's response topics, with one waiter per TV."""
        # Entity metadata probes are optional while the TV is asleep. Keep
        # explicit command failures in _publish visible to their caller.
        if not self._connected:
            return None
        routes = {
            TOPIC_GET_VOLUME: (TOPIC_VOLUME_RESPONSE,
                "/remoteapp/mobile/broadcast/platform_service/actions/volumechange"),
            TOPIC_GET_SOURCES: (TOPIC_SOURCES_RESPONSE,),
            TOPIC_GET_APPS: (TOPIC_APPS_RESPONSE,),
            TOPIC_GET_TV_INFO: (TOPIC_TV_INFO_RESPONSE,),
            TOPIC_GET_DEVICE_INFO: (TOPIC_DEVICE_INFO_RESPONSE,),
            TOPIC_GET_CAPABILITY: (TOPIC_CAPABILITY_RESPONSE,),
            TOPIC_GET_APP_ICONS: (TOPIC_APP_ICONS_RESPONSE,),
        }
        responses = next((responses for request, responses in routes.items()
                          if get_topic(request, self.client_id) == topic), None)
        if responses is None:
            raise ValueError(f"No response route for {topic}")
        with self._response_lock:
            self._expected_response_topics = {get_topic(t, self.client_id) for t in responses}
            self._last_response = None
            self._response_event.clear()
        try:
            if not self._publish(topic, payload):
                return None
            if self._response_event.wait(timeout):
                with self._response_lock:
                    return self._last_response
            return None
        finally:
            with self._response_lock:
                self._expected_response_topics = set()

    # Authentication
    def authenticate(self, pin: str, wait_for_response: bool = True, timeout: float = 10.0) -> bool:
        """Send authentication PIN displayed on TV.

        Args:
            pin: 4-digit PIN shown on TV screen
            wait_for_response: Wait for auth confirmation
            timeout: Timeout for auth response

        Returns:
            True if authentication successful (or sent if not waiting)
        """
        self._auth_event.clear()
        self._token_event.clear()
        topic = get_topic(TOPIC_AUTH, self.client_id)

        # PIN must be sent as integer, not string!
        try:
            pin_int = int(pin)
        except ValueError:
            _LOGGER.error("Invalid PIN: %s", pin)
            return False

        # Send PIN as integer in JSON (critical for auth to work)
        if not self._publish(topic, {"authNum": pin_int}):
            return False

        if not wait_for_response:
            return True

        # Wait for PIN acceptance
        if not self._auth_event.wait(timeout):
            return False
        if not self._authenticated:
            return self._authenticated

        # PIN accepted - request the token and wait for it to actually arrive
        # and be persisted before reporting success (the token issuance is a
        # separate message; returning early raced with disconnect() and lost it).
        self._request_token()
        if self._access_token or self._token_event.wait(timeout):
            if self._access_token is None:
                return False
            # The TV takes commands in the session that paired but sends nothing
            # back: no replies, state or volume. A new one with the token works.
            self._using_saved_creds = True
            if not self.connect(timeout=timeout, try_fallback=False):
                _LOGGER.warning("Paired, but could not reconnect with the new token")
            return True

        if self._is_tokenless_auth():
            # Pre-dynamic firmware never issues a token: accepting the PIN IS
            # the pairing, and the TV authorizes this client_id from now on.
            _LOGGER.info(
                "PIN accepted; this TV issues no token and authorizes "
                "client_id %s directly", self.client_id
            )
            self._save_static_pairing()
            self._token_event.set()
            return True

        _LOGGER.warning("PIN accepted but no access token received within %ss", timeout)
        return False

    def _is_tokenless_auth(self) -> bool:
        """Whether the current auth method belongs to pre-token firmware.

        Only STATIC. A LEGACY TV pairs like newer ones: it shows a PIN after
        vidaa_app_connect and issues a token (seen on an 85U7H, protocol 3160).
        A missing token there is a real failure, and treating it as success
        would leave a client that cannot reconnect.
        """
        return self._auth_method == AuthMethod.STATIC

    def _queries_show_pin(self) -> bool:
        """Whether asking for state or volume opens a PIN dialog on the TV.

        LEGACY firmware answers gettvstate and getvolume that way even when
        paired, and never with data (seen on an 85U7H). Its broadcasts arrive
        normally, so the last broadcast values are used instead.
        """
        return self._auth_method == AuthMethod.LEGACY

    def _request_token(self, refresh_token: str = ""):
        """Request access token (new or refreshed).

        Args:
            refresh_token: If provided, requests a refreshed token.
                          If empty, requests initial token after PIN auth.
        """
        topic = get_topic(TOPIC_GET_TOKEN, self.client_id)
        self._publish(topic, {"refreshtoken": refresh_token})

        if not refresh_token:
            # Close authentication dialog (only for initial auth)
            close_topic = get_topic(TOPIC_AUTH_CLOSE, self.client_id)
            self._publish(close_topic, "")

    @_serialized
    def refresh_token(self, timeout: float = 10.0) -> bool:
        """Refresh the access token using the refresh token.

        Returns:
            True if token was successfully refreshed
        """
        if not self._refresh_token:
            _LOGGER.warning("No refresh token available")
            return False

        if not self._connected:
            _LOGGER.warning("Must be connected to refresh token")
            return False

        self._token_event.clear()
        _LOGGER.info("Refreshing access token...")
        self._request_token(self._refresh_token)

        # Wait for new token
        if self._token_event.wait(timeout):
            if self._access_token:
                _LOGGER.info("Token refreshed successfully!")
                # Update password for future reconnections
                self._password = self._access_token
                self._pending_token_refresh = False
                return True

        _LOGGER.warning("Token refresh failed")
        return False

    def start_pairing(self, wait_for_pin: float = 0.0) -> bool:
        """Start the pairing process to show PIN on TV.

        Call this to initiate pairing, then call authenticate() with the PIN.

        Args:
            wait_for_pin: Seconds to wait for the TV to confirm the PIN dialog
                is on screen (it pushes to .../ui_service/data/authentication).
                0 (the default) sends the request and returns immediately,
                preserving the historic behaviour.

        Returns:
            True if the pairing request was sent - and, when wait_for_pin is
            set, if the TV confirmed the dialog is showing.
        """
        # Subscribe to auth topics
        self._client.subscribe(get_topic(TOPIC_AUTH_RESPONSE, self.client_id))
        self._client.subscribe(get_topic(TOPIC_AUTH_CODE_RESPONSE, self.client_id))
        self._client.subscribe(get_topic(TOPIC_TOKEN_RESPONSE, self.client_id))

        self._client.subscribe(
            get_topic(TOPIC_VIDAA_CONNECT_RESPONSE, self.client_id)
        )

        self._pin_event.clear()
        self._connect_ack_event.clear()

        if self._is_tokenless_auth():
            # Pre-dynamic firmware has no vidaa_app_connect action. It shows the
            # PIN when an unauthorized client sends any ordinary command, then
            # pushes to .../ui_service/data/authentication.
            sent = self._publish(get_topic(TOPIC_GET_STATE, self.client_id), "")
        else:
            # Send vidaa_app_connect to trigger PIN dialog
            topic = get_topic(TOPIC_VIDAA_CONNECT, self.client_id)
            sent = self._publish(topic, {
                "app_version": 2,
                "connect_result": 0,
                "device_type": "Mobile App"
            })

        if not sent or not wait_for_pin:
            return sent

        if self._pin_event.wait(wait_for_pin):
            return True

        # No authentication push. Some firmware acknowledges vidaa_app_connect
        # and shows the PIN without ever sending one, so treating the missing
        # push as failure reported "pairing did not start" at TVs with a PIN
        # plainly on screen. The acknowledgement is weaker evidence - it also
        # arrives when the client is already authorized and no dialog appears -
        # so say which signal was actually seen rather than implying certainty.
        if self._connect_ack_event.is_set():
            _LOGGER.info(
                "TV accepted the pairing request but sent no PIN notification. "
                "Enter the PIN if one is on screen; if client_id %r is already "
                "authorized, none will be shown.", self.client_id,
            )
            return True

        _LOGGER.warning(
            "TV did not confirm the PIN dialog within %ss. It may already have "
            "authorized client_id %r (in which case no PIN is shown), or the "
            "screen is off.", wait_for_pin, self.client_id,
        )
        return False

    def get_hotel_mode(self) -> Optional[str]:
        """Last hotel mode the TV broadcast, e.g. "off".

        None means the TV has not broadcast one since connecting, which is the
        normal case - it only announces hotel mode when it changes. Absence is
        not evidence that hotel mode is off.
        """
        return self._hotel_mode

    def is_authenticated(self) -> bool:
        """Check if currently authenticated with the TV."""
        return self._authenticated

    def needs_authentication(self) -> bool:
        """Check if TV is requesting authentication."""
        return self._auth_required

    def clear_saved_token(self):
        """Clear saved authentication token for this TV.

        Keyword arguments are required: delete_token's first parameter is
        device_id, so passing (host, port) positionally bound the host to
        device_id and the port to host, matched nothing, and silently deleted
        nothing - while the caller reported success.
        """
        if self._storage:
            self._storage.delete_token(host=self.host, port=self.port)
        self._access_token = None
        self._authenticated = False

    def get_saved_token_info(self) -> Optional[dict]:
        """Get information about saved token for this TV.

        Returns:
            Token info dict or None if no token saved
        """
        if self._storage:
            return self._storage.get_token(host=self.host, port=self.port)
        return None

    # State checking
    def _is_tv_on(self, timeout: float = 3.0) -> bool:
        """Check if TV is powered on (not in fake_sleep state).

        Args:
            timeout: Timeout for state query

        Returns:
            True if TV is on, False if off or unreachable
        """
        return self.get_power(timeout) is True

    def get_power(self, timeout: float = 3.0) -> Optional[bool]:
        """Return True if the TV is on, False in standby, None if unknown.

        Some firmware never answers gettvstate and only broadcasts changes, so
        a fresh connection knows nothing. gettvinfo is answered there and says
        the same thing: fake_sleep_state 0 is standby (as in fake_sleep_0).
        """
        state = self.get_state(timeout=timeout)
        if state:
            return not is_sleeping(state)
        if not self._connected:
            return None
        info = self.get_tv_info(timeout=timeout)
        if isinstance(info, dict) and info.get("fake_sleep_state") is not None:
            return str(info["fake_sleep_state"]) != "0"
        return None

    def is_on(self) -> bool:
        """Check if TV is currently powered on.

        Returns:
            True if TV is on, False if off
        """
        return self._is_tv_on()

    # Remote keys
    def send_key(self, key: str, check_state: bool = False) -> bool:
        """Send a remote key press.

        Args:
            key: Key code, or the name of a constant in pyvidaa.keys (e.g.,
                "KEY_POWER", "KEY_VOLUME_UP"). An unknown code is still sent,
                since models differ.
            check_state: If True, check TV is on before sending (except power key)

        Returns:
            True if sent successfully
        """
        key = key_code(key)

        # Skip state check for power key
        if check_state and key != "KEY_POWER":
            if not self._is_tv_on():
                _LOGGER.debug("TV is off. Command not sent.")
                return False

        topic = get_topic(TOPIC_SEND_KEY, self.client_id)
        return self._publish(topic, key)

    @staticmethod
    def _literal_token(char: str) -> str:
        """Return the ``Lit_`` token the TV expects for a single character.

        Args:
            char: A single character to type.

        Returns:
            The token to publish, e.g. ``Lit_a`` or ``Lit_SPACE``.
        """
        specials = {" ": "Lit_SPACE", "\n": "Lit_ENTER", "\t": "Lit_TAB"}
        return specials.get(char, f"Lit_{char}")

    def send_text(
        self,
        text: str,
        delay: float = 0.2,
        clear_first: int = 0,
        check_state: bool = False,
    ) -> bool:
        """Type text into the TV's on-screen keyboard, character by character.

        A text field must already be focused on the TV (its on-screen keyboard
        visible); this types into whatever field has focus. Each character is
        sent as its own ``Lit_<char>`` token on the remote_service ``input``
        action, because the TV has no bulk-text command.

        Args:
            text: The text to type.
            delay: Seconds to wait between keystrokes. Too small a value can
                overrun the TV's input handler and drop characters.
            clear_first: Number of backspaces to send before typing, to clear
                an existing value.
            check_state: If True, do nothing when the TV is off.

        Returns:
            True if every token was published successfully.
        """
        if check_state and not self._is_tv_on():
            _LOGGER.debug("TV is off. Text not sent.")
            return False

        topic = get_topic(TOPIC_SEND_TEXT, self.client_id)
        success = True
        for _ in range(max(0, clear_first)):
            success = self._publish(topic, "Lit_BACKSPACE") and success
            time.sleep(delay)
        for char in text:
            success = self._publish(topic, self._literal_token(char)) and success
            time.sleep(delay)
        return success

    def power(self) -> bool:
        """Toggle power."""
        return self.send_key("KEY_POWER")

    @_serialized
    def power_on(self) -> bool:
        """Turn TV on (only if it's off).

        Returns:
            True if command sent or TV already on; False if its state is unknown.
        """
        is_on = self.get_power()
        if is_on is False:
            return self.send_key("KEY_POWER")
        elif is_on:
            _LOGGER.debug("TV is already on.")
            return True
        else:
            # KEY_POWER is a toggle. A missing reply is not evidence of sleep;
            # blindly sending it could turn off a TV just woken by WoL.
            _LOGGER.debug("TV state is unknown; not toggling power")
            return False

    def power_off(self) -> bool:
        """Turn TV off (only if it's on).

        Reads the state first, because KEY_POWER is a toggle: sending it blind
        to a TV that is already off would switch it back on. A caller that
        already knows the TV is on should send the key itself and skip the
        round-trip.

        Returns:
            True if command sent or TV already off. False if the state could not
            be read, in which case nothing was sent.
        """
        is_on = self.get_power()
        if is_on:
            return self.send_key("KEY_POWER")
        elif is_on is False:
            _LOGGER.debug("TV is already off.")
            return True
        else:
            # No answer: the TV is very likely already off, and KEY_POWER would
            # toggle it back on.
            _LOGGER.debug("TV did not report its state; not sending power off.")
            return False

    def volume_up(self) -> bool:
        """Increase volume."""
        return self.send_key("KEY_VOLUMEUP")

    def volume_down(self) -> bool:
        """Decrease volume."""
        return self.send_key("KEY_VOLUMEDOWN")

    def mute(self) -> bool:
        """Toggle mute."""
        return self.send_key("KEY_MUTE")

    def up(self) -> bool:
        """Navigate up."""
        return self.send_key("KEY_UP")

    def down(self) -> bool:
        """Navigate down."""
        return self.send_key("KEY_DOWN")

    def left(self) -> bool:
        """Navigate left."""
        return self.send_key("KEY_LEFT")

    def right(self) -> bool:
        """Navigate right."""
        return self.send_key("KEY_RIGHT")

    def ok(self) -> bool:
        """Press OK/Enter."""
        return self.send_key("KEY_OK")

    def back(self) -> bool:
        """Go back."""
        return self.send_key("KEY_RETURNS")

    def menu(self) -> bool:
        """Open menu."""
        return self.send_key("KEY_MENU")

    def home(self) -> bool:
        """Go to home screen."""
        return self.send_key("KEY_HOME")

    def exit(self) -> bool:
        """Exit current screen."""
        return self.send_key("KEY_EXIT")

    def play(self) -> bool:
        """Play."""
        return self.send_key("KEY_PLAY")

    def pause(self) -> bool:
        """Pause."""
        return self.send_key("KEY_PAUSE")

    def stop(self) -> bool:
        """Stop."""
        return self.send_key("KEY_STOP")

    # Volume control
    def get_volume(self, timeout: float = 5.0) -> Optional[int]:
        """Get current volume level.

        Returns:
            Volume level (0-100) or None if failed
        """
        if self._queries_show_pin():
            return self._cached_volume
        topic = get_topic(TOPIC_GET_VOLUME, self.client_id)
        response = self._request(topic, timeout=timeout)
        if response:
            volume_type = response.get("volume_type", 0)
            if volume_type in self._VOLUME_TYPES:
                for field in ["volume_value", "volume", "value"]:
                    if field in response:
                        try:
                            vol = int(response[field])
                            self._cached_volume = vol
                            return vol
                        except (ValueError, TypeError):
                            pass
            _LOGGER.debug("Volume response: type=%s, data=%s", volume_type, response)
        # Return cached volume if direct request failed or wrong type
        if self._cached_volume is not None:
            _LOGGER.debug("Using cached volume: %s", self._cached_volume)
            return self._cached_volume
        return None

    @property
    def cached_volume(self) -> Optional[int]:
        """Get last known volume from broadcasts."""
        return self._cached_volume

    @property
    def is_muted(self) -> bool:
        """Get mute status from broadcasts (False until the TV reports one)."""
        return bool(self._cached_muted)

    @property
    def cached_muted(self) -> Optional[bool]:
        """Mute status from broadcasts, or None until the TV reports one."""
        return self._cached_muted

    def set_mute(self, muted: bool) -> bool:
        """Mute or unmute, pressing the mute toggle only if it is needed.

        The TV reports mute only when it changes. Until it has, it is assumed
        to be unmuted.

        Returns:
            True if the TV is already in that state or the key was sent
        """
        if self.is_muted == muted:
            return True
        if not self.mute():
            return False
        # Not every TV confirms with a broadcast; one that does overrides this.
        self._cached_muted = muted
        return True

    def set_volume(self, level: int, check_state: bool = False) -> bool:
        """Set volume level.

        Args:
            level: Volume level (0-100)
            check_state: If True, check TV is on before sending

        Returns:
            True if sent successfully
        """
        if check_state and not self._is_tv_on():
            _LOGGER.debug("TV is off. Command not sent.")
            return False

        level = max(0, min(100, level))
        topic = get_topic(TOPIC_SET_VOLUME, self.client_id)
        return self._publish(topic, str(level))

    # Source control
    def get_sources(self, timeout: float = 5.0) -> Optional[list]:
        """Get available input sources.

        Returns:
            List of source dicts or None if failed
        """
        topic = get_topic(TOPIC_GET_SOURCES, self.client_id)
        self._source_ids_last_requested_at = time.monotonic()
        sources = self._request(topic, timeout=timeout)
        if isinstance(sources, list):
            source_ids = {}
            for entry in sources:
                if not isinstance(entry, dict) or entry.get("sourceid") is None:
                    continue
                source_id = str(entry["sourceid"])
                for field in ("sourceid", "sourcename", "displayname", "name"):
                    name = entry.get(field)
                    if name is not None:
                        source_ids[str(name).strip().lower()] = source_id
            self._source_ids = source_ids
        return sources

    def set_source(self, source: str, check_state: bool = False) -> bool:
        """Set input source.

        Args:
            source: Source name (hdmi1, hdmi2, tv, av) or source ID
            check_state: If True, check TV is on before sending

        Returns:
            True if sent successfully
        """
        if check_state and not self._is_tv_on():
            _LOGGER.debug("TV is off. Command not sent.")
            return False

        source_name = source.strip().lower()
        # Source IDs vary by TV: some use "4" for HDMI2, others use "HDMI2".
        # Prefer the ID advertised by this TV, but keep the legacy mapping if
        # its source list is unavailable.
        if (
            not self._source_ids
            and not source_name.isdecimal()
            and (
                self._source_ids_last_requested_at is None
                or time.monotonic() - self._source_ids_last_requested_at
                >= self._SOURCE_RETRY_INTERVAL_SECONDS
            )
        ):
            self.get_sources()
        source_id = self._source_ids.get(
            source_name, SOURCE_MAP.get(source_name, source)
        )
        topic = get_topic(TOPIC_SET_SOURCE, self.client_id)
        return self._publish(topic, {"sourceid": source_id})

    # State
    # Consecutive unanswered gettvstate requests before we stop waiting the full
    # timeout for a reply, and how long to wait once we have.
    _MAX_STATE_MISSES = 2
    _SILENT_TV_PROBE = 0.3

    @_serialized
    def get_state(self, timeout: float = 5.0) -> Optional[dict]:
        """Get TV state information.

        The state arrives on a broadcast topic, so this publishes gettvstate and
        waits for the TV to answer.

        Returns:
            The current state, or None if nothing is known about it.

            A fresh answer returns immediately. Firmware varies in whether it
            answers gettvstate at all - some models only broadcast state when
            it CHANGES - so a silent timeout is treated as "unchanged" and the
            last known state is returned, exactly as before. Absence of a reply
            is not evidence the TV is gone: loss of the connection and the
            tvsleep announcement are, and both are handled elsewhere.

            This used to wait for the payload to *change*, which meant an idle
            TV cost the full timeout on every single call even while answering
            promptly.
        """
        if not self._connected:
            return None
        if self._queries_show_pin():
            return self._state or None
        self._state_event.clear()

        # Send request to trigger state broadcast
        topic = get_topic(TOPIC_GET_STATE, self.client_id)
        if not self._publish(topic, ""):
            return None

        # Firmware that has never answered is not going to start mid-poll, and
        # waiting the caller's full timeout for it is the single largest cost in
        # a Home Assistant update cycle. Keep asking - it is one cheap message,
        # and the answer is free if it ever comes - but stop paying for it.
        wait = timeout
        if self._state_unanswered >= self._MAX_STATE_MISSES:
            wait = min(timeout, self._SILENT_TV_PROBE)

        if self._state_event.wait(wait):
            self._state_unanswered = 0
            return self._state

        self._state_unanswered += 1
        if self._state_unanswered == self._MAX_STATE_MISSES:
            _LOGGER.debug(
                "TV has not answered gettvstate %d times; it likely only "
                "broadcasts state when it changes. Still asking, but no longer "
                "waiting %ss for it.", self._state_unanswered, timeout,
            )

        if self._state:
            _LOGGER.debug(
                "TV did not answer gettvstate within %ss; reusing its last "
                "known state (this firmware may only broadcast on change)",
                wait,
            )
            return self._state

        _LOGGER.debug("TV has not reported any state yet")
        return None

    # Device Info
    def get_tv_info(self, timeout: float = 5.0) -> Optional[dict]:
        """Get TV info (chipplatform, brand, features, etc).

        Returns:
            Dict with: brand, chipplatform, deviceid, fake_sleep, uVersion, etc.
        """
        topic = get_topic(TOPIC_GET_TV_INFO, self.client_id)
        return self._request(topic, timeout=timeout)

    def get_device_info(self, timeout: float = 5.0) -> Optional[dict]:
        """Get device info (model, name, version, etc).

        Returns:
            Dict with: model_name, tv_name, tv_version, country, ip, etc.
        """
        topic = get_topic(TOPIC_GET_DEVICE_INFO, self.client_id)
        return self._request(topic, timeout=timeout)

    def get_capability(self, timeout: float = 5.0) -> Optional[dict]:
        """Get TV capabilities and software versions.

        Returns:
            Dict with: softwareVersion, devicemsg, resolution, etc.
        """
        topic = get_topic(TOPIC_GET_CAPABILITY, self.client_id)
        return self._request(topic, timeout=timeout)

    # Apps
    @_serialized
    def get_apps(self, timeout: float = 5.0) -> Optional[list]:
        """Request the current app list through the permanent MQTT dispatcher."""
        if not self._connected:
            return None
        apps = self._request(get_topic(TOPIC_GET_APPS, self.client_id), timeout=timeout)
        if not isinstance(apps, list) or not all(isinstance(app, dict) for app in apps):
            return None
        return apps

    def get_app_icons(self, apps: list, timeout: float = 5.0) -> Optional[list]:
        """Ask for the icons of apps from get_apps().

        Args:
            apps: Entries from get_apps()
            timeout: Timeout for all of them together

        Returns:
            List of app dicts with "url" and "icon", or None if not answered. It
            stops at the first app the TV does not answer for.
        """
        topic = get_topic(TOPIC_GET_APP_ICONS, self.client_id)
        deadline = time.monotonic() + timeout
        icons = []
        # The TV answers with one message per app, so ask for one at a time.
        for app in apps:
            reply = self._request(topic, [app], timeout=max(0, deadline - time.monotonic()))
            if not isinstance(reply, list):
                break
            icons.extend(reply)
        return icons or None

    def stop_casting(self) -> bool:
        """Stop media being cast to the TV. Experimental.

        Taken from the Vidaa app and not yet confirmed on a TV.
        """
        return self._publish(get_topic(TOPIC_STOP_CASTING, self.client_id), "")

    @_serialized
    def launch_app(self, app_name: str, check_state: bool = False) -> bool:
        """Launch an app.

        Args:
            app_name: App name (netflix, youtube, amazon, disney, hulu, or any installed app)
                      or custom app dict with appId, name, url
            check_state: If True, check TV is on before sending

        Returns:
            True if sent successfully
        """
        if check_state and not self._is_tv_on():
            _LOGGER.debug("TV is off. Command not sent.")
            return False

        # If passed a dict, use it directly
        if isinstance(app_name, dict):
            app_data = app_name
        # Check hardcoded common apps first (faster)
        elif app_name.lower() in APPS:
            app_data = APPS[app_name.lower()]
        else:
            # Query TV for app list and find by name
            app_list = self.get_apps()
            if app_list is not None:
                for app in app_list:
                    if app.get("name", "").upper() == app_name.upper():
                        app_data = {
                            "appId": app.get("appId"),
                            "name": app.get("name"),
                            "url": app.get("url")
                        }
                        break
                else:
                    raise AppNotFoundError(f"App {app_name!r} is not in the TV application list")
            else:
                if not self._connected:
                    return False
                raise AppListTimeoutError("The TV did not return a valid application list")

        topic = get_topic(TOPIC_LAUNCH_APP, self.client_id)
        return self._publish(topic, app_data)

    @property
    def auth_method(self) -> Optional[AuthMethod]:
        """The auth method in use - after connect(), the one that worked."""
        return self._auth_method

    @property
    def auth_mode(self) -> str:
        """The auth method in use, as a user-facing mode string.

        Worth persisting after a successful connect: storing what actually
        worked skips the failed attempts on every later connect.
        """
        if self._auth_method == AuthMethod.STATIC:
            return AUTH_MODE_STATIC
        return AUTH_MODE_DYNAMIC

    @property
    def is_connected(self) -> bool:
        """Check if connected to TV."""
        return self._connected

    @property
    def keyboard_open(self) -> Optional[bool]:
        """Whether the on-screen keyboard is open, or None if never reported.

        send_text() needs it open.
        """
        return self._keyboard_open

    @property
    def keyboard_text(self) -> str:
        """The text the TV last reported in the focused field."""
        return self._keyboard_text

    @property
    def login_rejected(self) -> bool:
        """Whether the last connect() reached the TV but was refused (code 4 or 5).

        False after a failure means the TV is off or unreachable, where trying
        again later helps. True means the pairing or the login method is wrong.
        """
        return self._login_rejected

    @property
    def state(self) -> dict:
        """Get last known TV state."""
        return self._state

    def __enter__(self):
        """Context manager entry."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        self.disconnect()


# Backwards-compatible alias. The class was named HisenseTV before 2.1.0;
# kept importable for existing code. Prefer VidaaTV in new code.
HisenseTV = VidaaTV
