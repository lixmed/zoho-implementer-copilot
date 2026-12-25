import functools
import socket

import httpx
import keyring
import pytest
from keyring.backend import KeyringBackend


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            raise keyring.errors.PasswordDeleteError(username)
        del self.store[(service, username)]


@pytest.fixture(autouse=True, scope="session")
def certificates_read_once():
    """Every new HTTP client reads the whole list of certificates, which takes longer than most
    tests. None of them talks to a real server, so once is enough."""
    transport = httpx._transports.default
    real = transport.create_ssl_context
    transport.create_ssl_context = functools.cache(real)
    yield
    transport.create_ssl_context = real


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """A test that forgot its fake must fail, not talk to the real Zoho."""
    real = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        if host not in ("127.0.0.1", "localhost", "::1", None):
            raise AssertionError(f"test tried to reach the network: {host}")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_only)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Never touch the real keychain or the real org registry in tests."""
    kr = MemoryKeyring()
    previous = keyring.get_keyring()
    keyring.set_keyring(kr)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    yield kr
    keyring.set_keyring(previous)
