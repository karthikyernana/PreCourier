"""Encryption for stored provider credentials, two-step secrets and backups."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any, Dict

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class VaultError(Exception):
    pass


class Vault:
    """`keys` is comma-separated, newest first, so a key can be rotated: new data
    is sealed with the first, and old data still opens with the others."""

    def __init__(self, keys: str) -> None:
        self._box = MultiFernet([Fernet(base64.urlsafe_b64encode(
            hashlib.scrypt(k.strip().encode(), salt=b"precourier-vault-v1",
                           n=2 ** 14, r=8, p=1, dklen=32)))
            for k in keys.split(",") if k.strip()])

    def seal(self, data: bytes) -> bytes:
        return self._box.encrypt(data)

    def open(self, sealed: bytes) -> bytes:
        try:
            return self._box.decrypt(sealed)
        except InvalidToken:
            raise VaultError("wrong encryption key, or damaged data")

    def seal_json(self, value: Dict[str, Any]) -> str:
        return self.seal(json.dumps(value).encode()).decode()

    def open_json(self, sealed: str) -> Dict[str, Any]:
        return json.loads(self.open(sealed.encode()))
