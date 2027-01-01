"""Tests for how help-me-setup of uncanvas-sak gets an OAuth client"""

import json
import os
import stat
from configparser import ConfigParser
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from canvas_sak import core
from canvas_sak.uncanvas import google, oauth_client
from tests.test_uncanvas_setup import config, logins  # noqa: F401, fixtures

SERVER = "[SERVER]\nurl=https://canvas.school.edu\ntoken=t"
LOGIN = ["y", "y", "y", "y", "y"]  # the optional services, and making things for a test
GCLOUD = """#!/bin/sh
echo "$@" >> {log}
case "$1 $2" in
"auth list") echo other@gmail.com; echo prof@school.edu; exit 0;;
"auth print-access-token") echo secret-token; [ ! -f {expired} ]; exit;;
"auth login") {login}; exit;;
esac
[ ! -f {expired} ] && exit {status}
exit 1
"""


@pytest.fixture
def new(logins, config, monkeypatch):  # noqa: F811
    """there is no client yet, only the config of canvas-sak"""
    config.client.unlink()
    config.ini.write_text(SERVER)
    # only there, because subprocess sleeps too
    monkeypatch.setattr(google, "time", SimpleNamespace(sleep=lambda seconds: new.slept.append(seconds)))
    downloads, log, expired = (config.dir / name for name in ("Downloads", "gcloud.log", "expired"))

    def download(name="client_secret_1.json", project="p-123456", kind="installed", age=0):
        path = downloads / name
        path.write_text(json.dumps({kind: {
            "client_id": name, "client_secret": "s", **({"project_id": project} if project else {})}}))
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime - age))
        return path

    def gcloud(status=0, login=None):
        """login is what logging in does, if that is necessary"""
        path = config.dir / "bin" / "gcloud"
        path.write_text(GCLOUD.format(log=log, status=status, expired=expired, login=login))
        path.chmod(0o755)
        if login:
            expired.touch()

    def setup(*answers):
        return CliRunner().invoke(core.canvas_sak, ["help-me-setup"], input="".join(f"{a}\n" for a in answers))

    new = SimpleNamespace(
        **vars(config), google=logins.google, logins=logins, download=download, gcloud=gcloud, setup=setup, slept=[],
        saved=config.dir / "uncanvas_sak_client.json",
        gcloud_calls=lambda: [line for line in (log.read_text().splitlines() if log.exists() else [])
                              if not line.startswith("auth print-access-token")])
    return new


def configured(new):
    parser = ConfigParser()
    parser.read(new.ini)
    return parser["GOOGLE"]["client"]


def test_from_nothing(new, monkeypatch):
    new.gcloud()
    monkeypatch.setattr(oauth_client.click, "launch", lambda page: (new.pages.append(page), new.download()))
    # open the page, the file is there, move it, the account for gcloud
    result = new.setup("y", "", "y", "2", *LOGIN)
    assert result.exit_code == 0, result.output
    assert new.pages == [oauth_client.PERSONAL_PAGE]
    assert json.loads(new.saved.read_text())["installed"]["client_id"] == "client_secret_1.json"
    if os.name == "posix":
        assert stat.S_IMODE(new.saved.stat().st_mode) == 0o600
    assert not list((new.dir / "Downloads").iterdir())
    assert new.ini.read_text() == f"{SERVER}\n\n[GOOGLE]\nclient={new.saved}\n"
    assert new.gcloud_calls()[1:] == [
        "services enable forms.googleapis.com sheets.googleapis.com drive.googleapis.com calendar-json.googleapis.com "
        "cloudidentity.googleapis.com gmail.googleapis.com --project=p-123456 --account=prof@school.edu"]
    # and it isn't asked for again
    result = new.setup(*LOGIN)
    assert result.exit_code == 0, result.output
    assert len(new.pages) == 1 and len(new.gcloud_calls()) == 2


def test_what_the_user_has_to_do_is_explained(new):
    result = new.setup()
    for text in oauth_client.PERSONAL_PAGE, "school account", "Desktop app", "Continue", "Download JSON":
        assert text in result.output
    # nothing happens without an answer
    assert result.exit_code == 1 and not new.pages and new.ini.read_text() == SERVER


def test_file_that_is_already_there(new):
    new.download("client_secret_old.json", age=1000, project="old-project")
    new.download("client_secret_web.json", kind="web")
    new.download("client_secret_new.json", age=10, project="new-project")
    result = new.setup("y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    assert "new-project" in result.output and "old-project" not in result.output
    assert json.loads(new.saved.read_text())["installed"]["client_id"] == "client_secret_new.json"
    assert sorted(p.name for p in (new.dir / "Downloads").iterdir()) == ["client_secret_old.json", "client_secret_web.json"]


def test_download_that_is_gone(new):
    (new.dir / "Downloads" / "client_secret_0.json").symlink_to(new.dir / "gone.json")
    new.download()
    result = new.setup("y", "", *LOGIN)
    assert result.exit_code == 0, result.output


def test_nothing_is_moved_without_asking(new):
    path = new.download()
    new.setup("n")
    assert path.exists() and not new.saved.exists() and new.ini.read_text() == SERVER


@pytest.mark.parametrize("typed", ["{dir}/my client.json", "~/my client.json", "'{dir}/my client.json'"])
def test_file_in_another_place(new, typed):
    path = new.download("x.json").rename(new.dir / "my client.json")
    # there is nothing in the downloads, and the first answers are wrong
    result = new.setup("y", "", "/nowhere.json", new.dir, typed.format(dir=new.dir), "y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    assert "Downloads" in result.output and "can't read /nowhere.json" in result.output
    assert new.saved.exists() and not path.exists()


def test_download_that_is_not_finished_yet(new, monkeypatch):
    find, looks = oauth_client.downloaded_client, []
    monkeypatch.setattr(oauth_client, "downloaded_client", lambda: (
        looks.append(1), new.download() if len(looks) == 3 else None, find())[-1])
    result = new.setup("y", "", "", "y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    assert result.output.count("press enter to look again") == 1


def test_file_of_another_type_of_client(new):
    path = new.download("web.json", kind="web")
    result = new.setup("y", path)
    assert "not the JSON file of a client of the type Desktop app" in result.output
    assert result.exit_code == 1 and path.exists() and not new.saved.exists()


@pytest.mark.parametrize("answers", [["n"], ["y", "n"]])
def test_without_personal_mode(new, answers):
    """the page might not work for the school. what comes after it is the same"""
    path = new.download("x.json").rename(new.dir / "client.json")
    result = new.setup(*answers, path, "y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    pages = ["/projectcreate", "/auth/overview and", "/auth/clients", "/auth/audience"]
    positions = [result.output.index(page) for page in pages]
    assert positions == sorted(positions)
    for choice in "Audience: Internal", "Application type: Desktop app", "Download JSON", "IT", "External", "Test users", "7 days":
        assert choice in result.output


def test_file_that_is_already_in_its_place(new):
    new.download().rename(new.saved)
    new.saved.chmod(0o644)
    result = new.setup("y", new.saved, "y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    assert configured(new) == str(new.saved) and new.saved.exists()
    if os.name == "posix":
        assert stat.S_IMODE(new.saved.stat().st_mode) == 0o600


@pytest.mark.parametrize("same", ["another name", "another case"])
def test_file_in_its_place_with_another_name(new, same):
    """it would be deleted after moving it to itself, and Google doesn't show the secret again"""
    new.download().rename(new.saved)
    path = new.saved.with_name(new.saved.name.upper())
    if same == "another name":
        path = new.dir / "link.json"
        os.link(new.saved, path)
    elif not path.exists():
        pytest.skip("the names of files are case sensitive here")
    result = new.setup("y", path, "y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    assert new.saved.exists() and path.exists()


@pytest.mark.skipif(os.name != "posix", reason="there are no such permissions")
@pytest.mark.parametrize("before, after", [(None, 0o600), (0o640, 0o640)])
def test_permissions_of_the_config(new, before, after):
    """the token for canvas can be added to it. what the user chose stays"""
    new.ini.chmod(before) if before else new.ini.unlink()
    new.download()
    assert new.setup("y", "", *LOGIN).exit_code == 0
    assert stat.S_IMODE(new.ini.stat().st_mode) == after


def test_replacing_a_client_is_announced(new):
    new.saved.write_text("another one")
    path = new.download()
    result = new.setup("n")
    assert "replace" in result.output and new.saved.read_text() == "another one" and path.exists()
    path.unlink()
    new.saved.unlink()
    new.download()
    assert "replace" not in new.setup("n").output


@pytest.mark.parametrize("before, after", [
    (None, "[GOOGLE]\nclient={}\n"),
    ("", "[GOOGLE]\nclient={}\n"),
    (SERVER + "\n", SERVER + "\n\n[GOOGLE]\nclient={}\n"),
    ("# mine\n[GOOGLE]\ncustomer=C1\n\n[A]\nclient=x\n", "# mine\n[GOOGLE]\nclient={}\ncustomer=C1\n\n[A]\nclient=x\n"),
    ("[A]\nclient=x\n[GOOGLE]\ncustomer=C1\nclient = \n# mine", "[A]\nclient=x\n[GOOGLE]\nclient={}\ncustomer=C1\n# mine\n"),
    ("[GOOGLE]\nclient=/nowhere.json\n[A]\nb=1\n", "[GOOGLE]\nclient={}\n[A]\nb=1\n"),
    # a line that is indented more than the one before it belongs to it
    ("[GOOGLE]\n  client=/nowhere.json\n  customer=C1\n", "[GOOGLE]\n  client={}\n  customer=C1\n"),
    ("[GOOGLE]\n# mine\n\n  customer=C1\n", "[GOOGLE]\n  client={}\n# mine\n\n  customer=C1\n"),
    ("[GOOGLE]\nclient=\n  /nowhere.json\n  # mine\n\n  /b\ncustomer=C1\n", "[GOOGLE]\nclient={}\n  # mine\n\ncustomer=C1\n"),
    ("  [GOOGLE]\n  customer=C1\n  [A]\n  client=x\n", "  [GOOGLE]\n  client={}\n  customer=C1\n  [A]\n  client=x\n"),
])
def test_the_rest_of_the_config_stays_as_it_is(new, before, after):
    new.ini.unlink() if before is None else new.ini.write_text(before)
    new.download()
    result = new.setup("y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    assert new.ini.read_text() == after.format(new.saved)
    assert google.google_config()["client"] == str(new.saved)
    assert google.google_config().get("customer", "C1") == "C1"


def test_percent_in_the_path(new, monkeypatch):
    (new.dir / "100%").mkdir()
    monkeypatch.setattr(google, "config_ini", str(new.dir / "100%" / "canvas_sak.ini"))
    new.download()
    result = new.setup("y", "", *LOGIN)
    assert result.exit_code == 0, result.output
    assert new.setup(*LOGIN).exit_code == 0


class TestApis:
    @pytest.mark.parametrize("gcloud, choice", [(None, []), (0, ["0"]), (1, ["2"])])
    def test_without_gcloud(self, new, gcloud, choice):
        if gcloud is not None:
            new.gcloud(gcloud)
        new.download()
        result = new.setup("y", *choice, "", *LOGIN)
        assert result.exit_code == 0, result.output
        page, = new.pages
        assert page in result.output
        assert "/flows/enableapi?apiid=forms.googleapis.com," in page and page.endswith("&project=p-123456")
        for name in "Google Forms API", "Cloud Identity API", "Gmail API":
            assert name in result.output
        assert len(new.gcloud_calls()) == {None: 0, 0: 1, 1: 2}[gcloud]

    @pytest.mark.parametrize("project", [None, "p & rm", "--flag x"])
    def test_file_without_a_usable_project(self, new, project):
        new.gcloud()
        new.download(project=project)
        result = new.setup("y", "", *LOGIN)
        assert result.exit_code == 0, result.output
        assert new.gcloud_calls() == [] and "project=" not in new.pages[0]

    def test_it_takes_a_while_until_they_are_on(self, new):
        new.gcloud()
        new.download()
        new.google.starting = {"/drive/v3/about": 2, "forms$": 3, "gmail": 1}
        result = new.setup("y", "2", *LOGIN)
        assert result.exit_code == 0, result.output
        assert "does not work" not in result.output
        assert len(new.slept) == 6
        assert result.output.count("still turning on") == 1

    def test_waiting_ends(self, new):
        new.gcloud()
        new.download()
        new.google.starting = {"gmail": 10 ** 6, "POST https://sheets": 10 ** 6}
        result = new.setup("y", "2", *LOGIN, "2")
        assert result.exit_code == 2
        for name in "sheet", "gmail":
            assert result.output.count(f"{name}: does not work: the API has not been used") == 1
        # together, not for each, and again after turning them on again
        assert sum(new.slept) == 2 * google.API_WAIT

    def test_other_errors_are_not_waited_for(self, new):
        new.gcloud()
        new.download()
        new.google.denied["gmail"] = (403, "not allowed by your administrator")
        assert "gmail: does not work: not allowed" in new.setup("y", "2", *LOGIN).output
        assert new.slept == []

    def test_setup_that_was_stopped_before_they_were_on(self, new):
        new.gcloud()
        new.download()
        assert new.setup("y").exit_code == 1
        new.google.starting = {"/drive/v3/about": 2}
        # the services, the account for gcloud, and making things
        result = new.setup(*LOGIN[:-1], "2", LOGIN[-1])
        assert result.exit_code == 0, result.output
        assert new.gcloud_calls()[-1].startswith("services enable")

    @pytest.mark.parametrize("answer, login, works", [
        ("y", "/bin/rm {expired}", True), ("y", "false", False), ("n", "/bin/rm {expired}", False)])
    def test_gcloud_login_that_has_expired(self, new, capfd, answer, login, works):
        new.gcloud(login=login.format(expired=new.dir / "expired"))
        new.download()
        result = new.setup("y", "2", answer, *([] if works else [""]), *LOGIN)
        assert result.exit_code == 0, result.output
        # gcloud writes to the terminal itself
        assert "secret-token" not in result.output + "".join(capfd.readouterr())
        calls = new.gcloud_calls()[1:]
        if answer == "y":
            # the account that is active stays the same
            assert calls.pop(0) == "auth login prof@school.edu --no-activate --force"
        assert [call.split(" forms")[0] for call in calls] == ["services enable"] * works
        assert len(new.pages) == (0 if works else 1)

    def test_one_that_is_not_on(self, new):
        """the client is there already, and most of the APIs are on"""
        new.gcloud()
        new.download()
        assert new.setup("y").exit_code == 1
        new.google.starting = {"cloudidentity": 3}
        result = new.setup(*LOGIN, "2")
        assert result.exit_code == 0, result.output
        assert "group: its API is not turned on" in result.output and "group: works" in result.output
        assert "does not work" not in result.output and "by hand" not in result.output
        # only that one is tried again
        assert result.output.count("form: works") == 1
        assert sum(call[:2] == ("POST", google.FORMS) for call in new.google.calls) == 1
        assert not new.google.files and new.google.groups == new.google.existing_groups

    @pytest.mark.parametrize("off, exit_code", [("cloudidentity", 0), ("POST https://sheets", 2)])
    def test_one_that_can_not_be_turned_on(self, new, off, exit_code):
        new.gcloud(status=1)
        new.download()
        assert new.setup("y").exit_code == 1
        new.google.starting = {off: 10 ** 6}
        result = new.setup(*LOGIN, "2", "")
        assert result.exit_code == exit_code, result.output
        assert result.output.count("does not work: the API has not been used") == 1

    def test_nothing_is_left_when_the_user_stops_there(self, new):
        new.gcloud()
        new.download()
        assert new.setup("y").exit_code == 1
        new.google.starting = {"cloudidentity": 1}
        assert new.setup(*LOGIN).exit_code == 1
        assert not new.google.files and not new.google.calendars
