"""
services/marketing/crypto.py
────────────────────────────
Symmetric encryption for the tokens stored in mkt_connections.secret_enc.

Why encrypt at all when the DB is already private: these are third-party tokens
that can spend money (Meta Ads) and publish in the store's name (Instagram,
YouTube, WhatsApp). A database dump, a backup file or a support query that
happens to `SELECT *` should not hand those over in the clear. This is the same
reasoning that keeps .zoho_tokens.json off the wire — but unlike that file, this
survives in a place every gunicorn worker can read.

Uses Fernet from `cryptography`, which is already pinned in requirements.txt
(46.0.3) for python-jose — no new dependency.

Fail closed: with no MKT_SECRET_KEY configured, `encrypt` raises rather than
silently storing a token in plaintext. The rest of the suite keeps working; only
connections that carry a secret refuse to save, and the API says why.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken

from . import config

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_fernet: Optional[Fernet] = None


class SecretsUnavailable(RuntimeError):
    """No usable MKT_SECRET_KEY, so a secret can be neither stored nor read."""


def _derive_key(raw: str) -> bytes:
    """Accept either a real Fernet key or any passphrase.

    A Fernet key is 32 url-safe base64 bytes. Admins reliably paste something
    else, so rather than failing on a 'wrong-looking' key we hash whatever we're
    given into the right shape. Deterministic, so restarts keep decrypting.
    """
    candidate = raw.strip()
    try:
        Fernet(candidate.encode())
        return candidate.encode()
    except Exception:
        digest = hashlib.sha256(candidate.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)


def _cipher() -> Fernet:
    global _fernet
    if _fernet is not None:
        return _fernet
    with _lock:
        if _fernet is not None:
            return _fernet
        if not config.SECRET_KEY:
            raise SecretsUnavailable(
                "MKT_SECRET_KEY is not set, so third-party tokens cannot be stored. "
                "Generate one with: python -c \"from cryptography.fernet import "
                "Fernet;print(Fernet.generate_key().decode())\" and add it to backend/.env"
            )
        _fernet = Fernet(_derive_key(config.SECRET_KEY))
        return _fernet


def available() -> bool:
    """True when secrets can be stored. The Connections UI checks this so it can
    explain the missing env var instead of failing on save."""
    try:
        _cipher()
        return True
    except SecretsUnavailable:
        return False


def encrypt(payload: Any) -> str:
    """Encrypt a JSON-serialisable secret bundle into a storable string."""
    raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    return _cipher().encrypt(raw).decode("utf-8")


def decrypt(blob: Optional[str], default: Any = None) -> Any:
    """Decrypt a bundle. Returns `default` on a missing or undecryptable value.

    An undecryptable blob almost always means MKT_SECRET_KEY changed; treat the
    connection as disconnected and make the admin reconnect rather than crashing
    every call that touches it.
    """
    if not blob:
        return default
    try:
        return json.loads(_cipher().decrypt(blob.encode("utf-8")).decode("utf-8"))
    except (InvalidToken, SecretsUnavailable) as exc:
        logger.warning("marketing: stored secret is unreadable (%s) — reconnect needed", exc)
        return default
    except Exception as exc:
        logger.warning("marketing: secret decrypt failed: %s", exc)
        return default
