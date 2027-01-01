"""What students hand in with uncanvas-sak. GitHub and Google are fakes, the repos are real ones in a directory"""

import datetime
import io
import zipfile
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

pytest.importorskip("gh_class_sak")

from gh_class_sak import github_api, meta_store  # noqa: E402

from canvas_sak.commands.code_similarity import code_similarity  # noqa: E402
from canvas_sak.commands.download_submissions import download_submissions  # noqa: E402
from canvas_sak.commands.grade_submission import grade_submission  # noqa: E402
from canvas_sak import uncanvas_sak  # noqa: E402
from canvas_sak.uncanvas import repo, submissions  # noqa: E402
from canvas_sak.uncanvas.course import CourseError  # noqa: E402
from canvas_sak.uncanvas.gradebook import COMMENTS, ROSTER  # noqa: E402
from canvas_sak.uncanvas.sync import sync  # noqa: E402
from tests.fake_github import FakeGitHub, git  # noqa: E402
from tests.fake_course import write_files  # noqa: E402
from tests.test_uncanvas_gradebook import command, course, fake, fill, run, scores  # noqa: E402,F401, two are fixtures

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

    def test_what_somebody_is_about_to_commit(self, course, records, tmp_path):  # noqa: F811
        run(sync, course)
        write_files(tmp_path / "classroom-meta" / "school", {"course_7/draft.tsv": "x\n"})
        git(tmp_path / "classroom-meta" / "school", "add", "course_7/draft.tsv")
        output = run(sync, course, "--no-dryrun").output
        assert records.commits() == 1 and "course_7/draft.tsv" in output

    def test_public_records(self, course, records):  # noqa: F811
        """they would show everybody who is in the course"""
        records.github.repos["school/classroom-meta"]["private"] = False
        output = run(sync, course, "--no-dryrun").output
        assert records.commits() == 1 and "classroom-meta is public" in output

    @pytest.mark.parametrize("name", ["R\u00e9sum\u00e9", "\u4f5c\u4e1a 1", "Lab #1: C++"])
    def test_names_that_a_repo_can_not_have(self, course, records, name):  # noqa: F811
        lab, midterm = course.get_assignments()
        lab.edit({"name": name})
        run(sync, course, "--no-dryrun")
        seen = submissions.Records(course)
        assert seen.open() and seen.find(lab) and seen.find(lab) != seen.find(midterm)

    def test_assignments_with_the_same_name(self, course, records):  # noqa: F811
        lab, midterm = course.get_assignments()
        midterm.edit({"name": "lab-1"})
        output = run(sync, course, "--no-dryrun").output
        assert records.commits() == 1 and "Lab 1 and lab-1" in output

    def test_broken_records(self, course, records):  # noqa: F811
        """the rest is done anyway"""
        records.write({"course_7/classroom.ini": "[CLASSROOM]\nprotection = maybe\n"})
        result = run(sync, course, "--no-dryrun")
        assert "protection must be one of" in result.output and result.exit_code == 0


def zipped(**files):
    """as GitHub does it: everything is in a directory"""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, text in files.items():
            z.writestr(f"school-repo-1234/{name}.py", text)
    return data.getvalue()


class FakeIssue:
    def __init__(self, title, body, login="prof"):
        self.title, self.body, self.user, self.comments = title, body, SimpleNamespace(login=login), []

    def create_comment(self, body, login="prof"):
        self.comments.append(SimpleNamespace(body=body, user=SimpleNamespace(login=login)))
        comment = self.comments[-1]
        comment.delete = lambda: self.comments.remove(comment)
        return comment

    def get_comments(self):
        return list(self.comments)


def fake_repo(id, name):
    issues = []

    def create_issue(title, body):
        issues.append(FakeIssue(title, body))
        return issues[-1]
    return SimpleNamespace(id=id, name=name, full_name=f"school/{name}", private=True, default_branch="main", issues=issues,
                           url=f"https://api.github.com/repos/school/{name}", get_commits=lambda until: [],
                           get_issues=lambda **kwargs: list(issues), create_issue=create_issue)


@pytest.fixture
def repos(records, monkeypatch):
    """Ann and Bob have a repo for Lab 1, and a team has one for the midterm. there is a push each day"""
    records.write({"course_7/lab-1.tsv": "ann ann@school.test/a https://github.com/school/c7-lab-1-ann 1\n"
                                         "bob bob@school.test/b https://github.com/school/c7-lab-1-bob 2\ncy cy@school.test/ - -\n",
                   "course_7/midterm.tsv": "team ann@school.test/a,bob@school.test/b https://github.com/school/c7-midterm-team 3\n"})
    repos = {id: fake_repo(id, name) for id, name in ((1, "c7-lab-1-ann"), (2, "c7-lab-1-bob"), (3, "c7-midterm-team"))}
    monkeypatch.setattr(submissions, "login", lambda: "prof")
    for r in repos.values():
        r.pushes = [SimpleNamespace(timestamp=datetime.datetime(2026, 2, day, 12, tzinfo=datetime.timezone.utc), after=f"{r.id}day{day}")
                    for day in range(9, 0, -1)]
    asked = []

    def get(url, headers, **kwargs):
        assert headers == {"Authorization": "Bearer t"}
        asked.append(url)
        return SimpleNamespace(status_code=200, content=zipped(main=url))
    monkeypatch.setattr(submissions, "find_repo", repos.get)
    monkeypatch.setattr(github_api, "branch_pushes", lambda repo, branch: repo.pushes)
    monkeypatch.setattr(submissions.requests, "get", get)
    repos["asked"] = asked
    return repos


class TestDownload:
    def download(self, course, tmp_path, monkeypatch, *args):  # noqa: F811
        """Return {student: commit}"""
        monkeypatch.chdir(tmp_path)
        result = run(download_submissions, course, *(args or ("Lab 1",)), "--no-dryrun")
        assert result.exit_code == 0, result.output
        self.output = result.output
        found = {}
        for path in tmp_path.glob("*/*/submission1.zip"):
            z = zipfile.ZipFile(path)
            found[path.parent.name] = z.read(z.namelist()[0]).decode().rpartition("/")[2]
        return found

    @pytest.mark.parametrize("dates, ann, bob", [
        ({}, "1day9", "2day9"),
        ({"due_at": "2026-02-05T08:00:00Z"}, "1day4", "2day4"),
        ({"due_at": "2026-02-05T08:00:00Z", "lock_at": "2026-02-07T12:00:00Z"}, "1day7", "2day7"),
        ({"due_at": "2026-02-05T08:00:00Z", "overrides": [{"course_section_id": "B", "due_at": "2026-02-03T08:00:00Z"}]}, "1day4", "2day2"),
        ({"due_at": "2026-02-05T08:00:00Z", "overrides": [{"course_section_id": "B", "due_at": None}]}, "1day4", "2day9")])
    def test_what_was_there_at_the_deadline(self, course, repos, tmp_path, monkeypatch, dates, ann, bob):  # noqa: F811
        b = course.get_sections()[1].id
        for override in dates.get("overrides", []):
            override["course_section_id"] = b
        course.get_assignments()[0].edit(dates)
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": ann, "Bob_Bell": bob}

    def test_teams(self, course, repos, tmp_path, monkeypatch):  # noqa: F811
        """everybody in it handed in the same. the one with more time counts"""
        course.get_assignments()[1].edit({"due_at": "2026-02-05T08:00:00Z", "overrides": [
            {"course_section_id": course.get_sections()[1].id, "due_at": "2026-02-06T08:00:00Z"}]})
        assert self.download(course, tmp_path, monkeypatch, "Midterm") == {"Ann_Ames": "3day5", "Bob_Bell": "3day5"}

    def test_nothing_before_the_deadline(self, course, repos, tmp_path, monkeypatch):  # noqa: F811
        course.get_assignments()[0].edit({"due_at": "2026-01-05T08:00:00Z"})
        assert self.download(course, tmp_path, monkeypatch) == {} and not repos["asked"]

    def test_a_repo_that_is_gone(self, course, repos, tmp_path, monkeypatch):  # noqa: F811
        del repos[1]
        assert self.download(course, tmp_path, monkeypatch) == {"Bob_Bell": "2day9"}
        assert "the repo of ann is gone" in self.output

    def test_no_times_of_pushes(self, course, repos, tmp_path, monkeypatch):  # noqa: F811
        """then the dates of the commits are all there is"""
        repos[1].pushes = []
        repos[1].get_commits = lambda until: [SimpleNamespace(sha="1commit"), SimpleNamespace(sha="older")]
        assert self.download(course, tmp_path, monkeypatch)["Ann_Ames"] == "1commit"
        assert "c7-lab-1-ann" in self.output and "students can change" in self.output

    def test_students_with_the_same_name(self, course, repos, tmp_path, monkeypatch):  # noqa: F811
        course.tab(ROSTER).cells[2, 0] = "Ann Ames"
        assert sorted(self.download(course, tmp_path, monkeypatch).values()) == ["1day9", "2day9"]

    def test_no_records(self, course, github, tmp_path, monkeypatch):  # noqa: F811
        monkeypatch.chdir(tmp_path)
        result = run(download_submissions, course, "Lab 1", "--no-dryrun")
        assert result.exit_code == 1 and "gh-class-sak course init" in result.output

    def test_code_similarity(self, course, repos, tmp_path, monkeypatch):  # noqa: F811
        (tmp_path / "config.ini").write_text("[MOSS]\nuserid = 1\n")
        monkeypatch.setitem(code_similarity.callback.__globals__, "config_ini", str(tmp_path / "config.ini"))
        result = run(code_similarity, course, "Lab 1", "py")
        assert result.exit_code == 0, result.output
        assert "Ann_Ames/school-repo-1234/main.py" in result.output and "would upload 2 files to MOSS" in result.output


class TestGrade:
    ANN = "--sisid", "012345678"

    @pytest.fixture(autouse=True)
    def user(self, fake, course):  # noqa: F811
        fake.email = "Prof@school.edu"
        course.user_id = repo.Client().user_id

    def comments(self, course):  # noqa: F811
        """Return [(student, comment)]"""
        return [(row[0], row[5]) for row in course.tab(COMMENTS).table()[1:] if row[0]]

    def test_grade_and_comment(self, course):  # noqa: F811
        args = grade_submission, "Lab 1", *self.ANN, "--grade", "8", "--message", "=nice"
        assert run(*args[:1], course, *args[1:]).exit_code == 0 and self.comments(course) == []
        result = command(course, *args, "--no-dryrun")
        assert result.exit_code == 0, result.output
        assert scores(course)["Ann Ames"]["Lab 1"] == 8 and self.comments(course) == [("ann@school.test", "=nice")]
        assert "current grade: 8 (+1)" in run(grade_submission, course, "Lab 1", *self.ANN, "--grade", "9", "--message", "m").output
        command(course, grade_submission, "Lab 1", *self.ANN, "--grade", "-1", "--message", "again", "--no-dryrun")
        assert scores(course)["Ann Ames"]["Lab 1"] in (None, "")

    def test_somebody_who_is_not_a_student(self, course):  # noqa: F811
        result = run(grade_submission, course, "Lab 1", "--sisid", "999", "--grade", "8", "--message", "m")
        assert result.exit_code == 2 and "no student found" in result.output

    def test_delete_previous(self, course):  # noqa: F811
        """only the ones of the user, for this student and assignment"""
        lab, midterm = course.get_assignments()
        me, before = "Prof@school.edu", "2026-02-01T08:00:00Z"
        fill(course, COMMENTS, [["ann@school.test", lab.id, "", me, before, "old"], ["ann@school.test", lab.id, "", "ta@school.test", before, "of the ta"],
                                ["ann@school.test", midterm.id, "", me, before, "midterm"], ["bob@school.test", lab.id, "", me, before, "bob"],
                                ["Ann@school.test", lab.id, "", me.upper(), before, "older"]])
        args = "Lab 1", *self.ANN, "--grade", "8", "--message", "new", "--delete-previous"
        output = run(grade_submission, course, *args).output
        assert output.count("would delete comment") == 2 and ": old" in output and len(self.comments(course)) == 5
        result = command(course, grade_submission, *args, "--no-dryrun")
        assert result.exit_code == 0, result.output
        assert sorted(self.comments(course)) == [("ann@school.test", "midterm"), ("ann@school.test", "new"), ("ann@school.test", "of the ta"),
                                                 ("bob@school.test", "bob")]

    def grade(self, course, assignment, message, *args):  # noqa: F811
        """as the program does it. returns the output of both parts"""
        course.checkout.is_changed = lambda: False
        result = run(grade_submission, course, assignment, *self.ANN, "--grade", "8", "--message", message, "--no-dryrun", *args)
        assert result.exit_code == 0, result.output
        client = repo.Client()
        client._courses = [course]
        client.save("uncanvas-sak grade-submission")

    def test_feedback_in_the_repo(self, course, repos):  # noqa: F811
        self.grade(course, "Lab 1", "first")
        self.grade(course, "Lab 1", "second")
        issue, = repos[1].issues
        assert issue.title == "Feedback for Lab 1" and [c.body for c in issue.comments] == ["first", "second"]
        assert "8" not in issue.title + issue.body and not repos[2].issues
        somebody = issue.create_comment("first", login="student")
        self.grade(course, "Lab 1", "third", "--delete-previous")
        assert [c.body for c in issue.comments] == ["first", "third"] and issue.comments[0] is somebody

    @pytest.mark.parametrize("problem", ["team", "public", "gone"])
    def test_no_feedback_where_others_see_it(self, course, repos, problem):  # noqa: F811
        """it is in the gradebook anyway"""
        ann = repos[1]
        if problem == "public":
            ann.private = False
        elif problem == "gone":
            del repos[1]
        self.grade(course, "Midterm" if problem == "team" else "Lab 1", "hi")
        assert self.comments(course) == [("ann@school.test", "hi")] and not ann.issues and not repos[3].issues

    def test_feedback_for_somebody_who_just_left(self, course, repos):  # noqa: F811
        lab = course.get_assignments()[0]
        submissions.post_feedback(course, [(("gone@school.test", lab.id), "hi"), (("bob@school.test", lab.id), "hi")], [])
        assert repos[2].issues[0].comments[0].body == "hi"

    def test_attachment(self, course, tmp_path, monkeypatch):  # noqa: F811
        """nothing is done without it, and the old comments stay"""
        (tmp_path / "a.pdf").write_text("x")
        fill(course, COMMENTS, [["ann@school.test", course.get_assignments()[0].id, "", "prof@school.edu", "2026-02-01T08:00:00Z", "old"]])
        course.checkout.is_changed = lambda: False
        course.__dict__.pop("_gradebook", None)
        host = uncanvas_sak.Uncanvas()
        host.client = repo.Client()
        host.client._courses = [course]
        monkeypatch.setitem(grade_submission.callback.__globals__, "get_canvas_object", lambda: host.client)
        monkeypatch.setitem(grade_submission.callback.__globals__, "get_course", lambda *args: course)
        result = CliRunner().invoke(uncanvas_sak.make_program(host), [
            "grade-submission", "C", "Lab 1", *self.ANN, "--grade", "8", "--message", "m", "--delete-previous",
            "--attachment", str(tmp_path / "a.pdf"), "--no-dryrun"])
        assert self.comments(course) == [("ann@school.test", "old")]
        assert result.exit_code == 1 and "link" in result.output and "nothing was saved" in result.output

    @pytest.mark.parametrize("status", [404, 500])
    def test_a_repo_that_github_does_not_give(self, monkeypatch, status):
        """gh-class-sak ends the program, but then the sheets of the students would not be updated"""
        def get_repo(id):
            raise submissions.GithubException(status, {"message": "it is raining"}, {})
        monkeypatch.setattr("gh_class_sak.core.get_github", lambda: SimpleNamespace(get_repo=get_repo))
        if status == 404:
            assert submissions.find_repo(1) is None
        else:
            with pytest.raises(CourseError, match="raining"):
                submissions.find_repo(1)

    def test_feedback_when_github_is_down(self, course, repos, capsys):  # noqa: F811
        def fail(**kwargs):
            raise submissions.GithubException(500, {"message": "it is raining"}, {})
        repos[1].get_issues = fail
        self.grade(course, "Lab 1", "hi")
        assert self.comments(course) == [("ann@school.test", "hi")]
        captured = capsys.readouterr()
        assert "raining" in captured.out + captured.err and "in the gradebook" in captured.out + captured.err

    def test_delete_while_somebody_sorts_the_comments(self, course):  # noqa: F811
        lab = course.get_assignments()[0]
        me = "prof@school.edu"
        rows = [["ann@school.test", lab.id, "", me, "2026-02-01T08:00:00Z", "old"], ["bob@school.test", lab.id, "", me, "2026-02-01T08:00:00Z", "bob"]]
        fill(course, COMMENTS, rows)
        result = run(grade_submission, course, "Lab 1", *self.ANN, "--grade", "8", "--message", "new", "--delete-previous", "--no-dryrun")
        assert result.exit_code == 0, result.output
        fill(course, COMMENTS, rows[::-1])
        course.gradebook.save()
        assert sorted(self.comments(course)) == [("ann@school.test", "new"), ("bob@school.test", "bob")]
