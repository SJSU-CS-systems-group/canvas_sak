"""Tests for courses on GitHub: making and finding them, and saving what a command did"""

import datetime
import json
import subprocess
import sys
from types import SimpleNamespace

import click
import pytest
import yaml

from canvas_sak import host, uncanvas_sak
from canvas_sak.uncanvas import create_course, repo
from canvas_sak.uncanvas.course import CourseError, read_yaml
from tests.fake_course import new_process, write_files
from tests.fake_github import FakeGitHub, git
from tests.local_course import LocalCourse

WORKFLOW = ".github/workflows/site.yml"
CREATE = ("create-course", "CS 1", "--org", "school", "--time-zone", "America/Los_Angeles", "--install", "canvas-sak[site]")


@pytest.fixture
def github(tmp_path, monkeypatch):
    fake = FakeGitHub(tmp_path / "github")
    monkeypatch.setattr(repo, "call", fake.call)
    monkeypatch.setattr(repo, "token", lambda: "t")
    monkeypatch.setattr(repo, "token_scopes", lambda: fake.scopes)
    monkeypatch.setattr(repo, "COURSES", str(tmp_path / "checkouts"))
    # the settings of the user must not matter. this one changes line ends
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (tmp_path / "gitconfig").write_text("[core]\n\tautocrlf = true\n")
    yield fake
    host.use_host(None)


@pytest.fixture
def uncanvas(github, monkeypatch, capsys):
    """Run uncanvas-sak as the shell does. returns (exit code, output)"""
    def uncanvas(*args):
        monkeypatch.setattr(sys, "argv", ["uncanvas-sak", *args])
        with pytest.raises(SystemExit) as e, new_process():
            uncanvas_sak.main()
        repo.release_locks()  # as when the process ends
        captured = capsys.readouterr()
        return e.value.code or 0, captured.out + captured.err
    return uncanvas


@pytest.fixture
def course(github, uncanvas):
    """Returns a function for git commands in the repo of the course on GitHub"""
    code, output = uncanvas(*CREATE, "--no-dryrun")
    assert code == 0, output
    return lambda *args: git(github.path("school/cs-1"), *args)


@pytest.fixture
def content(tmp_path):
    return write_content(tmp_path / "content", {"pages/a.md": "title: A\npublished: true\n\nhi\n"})


def write_content(directory, files):
    write_files(directory, {"modules": "", **files})
    return ("upload-course-content", "CS 1", "--all", "--source", str(directory), "--no-dryrun")


class TestCreateCourse:
    def test_dryrun(self, github, uncanvas):
        code, output = uncanvas(*CREATE)
        assert code == 0 and github.changes == 0 and not github.repos
        assert "would create" in output and "school/cs-1" in output and "public" in output

    def test_create(self, github, uncanvas):
        code, output = uncanvas(*CREATE, "--start", "2026-01-20", "--end", "2026-05-20", "--section", "A", "--section", "B",
                                "--no-dryrun")
        assert code == 0 and "https://school.github.io/cs-1" in output and "public" in output
        created = github.repos["school/cs-1"]
        assert created["private"] is True and created["topics"] == ["uncanvas-course"]
        course = read_yaml(github.text("school/cs-1"), "course.yml")
        assert course["id"] == created["id"] and course["name"] == "CS 1" and course["site"] == "https://school.github.io/cs-1/"
        assert [section["name"] for section in course["sections"]] == ["A", "B"]
        # the first and last day are included
        assert (course["start_at"], course["end_at"]) == ("2026-01-20T08:00:00Z", "2026-05-21T06:59:59Z")
        assert "canvas-sak[site]" in github.text("school/cs-1", WORKFLOW)

    @pytest.mark.parametrize("fail_at", [1, 2, 3])
    def test_run_again_after_a_failure(self, github, uncanvas, fail_at):
        github.fail_at = fail_at
        code, output = uncanvas(*CREATE, "--no-dryrun")
        assert code == 1 and "it is raining" in output
        code, output = uncanvas(*CREATE, "--no-dryrun")
        assert code == 0, output
        assert github.repos["school/cs-1"]["topics"] == ["uncanvas-course"] and github.text("school/cs-1", WORKFLOW)
        assert len(github.repos) == len(github.pages) == 1

    @pytest.mark.parametrize("fail_at", [1, 2])
    def test_run_again_after_a_failed_push(self, github, uncanvas, monkeypatch, fail_at):
        pushes = []

        def broken(directory, *args):
            if args[0] == "push":
                pushes.append(args)
                if len(pushes) == fail_at:
                    raise CourseError("the network is gone")
            return real(directory, *args)
        real = repo.git
        monkeypatch.setattr(repo, "git", broken)
        code, output = uncanvas(*CREATE, "--no-dryrun")
        assert code == 1 and "the network is gone" in output
        # what somebody does in between doesn't look like the rest of it
        posted = uncanvas("announcement", "post", "CS 1", "--subject", "In between", "--message", "b")[0] == 0
        assert posted == (fail_at == 2)  # there is no course before the first push
        code, output = uncanvas(*CREATE, "--no-dryrun")
        assert code == 0, output
        assert ("In between" in uncanvas("announcement", "list", "CS 1")[1]) == posted
        assert "site: https://school.github.io/cs-1/" in github.text("school/cs-1") and github.text("school/cs-1", WORKFLOW)

    def test_an_existing_course_is_not_changed(self, github, uncanvas, course, content):
        uncanvas(*content)
        before = course("log", "--format=%H")
        code, output = uncanvas(*CREATE, "--no-dryrun")
        assert code == 0 and course("log", "--format=%H") == before

    @pytest.mark.parametrize("dryrun", ["--dryrun", "--no-dryrun"])
    @pytest.mark.parametrize("problem, message", [
        ("free", "free plan"), ("missing", "no organization"), ("public", "is public"), ("other", "something else"),
        ("scope", "gh auth refresh -h github.com -s workflow"), ("zone", "Mars/Base is not a time zone")])
    def test_problems(self, github, uncanvas, tmp_path, problem, message, dryrun):
        args = list(CREATE)
        if problem == "free":
            github.orgs["school"] = "free"
        elif problem == "missing":
            github.orgs.clear()
        elif problem == "scope":
            github.scopes = ["repo"]
        elif problem == "zone":
            args[args.index("--time-zone") + 1] = "Mars/Base"
        else:
            github.call("POST", "/orgs/school/repos", {"name": "cs-1", "private": problem != "public"})
            if problem == "other":
                push(github, tmp_path, "school/cs-1", {"thesis.txt": "mine"})
        changes = github.changes
        code, output = uncanvas(*args, dryrun)
        assert code != 0 and message in output and github.changes == changes

    @pytest.mark.parametrize("url, install", [
        (None, "canvas-sak[site]"),
        ({"url": "https://x.test/sak", "vcs_info": {"vcs": "git", "requested_revision": "b", "commit_id": "abc"}},
         "canvas-sak[site] @ git+https://x.test/sak@abc"),
        ({"url": "file:///home/me/sak", "dir_info": {}}, None)])
    def test_what_the_workflow_installs(self, github, uncanvas, monkeypatch, url, install):
        """the version that made the course, if others can install it too"""
        monkeypatch.setattr(create_course, "distribution", lambda name: SimpleNamespace(
            read_text=lambda path: url and json.dumps(url)))
        code, output = uncanvas(*CREATE[:CREATE.index("--install")], "--no-dryrun")
        if install:
            assert code == 0 and f"PACKAGE: {json.dumps(install)}\n" in github.text("school/cs-1", WORKFLOW)
        else:
            assert code != 0 and "--install" in output and not github.repos


def somebody(github, tmp_path, name, change):
    """Somebody else changes the repo. change gets the directory"""
    other = tmp_path / f"other{github.changes}{len(github.calls)}"
    subprocess.run(["git", "clone", "-q", str(github.path(name)), str(other)], check=True, capture_output=True)
    change(other)
    git(other, "add", "-A")
    git(other, "-c", "user.name=o", "-c", "user.email=o@o.test", "commit", "-qm", "by hand")
    git(other, "push", "-q", "origin", "HEAD:main")


def push(github, tmp_path, name, files):
    somebody(github, tmp_path, name, lambda directory: write_files(directory, files))


def remove(github, tmp_path, name, path):
    somebody(github, tmp_path, name, lambda directory: (directory / path).unlink())


class TestFindCourses:
    def test_list(self, github, uncanvas, course, tmp_path):
        code, output = uncanvas("list-courses")
        assert code == 0 and "CS 1" in output

    def test_listing_does_not_download(self, github, uncanvas, course, tmp_path, monkeypatch):
        monkeypatch.setattr(repo, "COURSES", str(tmp_path / "another computer"))
        assert "CS 1" in uncanvas("list-courses")[1]
        assert not (tmp_path / "another computer").exists()

    def test_the_search_does_not_know_it_yet(self, github, uncanvas, course, content):
        github.not_indexed.add("school/cs-1")
        assert "CS 1" in uncanvas("list-courses")[1]
        assert uncanvas(*content)[0] == 0 and "hi" in github.text("school/cs-1", "pages/a.html")

    def test_a_course_that_is_gone(self, github, uncanvas, course):
        del github.repos["school/cs-1"]
        code, output = uncanvas("list-courses")
        assert code == 0 and "CS 1" not in output

    def test_only_the_ones_that_can_be_changed(self, github, uncanvas, course):
        github.permission["school/cs-1"] = "READ"
        assert "CS 1" not in uncanvas("list-courses")[1]

    def test_public_repos(self, github, uncanvas, course, content):
        """what is not published would be public with the next command, and what is there is already"""
        github.repos["school/cs-1"]["private"] = False
        before = course("log", "--format=%H")
        code, output = uncanvas(*content)
        assert code != 0 and "school/cs-1 is public" in output and course("log", "--format=%H") == before

    def test_a_broken_one_does_not_hide_the_others(self, github, uncanvas, course, tmp_path):
        other = [arg.replace("CS 1", "CS 2") for arg in CREATE]
        assert uncanvas(*other, "--no-dryrun")[0] == 0
        push(github, tmp_path, "school/cs-1", {"course.yml": "a: ["})
        code, output = uncanvas("list-courses")
        assert code == 0 and "CS 2" in output and "school/cs-1" in output and "not usable" in output

    def test_a_course_that_is_not_text(self, github, uncanvas, course, monkeypatch):
        """GitHub doesn't give the content of a file in utf-16"""
        call = github.call

        def without_text(method, path, body=None):
            answer = call(method, path, body)
            for node in answer.get("data", {}).get("search", {}).get("nodes", []) if path == "/graphql" else []:
                node["object"] = {"text": None}
            return answer
        monkeypatch.setattr(repo, "call", without_text)
        code, output = uncanvas("list-courses")
        assert code == 0 and "skipping school/cs-1" in output

    def test_finished_and_future_courses(self, github, uncanvas):
        uncanvas(*CREATE, "--start", "2020-01-20", "--end", "2020-05-20", "--no-dryrun")
        assert "CS 1" not in uncanvas("list-courses")[1]
        assert "2020-05-21" in uncanvas("list-courses", "--inactive")[1]


class TestSaving:
    def test_one_commit(self, github, uncanvas, course, content):
        before = course("log", "--format=%H").split()
        code, output = uncanvas(*content)
        assert code == 0 and "https://school.github.io/cs-1" in output
        assert course("log", "--format=%H").split()[1:] == before
        # the names of students can be in the arguments of other commands
        assert course("log", "-1", "--format=%B").strip() == "uncanvas-sak upload-course-content"
        uncanvas(*content)
        assert len(course("log", "--format=%H").split()) == len(before) + 1

    def test_dryrun(self, github, uncanvas, course, content):
        before = course("log", "--format=%H")
        code, output = uncanvas(*content[:-1])
        assert code == 0 and "would" in output and course("log", "--format=%H") == before

    def test_what_works_is_kept(self, github, uncanvas, course, tmp_path):
        args = write_content(tmp_path / "content", {"pages/a.md": "title: A\n\nhi\n", "assignments/a.md": "points: 5\n\nno title\n"})
        code, output = uncanvas(*args)
        assert code == 1 and "hi" in github.text("school/cs-1", "pages/a.html")

    def test_file_that_is_too_large(self, uncanvas, course, tmp_path, monkeypatch):
        """something that ends the command isn't the failure of one discussion, after which the others are saved"""
        monkeypatch.setattr("canvas_sak.uncanvas.course.MAX_FILE_SIZE", 10)
        before = course("log", "--format=%H")
        code, output = uncanvas(*write_content(tmp_path / "content", {
            "discussions/a.md": "title: A\n\n![](small.png) ![](large.png)\n", "discussions/b.md": "title: B\n\nx\n",
            "discussions/small.png": "x", "discussions/large.png": "x" * 11}))
        assert code == 1 and "large.png is larger than 100 MB" in output and "nothing was saved" in output, output
        assert course("log", "--format=%H") == before

    @pytest.mark.parametrize("error", [KeyboardInterrupt, click.Abort, RuntimeError, click.ClickException("stop")])
    def test_interrupted(self, github, uncanvas, course, content, monkeypatch, error):
        """half of a course is not what the user wanted"""
        from canvas_sak.uncanvas.course import Course
        before = course("log", "--format=%H")
        create = Course.create_page

        def create_page(self, page):
            create(self, page)
            raise error
        with monkeypatch.context() as patch:
            patch.setattr("canvas_sak.commands.upload_canvas_course.upload_pages", lambda c, *a, **k: c.create_page({"title": "x"}))
            patch.setattr(Course, "create_page", create_page)
            if error is RuntimeError:
                with pytest.raises(RuntimeError):
                    uncanvas(*content)
                repo.release_locks()
            else:
                code, output = uncanvas(*content)
                assert code == 1 and "nothing was saved" in output
        assert course("log", "--format=%H") == before
        # and it is not in the next one
        assert uncanvas(*content)[0] == 0
        assert github.text("school/cs-1", "pages/x.html") is None and github.text("school/cs-1", "pages/a.html")

    def test_somebody_else_at_the_same_time(self, github, uncanvas, course, content, tmp_path, monkeypatch):
        save = repo.Checkout.save

        def slow(self, *args):
            push(github, tmp_path, "school/cs-1", {"pages/b.html": "theirs"})
            return save(self, *args)
        with monkeypatch.context() as patch:
            patch.setattr(repo.Checkout, "save", slow)
            code, output = uncanvas(*content)
        assert code == 1 and "somebody else" in output and "again" in output
        assert uncanvas(*content)[0] == 0
        assert github.text("school/cs-1", "pages/b.html").endswith("\ntheirs") and github.text("school/cs-1", "pages/a.html")

    @pytest.mark.parametrize("settings", ["[core]\n\texcludesFile = {}\n", "[status]\n\tshowUntrackedFiles = no\n", None])
    def test_files_that_git_ignores(self, github, course, tmp_path, settings):
        """the user can have settings for the own repos, and the course can have a .gitignore"""
        (tmp_path / "ignore").write_text("*.zip\n")
        if settings:
            (tmp_path / "gitconfig").write_text(settings.format(tmp_path / "ignore"))
        else:
            push(github, tmp_path, "school/cs-1", {".gitignore": "*.zip\n"})
        found, = repo.find_courses()
        (tmp_path / "lab.zip").write_text("zip")
        for name in "lab.zip", "again.zip":
            assert found.upload(str(tmp_path / "lab.zip"), "", name)[0]
            assert found.checkout.save(found, "x")
            assert github.text("school/cs-1", f"files/{name}") == "zip"
        # also if nothing else is changed
        write_files(found.checkout.directory, {"files/third.zip": "third"})
        assert found.checkout.save(found, "x") and github.text("school/cs-1", "files/third.zip") == "third"

    def test_two_commands_at_the_same_time(self, github, course):
        first, = repo.find_courses()
        first.directory
        code = f"from canvas_sak.uncanvas import repo; repo.lock({first.checkout.directory!r})"
        second = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert second.returncode != 0 and "another uncanvas-sak" in second.stderr
        repo.release_locks()
        assert subprocess.run([sys.executable, "-c", code]).returncode == 0

    @pytest.mark.parametrize("body", ["a\r\nb\n\r\n", "\u2028é"])
    def test_text_stays_as_it_is(self, github, course, body, tmp_path, monkeypatch):
        found, = repo.find_courses()
        found.create_page({"title": "a", "body": body})
        found.checkout.save(found, "x")
        repo.release_locks()
        monkeypatch.setattr(repo, "COURSES", str(tmp_path / "another computer"))
        again, = repo.find_courses()
        assert again.get_page("a").body == body

    def test_links_to_other_files(self, github, uncanvas, course, tmp_path):
        """a course must not be able to change the files of the instructor"""
        outside = tmp_path / "outside.html"
        outside.write_text("---\ntitle: A\n---\nmine")
        def link(directory):
            (directory / "pages").mkdir()
            (directory / "pages" / "a.html").symlink_to(outside)
        somebody(github, tmp_path, "school/cs-1", link)
        before = github.path("school/cs-1").joinpath("refs/heads/main").read_text()
        for command in ("announcement", "post", "CS 1", "--subject", "a", "--message", "b"), ("validate-course-setup", "CS 1"):
            code, output = uncanvas(*command)
            assert code == 1 and "pages/a.html is a link" in output
        assert outside.read_text() == "---\ntitle: A\n---\nmine"
        assert github.path("school/cs-1").joinpath("refs/heads/main").read_text() == before

    def test_downloading_modules_that_somebody_changed(self, github, uncanvas, course, tmp_path):
        push(github, tmp_path, "school/cs-1", {"pages/exam-info.html": "x", "modules.yml": (
            "- name: M\n  items:\n  - {title: Info, type: Page, page_url: Exam-Info}\n  - {title: a, type: Page}\n"
            "  - {title: b, type: File}\n  - {title: c, type: File, content_id: 999}\n")})
        code, output = uncanvas("download-course-content", "CS 1", "--modules", "--target", str(tmp_path / "out"), "--no-dryrun")
        assert code == 0, output
        assert (tmp_path / "out" / "modules").read_text().splitlines()[1:] == [
            "  * Info; Page; target=exam-info"]  # upload-course-content would make new things for the others
        assert all(f"leaving out {title}: " in output for title in "abc") and "leaving out Info" not in output

    def test_copy_of_a_course(self, github, uncanvas, course, tmp_path):
        """GitHub can fork a repo, or make one from a template. it would have the id and the web site of the first"""
        before = repo.call("GET", "/repos/school/cs-1")
        github.call("POST", "/orgs/school/repos", {"name": "cs-2", "description": "", "private": True})
        push(github, tmp_path, "school/cs-2", {"course.yml": github.text("school/cs-1").replace("CS 1", "CS 2")})
        for dryrun in "--dryrun", "--no-dryrun":
            code, output = uncanvas(CREATE[0], "CS 2", *CREATE[2:], dryrun)
            assert code == 1 and "school/cs-2 is a copy of another course" in output
            assert not github.repos["school/cs-2"]["topics"]  # it is left as it is
        assert before["id"] != github.call("GET", "/repos/school/cs-2")["id"]
        github.call("PUT", "/repos/school/cs-2/topics", {"names": [repo.TOPIC]})
        code, output = uncanvas("list-courses")
        assert code == 0 and "school/cs-2 is a copy of another course" in output and "CS 2" not in output

    def test_two_commands_at_the_same_time_on_windows(self, tmp_path):
        """it has msvcrt in place of fcntl, and nobody else can change what is locked, not even by opening it to write"""
        pytest.importorskip("fcntl")  # there the test above does this
        (tmp_path / "7.lock").write_text("x")
        code = f"""if True:
            import fcntl, subprocess, sys, types  # subprocess has its own way to know what windows is
            def locking(fd, mode, count):
                assert (mode, count) == ("LK_NBLCK", 1)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sys.modules.update(msvcrt=types.SimpleNamespace(locking=locking, LK_NBLCK="LK_NBLCK"), fcntl=None)
            from canvas_sak.uncanvas import repo
            repo.lock({str(tmp_path / "7")!r})
            print("locked", flush=True)
            input()"""
        run = lambda: subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
        first = run()
        assert first.stdout.readline() == "locked\n"
        output, errors = run().communicate("\n", timeout=30)
        assert not output and "another uncanvas-sak" in errors
        first.communicate("\n", timeout=30)
        assert run().communicate("\n", timeout=30)[0] == "locked\n"
        assert (tmp_path / "7.lock").read_text() == "x"

    def test_a_broken_checkout_is_replaced(self, github, uncanvas, course, content, tmp_path):
        for checkout in (tmp_path / "checkouts").iterdir():
            if checkout.is_dir():
                (checkout / ".git" / "HEAD").write_text("garbage")
        assert uncanvas(*content)[0] == 0


class TestWorkflow:
    """the site has to be built again when something becomes visible"""
    @pytest.fixture
    def local(self, tmp_path):
        return LocalCourse(7, tmp_path / "course")

    def runs(self, course):
        """Return {(minute, hour, day, month)} of the schedule, in the time zone of the course"""
        workflow = yaml.load(repo.site_workflow(course, "main", "canvas-sak[site]"), yaml.BaseLoader)
        found = set()
        # somebody can add a date on GitHub, where nothing changes the schedule
        daily, *entries = workflow["on"]["schedule"]
        assert daily["cron"].endswith(" * * *")
        for entry in entries:
            assert entry["timezone"] == "America/Los_Angeles"
            minute, hour, days, month, weekday = entry["cron"].split()
            assert weekday == "*"
            hours = range(24) if hour == "*" else [int(hour)]
            found |= {(int(minute), h, int(day), int(month)) for day in days.split(",") for h in hours}
        return found

    def test_nothing_to_wait_for(self, local):
        local.create_assignment({"name": "Lab", "due_at": "2026-02-01T08:00:00Z"})
        assert self.runs(local) == set()

    @pytest.mark.parametrize("many", [False, True])
    def test_every_date(self, local, many):
        start = datetime.datetime(2026, 1, 20, 17, tzinfo=datetime.timezone.utc)
        dates = [start + datetime.timedelta(days=i, minutes=i * 7 if many else 0) for i in range(100 if many else 12)]
        for i, date in enumerate(dates):
            local.create_page({"title": str(i), "publish_at": date.isoformat()})
        text = repo.site_workflow(local, "main", "x")
        assert text.count("cron:") <= repo.MAX_SCHEDULES + 1
        runs = self.runs(local)
        for date in dates:
            hour_after = [(date + datetime.timedelta(minutes=m)).astimezone(local.zone) for m in range(61)]
            assert runs & {(d.minute, d.hour, d.day, d.month) for d in hour_after}, date

    def test_everything_that_appears(self, local):
        at = "2026-0{}-03T17:00:00Z".format
        local.create_page({"title": "a", "publish_at": at(3)})
        local.create_module({"name": "M", "unlock_at": at(4)})
        local.create_discussion_topic(title="N", message="", is_announcement=True, delayed_post_at=at(5))
        lab = local.create_assignment({"name": "L", "unlock_at": at(6)})
        lab.overrides.append({"id": 1, "title": "A", "unlock_at": at(7), "due_at": at(8)})
        assert {month for _, _, _, month in self.runs(local)} == {3, 4, 5, 6, 7}

    def test_it_follows_the_course(self, github, course):
        assert "9 1 3 *" not in github.text("school/cs-1", WORKFLOW)
        found, = repo.find_courses()
        found.create_module({"name": "M", "unlock_at": "2026-03-01T17:00:00Z"})
        found.checkout.save(found, "x")
        assert "9 1 3 *" in github.text("school/cs-1", WORKFLOW)

    def test_the_course_does_not_say_what_is_installed(self, github, uncanvas, course, content, tmp_path):
        """who can change the course can't always change the workflow"""
        push(github, tmp_path, "school/cs-1", {"course.yml": github.text("school/cs-1") + "install: evil\n"})
        assert uncanvas(*content)[0] == 0
        assert "evil" not in github.text("school/cs-1", WORKFLOW) and "canvas-sak[site]" in github.text("school/cs-1", WORKFLOW)

    def test_a_workflow_that_somebody_removed(self, github, uncanvas, course, content, tmp_path):
        """then there is no web site, and that stays"""
        remove(github, tmp_path, "school/cs-1", WORKFLOW)
        assert uncanvas(*content)[0] == 0 and github.text("school/cs-1", WORKFLOW) is None

    def test_what_it_runs(self, local, tmp_path):
        """without the libraries for GitHub and Google"""
        local.create_page({"title": "a", "published": True, "body": "hi"})
        workflow = yaml.load(repo.site_workflow(local, "main", "x"), yaml.BaseLoader)
        run, = [step["run"] for step in workflow["jobs"]["site"]["steps"] if "build-site" in step.get("run", "")]
        blocked = "; ".join(f"sys.modules[{name!r}] = None" for name in
                            ("gh_class_sak", "github", "git", "google", "google_auth_oauthlib"))
        code = f"import sys; {blocked}; sys.argv = {run.split()!r}; from canvas_sak.uncanvas_sak import main; main()"
        result = subprocess.run([sys.executable, "-c", code], cwd=local.directory, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert "hi" in (tmp_path / "course" / "_site" / "pages" / "a.html").read_text()


class TestProgram:
    def test_commands_that_come_later(self, github, uncanvas):
        code, output = uncanvas("grade-discussion", "CS 1")
        assert code == 2 and "can't do this yet" in output and not github.calls

    def test_help(self, uncanvas):
        code, output = uncanvas("--help")
        assert code == 0 and "Usage: uncanvas-sak" in output
        assert "create-course" in output and "build-site" in output
        listed = {line.split()[0]: line for line in output.splitlines() if line.startswith("  ") and line.strip()}
        assert "not yet" in listed["grade-discussion"] and "not yet" not in listed["list-courses"]
        assert uncanvas("--version")[1].startswith("uncanvas-sak")

    def test_canvas_sak_does_not_have_the_new_commands(self):
        from canvas_sak import core
        assert not {"create-course", "build-site"} & set(core.canvas_sak.commands)
        assert "not yet" not in str([c.get_short_help_str() for c in core.canvas_sak.commands.values()])

    def test_ready_commands_exist(self):
        from canvas_sak import core
        assert uncanvas_sak.READY <= set(core.canvas_sak.commands)

    def test_build_site_of_a_course(self, github, uncanvas, course, content, tmp_path):
        """to look at it before it is public"""
        uncanvas(*content)
        code, output = uncanvas("build-site", "CS 1", str(tmp_path / "preview"))
        assert code == 0 and "hi" in (tmp_path / "preview" / "pages" / "a.html").read_text()

    def test_validate(self, github, uncanvas, course, tmp_path):
        uncanvas(*write_content(tmp_path / "content", {"assignments/a.md": "title: Lab\npublished: true\n\nx\n"}))
        code, output = uncanvas("validate-course-setup", "CS 1")
        assert "missing due date" in output

    def test_rubric_is_replaced(self, github, uncanvas, course, tmp_path):
        definition = tmp_path / "rubric"
        for points in 10, 5:
            definition.write_text(f"R ({points} pts)\n* Works ({points} pts)\n  - Full ({points} pts)\n  - None (0 pts)\n")
            assert uncanvas("rubrics", "CS 1", "R", "--update-with", str(definition), "--no-dryrun")[0] == 0
        assert uncanvas("rubrics", "CS 1", "R")[1].endswith(definition.read_text())
        assert github.text("school/cs-1", "rubrics.yml").count("title: R") == 1

    def test_announcements(self, github, uncanvas, course, tmp_path):
        code, output = uncanvas("announcement", "post", "CS 1", "--subject", "No class", "--message", "today")
        assert code == 0 and output.count("not notified") == 1
        push(github, tmp_path, "school/cs-1", {"announcements/by hand.html": "x"})
        listed = uncanvas("announcement", "list", "CS 1")[1]
        assert "No class" in listed and "by hand" in listed
