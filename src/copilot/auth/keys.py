"""The human's key: signs approvals and protects every credential that can write to Zoho.

One passphrase, known only to the human, unlocks one record in the OS keychain:

    passphrase --scrypt--> key-encryption key --AES-256-GCM--> { Ed25519 seed, vault key }

- The Ed25519 key signs approvals (copilot.planner.store). The public key is stored in clear, so
  anything can VERIFY an approval; only an unlocked key can make one.
- The vault key encrypts write tokens and function API-key URLs (`seal` / `open`). Each is bound
  to its context (which org, host, environment), so editing orgs.json cannot redirect it.

The public key and the scrypt settings are authenticated too: changing them breaks the unlock.
There is no way to unlock without the passphrase: no flag, no env var, no file. What this does
not protect against is written in docs/security-model.md ("Residual risk").
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets as pysecrets

import keyring
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from copilot.auth.secrets import SERVICE

KEY_NAME = "approval-key"
MIN_PASSPHRASE = 12
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**17, 8, 1  # 128 MB per guess


class KeysError(RuntimeError):
    pass


class NoKeyError(KeysError):
    def __init__(self):
        super().__init__("no approval key yet. Create one in your own terminal: copilot keys init")


class WrongPassphraseError(KeysError):
    def __init__(self):
        super().__init__("wrong passphrase (or the stored key was altered). Nothing was done")


class SealError(KeysError):
    pass


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _header(record: dict) -> bytes:
    """Everything outside the ciphertext, authenticated with it."""
    return json.dumps(
        {k: record[k] for k in ("v", "n", "r", "p", "salt", "public")}, sort_keys=True
    ).encode()


def _kek(passphrase: str, record: dict) -> bytes:
    kdf = Scrypt(salt=base64.b64decode(record["salt"]), length=32,
                 n=record["n"], r=record["r"], p=record["p"])  # fmt: skip
    return kdf.derive(passphrase.encode("utf-8"))


def fingerprint(public_key: bytes) -> str:
    digest = hashlib.sha256(public_key).hexdigest()[:16]
    return ":".join(digest[i : i + 4] for i in range(0, 16, 4))


def verify(public_key: bytes, payload: bytes, signature_b64: str) -> bool:
    try:
        signature = base64.b64decode(signature_b64, validate=True)
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, payload)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


class UnlockedKey:
    """Proof that the human typed the passphrase in this process. Memory only, never stored."""

    def __init__(self, seed: bytes, vault: bytes):
        self._private = Ed25519PrivateKey.from_private_bytes(seed)
        self._vault = AESGCM(vault)
        self.public_key = self._private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    def __repr__(self) -> str:
        return f"UnlockedKey({fingerprint(self.public_key)})"

    def sign(self, payload: bytes) -> str:
        return _b64(self._private.sign(payload))

    def seal(self, secret: str, context: bytes) -> str:
        nonce = os.urandom(12)
        return _b64(nonce + self._vault.encrypt(nonce, secret.encode("utf-8"), context))

    def open(self, sealed: str, context: bytes) -> str:
        try:
            raw = base64.b64decode(sealed, validate=True)
            return self._vault.decrypt(raw[:12], raw[12:], context).decode("utf-8")
        except (InvalidTag, ValueError):
            raise SealError(
                "this credential cannot be opened: the org's connection details changed since it "
                "was stored, or it belongs to an older approval key"
            ) from None


def _load_record() -> dict:
    raw = keyring.get_password(SERVICE, KEY_NAME)
    if not raw:
        raise NoKeyError()
    try:
        record = json.loads(raw)
        _header(record), record["box"]
        return record
    except (ValueError, KeyError, TypeError):
        raise KeysError("the stored approval key is damaged") from None


def exists() -> bool:
    return bool(keyring.get_password(SERVICE, KEY_NAME))


def public_key() -> bytes | None:
    """The stored public key, or None. Needs no passphrase."""
    return base64.b64decode(_load_record()["public"]) if exists() else None


def check_passphrase(passphrase: str) -> None:
    if len(passphrase) < MIN_PASSPHRASE:
        raise KeysError(f"use at least {MIN_PASSPHRASE} characters (a few random words work well)")


def create(passphrase: str, replace: bool = False, scrypt_n: int = SCRYPT_N) -> UnlockedKey:
    check_passphrase(passphrase)
    if exists() and not replace:
        raise KeysError("an approval key already exists")
    seed, vault = pysecrets.token_bytes(32), pysecrets.token_bytes(32)
    key = UnlockedKey(seed, vault)
    record = {"v": 1, "n": scrypt_n, "r": SCRYPT_R, "p": SCRYPT_P,
              "salt": _b64(os.urandom(16)), "public": _b64(key.public_key)}  # fmt: skip
    nonce = os.urandom(12)
    box = AESGCM(_kek(passphrase, record)).encrypt(nonce, seed + vault, _header(record))
    keyring.set_password(SERVICE, KEY_NAME, json.dumps(record | {"box": _b64(nonce + box)}))
    return key


def unlock(passphrase: str) -> UnlockedKey:
    record = _load_record()
    raw = base64.b64decode(record["box"])
    try:
        plain = AESGCM(_kek(passphrase, record)).decrypt(raw[:12], raw[12:], _header(record))
    except (InvalidTag, ValueError):
        raise WrongPassphraseError() from None
    return UnlockedKey(plain[:32], plain[32:])
