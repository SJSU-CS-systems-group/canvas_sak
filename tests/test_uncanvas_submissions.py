"""What students hand in with uncanvas-sak, with forms of the fake Google"""
# ruff: noqa: F811, the fixtures have the names of the parameters

import re

import pytest
from click.testing import CliRunner

from canvas_sak import uncanvas_sak
from canvas_sak.commands.code_similarity import code_similarity
from canvas_sak.commands.download_submissions import download_submissions
from canvas_sak.commands.grade_submission import grade_submission
from canvas_sak.uncanvas import google, repo
from canvas_sak.uncanvas.course import CourseError, now
from canvas_sak.uncanvas.gradebook import COMMENTS, ROSTER
from canvas_sak.uncanvas.site import build_site
from canvas_sak.uncanvas.sync import sync
from tests.test_uncanvas_gradebook import command, course, fake, fill, run, scores  # noqa: F401, two are fixtures


@pytest.fixture
def moss(tmp_path, monkeypatch):
    (tmp_path / "config.ini").write_text("[MOSS]\nuserid = 1\n")
    monkeypatch.setitem(code_similarity.callback.__globals__, "config_ini", str(tmp_path / "config.ini"))


class TestSync:
    def test_forms(self, fake, course):
        """the course fixture has run sync"""
        lab, midterm = course.get_assignments()
        forms = course.settings["forms"]
        assert set(forms) == {lab.id, midterm.id} and forms[lab.id]["url"].startswith("https://docs.google.com/forms/")
        form = fake.files[forms[lab.id]["id"]]
        assert form["title"] == form["name"] == "Course 7: Lab 1" and form["published"] and form["settings"] == {"emailCollectionType": "VERIFIED"}
        assert "email" in form["description"] and [item["title"] for item in form["items"]] == ["Link to your work"]
        # everybody can answer, but only the user can see the answers
        assert [(p["type"], p["role"], p.get("view")) for p in form["permissions"]] == [
            ("user", "owner", None), ("anyone", "reader", "published")]
        count = len(fake.files)
        assert run(sync, course, "--no-dryrun").exit_code == 0 and len(fake.files) == count

    @pytest.mark.parametrize("types, questions", [
        (["online_text_entry"], ["Your answer"]), (["online_url", "online_text_entry"], ["Link to your work", "Your answer"]),
        (["on_paper"], None), (["online_quiz"], None), (["none"], None)])
    def test_what_it_asks(self, fake, course, types, questions):
        essay = course.create_assignment({"name": "Essay", "submission_types": types, "published": True})
        output = run(sync, course).output
        assert ("would make a form to hand in Essay" in output) == bool(questions) and essay.id not in course.settings["forms"]
        run(sync, course, "--no-dryrun")
        form = course.settings["forms"].get(essay.id)
        assert (form and [item["title"] for item in fake.files[form["id"]]["items"]]) == questions

    def test_not_published(self, fake, course):
        secret = course.create_assignment({"name": "Secret", "submission_types": ["online_url"]})
        run(sync, course, "--no-dryrun")
        assert secret.id not in course.settings["forms"]

    @pytest.mark.parametrize("lost", ["POST .*:batchUpdate", "POST .*:setPublishSettings"])
    def test_interrupted(self, fake, course, lost):
        """no form is left that nobody knows about"""
        for name in "Essay 1", "Essay 2":
            course.create_assignment({"name": name, "submission_types": ["online_url"], "published": True})
        before = set(fake.files)
        fake.lost = [lost.replace("POST ", "POST https://forms")]
        assert run(sync, course, "--no-dryrun").exit_code == 1 and set(fake.files) == before
        fake.lost = []
        assert run(sync, course, "--no-dryrun").exit_code == 0 and len(course.settings["forms"]) == 4

    def test_interrupted_twice(self, fake, course, monkeypatch):
        """the repo can't be changed, and then Google doesn't delete the first one"""
        for name in "Essay 1", "Essay 2":
            course.create_assignment({"name": name, "submission_types": ["online_url"], "published": True})
        before, made = set(fake.files), []

        def save(course, message):
            made.extend(list(course.settings["forms"].values())[2:])
            fake.denied = {f"DELETE .*/{made[0]['id']}$": (403, "not now")}
            raise CourseError("no network")
        monkeypatch.setattr(course.checkout, "save", save)
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "no network" in result.output and set(fake.files) - before == {made[0]["id"]}
        assert f"https://docs.google.com/forms/d/{made[0]['id']}/edit" in result.output and made[1]["id"] not in result.output

    def test_school_that_allows_only_its_own_accounts(self, fake, course):
        for name in "Essay 1", "Essay 2":
            course.create_assignment({"name": name, "submission_types": ["online_url"], "published": True})
        fake.is_closed = True
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 0 and result.output.count("only accounts of school.edu can answer") == 1
        for form in list(course.settings["forms"].values())[2:]:
            assert [(p["type"], p.get("domain"), p.get("view")) for p in fake.files[form["id"]]["permissions"][1:]] == [
                ("domain", "school.edu", "published")]

    def test_form_that_is_left(self, fake, course):
        """Google doesn't let the form be finished, or deleted"""
        course.create_assignment({"name": "Essay", "submission_types": ["online_url"], "published": True})
        before, fake.denied = set(fake.files), {"POST .*forms.*:batchUpdate": (500, "the first problem"), "DELETE": (500, "the second one")}
        result = run(sync, course, "--no-dryrun")
        form, = set(fake.files) - before
        assert result.exit_code == 1 and "the first problem" in result.output
        assert f"https://docs.google.com/forms/d/{form}/edit" in result.output

    def test_another_submission_type(self, fake, course):
        lab = course.get_assignments()[0]
        form = course.settings["forms"][lab.id]["id"]
        lab.edit({"submission_types": ["online_text_entry"]})
        for args in [], ["--no-dryrun"]:
            output = run(sync, course, *args).output
            assert "Lab 1 needs a question with the title Your answer" in output and f"https://docs.google.com/forms/d/{form}/edit" in output
        fake.files[form]["items"].append({"title": "Your answer", "questionItem": {"question": {"questionId": "q"}}})  # by hand
        assert "needs a question" not in run(sync, course).output
        lab.edit({"submission_types": ["on_paper"]})
        assert "needs a question" not in run(sync, course).output


def test_link_on_the_site(course, tmp_path):
    """from when it is available"""
    lab, midterm = course.get_assignments()
    midterm.edit({"unlock_at": "2126-01-01T08:00:00Z"})
    quiz = course.create_assignment({"name": "Quiz", "submission_types": ["online_url"], "published": True})
    run(sync, course, "--no-dryrun")
    quiz.edit({"submission_types": ["on_paper"]})  # it still has the form
    build_site(course, tmp_path / "site", now())
    for assignment in lab, midterm, quiz:
        page = (tmp_path / "site" / assignment.path).read_text()
        assert (f'href="{course.settings["forms"][assignment.id]["url"]}"' in page) == (assignment is lab)


class TestDownload:
    def answer(self, fake, course, name, *args, assignment=0):
        form = course.settings["forms"][course.get_assignments()[assignment].id]["id"]
        fake.answer(form, name if "@" in name else f"{name}@school.test", *args)

    def download(self, course, tmp_path, monkeypatch, *args):
        """Return {student: text}"""
        monkeypatch.chdir(tmp_path)
        result = run(download_submissions, course, *(args or ("Lab 1",)), "--no-dryrun")
        assert result.exit_code == 0, result.output
        self.output = result.output
        return {path.parent.name: path.read_text() for path in tmp_path.glob("*/*/submission1.txt")}

    DAYS = [(f"2026-02-0{day}T12:00:00.123456789Z", f"day{day}") for day in (3, 9, 4, 7, 1, 2, 5, 6, 8)]

    @pytest.mark.parametrize("dates, ann, bob", [
        ({}, 9, 9),
        ({"due_at": "2026-02-05T08:00:00Z"}, 4, 4),
        ({"due_at": "2026-02-05T08:00:00Z", "lock_at": "2026-02-07T13:00:00Z"}, 7, 7),
        ({"due_at": "2026-02-05T08:00:00Z", "overrides": [{"due_at": "2026-02-03T08:00:00Z"}]}, 4, 2),
        ({"due_at": "2026-02-05T08:00:00Z", "overrides": [{"due_at": None}]}, 4, 9),
        ({"due_at": "2026-02-05T08:00:00Z", "lock_at": "2026-02-03T13:00:00Z"}, 3, 3),
        ({"due_at": "2026-02-03T08:00:00Z", "lock_at": "2026-02-04T08:00:00Z", "overrides": [{"due_at": None}]}, 3, 9),
        # the section has more time, but nobody gave it another until
        ({"due_at": "2026-02-03T08:00:00Z", "lock_at": "2026-02-04T08:00:00Z", "overrides": [{"due_at": "2026-02-06T13:00:00Z"}]}, 3, 6)])
    def test_the_last_one_before_the_deadline(self, fake, course, tmp_path, monkeypatch, dates, ann, bob):
        overrides = [{**override, "course_section_id": course.get_sections()[1].id} for override in dates.get("overrides", [])]
        course.get_assignments()[0].edit({**dates, "overrides": overrides})
        for name in "Ann", "bob":
            for time, text in self.DAYS:
                self.answer(fake, course, name, time, text)
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": f"day{ann}", "Bob_Bell": f"day{bob}"}

    def test_in_two_sections(self, fake, course, tmp_path, monkeypatch):
        """the one with more time counts. without an until that is the due date"""
        fill(course, ROSTER, [["Ann Ames", "ann@school.test", None, None, "Section B"]], 5)
        a, b = course.get_sections()[:2]
        due = "2026-02-05T08:00:00Z"
        course.get_assignments()[0].edit({"due_at": due, "overrides": [
            {"course_section_id": a.id, "due_at": due, "lock_at": None},
            {"course_section_id": b.id, "due_at": due, "lock_at": "2026-02-07T13:00:00Z"}]})
        for time, text in self.DAYS:
            self.answer(fake, course, "ann", time, text)
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": "day7"}

    def test_empty(self, fake, course, tmp_path, monkeypatch):
        """it must not replace the one before"""
        self.answer(fake, course, "ann", "2026-02-01T08:00:00Z", "the work")
        self.answer(fake, course, "ann", "2026-02-02T08:00:00Z", None)
        self.answer(fake, course, "ann", "2026-02-03T08:00:00Z", " ")
        form = fake.files[course.settings["forms"][course.get_assignments()[0].id]["id"]]
        form["responses"][-1]["answers"]["other"] = {"textAnswers": {"answers": [{}]}}  # Google leaves out the value if it is empty
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": "the work"}

    def test_question_that_was_deleted(self, fake, course, tmp_path, monkeypatch):
        """the answers to it are still there"""
        self.answer(fake, course, "ann", "2026-02-01T08:00:00Z", "the work")
        del fake.files[course.settings["forms"][course.get_assignments()[0].id]["id"]]["items"][0]
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": "the work"}

    def test_several_answers_to_a_question(self, fake, course, tmp_path, monkeypatch):
        """somebody can add a question like that by hand"""
        self.answer(fake, course, "ann", "2026-02-01T08:00:00Z", ["first", "second"])
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": "first"}
        assert [path.read_text() for path in tmp_path.glob("*/*/submission2.txt")] == ["second"]

    def test_grid(self, fake, course, tmp_path, monkeypatch):
        """somebody can add one by hand. each row is a question"""
        form = course.settings["forms"][course.get_assignments()[0].id]["id"]
        fake.files[form]["items"] += [{"title": "a picture", "imageItem": {}}, {"title": "How sure are you?", "questionGroupItem": {
            "questions": [{"questionId": "r1", "rowQuestion": {"title": "part 1"}}, {"questionId": "r2", "rowQuestion": {"title": "part 2"}}],
            "grid": {}}}]
        self.answer(fake, course, "ann", "2026-02-01T08:00:00Z", "the work", "very", "not at all")
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": "the work"}
        assert [path.read_text() for n in (2, 3) for path in tmp_path.glob(f"*/*/submission{n}.txt")] == ["very", "not at all"]

    def test_parts_of_a_second(self, fake, course, tmp_path, monkeypatch):
        course.get_assignments()[0].edit({"due_at": "2026-02-05T08:00:00Z"})
        for time in ".900Z", ".95Z", ".949999999Z", "Z", ".1Z":
            self.answer(fake, course, "ann", f"2026-02-05T07:59:59{time}", time)
        self.answer(fake, course, "ann", "2026-02-05T08:00:00.000000001Z", "late")
        self.answer(fake, course, "bob", "2026-02-05T08:00:00Z", "on time")
        assert self.download(course, tmp_path, monkeypatch) == {"Ann_Ames": ".95Z", "Bob_Bell": "on time"}
        assert "doesn't count: ann@school.test" in self.output

    def test_what_does_not_count(self, fake, course, tmp_path, monkeypatch):
        """somebody has to know about it"""
        course.get_assignments()[0].edit({"due_at": "2026-02-05T08:00:00Z"})
        self.answer(fake, course, "ann", "2026-02-06T08:00:00Z", "late")
        self.answer(fake, course, "ann.private@gmail.test", "2026-02-01T08:00:00Z", "wrong account")
        self.answer(fake, course, "tess", "2026-02-01T08:00:00Z", "a ta who tries it")
        assert self.download(course, tmp_path, monkeypatch) == {}
        assert "after the deadline, which doesn't count: ann@school.test" in self.output
        assert "not in the Roster as students: ann.private@gmail.test, tess@school.test" in self.output

    def test_more_than_one_question(self, fake, course, tmp_path, monkeypatch):
        essay = course.create_assignment({"name": "Essay", "submission_types": ["online_url", "online_text_entry"], "published": True})
        run(sync, course, "--no-dryrun")
        fake.answer(course.settings["forms"][essay.id]["id"], "ann@school.test", "2026-02-01T08:00:00Z", None, "two\nlines \u00e9")
        assert self.download(course, tmp_path, monkeypatch, "Essay") == {"Ann_Ames": "two\nlines \u00e9"}

    @pytest.mark.parametrize("name", ["Ann Ames", "Ann_Ames", "ann ames"])  # these would use the same directory
    def test_students_with_the_same_name(self, fake, course, tmp_path, monkeypatch, name):
        course.tab(ROSTER).cells[2, 0] = name
        for name in "ann", "bob":
            self.answer(fake, course, name, "2026-02-01T08:00:00Z", name)
        found = self.download(course, tmp_path, monkeypatch)
        assert sorted(found.values()) == ["ann", "bob"] and len({name.lower() for name in found}) == 2  # as some filesystems do

    @pytest.mark.parametrize("problem, message", [("none", "uncanvas-sak sync"), ("deleted", "trash")])
    def test_no_form(self, fake, course, tmp_path, monkeypatch, problem, message):
        monkeypatch.chdir(tmp_path)
        form = course.settings["forms"][course.get_assignments()[0].id]
        if problem == "none":
            course.settings["forms"] = {}
        else:
            del fake.files[form["id"]]
        result = run(download_submissions, course, "Lab 1", "--no-dryrun")
        assert result.exit_code == 1 and message in result.output

    def test_code_similarity_keeps_all(self, fake, course, moss):
        """also those of students with the same name, and of each question"""
        essay = course.create_assignment({"name": "Essay", "submission_types": ["online_text_entry"], "published": True})
        run(sync, course, "--no-dryrun")
        form = course.settings["forms"][essay.id]["id"]
        fake.files[form]["items"].append({"title": "Part 2", "questionItem": {"question": {"questionId": "part2"}}})  # by hand
        course.tab(ROSTER).cells[2, 0] = "Ann Ames"
        for name in "ann", "bob":
            fake.answer(form, f"{name}@school.test", "2026-02-01T08:00:00Z", "int a;", "int b;")
        result = run(code_similarity, course, "Essay", "c")
        assert "would upload 4 files to MOSS" in result.output and "school.test" not in result.output, result.output

    def test_code_similarity(self, fake, course, moss):
        essay = course.create_assignment({"name": "Essay", "submission_types": ["online_url", "online_text_entry"], "published": True})
        run(sync, course, "--no-dryrun")
        for name in "ann", "bob":
            fake.answer(course.settings["forms"][essay.id]["id"], f"{name}@school.test", "2026-02-01T08:00:00Z", "https://a.test", "int main() {}")
        result = run(code_similarity, course, "Essay", "c")  # a language that MOSS knows
        assert result.exit_code == 0 and "would upload 2 files to MOSS" in result.output, result.output
        assert "Ann_Ames/answer.c" in result.output and "link" not in result.output


class TestFiles:
    """with a login that can read what the students upload. that is optional"""

    @pytest.fixture(autouse=True)
    def login(self, fake, course):
        fake.credentials.scopes += google.SCOPES["uploads"]

    @pytest.fixture
    def essay(self, fake, course):
        """has a form that takes files"""
        essay = course.create_assignment({"name": "Essay", "submission_types": ["online_upload"], "published": True})
        run(sync, course, "--no-dryrun")
        template, = self.templates(fake)
        fake.add_file_question(template)
        assert run(sync, course, "--no-dryrun").exit_code == 0
        return essay

    @staticmethod
    def templates(fake):
        return [id for id, file in fake.files.items() if "template" in file["name"]]

    def test_template(self, fake, course):
        """somebody has to add the question for files by hand, but only once"""
        essay, lab, url = (course.create_assignment({"name": name, "submission_types": types, "published": True}) for name, types in (
            ("Essay", ["online_upload"]), ("Lab 2", ["online_upload", "online_text_entry"]), ("Repo", ["online_url"])))
        before = set(fake.files)
        assert "would make a template" in run(sync, course).output and set(fake.files) == before
        for _ in range(2):
            result = run(sync, course, "--no-dryrun")
            template, = self.templates(fake)
            assert result.exit_code == 0 and f"https://docs.google.com/forms/d/{template}/edit" in result.output
            forms = course.settings["forms"]
            assert essay.id not in forms and lab.id not in forms and url.id in forms  # the others don't wait for it
        fake.add_file_question(template)
        fake.files[template]["parents"] = ["shared"]  # somebody moved it. who sees that folder must not see the answers
        assert "would make a form to hand in Essay" in run(sync, course).output and essay.id not in course.settings["forms"]
        run(sync, course, "--no-dryrun")
        form, other = (fake.files[course.settings["forms"][a.id]["id"]] for a in (essay, lab))
        assert form["title"] == form["name"] == "Course 7: Essay" and form["published"] and "email" in form["description"]
        assert form["parents"] == ["root"]
        assert form["settings"] == {"emailCollectionType": "VERIFIED"}
        assert ("anyone", "published") in [(p["type"], p.get("view")) for p in form["permissions"]]
        assert [item["title"] for item in form["items"]] == ["Your files"]
        assert [item["title"] for item in other["items"]] == ["Your files", "Your answer"]
        assert not fake.files[template]["published"] and len(fake.files[template]["items"]) == 1
        assert [p["role"] for p in fake.files[template]["permissions"]] == ["owner"]  # somebody else could add questions
        count = len(fake.files)
        result = run(sync, course, "--no-dryrun")
        assert len(fake.files) == count and "form" not in result.output

    def test_interrupted_while_making_the_template(self, fake, course):
        course.create_assignment({"name": "Essay", "submission_types": ["online_upload"], "published": True})
        before, fake.denied = set(fake.files), {"PATCH": (500, "not now")}
        assert run(sync, course, "--no-dryrun").exit_code == 1 and set(fake.files) == before

    def test_files(self, fake, course, essay, tmp_path, monkeypatch):
        form = course.settings["forms"][essay.id]["id"]
        files = [fake.upload("main - Ann Ames.c", b"\xffint a;"), fake.upload("main - part 2 - Ann Ames.c", b"int b;"),
                 fake.upload("Essay v1.2 - Ann Ames", b"%PDF", "application/vnd.google-apps.document")]
        fake.answer(form, "ann@school.test", "2026-02-01T08:00:00Z", files)
        fake.answer(form, "bob@school.test", "2026-02-01T08:00:00Z", [
            fake.upload("virus - Bob Bell.exe", None), fake.upload("ok - Bob Bell.txt", b"ok"),
            fake.upload("script - Bob Bell", None, "application/vnd.google-apps.script")])
        monkeypatch.chdir(tmp_path)
        result = run(download_submissions, course, "Essay", "--no-dryrun")
        assert result.exit_code == 0 and "could not download virus.exe: This file has been identified as malware" in result.output
        assert "could not download script.pdf: Export only supports Docs Editors files" in result.output
        assert {str(path.relative_to(tmp_path / "Essay")): path.read_bytes() for path in (tmp_path / "Essay").rglob("*.*")} == {
            "Ann_Ames/submission1.c": b"\xffint a;", "Ann_Ames/submission2.c": b"int b;", "Ann_Ames/submission3.pdf": b"%PDF",
            "Bob_Bell/submission2.txt": b"ok"}

    def test_similarity_of_files(self, fake, course, essay, moss):
        files = [fake.upload(f"{name} - Ann Ames.c", b"int a;") for name in ("main", "main", "../../util", "a b")]
        fake.answer(course.settings["forms"][essay.id]["id"], "ann@school.test", "2026-02-01T08:00:00Z", files)
        result = run(code_similarity, course, "Essay", "c")
        assert "would upload 4 files to MOSS" in result.output, result.output
        assert {name for name in re.findall(r"/Ann_Ames/([^']*)'", result.output)} == {"main.c", "main-2.c", "util.c", "a_b.c"}

    def test_similarity_of_a_file_named_like_an_answer(self, fake, course, essay, moss):
        both = course.create_assignment({"name": "Both", "submission_types": ["online_upload", "online_text_entry"], "published": True})
        run(sync, course, "--no-dryrun")
        fake.answer(course.settings["forms"][both.id]["id"], "ann@school.test", "2026-02-01T08:00:00Z",
                    [fake.upload("answer - Ann Ames.c", b"int a;")], "int b;")
        result = run(code_similarity, course, "Both", "c")
        assert "would upload 2 files to MOSS" in result.output, result.output

    @pytest.mark.parametrize("is_deleted", [False, True])
    def test_login_without_it(self, fake, course, essay, tmp_path, monkeypatch, is_deleted):
        form = course.settings["forms"][essay.id]["id"]
        fake.answer(form, "ann@school.test", "2026-02-01T08:00:00Z", [fake.upload("main - Ann Ames.c", b"int a;")])
        if is_deleted:  # the answers to the question are still there
            fake.files[form]["items"].clear()
        fake.credentials.scopes = fake.credentials.scopes[:-1]
        monkeypatch.chdir(tmp_path)
        result = run(download_submissions, course, "Essay")
        assert result.exit_code == 1 and "not for uploads" in result.output and "help-me-setup" in result.output

    def test_type_that_was_added(self, fake, course, essay):
        essay.edit({"submission_types": ["online_upload", "online_url"]})
        assert "Essay needs a question with the title Link to your work." in run(sync, course).output

    def test_files_for_a_form_without_them(self, fake, course):
        repo = course.create_assignment({"name": "Repo", "submission_types": ["online_url"], "published": True})
        run(sync, course, "--no-dryrun")
        assert "needs a question" not in run(sync, course).output
        repo.edit({"submission_types": ["online_url", "online_upload"]})
        assert "Repo needs a question with the type File upload." in run(sync, course).output
        fake.add_file_question(course.settings["forms"][repo.id]["id"])
        assert "needs a question" not in run(sync, course).output


class TestGrade:
    ANN = "--sisid", "012345678"

    def test_two_students_with_the_same_number(self, course):
        """the grade would go to the wrong one"""
        course.tab(ROSTER).cells[2, 3] = self.ANN[1]
        result = run(grade_submission, course, "Lab 1", *self.ANN, "--grade", "9", "--message", "good", "--no-dryrun")
        assert result.exit_code == 1 and "rows 2 and 3 of the Roster" in result.output

    def test_student_with_two_numbers(self, course):
        """somebody copied a row, and didn't change the email"""
        fill(course, ROSTER, [["Di Dell", "ann@school.test", None, "012345677", "Section B"]], 5)
        result = run(grade_submission, course, "Lab 1", "--sisid", "012345677", "--grade", "9", "--message", "good")
        assert result.exit_code == 1 and "ann@school.test is in the Roster" in result.output and "Student ID" in result.output

    def test_number_in_the_second_section(self, course):
        course.tab(ROSTER).cells[1, 3] = None
        fill(course, ROSTER, [["Ann Ames", "ann@school.test", None, self.ANN[1], "Section B"]], 5)
        result = run(grade_submission, course, "Lab 1", *self.ANN, "--grade", "9", "--message", "good")
        assert result.exit_code == 0 and "would grade Lab 1 for student ann@school.test" in result.output, result.output

    @pytest.fixture(autouse=True)
    def user(self, fake, course):
        fake.email = "Prof@school.edu"
        course.user_id = repo.Client().user_id

    def comments(self, course):
        """Return [(student, comment)]"""
        return [(row[0], row[5]) for row in course.tab(COMMENTS).table()[1:] if row[0]]

    def test_grade_and_comment(self, course):
        args = grade_submission, "Lab 1", *self.ANN, "--grade", "8", "--message", "=nice"
        assert run(*args[:1], course, *args[1:]).exit_code == 0 and self.comments(course) == []
        result = command(course, *args, "--no-dryrun")
        assert result.exit_code == 0, result.output
        assert scores(course)["Ann Ames"]["Lab 1"] == 8 and self.comments(course) == [("ann@school.test", "=nice")]
        assert "current grade: 8 (+1)" in run(grade_submission, course, "Lab 1", *self.ANN, "--grade", "9", "--message", "m").output
        command(course, grade_submission, "Lab 1", *self.ANN, "--grade", "-1", "--message", "again", "--no-dryrun")
        assert scores(course)["Ann Ames"]["Lab 1"] in (None, "")

    def test_somebody_who_is_not_a_student(self, course):
        result = run(grade_submission, course, "Lab 1", "--sisid", "999", "--grade", "8", "--message", "m")
        assert result.exit_code == 2 and "no student found" in result.output

    def test_delete_previous(self, course):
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

    def test_attachment(self, course, tmp_path, monkeypatch):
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

    def test_delete_while_somebody_sorts_the_comments(self, course):
        lab = course.get_assignments()[0]
        me = "prof@school.edu"
        rows = [["ann@school.test", lab.id, "", me, "2026-02-01T08:00:00Z", "old"], ["bob@school.test", lab.id, "", me, "2026-02-01T08:00:00Z", "bob"]]
        fill(course, COMMENTS, rows)
        result = run(grade_submission, course, "Lab 1", *self.ANN, "--grade", "8", "--message", "new", "--delete-previous", "--no-dryrun")
        assert result.exit_code == 0, result.output
        fill(course, COMMENTS, rows[::-1])
        course.gradebook.save()
        assert sorted(self.comments(course)) == [("ann@school.test", "new"), ("bob@school.test", "bob")]
