"""The version of uncanvas-sak that GitHub uses to build the web site of a course"""
# ruff: noqa: F811, the fixtures have the names of the parameters

import json
import re
import shutil
from types import SimpleNamespace

import pytest

from canvas_sak.uncanvas import create_course, google, repo
from canvas_sak.uncanvas.repo import WORKFLOW
from canvas_sak.uncanvas.sync import PROJECT
from tests.test_uncanvas_gradebook import fake  # noqa: F401, a fixture
from tests.test_uncanvas_repo import CREATE, github, push, somebody, uncanvas  # noqa: F401, two are fixtures

RELEASE = "canvas-sak[site]"
OLD, NEW, GONE = ("a" * 40), ("b" * 40), ("c" * 40)


def version(commit, name=PROJECT):
    return f"{RELEASE} @ git+https://github.com/{name}@{commit}"


@pytest.fixture
def site(github, uncanvas, fake, monkeypatch):
    """Returns a function that makes a course with the first version, and then uses the second one, which is what pip says"""
    # GitHub doesn't care about the case of a name, but the fake does
    github.dates = {f"{name}@{commit}": date for name in (PROJECT, PROJECT.lower()) for commit, date in (
        (OLD, "2026-01-05T08:00:00Z"), (NEW, "2026-02-01T08:00:00Z"))}
    github.history = [OLD, NEW]

    def site(there, mine):
        code, output = uncanvas(*CREATE[:CREATE.index("--install")], "--install", there, "--no-dryrun")
        assert code == 0, output
        shutil.rmtree(repo.COURSES)  # as on another computer, which has no copy of the course yet
        url, _, commit = mine.partition("@ git+")[2].partition("@")
        source = {"url": url, "vcs_info": {"vcs": "git", "commit_id": commit}} if url else None
        monkeypatch.setattr(create_course, "distribution", lambda name: SimpleNamespace(
            read_text=lambda path: json.dumps({"url": mine, "dir_info": {}} if mine.startswith("file:") else source)
            if source or mine.startswith("file:") else None))
        return lambda: json.loads(re.search("PACKAGE: (.*)", github.text("school/cs-1", WORKFLOW))[1])
    return site


@pytest.mark.parametrize("there, mine", [
    (version(OLD), version(NEW)), (version(OLD), version(NEW, f"{PROJECT.lower()}.git")), (version(GONE), version(NEW)),
    (version(OLD, f"{PROJECT}/"), version(NEW)),
    (version(OLD), RELEASE), (RELEASE, version(NEW))])
def test_update(github, uncanvas, site, there, mine):
    installed = site(there, mine)
    before = github.text("school/cs-1", WORKFLOW)
    code, output = uncanvas("sync", "CS 1")
    assert code == 0 and "would build the web site with your version of uncanvas-sak" in output and installed() == there
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 0 and "the web site is built with your version of uncanvas-sak" in output and installed() == mine
    assert github.text("school/cs-1", WORKFLOW) == before.replace(json.dumps(there), json.dumps(mine))
    for args in [], ["--no-dryrun"]:
        assert "version" not in uncanvas("sync", "CS 1", *args)[1]


@pytest.mark.parametrize("history, date", [
    ([OLD, NEW], "2026-01-05T08:00:00Z"),
    ([OLD, NEW], "2026-02-01T08:00:00Z"),  # commits can have the same date, or even a wrong one
    ([OLD, NEW], "2026-03-01T08:00:00Z"),
    ([NEW], "2026-01-05T08:00:00Z")])  # of a branch
def test_older_than_the_site(github, uncanvas, site, history, date):
    """as on another computer. what the site has must not go away again"""
    installed = site(version(NEW), version(OLD))
    github.history, github.dates[f"{PROJECT}@{OLD}"] = history, date
    for args in [], ["--no-dryrun"]:
        code, output = uncanvas("sync", "CS 1", *args)
        assert code == 0 and "newer version of uncanvas-sak than yours" in output and installed() == version(NEW)


@pytest.mark.parametrize("there", [version(OLD), RELEASE])
def test_version_that_is_gone(uncanvas, site, there):
    """GitHub could not install it"""
    installed = site(there, version(GONE))
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 0 and "GitHub doesn't have your version of uncanvas-sak" in output and installed() == there


@pytest.mark.parametrize("history, date", [
    ([NEW], "2026-01-05T08:00:00Z"),  # the old one is of a branch that was merged as one commit
    ([OLD, NEW], "2026-03-01T08:00:00Z")])
def test_newer_than_the_site(github, uncanvas, site, history, date):
    installed = site(version(OLD), version(NEW))
    github.history, github.dates[f"{PROJECT}@{OLD}"] = history, date
    assert uncanvas("sync", "CS 1", "--no-dryrun")[0] == 0 and installed() == version(NEW)


@pytest.mark.parametrize("there, mine", [
    (version(OLD), "file:///home/me/sak"),  # GitHub can't install it
    (version(OLD), version(NEW, "me/sak")), (version(OLD, "me/sak"), RELEASE), (version("main"), version(NEW)), ("./sak", version(NEW))])
def test_what_somebody_chose(uncanvas, site, there, mine):
    """with --install, or by hand"""
    installed = site(there, mine)
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 0 and "version" not in output and installed() == there


@pytest.mark.parametrize("workflow", [
    "name: mine\n", None, 'jobs:\n  site:\n    env:\n      PACKAGE: "canvas-sak[site]"\n',
    '# made by uncanvas-sak, which also changes it\nenv:\n  PACKAGE: "canvas-sak[site]" # not "main"\n',
    '# made by uncanvas-sak, which also changes it\nenv:\n  PACKAGE: "canvas-sak[site]\\ "\n'])  # not JSON
def test_own_workflow(github, uncanvas, site, tmp_path, workflow):
    site(version(OLD), version(NEW))

    def change(directory):
        (directory / WORKFLOW).write_text(workflow) if workflow else (directory / WORKFLOW).unlink()
    somebody(github, tmp_path, "school/cs-1", change)
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 0 and "your version" not in output and github.text("school/cs-1", WORKFLOW) == workflow


def test_line_ends_of_windows(github, uncanvas, site, tmp_path):
    installed = site(version(OLD), version(NEW))

    def change(directory):
        (directory / WORKFLOW).write_bytes((directory / WORKFLOW).read_bytes().replace(b"\n", b"\r\n"))
    somebody(github, tmp_path, "school/cs-1", change)
    assert uncanvas("sync", "CS 1", "--no-dryrun")[0] == 0 and installed() == version(NEW)


def test_same_version(uncanvas, site):
    """with another address"""
    installed = site(version(NEW), version(NEW, f"{PROJECT.lower()}.git"))
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 0 and "version" not in output and installed() == version(NEW)


def test_not_allowed_to_change_the_workflow(github, uncanvas, site, fake):
    """as with the login that gh makes if nobody asks for more. the rest of sync must still work"""
    installed = site(version(OLD), version(NEW))
    hook = github.path("school/cs-1") / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("""#!/bin/sh
read old new ref
if git diff --name-only $old $new | grep -q workflows; then
    echo 'refusing to allow an OAuth App to create or update workflow without `workflow` scope' >&2
    exit 1
fi
""")
    hook.chmod(0o755)
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 0 and "gh auth refresh -h github.com -s workflow" in output and installed() == version(OLD)
    assert "from now on" not in output
    (gradebook,) = fake.files
    assert f"gradebook: {gradebook}" in github.text("school/cs-1")


def test_change_at_the_same_time(github, uncanvas, site, fake, monkeypatch, tmp_path):
    """then the settings that sync has are old, so it must not go on with them"""
    installed = site(version(OLD), version(NEW))

    def this_version():  # sync has read the course already
        push(github, tmp_path, "school/cs-1", {"pages/new.md": "x"})
        return version(NEW)
    monkeypatch.setattr("canvas_sak.uncanvas.sync.this_version", this_version)
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 1 and "somebody else changed" in output and not fake.files and installed() == version(OLD)


@pytest.mark.parametrize("files, message", [
    ({"assignments/1-a.html": "---\nid: 1\ntitle: A\n---\n", "assignments/2-b.html": "---\nid: 1\ntitle: B\n---\n"}, "same id"),
    ({"pages/a.html": "---\ntitle: A\n"}, "pages/a.html")])
def test_mistake_in_the_course(github, uncanvas, site, fake, tmp_path, files, message):
    """sync must stop, as it does if there is nothing to update. the grades could get to another assignment"""
    site(version(OLD), version(NEW))
    push(github, tmp_path, "school/cs-1", files)
    code, output = uncanvas("sync", "CS 1", "--no-dryrun")
    assert code == 1 and message in output and not fake.files


def test_without_google(uncanvas, site, monkeypatch):
    """the site works without it, so this must too"""
    installed = site(version(OLD), version(NEW))
    monkeypatch.setattr(google, "saved_login", lambda: None)
    assert uncanvas("sync", "CS 1", "--no-dryrun")[0] == 1 and installed() == version(NEW)
