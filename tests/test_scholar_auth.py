import json

import httpx
import pytest

from litterature_assistant import scholar
from litterature_assistant.core import PipelineError, save_json
from test_pipeline import cfg


LINK = "https://www.scholar-inbox.com/login?sha_key=test-private-token"


@pytest.fixture
def client(cfg, monkeypatch):
    import scholarinboxcli.api.client as upstream
    import scholarinboxcli.config as config_module

    class Client:
        links = []
        failure = None
        authenticated = True

        def __init__(self, **kwargs):
            pass

        def login_with_magic_link(self, link):
            self.links.append(link)
            if self.failure:
                raise self.failure

        def session_info(self):
            return {"is_logged_in": self.authenticated}

        def save_cookies(self):
            save_json(config_module.CONFIG_PATH, {"cookies": []})

        def close(self):
            pass

    monkeypatch.setattr(upstream, "ScholarInboxClient", Client)
    monkeypatch.setattr(scholar.getpass, "getpass", lambda _: LINK)
    monkeypatch.setattr(scholar, "cli_json", lambda *args: {"is_logged_in": False})
    # Restore process-global upstream config paths after each test.
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_module.CONFIG_DIR)
    monkeypatch.setattr(config_module, "CONFIG_PATH", config_module.CONFIG_PATH)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg["root"] / ".secrets"))
    monkeypatch.setenv("SCHOLAR_INBOX_API_BASE", "https://api.scholar-inbox.com")
    return Client


def test_verified_link_is_private_and_renews_expired_cookies(cfg, client, capsys):
    scholar.login(cfg["root"])
    saved = cfg["root"] / ".secrets/scholar-magic-link.json"
    assert json.loads(saved.read_text())["url"] == LINK
    assert saved.stat().st_mode & 0o777 == 0o600
    assert saved.parent.stat().st_mode & 0o777 == 0o700
    scholar.ensure_session(cfg)
    assert client.links == [LINK, LINK]
    assert "test-private-token" not in capsys.readouterr().out


def test_valid_cookie_does_not_reuse_magic_link(cfg, client, monkeypatch):
    scholar.login(cfg["root"])
    monkeypatch.setattr(scholar, "cli_json", lambda *args: {"is_logged_in": True})
    scholar.ensure_session(cfg)
    assert client.links == [LINK]


def test_expired_link_requires_replacement_once(cfg, client):
    scholar.login(cfg["root"])
    client.authenticated = False
    for _ in range(2):
        with pytest.raises(scholar.AuthenticationRequired, match="fresh email link") as error:
            scholar.ensure_session(cfg)
        assert "test-private-token" not in str(error.value)
    assert client.links == [LINK, LINK]
    client.authenticated = True
    scholar.login(cfg["root"])
    scholar.ensure_session(cfg)
    assert len(client.links) == 4


def test_network_outage_does_not_expire_saved_link(cfg, client):
    scholar.login(cfg["root"])
    client.failure = httpx.ConnectError(LINK)
    with pytest.raises(PipelineError) as error:
        scholar.ensure_session(cfg)
    assert not isinstance(error.value, scholar.AuthenticationRequired)
    assert "test-private-token" not in str(error.value)
    assert not json.loads((cfg["root"] / ".secrets/scholar-magic-link.json").read_text())["expired"]
    client.failure = None
    scholar.ensure_session(cfg)


def test_failed_new_link_preserves_previous_link(cfg, client, monkeypatch):
    scholar.login(cfg["root"])
    client.authenticated = False
    monkeypatch.setattr(scholar.getpass, "getpass", lambda _: LINK + "-invalid")
    with pytest.raises(scholar.AuthenticationRequired):
        scholar.login(cfg["root"])
    assert json.loads((cfg["root"] / ".secrets/scholar-magic-link.json").read_text())["url"] == LINK


def test_saved_link_not_used_for_different_account(cfg, client, monkeypatch):
    scholar.login(cfg["root"], username="first@example.test")
    cfg["scholar_inbox"]["username"] = "second@example.test"
    passwords = []
    monkeypatch.setattr(scholar, "password_login", lambda cfg: passwords.append(True))
    scholar.ensure_session(cfg)
    assert passwords == [True]
    assert client.links == [LINK]


@pytest.mark.parametrize("code,expired", [(401, True), (410, True), (403, False), (429, False), (503, False)])
def test_only_explicit_rejection_invalidates_link(cfg, client, code, expired):
    from scholarinboxcli.api.client import ApiError
    scholar.login(cfg["root"])
    client.failure = ApiError("upstream", code, LINK)
    with pytest.raises(PipelineError) as error:
        scholar.ensure_session(cfg)
    assert "test-private-token" not in str(error.value)
    assert isinstance(error.value, scholar.AuthenticationRequired) is expired
    assert json.loads((cfg["root"] / ".secrets/scholar-magic-link.json").read_text())["expired"] is expired


def test_unexpected_session_response_does_not_expire_link(cfg, client, monkeypatch):
    scholar.login(cfg["root"])
    monkeypatch.setattr(client, "session_info", lambda self: "<html>service unavailable</html>")
    with pytest.raises(PipelineError) as error:
        scholar.ensure_session(cfg)
    assert not isinstance(error.value, scholar.AuthenticationRequired)
    assert not json.loads((cfg["root"] / ".secrets/scholar-magic-link.json").read_text())["expired"]
