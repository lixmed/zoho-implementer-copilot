"""A test that runs without this folder's conftest.py must fail, not write into the keychain and the
data folder of whoever runs it. It happened once: a test file outside this folder replaced real
credentials with made-up ones."""

from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend

import copilot
from copilot.auth import keys, secrets
from copilot.orgs.registry import home_dir


class Real(KeyringBackend):
    """Stands in for the keychain of the computer, which is one of keyring's own backends."""

    priority = 1

    def get_password(self, service, username):
        return None

    def set_password(self, service, username, password):
        raise AssertionError(f"{username} was written into the real keychain")

    def delete_password(self, service, username):
        raise AssertionError(f"{username} was deleted from the real keychain")


Real.__module__ = "keyring.backends.Windows"


@pytest.mark.parametrize("save", [
    lambda: secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"})),
    lambda: secrets.save_read_token("live", "rt"),
    lambda: secrets.save_app_token("books", "rt"),
    lambda: keys.create("made-up pass phrase for a test"),
    lambda: secrets.delete_org_tokens("live"),
])  # fmt: skip
def test_a_test_can_not_change_the_real_keychain(isolated, save):
    keyring.set_keyring(Real())  # `isolated` puts the old one back
    with pytest.raises(RuntimeError, match="real keychain"):
        save()


def test_a_test_can_not_use_the_real_data_folder(monkeypatch):
    monkeypatch.delenv("COPILOT_HOME")
    with pytest.raises(RuntimeError, match="real data folder"):
        home_dir()


def test_every_change_of_the_keychain_goes_through_the_guard():
    src = Path(copilot.__file__).parent
    direct = [p.name for p in src.rglob("*.py")
              if any(f"keyring.{x}_password(" in p.read_text("utf-8") for x in ("set", "delete"))]  # fmt: skip
    assert direct == ["secrets.py"]
