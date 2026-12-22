"""Ed25519 signing of what is sent to agents (one-time actions and the "keep stopped" list).

The private key is the server's env AI_ACTION_SIGNING_KEY (base64 of the 32-byte seed), never the database, so a
database write alone cannot order a PC to stop or block a program. The agent keeps the public key from its first job
poll that carries one (trust on first use, over TLS). The signed texts are fixed; agent/sw_enforce.go builds the same.
The target is signed through the SHA-256 of its exact JSON text, so the agent acts only on the folders it was given.
"""
from __future__ import annotations

import base64
import os
from datetime import datetime
from typing import Any, List, Optional

from .targets import digest

KEY_ENV = "AI_ACTION_SIGNING_KEY"


def private_key():
    raw = os.environ.get(KEY_ENV, "").strip()
    if not raw:
        return None
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    seed = base64.b64decode(raw)
    if len(seed) != 32:
        raise ValueError(f"{KEY_ENV} must be base64 of 32 bytes")
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_key() -> Optional[str]:
    """The public key agents keep (base64 of the 32 raw bytes), or None when the server has no signing key."""
    k = private_key()
    if k is None:
        return None
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    return base64.b64encode(k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def ts(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def action_message(action_id: int, token_hash: str, asset_id: int, kind: str, target_type: str, target_key: str,
                   target_json: str, expires_at: str) -> bytes:
    return "|".join(["caiva-sw-action-v1", str(action_id), token_hash, str(asset_id), kind, target_type, target_key,
                     digest(target_json), expires_at]).encode()


def block_message(token_hash: str, asset_id: int, block_key: str, target_json: str) -> bytes:
    return "|".join(["caiva-sw-block-v1", token_hash, str(asset_id), block_key, digest(target_json)]).encode()


def agentless_message(action_id: int, tenant_id: int, asset_id: int, kind: str, target_type: str, target_key: str,
                      target_json: str, expires_at: str) -> bytes:
    """Signed when an agentless action is asked, checked before the server logs in to the PC (agentless.py)."""
    return "|".join(["caiva-sw-agentless-v1", str(action_id), str(tenant_id), str(asset_id), kind, target_type,
                     target_key, digest(target_json), expires_at]).encode()


def sign(msg: bytes) -> str:
    return base64.b64encode(private_key().sign(msg)).decode()


def verify(sig: str, msg: bytes) -> bool:
    k = private_key()
    if k is None:
        return False
    from cryptography.exceptions import InvalidSignature
    try:
        k.public_key().verify(base64.b64decode(sig), msg)
        return True
    except (InvalidSignature, ValueError):
        return False


def file_names(v: Any) -> List[str]:
    """Program file names only (a full path can carry a user name): what is stored for a done action or a block."""
    progs = v if isinstance(v, list) else []
    return sorted({str(p)[:120] for p in progs if isinstance(p, str) and p and "\\" not in p and "/" not in p})[:50]
