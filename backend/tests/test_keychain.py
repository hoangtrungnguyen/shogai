"""The app's Gemini key in the keychain (shogai.keychain, TSK-009.4), or in the keyring on Linux. /usr/bin/security and
secret-tool are faked: tests never touch a real keychain."""

import shlex
import subprocess

import pytest
from fastapi.testclient import TestClient

from shogai.config import missing_key_message
from shogai.gemini import GeminiError, GeminiService
from shogai.keychain import GEMINI, AppKeys, Keychain, KeychainError, SecretService, clean_key
from shogai.main import create_app

KEY = "AIzaSyD-fake_key.for-tests-0123456789"


class FakeSecurity:
    """/usr/bin/security over a dict, recording every command line."""

    def __init__(self, ignore_writes: bool = False):
        self.items: dict[tuple[str, str], str] = {}
        self.argv: list[list[str]] = []
        self.ignore_writes = ignore_writes

    def __call__(self, argv, input=None, **_):
        self.argv.append(argv)
        args = argv[1:]
        if args == ["-i"]:
            args = shlex.split(input)
        opts = dict(zip(args[1::2], args[2::2])) if args[0] != "add-generic-password" else dict(
            zip(args[2::2], args[3::2]))  # add-generic-password -U -s S -a A -l L -w V
        item = (opts.get("-s"), opts.get("-a"))
        code, out = 0, ""
        if args[0] == "add-generic-password":
            if not self.ignore_writes:
                self.items[item] = opts["-w"]
        elif args[0] == "find-generic-password":
            code, out = (0, self.items[item] + "\n") if item in self.items else (44, "")
        elif args[0] == "delete-generic-password":
            code = 0 if self.items.pop(item, None) else 44
        return subprocess.CompletedProcess(argv, code, out, "")


class FakeSecretTool:
    """secret-tool over a dict, answering as libsecret 0.21 does: exit 1 without a word for a missing item."""

    def __init__(self, error: str = ""):
        self.items: dict[tuple[str, ...], str] = {}
        self.argv: list[list[str]] = []
        self.error = error

    def __call__(self, argv, input=None, env=None, **_):
        self.argv.append(argv)
        assert env["LC_ALL"] == "C.UTF-8"
        item = tuple(a for a in argv[2:] if not a.startswith("--"))
        code, out = 0, ""
        if self.error:
            code = 1
        elif argv[1] == "store":
            self.items[item] = input
        elif argv[1] == "lookup":
            code, out = (0, self.items[item]) if item in self.items else (1, "")
        elif argv[1] == "clear":
            code = 0 if self.items.pop(item, None) else 1
        return subprocess.CompletedProcess(argv, code, out, self.error)


def test_on_linux_the_key_is_kept_in_the_keyring():
    tool = FakeSecretTool()
    keys = AppKeys(SecretService(run=tool))
    assert keys.gemini is None and keys.error is None  # nothing saved yet is no error
    keys.set_gemini(KEY)
    assert tool.items == {("service", "Shogai", "account", GEMINI): KEY}
    assert all(KEY not in " ".join(argv) for argv in tool.argv)
    assert AppKeys(SecretService(run=tool)).gemini == KEY
    keys.remove_gemini()
    assert keys.gemini is None and not tool.items
    keys.remove_gemini()  # already gone: fine


def test_a_keyring_that_fails_is_reported_not_fatal():
    keys = AppKeys(SecretService(run=FakeSecretTool(error="secret-tool: Could not connect")))
    assert keys.gemini is None and "Reading the keyring failed" in keys.error
    with pytest.raises(KeychainError):
        keys.set_gemini(KEY)


def test_the_key_never_appears_on_a_command_line():
    security = FakeSecurity()
    keys = AppKeys(Keychain(run=security))
    keys.set_gemini(KEY)
    assert keys.gemini == KEY and security.items[("Shogai", GEMINI)] == KEY
    assert all(KEY not in " ".join(argv) for argv in security.argv)
    assert all(argv[0] == "/usr/bin/security" for argv in security.argv)

    assert AppKeys(Keychain(run=security)).gemini == KEY  # read back at the next start
    keys.remove_gemini()
    assert keys.gemini is None and not security.items
    keys.remove_gemini()  # already gone: fine


@pytest.mark.parametrize("pasted", [f"  {KEY}\n", f'GEMINI_API_KEY="{KEY}"', f"'{KEY}'"])
def test_a_pasted_key_is_cleaned(pasted):
    assert clean_key(pasted) == KEY


@pytest.mark.parametrize("pasted", ["", "short", f"{KEY} extra", f'{KEY}" -A', "AIzaé" * 8])
def test_what_is_not_a_key_is_refused_and_not_stored(pasted):
    security = FakeSecurity()
    with pytest.raises(ValueError):
        AppKeys(Keychain(run=security)).set_gemini(pasted)
    assert not security.items


def test_a_write_that_does_not_read_back_fails():
    with pytest.raises(KeychainError):
        AppKeys(Keychain(run=FakeSecurity(ignore_writes=True))).set_gemini(KEY)


def test_an_unreachable_keychain_is_reported_not_fatal():
    def broken(*_, **__):
        raise OSError("no security here")

    keys = AppKeys(Keychain(run=broken))
    assert keys.gemini is None and "could not be reached" in keys.error


@pytest.fixture
def app_settings(settings):
    """The macOS app's settings: no GEMINI_API_KEY, a (fake) keychain."""
    return settings.with_overrides(gemini_api_key=None, app_keys=AppKeys(Keychain(run=FakeSecurity())))


def test_models_page_saves_and_removes_the_key(app_settings):
    with TestClient(create_app(settings=app_settings)) as client:
        gemini = client.get("/api/models").json()["gemini"]
        assert gemini == {"configured": False, "model": app_settings.model_analyze, "key_source": None,
                          "key_hint": None, "key_editable": True, "key_error": None}
        assert client.get("/api/health").json()["gemini_configured"] is False

        reply = client.put("/api/models/gemini-key", json={"key": f" {KEY} "})
        assert reply.status_code == 200 and KEY not in reply.text
        assert reply.json()["gemini"] == {**gemini, "configured": True, "key_source": "app",
                                          "key_hint": "…6789"}
        assert client.get("/api/health").json()["gemini_configured"] is True

        bad = client.put("/api/models/gemini-key", json={"key": "not a key"})
        assert bad.status_code == 422 and "does not look like" in bad.json()["detail"]
        assert app_settings.app_keys.gemini == KEY  # unchanged

        gone = client.delete("/api/models/gemini-key").json()["gemini"]
        assert gone["configured"] is False and gone["key_source"] is None


def test_a_new_key_applies_at_once(app_settings):
    gem = GeminiService(app_settings)
    with pytest.raises(GeminiError, match="Models page"):
        _ = gem.client
    app_settings.app_keys.set_gemini(KEY)
    first = gem.client
    assert gem.configured and gem._client_key == KEY
    app_settings.app_keys.set_gemini(KEY.upper())
    assert gem.client is not first and gem._client_key == KEY.upper()  # a new client for the new key


def test_from_source_the_key_stays_in_backend_env(settings):
    with TestClient(create_app(settings=settings)) as client:
        gemini = client.get("/api/models").json()["gemini"]
        assert gemini["key_editable"] is False and gemini["key_source"] == "env"
        reply = client.put("/api/models/gemini-key", json={"key": KEY})
        assert reply.status_code == 404 and "backend/.env" in reply.json()["detail"]
    assert "backend/.env" in missing_key_message(False) and "Models page" in missing_key_message(True)
