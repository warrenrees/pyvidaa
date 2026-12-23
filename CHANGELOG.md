# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `VidaaTV.send_text()` and `AsyncVidaaTV.async_send_text()` type a string into
  the TV's focused on-screen keyboard, one `Lit_<char>` token per keystroke on
  the new `TOPIC_SEND_TEXT` (`remote_service/.../actions/input`) action. A text
  field must already be focused on the TV. Supports `clear_first` backspaces,
  a per-key `delay`, and maps space/newline/tab to `Lit_SPACE`/`Lit_ENTER`/
  `Lit_TAB`. There is no bulk-text command on the TV, so each character is sent
  individually.
- `set_mute()` mutes or unmutes without guessing. `cached_muted` is `None` until
  the TV reports its mute state.
- `get_power()` returns `None` when the TV does not say whether it is on.
- `login_rejected` tells a refused login from a TV that is off.
- A refused login now says so if your client certificate is not the one from the
  current Vidaa app (see #7).
- From the Vidaa app 1.02.007, and not yet confirmed on a TV: `keyboard_open`,
  `keyboard_text`, `on_keyboard_change`, `on_sources_change`, `on_apps_change`,
  `get_app_icons()`, `stop_casting()`, and more key codes.

### Changed

- `launch_app()` raises `AppNotFoundError` when the TV does not list the app, and
  `AppListTimeoutError` when the TV does not return its app list. Both used to
  return `False`. The `tv app` command and the MQTT bridge report them.
- `power_on()` returns `False` instead of sending the power toggle when the TV's
  state is unknown, since that could turn off a TV that was already on. `tv on`
  says so and exits with an error.
- `AsyncVidaaTV` runs one operation at a time. `async with` now closes the client
  for good; `async_close()` does the same explicitly.
- Saved pairings skip protocol detection, which took about 30 seconds when the
  TV was off. Detection itself now stops after about 12 seconds.
- `wake_tv()` also sends the packets the Vidaa app does, to UDP port 33129, and
  accepts several MAC addresses. It takes about half a second longer.
- Bridge: a TV that is off stays `online`, so Home Assistant can turn it on.
  `offline` means the bridge is stopped or the TV refuses its login.
- Bridge: the `media_player` discovery message is gone, because Home Assistant
  does not support it. For a media player, use the VIDAA Smart TV integration
  (https://github.com/stevene1919/vidaa); `ha_vidaatv` is no longer developed.
- Settings are saved to the file they were loaded from, not always
  `./config.yaml`, and values from the environment are left out.
- `discover_all()` returns only VIDAA TVs.
- `tokens.json` is readable only by its owner.
- paho-mqtt 2.0.0 is excluded; nothing could connect with it.

### Fixed

- Concurrent async calls could build several clients with the same MQTT client
  ID, which then disconnected each other.
- A reply is matched to its request by topic, so an unrelated message such as a
  volume broadcast no longer answers it.
- A token received while connected is used for later refreshes and reconnects.
- `get_token_status()` no longer fails on a saved record without an expiry.
- An error while handling a command no longer stops the MQTT bridge from
  receiving further commands.
- After pairing, the client reconnects with its new token. Until then the TV
  accepted commands but sent back no replies, state or volume.
- LEGACY TVs show a PIN when pairing, and the pairing is saved with the right
  login method (#3). State and volume requests no longer open PIN dialogs on them.
- Turning the TV on or off works on firmware that never answers a state request.
- Volume from a soundbar on ARC/eARC is read, and a mute message no longer ends
  `get_volume()` early.
- Back sent `KEY_BACK` instead of `KEY_RETURNS` from the bridge and `tv key`, and
  `KEY_FAST_FORWARD` and `KEY_REWIND` were sent as is.
- Rewind sends `KEY_BACKS`. `KEY_BACK` did nothing on the TV tested.
- Bridge: power and mute commands could do the opposite of what was asked, the
  bridge did not reconnect after a dropped session, an open settings menu counted
  as off, and `auth_mode` was ignored under `tvs:`.
- Bridge: power no longer flips back for a moment after a power command.
- `tv config list` and `config show` crashed once a TV was configured. `--ip` used
  the default TV's details for `wake`, `on`, `auth` and `monitor`.
- A damaged `tokens.json` is kept aside instead of being overwritten.
- A malformed message no longer raises an error in the MQTT thread.
- The Docker image can be built again.

## [2.3.0] - 2026-08-04

Version 2.2.7 was declared on the repository but never released; nothing was
ever published under it. This release supersedes it, so that number is skipped
rather than reused for different code.

### Added

- `python -m pyvidaa` runs the CLI straight from a source checkout, with no
  install and no console script, so edits take effect on the next run.

### Changed

- The standby check is centralised in `is_sleeping()`, documented with what a
  real TV actually sends. Behaviour is unchanged and deliberately so: `fake_sleep_0`
  is matched **exactly**, because the trailing digit is a direction rather than a
  sleep depth. Captured from hardware — pressing power sends `fake_sleep_0`
  going into standby and `fake_sleep_1` coming out of it, immediately followed by
  `remote_launcher`. Matching `fake_sleep*` as a prefix would report the TV off at
  the very moment it is being switched on.

### Added

- **The TV's reply to `vidaa_app_connect` is now subscribed to.** The library
  published that action to start pairing but never listened for the answer, so
  the acknowledgement was thrown away. `start_pairing(wait_for_pin=…)` now
  accepts it as a fallback: firmware that shows the PIN without ever pushing to
  `.../ui_service/data/authentication` used to be reported as "pairing did not
  start" with a PIN plainly on screen. The acknowledgement is deliberately kept
  distinct from the PIN signal and logged differently, because it also arrives
  when the client is already authorized and no dialog appears.
- **`hotelmodechange` is now subscribed to**, exposed via `get_hotel_mode()` and
  the assignable `on_hotel_mode_change` callback. In hotel mode the TV restricts
  source switching and app launches, so commands can be accepted and then
  silently ignored.

### Notes from a live capture (`tv sniff`)

- Its state topic is **retained**, so a fresh subscribe immediately replays the
  last state. That is helpful rather than harmful — the TV publishes every
  change, so the retained value is current.
- It announces standby as a `fake_sleep_0` state on the ordinary broadcast
  topic and **never sends `tvsleep`**. That subscription stays as an accelerator
  for models that do use it, but it is not the only route.

### Corrections to the previous notes

Both of these were wrong, and both were wrong in the same way — a negative
result from a test that could not have produced a positive one.

- **Wildcard subscriptions are accepted, and deliver.** `/remoteapp/#` was
  re-tested directly: the TV grants it and publishes through it. The earlier
  "refuses wildcards" note, and the protocol notes it claimed to confirm, are
  wrong for this firmware. This matters beyond tidiness — a wildcard makes the
  whole topic surface observable at once, without guessing names.
- **`hotelmodechange` is real.** It was recorded as producing nothing, but the
  capture that concluded that was only subscribed to a list of guessed topics.
  With a wildcard listener the TV emits
  `/remoteapp/mobile/broadcast/ui_service/data/hotelmodechange` with
  `{"hotel_mode":"off"}`. `bwsinputdata` remains unobserved.

## [2.2.6] - 2026-08-04

### Added

- **`tv sniff`** — capture everything a TV publishes, to find out what it
  really sends rather than what the notes claim. Tries `/remoteapp/#` first
  (the protocol notes say wildcards are refused; the Mosquitto bridge setups
  that work against these TVs use exactly that, so it is now tested rather than
  assumed) and falls back to an enumerated list including topics the client
  does not yet subscribe to. Logs the **retain** flag, which nothing in the
  codebase previously inspected and which is the one way a stale "on" could
  survive a resubscribe. `--seconds` and `--output` for sharing a capture.

### Fixed

- **A TV that never answers `gettvstate` no longer costs the full timeout on
  every call.** Observed on real hardware: the TV replies to `getvolume` in 8ms
  and never replies to `gettvstate` at all, because that firmware only
  broadcasts state when it *changes*. After two unanswered requests the wait
  drops to a short probe; the request is still sent, and any state message —
  poll or change broadcast — restores the full wait immediately. Reported state
  is unchanged. In Home Assistant this takes an update cycle from ~3.0s to
  ~0.02s.
- **Only genuine state topics can set the power state.** Routing tested for
  `"broadcast"` anywhere in the topic, so any future broadcast subscription
  (`hotelmodechange`, `bwsinputdata`) would have overwritten the TV state with
  an unrelated payload — and with `statetype` then absent, the TV would read as
  *on* with its source and app silently cleared. The two real state topics are
  now matched exactly.

## [2.2.5] - 2026-08-04

### Fixed

- **A TV that does not answer `gettvstate` was reported as off.** 2.2.4 treated
  a silent poll as proof the TV had gone away, but firmware varies: some models
  only broadcast their state when it *changes*, and never reply to the request.
  On those, an idle TV switched itself off in Home Assistant one poll after
  being switched on. A silent poll is now treated as "unchanged" and the last
  known state is returned, as before. Absence of a reply is not evidence of
  absence — losing the connection and the `tvsleep` announcement are, and both
  are handled on their own.
- Subscribed to `/remoteapp/mobile/{client}/ui_service/data/state`, where some
  firmware answers `gettvstate` instead of re-broadcasting it. That topic was
  never subscribed to, so such a reply was not merely mishandled — it never
  arrived at all.

## [2.2.4] - 2026-08-04

### Fixed

- **`get_state()` could not report that the TV had gone away.** It waited for
  the payload to *change* rather than for the TV to *respond*, and returned the
  last known state on timeout - so a TV that had been switched off kept
  reporting whatever it was last doing. Home Assistant showed such a TV as on
  for around two minutes, until the MQTT keepalive expired and a reconnect
  finally failed. It now returns `None` when the TV does not answer, which is
  distinct from an empty state.
- **Every poll against a healthy but idle TV cost the full timeout.** An idle
  TV reports an identical payload each time, which the change-detection above
  could not tell apart from silence. Polls drop from ~3s to ~0.1s.
- **The TV's own standby announcement was ignored.** Pre-dynamic firmware
  publishes to `/remoteapp/mobile/broadcast/platform_service/actions/tvsleep`
  the instant it powers off - including from the physical remote - and sends
  nothing else to say so. That topic was never subscribed to; it now is, and is
  surfaced as a `fake_sleep_0` state through the usual `on_state_change`
  callback.
- The cached state is dropped on disconnect, so a reconnect cannot resurrect a
  stale "on".
- `clear_saved_token()` (and `tv auth clear`) passed host/port positionally into
  `delete_token`, whose first parameter is `device_id` - so they matched nothing
  and silently deleted nothing while reporting success. `delete_token()` now
  returns whether it removed a record, and the CLI reports accordingly.
- The MQTT keepalive drops from 60s to 20s (`DEFAULT_KEEPALIVE`), so a TV that
  vanishes without closing its connection is noticed in ~30s rather than ~90s.
- An unexpected disconnect now names the actual reason. Code 16 is a keepalive
  timeout - a TV switched off without closing the socket - and was being
  reported as a probable client-id collision.
- Removed a duplicate subscription to the state broadcast topic.

## [2.2.3] - 2026-08-04

### Added

- `DiscoveredTV` now exposes `mac_ethernet` and `mac_wifi` alongside the
  preferred `mac`. The descriptor does not say which interface the TV is
  actually connected on, and Wake-on-LAN only reaches that one, so callers need
  both to offer a choice rather than guessing.

## [2.2.2] - 2026-08-04

### Changed

- `DEFAULT_CLIENT_ID` is now `pyvidaa`, not `HomeAssistant`, for both the MQTT
  client id and the topics. `HomeAssistant` is what the widely-used
  Mosquitto-bridge setups send, and a TV drops the older session whenever a
  client id is reused, so sharing it meant fighting them for the connection.
  **Existing pairings are unaffected**: the authorized id is restored from
  storage, so only newly-paired TVs use the new value.

### Fixed

- `get_token_status()` now reports `tokenless: True` for a static-auth pairing.
  Its zero expiry otherwise read as "overdue for renewal", so callers retried a
  token refresh on every poll against firmware that issues no tokens at all.

## [2.2.1] - 2026-08-04

### Fixed

- **Static auth reused one MQTT client id for every client, causing an endless
  reconnect loop.** MQTT requires a broker to drop the older session whenever a
  client id is reused, so two live pyvidaa clients - a retried config flow, or
  a user's existing Mosquitto bridge on the same id - kicked each other roughly
  once a second, and pairing never survived long enough for the TV to show its
  PIN. The MQTT client id is now unique per connection, while the *topic*
  client id (the identity the TV actually authorizes after a PIN, and what gets
  persisted) stays stable. 2.2.0 collapsed the two into one value.
- **The TV's "PIN is on screen" notification was discarded.** It arrives as an
  empty payload on `.../ui_service/data/authentication`, so it fell through to
  JSON parsing and was dropped - leaving no way to distinguish a displayed PIN
  from a TV that ignored the request. It now sets `needs_authentication()`,
  fires the `on_auth_required` callback, and can be awaited via
  `start_pairing(wait_for_pin=<seconds>)`, which still defaults to the previous
  non-blocking behaviour.
- **Discovery rejected the very TVs this release added support for.** Older
  firmware omits `vidaa_support` from its UPnP descriptor entirely, so
  `probe_ip()` skipped it and no MAC, brand or protocol version was resolved. A
  descriptor carrying `transport_protocol` now counts as proof it is a VIDAA
  TV; unrelated MediaRenderers answering the same SSDP search (Sonos, DLNA
  speakers) publish no such field and are still ignored.
- An unexpected disconnect is now logged with its return code. Previously a TV
  that accepted a connection and immediately closed it produced nothing but a
  stream of successful "Connected to TV" lines with no hint as to why.

## [2.2.0] - 2026-08-04

### Added

- **Support for pre-dynamic firmware** (`transport_protocol` below 3000, e.g.
  1140). These TVs predate the dynamic credential algorithm and expect the
  fixed `hisenseservice`/`multimqttservice` login with a stable client_id -
  the configuration a Mosquitto bridge uses successfully on that firmware.
  They were previously rejected with MQTT CONNACK 5 on every attempt.
  - New `AuthMethod.STATIC`, selected automatically for those protocol versions.
  - Such TVs issue no token: they answer the PIN with `result: 1` and authorize
    the client_id itself. `authenticate()` now accepts that as success (for
    STATIC/LEGACY only) and persists the pairing so reconnects reuse the same
    client_id. `start_pairing()` triggers their PIN dialog with `gettvstate`,
    since they have no `vidaa_app_connect` action.
- **Auth mode selector**: `auth_mode_kwargs()`, the `tv --auth-mode
  {auto,dynamic,static}` CLI flag (persisted by `tv config add`), and an
  `auth_mode` key for bridge TV configs. `auto` is the default and behaves as
  before plus the new fallback.
- `allow_static_auth` on `VidaaTV`/`AsyncVidaaTV`, to force the dynamic
  algorithm on a TV that misreports its protocol version.

### Fixed

- **Auth-method fallback never ran when protocol detection succeeded.** It was
  gated on the protocol being *unknown*, so a TV that reported its version and
  then rejected the resulting credentials failed outright, without trying any
  other method. Fallback now runs whenever the TV actually rejects the
  credentials (CONNACK 4/5).
- Fallback is now skipped for failures that are not authorization rejections,
  so an unreachable TV still fails after one timeout instead of walking the
  whole method chain.
- Fallback is also skipped for credentials loaded from storage: a rejection
  there means the pairing was dropped, and switching methods would discard the
  client_id the TV authorized.
- A rejected connection no longer leaves paho auto-reconnecting with the same
  (already stale) credentials, which logged the same CONNACK 5 every few
  seconds.
- Credential selection and TLS setup are no longer duplicated between the
  constructor and the fallback path, which had drifted: the fallback copy
  ignored `verify_ssl` and never used the bundled RemoteCA.

### Changed

- `get_auth_method()` returns `AuthMethod.STATIC` (was `LEGACY`) for protocol
  versions below 3000. `LEGACY` remains, immediately behind it in the fallback
  order.
- `get_auth_method_order()` now takes an optional protocol version and returns
  *all* methods, ordered by likelihood, so a misreported version can no longer
  make a method unreachable.
- `generate_credentials_static()` returns the client_id it is given (default
  `HomeAssistant`) rather than a MAC-derived `{uuid}$vidaa_common`, which no
  observed TV accepts. With `use_dynamic_auth=False`, the MQTT client_id is now
  that stable id instead of `hisense_{client_id}_{timestamp}` - a per-run id
  can never stay paired with firmware that authorizes by client_id.
- `generate_credentials()` raises `ValueError` for a missing MAC on the dynamic
  methods instead of failing later with a `TypeError`.
- Renamed the Home Assistant integration domain `hisense_tv` → `vidaa_tv` and the
  display name to "Vidaa TV" (existing installs must be removed and re-added).
- The Home Assistant integration now lives in its own repository, `ha_vidaatv`;
  this repository is now the `pyvidaa` library and the `hisense2mqtt` bridge.

## [2.1.0] - 2026-05-25

### Changed

- Standardized class names on the Vidaa naming: `HisenseTV` → `VidaaTV`,
  `AsyncHisenseTV` → `AsyncVidaaTV` (and the internal Home Assistant entity/
  coordinator and bridge classes likewise renamed from `HisenseTV*` /
  `HisenseMQTT*` to `VidaaTV*` / `VidaaMQTT*`).
- `HisenseTV` and `AsyncHisenseTV` remain available as **deprecated aliases**
  so code written against 2.0.x keeps working; prefer the new names.

## [2.0.1] - 2026-05-25

### Fixed

- CLI: when the client certificate is missing and the TV requires mutual TLS,
  print a single clean error instead of dumping paho's background-thread
  SSLError traceback. Other thread exceptions are unaffected.

## [2.0.0] - 2026-05-25

### Changed

- **Renamed the library `myhisense-tv` → `pyvidaa`** to reflect that it supports
  any Vidaa-OS TV (Hisense, Toshiba, etc.), not just Hisense.
  - **BREAKING (library users):** the import package is now `pyvidaa` — update
    `from hisense_tv import ...` to `from pyvidaa import ...`. The PyPI package
    is now `pyvidaa` (`pip install pyvidaa`).
  - The Home Assistant integration **domain is unchanged (`hisense_tv`)**, so
    existing config entries, entities, and automations keep working. The
    integration now requires `pyvidaa==2.0.0`.
  - CLI: the `tv` command is unchanged; the secondary `myhisense-tv` command is
    now `pyvidaa`.
  - CLI config files at `~/.config/hisense_tv/` and `/etc/hisense_tv/` are still
    read as legacy fallbacks; the new primary locations are `~/.config/pyvidaa/`
    and `/etc/pyvidaa/`.
- Marked the package **Production/Stable**.

### Added

- VIDAA brand images (icon/logo) for the Home Assistant integration via the
  local `brand/` folder (HA 2026.3+).

## [1.7.0] - 2026-05-25

### Added

- **Multi-TV support in the hisense2mqtt bridge** — the bridge now runs one
  worker per TV defined in the `tvs:` config (each its own Home Assistant
  device), in addition to the legacy singular `tv:` section. Bridge versioned
  separately at 1.1.0.
- **Automatic access-token renewal** in both the bridge and the Home Assistant
  integration: proactive refresh before expiry while connected, and a client
  rebuild on reconnect so an expired access token is refreshed from the
  refresh token instead of being replayed.
- Core-library unit test suite (credentials, protocol detection, message
  handling, pairing/token persistence) where there was previously none.

### Fixed

- Pairing on the `--ip` path no longer drops the TV MAC (which degraded
  dynamic auth to empty static credentials and was rejected as MQTT code 5).
- `tv config add` now persists the discovered MAC/name/protocol and reports
  the default TV; commands echo their target IP.
- MQTT code 5 errors now hint at clock/timezone/DST skew (time-based
  credentials are rejected when the TV's clock is wrong).
- Non-dict MQTT payloads no longer crash the client's message loop.
- Pairing waits for the access token to be received and persisted instead of
  returning on PIN-accept and racing disconnect.
- `save_token()` is called with the required device id; saved tokens are
  looked up by keyword host/port (previously positional, so they were never
  found and reconnects silently re-authenticated).
- `detect_protocol()` retries on transient network errors.
- Home Assistant `config_flow` compatibility (friendlyName lookup, dropped
  deprecated `OptionsFlow.__init__`).

## [1.3.0] - 2024-12-30

### Added

- **Network Discovery Module** (`hisense_tv.discovery`)
  - SSDP M-SEARCH active discovery
  - SSDP NOTIFY passive listener
  - UDP broadcast discovery on port 36671
  - Direct IP probe functionality
  - `DiscoveredTV` dataclass for structured results

- **Protocol Auto-Detection**
  - Automatic detection of transport protocol version from TV's UPnP descriptor
  - Three authentication methods: LEGACY (< 3000), MIDDLE (3000-3285), MODERN (>= 3290)
  - Automatic fallback through authentication methods if detection fails

- **Token Persistence**
  - Save and restore authentication tokens
  - Automatic token refresh when access token expires
  - Support for storing multiple device credentials

### Changed

- Replaced `print()` statements with proper `logging` in library code
- Improved type hints for Python 3.8 compatibility
- Updated configuration to use empty defaults (user must configure)

### Fixed

- Protocol detection now correctly parses `transport_protocol` from XML text content
- Type hints now compatible with Python 3.8+

## [1.2.0] - 2024-12-28

### Added

- Dynamic credential generation based on protocol analysis
- XOR-based username obfuscation for modern protocol
- MD5 password hashing with protocol-specific suffixes
- Wake-on-LAN support

### Changed

- Improved MQTT connection handling
- Better error messages for authentication failures

## [1.1.0] - 2024-12-27

### Added

- Home Assistant MQTT auto-discovery
- Source selection (HDMI, TV, AV inputs)
- App launching functionality
- Volume control with get/set

### Changed

- Improved SSL/TLS handling for self-signed certificates

## [1.0.0] - 2024-12-26

### Added

- Initial release
- MQTT client for Hisense/Vidaa TV control
- Remote key sending (50+ keys)
- Power control
- Basic authentication flow
- CLI interface
- Docker support
