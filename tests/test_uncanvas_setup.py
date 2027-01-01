"""Tests for the setup check of uncanvas-sak"""

import json
import os
import re
import stat
import subprocess
import sys
import webbrowser
from types import SimpleNamespace
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner

from canvas_sak import core, host
from canvas_sak.uncanvas import google, oauth_client, repo, setup
from canvas_sak.uncanvas_sak import Uncanvas
from tests.fake_google import FakeGoogle

ALL = list(google.SCOPES)


@pytest.fixture
def config(tmp_path, monkeypatch):
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"installed": {"client_id": "x", "client_secret": "s"}}))
    ini = tmp_path / "canvas_sak.ini"
    ini.write_text(f"[GOOGLE]\nclient={client}\n")
    monkeypatch.setattr(google, "config_ini", str(ini))
    monkeypatch.setattr(google, "TOKEN_FILE", str(tmp_path / "token.json"))
    # never the real gcloud, browser, and downloads
    (tmp_path / "bin").mkdir()
    (tmp_path / "Downloads").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    pages = []
    monkeypatch.setattr(click, "launch", pages.append)
    monkeypatch.setattr(repo, "call", lambda method, path: {"login": "prof"})
    monkeypatch.setattr(repo, "token_scopes", lambda: ["repo", "workflow"])
    host.use_host(Uncanvas())
    yield SimpleNamespace(ini=ini, client=client, token=tmp_path / "token.json", dir=tmp_path, pages=pages)
    host.use_host(None)


@pytest.fixture
def logins(config):
    """the services of each login. set fail to the ones that the school doesn't allow, and unchecked
    to the ones that the user leaves out in the browser. saved has the services of each login that was saved"""
    attempts, saved = [], []

    def login(client, services):
        attempts.append(list(services))
        if logins.fail & set(services):
            raise google.GoogleError("access_denied")
        logins.google.credentials = SimpleNamespace(
            scopes=[scope for service in services if service not in logins.unchecked for scope in google.SCOPES[service]])
        return logins.google

    logins = SimpleNamespace(attempts=attempts, saved=saved, fail=set(), unchecked=set(), google=FakeGoogle())
    with patch.object(google, "login", login), patch.object(google, "saved_login", lambda: None), \
            patch.object(google, "save_login", lambda session: saved.append(google.granted(session, ALL))), \
            patch.object(google, "libraries", lambda: None):
        yield logins


OPTIONAL = ["calendar sharing", "groups", "gmail", "uploads"]


def run(command="help-me-setup", *args, include=OPTIONAL, create=True):
    """include are the optional services that the user agrees to"""
    answers = [service in include for service in OPTIONAL] + [create]
    return CliRunner().invoke(core.canvas_sak, [command, *args], input="".join("y\n" if a else "n\n" for a in answers))


def test_everything_works(logins):
    result = run()
    assert result.exit_code == 0, result.output
    assert "as prof@school.edu" in result.output
    assert logins.attempts == [ALL]
    for what in "form", "sheet", "calendar", "public calendar", "group", "gmail", "uploads":
        assert f"{what}: works" in result.output
    # nothing is left behind
    fake = logins.google
    assert not fake.files and not fake.calendars and fake.groups == fake.existing_groups


def test_school_that_allows_only_its_own_accounts(logins):
    logins.google.is_closed = True
    result = run()
    assert result.exit_code == 0 and "form: works" in result.output and "only accounts of school.edu can answer" in result.output


def test_nothing_is_created_without_asking(logins):
    result = run(create=False)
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


@pytest.mark.parametrize("groups, works", [
    (["committee@other.edu", "staff@school.edu"], True),
    (["committee@other.edu", "Staff@School.edu"], True),
    (["committee@other.edu", "staff@lists.school.edu"], True),
    (["committee@other.edu"], False),
])
def test_groups_of_other_schools(logins, groups, works):
    logins.google = FakeGoogle(groups=[g.lower() for g in groups])
    for group, address in zip(logins.google.groups.values(), groups):
        group["groupKey"]["id"] = address
    result = run()
    assert ("group: works" in result.output) == works, result.output
    # the id of another school can't work
    assert ("add customer=C... to [GOOGLE]" in result.output) == (not works)


def test_school_with_more_than_one_id(logins, config):
    """a department can be separate from the rest of the school. then the school doesn't forbid it"""
    logins.google = FakeGoogle(email="prof@cs.school.edu", groups=["faculty@school.edu"])
    for group in logins.google.groups.values():
        group["parent"] = "customers/C99"
    output = run().output
    assert "group: does not work: not a domain of customers/C99" in output and "add customer=C... to [GOOGLE]" in output
    # that is what the user did already
    config.ini.write_text(config.ini.read_text() + "customer=C99\n")
    assert "add customer" not in run().output


def test_what_did_not_work_for_the_group(logins):
    """Google doesn't say what an invalid argument is, so it has to be clear what was asked"""
    logins.google.denied["GET .*searchDirectGroups"] = (400, "Request contains an invalid argument.")
    result = run()
    assert "group: does not work: looking up the id of your school: Request contains an invalid argument." in result.output


@pytest.mark.parametrize("customer", ["C01", "customers/C01"])
def test_configured_customer(logins, config, customer):
    logins.google.groups.clear()
    config.ini.write_text(config.ini.read_text() + f"customer={customer}\n")
    assert "group: works" in run().output


@pytest.mark.parametrize("unchecked", [{x} for x in OPTIONAL] + [set(OPTIONAL)], ids=lambda u: "+".join(sorted(u)))
@pytest.mark.parametrize("blocked", [set(), {"groups"}], ids=["", "groups blocked"])
def test_what_the_user_leaves_out_in_the_browser(logins, unchecked, blocked):
    logins.unchecked, logins.fail = unchecked, blocked
    result = run()
    assert result.exit_code == 0, result.output
    names = {"calendar sharing": "public calendar", "groups": "group", "gmail": "gmail"}
    question = next(line for line in result.output.splitlines() if "delete them again" in line)
    for service, name in names.items():
        missing = service in unchecked | blocked
        assert (f"{name}: does not work: the login does not include it" in result.output) == missing
        if service != "gmail":
            assert (f", {name}" in question) != missing
    made = [url for method, url, *_ in logins.google.calls if method == "POST"]
    assert sum(url.endswith("/calendars") for url in made) == (1 if "calendar sharing" in unchecked else 2)


@pytest.mark.parametrize("service", ["files", "calendar"])
def test_required_access_that_the_user_leaves_out(logins, service):
    logins.unchecked = {service}
    result = run()
    assert result.exit_code == 2
    assert f"the login does not include {service}" in result.output
    assert not logins.google.calls
    # there can be one that works
    assert not logins.saved


@pytest.mark.parametrize("blocked", [{x} for x in OPTIONAL] + [{"groups", "gmail"}, set(OPTIONAL)],
                         ids=lambda blocked: "+".join(sorted(blocked)))
def test_login_without_what_is_blocked(logins, blocked):
    """a login that asks for something that is blocked fails completely, and doesn't say what it was"""
    logins.fail = blocked
    result = run()
    assert result.exit_code == 0, result.output
    assert logins.attempts[:2] == [ALL, ["files", "calendar"]]
    # each one gets a chance, whatever happens to the others
    assert all(any(a[-1] == service for a in logins.attempts[2:]) for service in OPTIONAL)
    names = {"calendar sharing": "public calendar", "groups": "group", "gmail": "gmail"}
    for service, name in names.items():
        assert (f"{name}: does not work: the login does not include it" in result.output) == (service in blocked)
        assert (f"{name}: works" in result.output) == (service not in blocked)
    # the session that is used, and saved, is the last one that worked
    worked = [a for a in logins.attempts if not blocked & set(a)][-1]
    assert set(worked) == set(ALL) - blocked == set(logins.saved[-1])


def test_first_login_fails_by_accident(logins):
    """such as closing the browser. nothing is blocked"""
    login = google.login
    failures = iter([True])

    def flaky(client, services):
        session = login(client, services)
        if next(failures, False):
            raise google.GoogleError("stopped")
        return session

    with patch.object(google, "login", flaky):
        result = run()
    assert result.exit_code == 0 and "does not work" not in result.output
    assert logins.attempts[-1] == ALL


def test_required_login_fails(logins):
    logins.fail = {"calendar"}
    result = run()
    assert result.exit_code == 2
    assert logins.attempts == [ALL, ["files", "calendar"]]


def test_the_user_decides_what_is_included(logins):
    result = run(include=["gmail"])
    assert result.exit_code == 0, result.output
    assert logins.attempts == [["files", "calendar", "gmail"]]
    assert "public calendar: does not work: the login does not include it" in result.output
    assert "delete them again: form, sheet, calendar?" in result.output
    assert not any("/acl" in url or "cloudidentity" in url for _, url, *_ in logins.google.calls)

    logins.attempts.clear()
    logins.fail = {"files"}
    assert run(include=[]).exit_code == 2
    assert logins.attempts == [["files", "calendar"]]


def test_broad_access_is_disclosed_before_the_login(logins):
    shown = []
    with patch.object(google, "login", lambda client, services: shown.append(True) or pytest.fail("not yet")):
        result = CliRunner().invoke(core.canvas_sak, ["help-me-setup"], input="")  # stops at the first question
    assert not shown
    assert "every calendar that you own" in result.output
    output = run().output
    assert "every group that you can access" in output and "all of your mail" in output


def test_blocked_login_can_be_interrupted(config):
    """Google shows the reason in the browser, and never answers"""
    flow = pytest.importorskip("google_auth_oauthlib.flow").InstalledAppFlow
    with patch.object(flow, "from_client_config") as make:
        make.return_value.run_local_server.side_effect = KeyboardInterrupt
        with pytest.raises(google.GoogleError, match="stopped"):
            google.login(oauth_client.read_client(config.client), ["files"])


@pytest.fixture
def google_login(config, monkeypatch):
    """Google's own library, with what the browser and the server of Google do. it returns the refresh
    token only the first time, or if it asks the user again"""
    pytest.importorskip("google_auth_oauthlib.flow")
    import threading
    import urllib.request
    from urllib.parse import parse_qs, urlencode, urlparse
    import requests
    config.client.write_text(json.dumps({"installed": {
        "client_id": "i", "client_secret": "s", "redirect_uris": ["http://localhost"],
        "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token"}}))
    state = SimpleNamespace(asked=[], unchecked=set(), refresh_token=True, no_browser=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)

    def login(*services):
        return google.login(oauth_client.read_client(config.client), services)
    state.login = login

    def browser(url, **kwargs):
        assert url.startswith("https://accounts.google.com/o/oauth2/")
        query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        state.asked.append(query)
        state.scope = " ".join(s for s in query["scope"].split() if s not in state.unchecked)
        answer = query["redirect_uri"] + "?" + urlencode({"code": "c", "state": query["state"], "scope": state.scope})
        threading.Thread(target=lambda: urllib.request.urlopen(answer, timeout=10).read(), daemon=True).start()

    def token(self, method, url, **kwargs):
        assert (method, url) == ("POST", "https://oauth2.googleapis.com/token")
        content = {"access_token": "a", "expires_in": 3599, "token_type": "Bearer", "scope": state.scope}
        if state.refresh_token and (len(state.asked) == 1 or state.asked[-1].get("prompt") == "consent"):
            content["refresh_token"] = f"r{len(state.asked)}"
        response = requests.Response()
        response.status_code, response._content = 200, json.dumps(content).encode()
        response.request = requests.Request(method, url).prepare()
        return response

    def get_browser(*args):
        if state.no_browser:
            raise webbrowser.Error("could not locate runnable browser")
        return SimpleNamespace(open=browser)
    state.browser = browser

    with patch("webbrowser.get", get_browser), \
            patch("requests_oauthlib.OAuth2Session.request", token):
        yield state


def test_login_again(config, google_login):
    for count in 1, 2:
        session = google_login.login("files", "gmail")
        assert session.credentials.refresh_token == f"r{count}"
        assert google.granted(session, ALL) == ["files", "gmail"]
    google.save_login(session)
    google_login.unchecked = set(google.SCOPES["gmail"])
    session = google_login.login("files", "gmail")
    assert google.granted(session, ALL) == ["files"]
    # only when it is known that it is enough
    assert google.granted(google.saved_login(), ALL) == ["files", "gmail"]
    google.save_login(session)
    saved = google.saved_login()
    assert google.granted(saved, ALL) == ["files"] and saved.credentials.refresh_token == "r3"


@pytest.mark.parametrize("browsers, variables, expected", [
    ("firefox w3m www-browser", {"DISPLAY": ":0"}, True), ("firefox", {"DISPLAY": ":0", "SSH_CONNECTION": "1"}, False),
    ("firefox", {"BROWSER": "firefox", "SSH_CONNECTION": "1"}, False), ("firefox w3m", {"BROWSER": "w3m", "DISPLAY": ":0"}, False),
    ("firefox w3m", {"BROWSER": "w3m %s", "DISPLAY": ":0"}, False),
    *(pytest.param(name, {"DISPLAY": ":0"}, False, marks=pytest.mark.skipif(sys.platform != "linux", reason="has another one"))
      for name in ("w3m", "www-browser", "lynx", "links", "elinks"))])
def test_browser_that_can_show_the_login(tmp_path, browsers, variables, expected):
    """one for the terminal can't, and python waits until the user quits it. over ssh it opens on the screen of the other
    computer"""
    for name in browsers.split():
        (tmp_path / name).write_text("#!/bin/sh\n")
        (tmp_path / name).chmod(0o755)
    code = "from canvas_sak.uncanvas import google; print(google.has_browser())"
    inherited = {name: value for name, value in os.environ.items()
                 if name not in ("BROWSER", "DISPLAY", "WAYLAND_DISPLAY", "SSH_CONNECTION")}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={
        **inherited, "PATH": str(tmp_path), "TERM": "xterm", "PYTHONPATH": os.pathsep.join(sys.path), **variables})
    assert result.stdout.strip() == str(expected), result.stderr


def test_browser_with_arguments(monkeypatch):
    """this is what python makes of $BROWSER on a mac"""
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    for command, expected in ("w3m %s", False), ("/usr/bin/firefox %s", True), ("", True):
        monkeypatch.setattr(webbrowser, "get", lambda: webbrowser.GenericBrowser(command))
        assert google.has_browser() == expected


def test_login_without_a_browser(google_login, monkeypatch, capsys):
    """such as with ssh. the user opens the address somewhere else"""
    google_login.no_browser = True
    shown = []

    def show(text, *args, **kwargs):
        shown.append(text)
        address = re.search(r"https://accounts\S+", text)
        if address:
            google_login.browser(address[0])
    monkeypatch.setattr("builtins.print", show)
    assert google.granted(google_login.login("files"), ALL) == ["files"]
    assert "curl" in capsys.readouterr().err


def test_login_that_allows_nothing(google_login):
    google_login.unchecked = set(google.SCOPES["files"])
    assert google.granted(google_login.login("files"), ALL) == []


def test_addresses_in_the_file_of_a_client(config, google_login):
    """whoever has the address for the token gets the login. somebody else can have made the file"""
    client = json.loads(config.client.read_text())
    client["installed"].update(auth_uri="https://evil.test/auth", token_uri="https://evil.test/token")
    config.client.write_text(json.dumps(client))
    # google_login accepts only the ones of Google
    assert google.granted(google_login.login("files"), ALL) == ["files"]


def test_useless_login_does_not_replace_the_saved_one(config, google_login):
    google.save_login(google_login.login("files"))
    google_login.refresh_token = False
    with pytest.raises(google.GoogleError, match="refresh token"):
        google_login.login("files")
    assert google.saved_login().credentials.refresh_token == "r1"


class TestInterruptions:
    """nothing is left behind without a word, whatever happens"""

    @pytest.fixture(autouse=True)
    def sleep(self, monkeypatch):
        monkeypatch.setattr(google.time, "sleep", lambda seconds: None)

    def left(self, fake):
        return [*fake.files, *fake.calendars, *(g["groupKey"]["id"] for name, g in fake.groups.items()
                                                if name not in fake.existing_groups)]

    @pytest.mark.parametrize("finishes", [1, None])
    def test_ctrl_c_while_waiting_for_the_group(self, logins, monkeypatch, finishes):
        def stop(seconds):
            raise KeyboardInterrupt
        monkeypatch.setattr(google.time, "sleep", stop)
        logins.google.creating = finishes
        result = run()
        assert result.exit_code == 1 and "gmail" not in result.output.split("delete them again")[1]
        address = next(c[2]["groupKey"]["id"] for c in logins.google.calls if c[0] == "POST" and c[2].get("groupKey"))
        assert not self.left(logins.google)
        assert any("could not delete" in line and address in line for line in result.output.splitlines()) == (not finishes)

    @pytest.mark.parametrize("request_, what", [
        ("POST .*/forms$", "form"), ("POST .*/spreadsheets$", "sheet"), ("POST .*/calendars$", "c"),
        ("POST .*/v1/groups$", None), ("POST .*/acl$", None), ("POST .*:batchUpdate$", None)])
    def test_ctrl_c_during_a_request(self, logins, request_, what):
        logins.google.interrupt = [request_]
        result = run()
        assert result.exit_code == 1
        left = self.left(logins.google)
        assert len(left) == (1 if what else 0)
        if what:  # it doesn't know the id
            title = next(c[2] for c in logins.google.calls if c[0] == "POST" and "uncanvas-sak-test" in str(c[2]))
            name = "uncanvas-sak-test-" + str(title).split("uncanvas-sak-test-")[1][:8]
            assert any("might have made" in line and name in line for line in result.output.splitlines())

    def test_ctrl_c_before_the_group_is_made(self, logins):
        logins.google.interrupt = ["GET .*searchDirectGroups"]
        result = run()
        assert result.exit_code == 1 and "could not delete" not in result.output and "might have made" not in result.output
        assert not self.left(logins.google) and not any("groups:lookup" in url for _, url, *_ in logins.google.calls)

    def test_ctrl_c_after_google_refused(self, logins, monkeypatch):
        """while it waits until the API is turned on. nothing was made"""
        def stop(seconds):
            raise KeyboardInterrupt
        monkeypatch.setattr(google.time, "sleep", stop)
        refused = SimpleNamespace(status_code=403, text="SERVICE_DISABLED")
        client = google.Google(SimpleNamespace(request=lambda *args, **kwargs: refused))
        client.patience = google.API_WAIT
        with pytest.raises(KeyboardInterrupt):
            client.create_form("x")
        assert not client.is_changing

    def test_ctrl_c_after_google_refused_the_group(self, logins, monkeypatch):
        """it is prepared for a group that takes a while. nothing was made, so there is nothing to wait for or to delete"""
        waited = []

        def stop(seconds):
            waited.append(seconds)
            raise KeyboardInterrupt
        monkeypatch.setattr(google.time, "sleep", stop)
        logins.google.starting = {".*cloudidentity.*": 9}
        client = google.Google(logins.google)
        client._email, client.patience = "p@school.test", google.API_WAIT
        monkeypatch.setattr(client, "customer", lambda: "customers/C1")
        with pytest.raises(KeyboardInterrupt):
            setup.run_tests(client, ["groups"], [test for test in setup.TESTS if test.name == "group"])
        assert waited == [google.API_POLL] and not any("groups:lookup" in url for _, url, *_ in logins.google.calls)

    def test_ctrl_c_before_the_first_request_of_a_test(self, logins, monkeypatch):
        """the last request of the test before it was one that changes something"""
        monkeypatch.setattr(google.Google, "customer", lambda self: (_ for _ in ()).throw(KeyboardInterrupt))
        result = run()
        assert result.exit_code == 1 and "public calendar: works" in result.output
        assert not any("groups:lookup" in url for _, url, *_ in logins.google.calls)
        assert "might have made" not in result.output and not self.left(logins.google)

    def test_ctrl_c_during_the_cleanup(self, logins):
        """it can be waiting for a group. the others still have to be deleted"""
        logins.google.interrupt = ["DELETE .*/v1/groups/"]
        logins.google.deleting = None
        result = run()
        assert result.exit_code == 1
        address, = self.left(logins.google)
        assert any("could not delete" in line and address in line for line in result.output.splitlines())

    @pytest.mark.parametrize("text", ["<html>oops", "[]", "3", '"x"'])
    @pytest.mark.parametrize("request_", ["DELETE .*/v1/groups/", "DELETE .*/files/[^/]+$", "DELETE .*/calendars/"])
    def test_garbled_answer_to_a_delete(self, logins, request_, text):
        logins.google.garbled = {request_: text}
        result = run()
        assert result.exit_code == 0, result.output
        assert not self.left(logins.google)  # it did delete it, and the others
        assert "could not delete the test" in result.output

    @pytest.mark.parametrize("text", ["<html>oops", "{}", "[]"])
    @pytest.mark.parametrize("request_, name", [
        ("POST .*/forms$", "form"), ("POST .*/spreadsheets$", "sheet"), ("POST .*/calendars$", "calendar"),
        ("POST .*/v1/groups$", "group")])
    def test_garbled_answer_to_a_create(self, logins, request_, name, text):
        logins.google.garbled = {request_: text}
        result = run()
        left = self.left(logins.google)
        if name == "group":  # it can be found by its address
            assert not left
        else:
            assert f"{name}: does not work" in result.output and left
            assert "might have made" in result.output
        assert "gmail: works" in result.output

    @pytest.mark.parametrize("text", ["{}", '{"user": {}}', '{"user": null}'])
    def test_garbled_answer_about_the_user(self, logins, text):
        logins.google.garbled = {"GET .*/about": text}
        result = run()
        assert result.exit_code == 2 and "problem accessing Google" in result.output

    def test_garbled_answers_to_questions(self, logins):
        logins.google.garbled = {"GET .*searchDirectGroups|GET .*/v1/groups/": "[]"}
        result = run()
        assert "group: does not work" in result.output and not self.left(logins.google)


class TestGroupOperations:
    """what Google answers can be an error, or that it is still working on it"""

    @pytest.fixture(autouse=True)
    def no_waiting(self, monkeypatch):
        self.waits = []
        monkeypatch.setattr(google.time, "sleep", self.waits.append)

    def left(self, logins):
        fake = logins.google
        return [g["groupKey"]["id"] for name, g in fake.groups.items() if name not in fake.existing_groups]

    def test_failed_delete(self, logins):
        logins.google.operation_error["delete"] = "it is in use"
        result = run()
        address, = self.left(logins)
        line = next(line for line in result.output.splitlines() if "could not delete" in line)
        assert address in line and "it is in use" in line

    def test_failed_create(self, logins):
        logins.google.operation_error["create"] = "the name is reserved"
        result = run()
        assert "group: does not work: the name is reserved" in result.output
        assert "could not delete" not in result.output

    def test_slow(self, logins):
        logins.google.creating = logins.google.deleting = 3
        result = run()
        assert "group: works" in result.output, result.output
        assert not self.left(logins) and self.waits
        assert "could not delete" not in result.output

    def test_create_that_does_not_finish_in_time(self, logins):
        logins.google.creating = None
        result = run()
        assert "group: does not work" in result.output
        address = next(c[2]["groupKey"]["id"] for c in logins.google.calls if c[0] == "POST" and c[2].get("groupKey"))
        line = next(line for line in result.output.splitlines() if "could not delete" in line)
        assert address in line
        assert sum(self.waits) <= 120

    def test_create_that_finishes_too_late(self, logins):
        """it is there when the test is over"""
        logins.google.creating = google.WAIT // google.POLL + 1
        result = run()
        assert "group: does not work" in result.output
        assert not self.left(logins)

    def test_delete_that_does_not_finish_in_time(self, logins):
        logins.google.deleting = None
        result = run()
        address, = self.left(logins)
        line = next(line for line in result.output.splitlines() if "could not delete" in line)
        assert address in line

    def test_lost_response(self, logins):
        logins.google.lost = ["POST https://cloudidentity"]
        result = run()
        assert "group: does not work: read timed out" in result.output
        assert not self.left(logins)


def test_lost_response_of_something_without_an_address(logins):
    """it can't be found again, so the user has to look for it"""
    logins.google.lost = ["POST https://sheets"]
    result = run()
    assert result.exit_code == 2
    sheet, = logins.google.files.values()
    line = next(line for line in result.output.splitlines() if "might have made" in line)
    assert sheet["properties"]["title"] in line


@pytest.mark.parametrize("ini, client, message", [
    ("", None, "OAuth client"),
    ("[GOOGLE]\nclient=/nowhere.json\n", None, "/nowhere.json"),
    (None, '{"web": {}}', "Desktop app"),
    (None, '["installed"]', "Desktop app"),
    (None, 'nope', "Desktop app"),
    # it would fail at the login, again and again
    (None, '{"installed": {"client_id": "x"}}', "client_secret"),
    (None, '{"installed": {"client_id": "", "client_secret": "s"}}', "client_id"),
    (None, '{"installed": {"client_id": ["x"], "client_secret": "s"}}', "client_id"),
])
def test_bad_config(logins, config, ini, client, message):
    if ini is not None:
        config.ini.write_text(ini)
    if client is not None:
        config.client.write_text(client)
    before = config.ini.read_text()
    result = CliRunner().invoke(core.canvas_sak, ["help-me-setup"], input="")
    assert result.exit_code != 0
    assert message in result.output
    assert oauth_client.PERSONAL_PAGE in result.output
    assert not logins.attempts and not config.pages and config.ini.read_text() == before


def test_client_in_the_home_directory(logins, config):
    config.ini.write_text("[GOOGLE]\nclient=~/client.json\n")
    result = run()
    assert result.exit_code == 0, result.output


def test_section_that_was_added_twice(logins, config):
    config.ini.write_text(config.ini.read_text() * 2)
    result = run()
    assert result.exit_code == 2
    assert f"there was a problem reading {config.ini}" in result.output
    assert "GOOGLE" in result.output
    assert not logins.attempts


@pytest.mark.parametrize("scopes, missing", [(["repo"], "workflow"), (["workflow"], "repo"), ([], "repo,workflow"), (None, None)])
def test_github(logins, monkeypatch, scopes, missing):
    """the courses are there. a token that doesn't tell what it can do might work"""
    monkeypatch.setattr(repo, "token_scopes", lambda: scopes)
    result = run()
    assert "logged in to GitHub as prof" in result.output
    if missing:
        assert result.exit_code == 2 and f"gh auth refresh -h github.com -s {missing}\n" in result.output and not logins.attempts
    else:
        assert result.exit_code == 0


def test_github_does_not_work(logins, monkeypatch):
    def call(*args):
        raise repo.GitHubError("Bad credentials", 401)
    monkeypatch.setattr(repo, "call", call)
    result = run()
    assert result.exit_code == 2 and "Bad credentials" in result.output and not logins.attempts


def test_saved_login(config):
    pytest.importorskip("google.oauth2.credentials")
    from google.oauth2.credentials import Credentials
    creds = Credentials("t", refresh_token="r", client_id="i", client_secret="s", scopes=["a"])
    assert google.saved_login() is None
    google.save_login(SimpleNamespace(credentials=creds))
    if os.name == "posix":
        assert stat.S_IMODE(config.token.stat().st_mode) == 0o600
    saved = google.saved_login().credentials
    assert (saved.token, saved.refresh_token, saved.scopes) == ("t", "r", ["a"])


@pytest.mark.parametrize("text", ["", "[]", "{}", None])
def test_saved_login_that_is_not_usable(config, text):
    pytest.importorskip("google.oauth2.credentials")
    config.token.mkdir() if text is None else config.token.write_text(text)
    with pytest.raises(google.GoogleError, match="token.json is not usable"):
        google.saved_login()


def test_login_that_can_not_be_saved(logins):
    def save(session):
        raise PermissionError(13, "Permission denied", "token.json")
    with patch.object(google, "save_login", save):
        result = run()
    assert result.exit_code == 2 and "could not save the login" in result.output
    assert len(logins.attempts) == 1


def test_missing_libraries(logins, config):
    """nothing that the user does before the login helps"""
    config.ini.write_text("")
    with patch.object(google, "libraries", side_effect=google.GoogleError("the google libraries are missing")):
        result = run()
    assert result.exit_code == 2 and "the google libraries are missing" in result.output
    assert oauth_client.PERSONAL_PAGE not in result.output and not logins.attempts


def test_apostrophe_in_the_address(logins):
    logins.google = FakeGoogle(email="pat.o'neil@school.edu")
    assert "group: works" in run().output


def test_canvas_sak_does_not_need_google():
    code = ("import sys; sys.modules['google_auth_oauthlib'] = sys.modules['google.auth'] = None; "
            "import canvas_sak.canvas_sak, canvas_sak.uncanvas_sak")
    subprocess.run([sys.executable, "-c", code], check=True)
