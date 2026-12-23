"""Client-certificate resolution for mutual TLS.

The Vidaa client certificate and private key are **not** distributed with
pyvidaa — they are extracted from the official Vidaa mobile app and remain the
property of their owner. Users supply their own copy; see the "Obtaining the
client certificate" section of the README.

Resolution precedence (first existing pair wins):

1. Explicit ``certfile`` / ``keyfile`` arguments.
2. ``$PYVIDAA_CERT_DIR`` environment variable.
3. The standard user location ``~/.config/pyvidaa/certs/``.
4. A repo-local ``./certs/`` directory next to the package (editable installs).
"""
from __future__ import annotations

import os
import ssl
from pathlib import Path
from typing import List, Optional, Tuple

from .config.constants import DEFAULT_CERT_FILENAME, DEFAULT_KEY_FILENAME

ENV_CERT_DIR = "PYVIDAA_CERT_DIR"

# Standard per-user location, consistent with the config search paths.
USER_CERT_DIR = Path.home() / ".config" / "pyvidaa" / "certs"
# Legacy location for editable/source checkouts (repo_root/certs). Resolves to a
# non-existent site-packages/certs for installed wheels, where it simply misses.
_DEV_CERT_DIR = Path(__file__).resolve().parent.parent / "certs"

# The RemoteCA root used to verify the TV's (self-signed) server certificate.
# Unlike the client key, this is a public CA certificate with no private key, so
# it IS shipped with the package. Used only when verify_ssl=True.
BUNDLED_CA = Path(__file__).resolve().parent / "remote_ca.pem"


def bundled_ca_path() -> Optional[str]:
    """Return the path to the bundled RemoteCA cert, or None if unavailable."""
    return str(BUNDLED_CA) if BUNDLED_CA.is_file() else None

# The certificate in current versions of the Vidaa app. Older copies shared
# online are named remoteclientmobile.
CURRENT_CERT_NAME = "VidaaAppAndroidV01"

MISSING_CERT_HELP = (
    "Vidaa client certificate not found. pyvidaa does not ship the certificate; "
    f"place '{DEFAULT_CERT_FILENAME}' and '{DEFAULT_KEY_FILENAME}' in "
    f"{USER_CERT_DIR} (or set ${ENV_CERT_DIR}, or pass certfile/keyfile). "
    "See the README section 'Obtaining the client certificate'."
)


def cert_search_dirs() -> List[Path]:
    """Return the directories searched for the client cert, in priority order."""
    dirs: List[Path] = []
    env = os.environ.get(ENV_CERT_DIR)
    if env:
        dirs.append(Path(env).expanduser())
    dirs.append(USER_CERT_DIR)
    dirs.append(_DEV_CERT_DIR)
    return dirs


def client_cert_name(certfile: str) -> Optional[str]:
    """Return the certificate's common name, or None if it cannot be read.

    For messages only: the standard library has no public way to parse a file.
    """
    try:
        subject = ssl._ssl._test_decode_cert(certfile)["subject"]  # type: ignore[attr-defined]
    except Exception:
        return None
    return next((value for rdn in subject for key, value in rdn if key == "commonName"), None)


def outdated_cert_hint(certfile: str) -> Optional[str]:
    """Return advice if the certificate is not the current app's, else None."""
    name = client_cert_name(certfile)
    if not name or name == CURRENT_CERT_NAME:
        return None
    return (
        f"Your client certificate is '{name}'. The current Vidaa app uses "
        f"'{CURRENT_CERT_NAME}', and some TVs refuse older ones, often saying "
        "that the app is no longer compatible. Try the certificate and key from "
        "the current app."
    )


def resolve_client_certs(
    certfile: Optional[str] = None,
    keyfile: Optional[str] = None,
) -> Optional[Tuple[str, str]]:
    """Locate the client certificate/key pair.

    Returns ``(certfile, keyfile)`` as strings if a readable pair is found,
    otherwise ``None``. Mutual TLS is required only by some protocol versions,
    so callers decide whether a missing pair is fatal.
    """
    if certfile and keyfile:
        if os.path.isfile(certfile) and os.path.isfile(keyfile):
            return str(certfile), str(keyfile)
        return None

    for directory in cert_search_dirs():
        cert = directory / DEFAULT_CERT_FILENAME
        key = directory / DEFAULT_KEY_FILENAME
        if cert.is_file() and key.is_file():
            return str(cert), str(key)
    return None
