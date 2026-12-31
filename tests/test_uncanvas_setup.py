"""Tests for the setup check of uncanvas-sak"""

import json
import os
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from canvas_sak import core, host
from canvas_sak.uncanvas import google, setup
from canvas_sak.uncanvas_sak import Uncanvas
from tests.fake_google import FakeGoogle

ALL = list(google.SCOPES)


@pytest.fixture
def config(tmp_path, monkeypatch):
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"installed": {"client_id": "x"}}))
    ini = tmp_path / "canvas_sak.ini"
    ini.write_text(f"[GOOGLE]\nclient={client}\n")
    monkeypatch.setattr(google, "config_ini", str(ini))
    monkeypatch.setattr(google, "TOKEN_FILE", str(tmp_path / "token.json"))
    host.use_host(Uncanvas())
    yield SimpleNamespace(ini=ini, client=client, token=tmp_path / "token.json")
    host.use_host(None)


@pytest.fixture
def logins(config):
    """the services of each login. set fail to the ones that the school doesn't allow"""
    attempts = []

    def login(client, services):
        attempts.append(list(services))
        if logins.fail & set(services):
            raise google.GoogleError("access_denied")
        return logins.google

    logins = SimpleNamespace(attempts=attempts, fail=set(), google=FakeGoogle())
    with patch.object(google, "login", login), patch.object(google, "saved_login", lambda: None):
        yield logins


def run(command="help-me-setup", *args, input="y\ny\ny\n"):
    return CliRunner().invoke(core.canvas_sak, [command, *args], input=input)


def test_everything_works(logins):
    result = run()
    assert result.exit_code == 0, result.output
    assert "as prof@school.edu" in result.output
    assert logins.attempts == [ALL]
    for what in "form", "sheet", "calendar", "public calendar", "group", "gmail":
        assert f"{what}: works" in result.output
    # nothing is left behind
    fake = logins.google
    assert not fake.files and not fake.calendars and fake.groups == fake.existing_groups


def test_nothing_is_created_without_asking(logins):
    result = run(input="n\n")
    assert result.exit_code == 2
    assert [c for c in logins.google.calls if c[0] != "GET"] == []


def test_the_form_is_a_published_quiz(logins):
    logins.google.denied["DELETE .*/form"] = (500, "keep it, to look at it")
    run()
    form, = logins.google.files.values()
    assert form["published"] is True
    assert form["settings"] == {"quizSettings": {"isQuiz": True}, "emailCollectionType": "VERIFIED"}


@pytest.mark.parametrize("denied, name, exit_code, advice", [
    ("POST https://cloudidentity", "group", 0, "make the group by hand"),
    ("calendars/.*/acl", "public calendar", 0, "share the calendar"),
    ("gmail", "gmail", 0, "discussions"),
    ("POST https://forms.*forms$", "form", 2, "quizzes"),
])
def test_what_the_school_does_not_allow(logins, denied, name, exit_code, advice):
    logins.google.denied[denied] = (403, "not allowed by your administrator")
    result = run()
    assert result.exit_code == exit_code, result.output
    assert f"{name}: does not work: not allowed by your administrator" in result.output
    assert advice in result.output
    assert result.output.count("does not work") == 1
    assert not logins.google.files and not logins.google.calendars


def test_what_cannot_be_deleted_is_named(logins):
    logins.google.denied["DELETE .*/drive/"] = (500, "try later")
    result = run()
    for id in logins.google.files:
        assert id in result.output
    assert len(logins.google.files) == 2
    assert not logins.google.calendars


def test_customer_id_needs_a_group(logins, config):
    logins.google.groups.clear()
    result = run()
    assert "group: does not work: you are not in a group" in result.output
    config.ini.write_text(config.ini.read_text() + "customer=C01\n")
    assert "group: works" in run().output


def test_login_without_what_is_blocked(logins):
    """a login that asks for something that is blocked fails completely"""
    logins.fail = {"gmail"}
    result = run()
    assert logins.attempts == [ALL, [s for s in ALL if s != "gmail"]]
    assert result.exit_code == 0, result.output
    assert "gmail: does not work: the login does not include it" in result.output
    assert not any("gmail" in url for _, url, *_ in logins.google.calls)


def test_login_fails(logins):
    logins.fail = set(ALL)
    result = run()
    assert result.exit_code == 2
    assert logins.attempts[-1] == ["files", "calendar"]


@pytest.mark.parametrize("ini, client, message", [
    ("", None, "OAuth client"),
    ("[GOOGLE]\nclient=/nowhere.json\n", None, "/nowhere.json"),
    (None, '{"web": {}}', "Desktop app"),
    (None, 'nope', "Desktop app"),
])
def test_bad_config(logins, config, ini, client, message):
    if ini is not None:
        config.ini.write_text(ini)
    if client is not None:
        config.client.write_text(client)
    result = run()
    assert result.exit_code == 2
    assert message in result.output
    assert "[GOOGLE]" in result.output
    assert not logins.attempts


def test_the_other_commands_say_that_they_do_not_work_yet(config):
    result = run("todo")
    assert result.exit_code == 2
    assert "uncanvas-sak can't do this yet" in result.output


def test_saved_login(config):
    pytest.importorskip("google.oauth2.credentials")
    creds = SimpleNamespace(granted_scopes=[google.SCOPES["files"][0]], to_json=lambda: json.dumps(
        {"token": "t", "refresh_token": "r", "client_id": "i", "client_secret": "s", "scopes": ["a", "b"]}))
    assert google.saved_login() is None
    google.save_login(creds)
    if os.name == "posix":
        assert stat.S_IMODE(config.token.stat().st_mode) == 0o600
    # what was granted, which can be less than what was asked for
    assert google.saved_login().credentials.scopes == [google.SCOPES["files"][0]]


def test_canvas_sak_does_not_need_google():
    code = ("import sys; sys.modules['google_auth_oauthlib'] = sys.modules['google.auth'] = None; "
            "import canvas_sak.canvas_sak, canvas_sak.uncanvas_sak")
    subprocess.run([sys.executable, "-c", code], check=True)
