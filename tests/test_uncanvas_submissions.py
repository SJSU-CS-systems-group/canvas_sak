"""What students hand in with uncanvas-sak. GitHub and Google are fakes, the repos are real ones in a directory"""

import pytest

pytest.importorskip("gh_class_sak")

from gh_class_sak import meta_store  # noqa: E402

from canvas_sak.uncanvas import repo  # noqa: E402
from canvas_sak.uncanvas.gradebook import ROSTER  # noqa: E402
from canvas_sak.uncanvas.sync import sync  # noqa: E402
from tests.fake_github import FakeGitHub, git  # noqa: E402
from tests.fake_course import write_files  # noqa: E402
from tests.test_uncanvas_gradebook import course, fake, run  # noqa: E402,F401, two are fixtures

HEADER = ["NAME", "STUDENTS", "REPO", "REPO_ID"]


class Records:
    """The classroom-meta repo of the org, as it is on GitHub"""

    def __init__(self, github, tmp_path):
        self.github, self.copy = github, tmp_path / "copy"
        github.create_repo({"name": "classroom-meta", "private": True}, "school")
        git(tmp_path, "clone", "-q", str(github.path("school/classroom-meta")), "copy")

    def write(self, files):
        """as gh-class-sak, or somebody by hand"""
        if git(self.copy, "ls-remote", "origin").strip():
            git(self.copy, "pull", "-q", "origin", "main")
        write_files(self.copy, files)
        git(self.copy, "add", "-A")
        git(self.copy, "-c", "user.name=p", "-c", "user.email=p@school.test", "commit", "-q", "-m", "by hand")
        git(self.copy, "push", "-q", "origin", "HEAD:main")

    def read(self, name):
        text = self.github.text("school/classroom-meta", f"course_7/{name}.tsv")
        return text and [line.split() for line in text.splitlines()]

    def commits(self):
        return len(git(self.github.path("school/classroom-meta"), "log", "--format=%H", "main").split())


@pytest.fixture
def github(tmp_path, monkeypatch, course):  # noqa: F811
    fake = FakeGitHub(tmp_path / "github")
    monkeypatch.setattr(repo, "call", fake.call)
    monkeypatch.setattr(repo, "token", lambda: "t")
    monkeypatch.setattr(meta_store, "meta_checkout_dir", lambda org: str(tmp_path / "classroom-meta" / org))
    return fake


@pytest.fixture
def records(github, tmp_path):
    records = Records(github, tmp_path)
    records.write({"course_7/classroom.ini": "[CLASSROOM]\nprefix = c7\n", "other/classroom.ini": "[CLASSROOM]\n"})
    return records


class TestSync:
    def test_no_records(self, github, course):  # noqa: F811
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 0, result.output
        assert 'gh-class-sak course init "Course 7" --org school' in result.output

    def test_course_is_not_in_the_records(self, github, course, tmp_path):  # noqa: F811
        Records(github, tmp_path).write({"other/classroom.ini": "[CLASSROOM]\n"})
        assert 'gh-class-sak course init "Course 7" --org school' in run(sync, course, "--no-dryrun").output

    def test_students(self, course, records):  # noqa: F811
        course.tab(ROSTER).cells[1, 6] = "ann-gh"
        result = run(sync, course)
        assert "would add 3 students to lab-1" in result.output and records.commits() == 1
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 0 and "gh-class-sak sync course_7 --org school --apply" in result.output, result.output
        assert "bob@school.test, cy@school.test" in result.output  # have no GitHub account
        for name in "lab-1", "midterm":
            assert records.read(name) == [HEADER, ["Ann-Ames", "Ann@school.test/ann-gh", "-", "-"],
                                          ["Bob-Bell", "bob@school.test/", "-", "-"], ["Cy-1", "cy@school.test/", "-", "-"]]
        assert records.commits() == 2
        run(sync, course, "--no-dryrun")
        assert records.commits() == 2

    def test_what_is_recorded_stays(self, course, records):  # noqa: F811
        """a student who has a repo doesn't get another one, whatever the name of the row is"""
        records.write({"course_7/Lab1.tsv": "ann-gh /ann-gh https://github.com/school/x 12\n"
                                            "bobby BOB@school.test/bob-gh https://github.com/school/y 13\n"
                                            "Cy-1 gone@school.test/ https://github.com/school/z 14\n"})
        course.tab(ROSTER).cells[1, 6] = "Ann-GH"
        run(sync, course, "--no-dryrun")
        assert records.read("lab-1") is None and records.read("Lab1") == [
            HEADER, ["ann-gh", "Ann@school.test/Ann-GH", "https://github.com/school/x", "12"],
            ["bobby", "bob@school.test/bob-gh", "https://github.com/school/y", "13"],
            ["Cy-1", "gone@school.test/", "https://github.com/school/z", "14"], ["Cy-1-2", "cy@school.test/", "-", "-"]]

    def test_teams(self, course, records):  # noqa: F811
        """they are made with gh-class-sak"""
        records.write({"course_7/lab-1.tsv": "team-1 ann@school.test/,/bob-gh - -\n"})
        course.tab(ROSTER).cells[2, 6] = "bob-gh"
        output = run(sync, course, "--no-dryrun").output
        assert records.read("lab-1") == [HEADER, ["team-1", "Ann@school.test/,bob@school.test/bob-gh", "-", "-"]]
        assert "not in a team for lab-1: cy@school.test" in output

    def test_only_what_is_handed_in(self, course, records):  # noqa: F811
        lab, midterm = course.get_assignments()
        lab.edit({"published": False})
        midterm.edit({"submission_types": ["on_paper"]})
        run(sync, course, "--no-dryrun")
        assert records.commits() == 1

    def test_another_place(self, course, records):  # noqa: F811
        course.settings["classroom"] = "school/other"
        run(sync, course, "--no-dryrun")
        assert records.github.text("school/classroom-meta", "other/lab-1.tsv") and records.read("lab-1") is None

    def test_what_somebody_is_working_on_is_not_saved(self, course, records, tmp_path):  # noqa: F811
        """gh-class-sak uses the same copy of the records"""
        run(sync, course)
        write_files(tmp_path / "classroom-meta" / "school", {"course_7/draft.tsv": "x\n"})
        run(sync, course, "--no-dryrun")
        assert records.read("lab-1") and records.read("draft") is None

    def test_broken_records(self, course, records):  # noqa: F811
        """the rest is done anyway"""
        records.write({"course_7/classroom.ini": "[CLASSROOM]\nprotection = maybe\n"})
        result = run(sync, course, "--no-dryrun")
        assert "protection must be one of" in result.output and result.exit_code == 0
