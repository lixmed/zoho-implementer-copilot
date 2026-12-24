"""A throwaway keychain stored in a JSON file, so a SUBPROCESS can share it with the test.

Selected with PYTHON_KEYRING_BACKEND; the path comes from TEST_KEYRING_FILE. Tests only: it is
what keeps the piped-stdin tests away from the developer's real keychain.
"""

import json
import os
from pathlib import Path

import keyring.errors
from keyring.backend import KeyringBackend


class FileKeyring(KeyringBackend):
    priority = 1

    @property
    def _path(self) -> Path:
        return Path(os.environ["TEST_KEYRING_FILE"])

    def _load(self) -> dict:
        return json.loads(self._path.read_text("utf-8")) if self._path.exists() else {}

    def get_password(self, service, username):
        return self._load().get(f"{service}|{username}")

    def set_password(self, service, username, password):
        data = self._load() | {f"{service}|{username}": password}
        self._path.write_text(json.dumps(data), "utf-8")

    def delete_password(self, service, username):
        data = self._load()
        if data.pop(f"{service}|{username}", None) is None:
            raise keyring.errors.PasswordDeleteError(username)
        self._path.write_text(json.dumps(data), "utf-8")
