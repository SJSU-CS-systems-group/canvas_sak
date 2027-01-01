"""The gradebook of uncanvas-sak. Google is a fake, and the students are made up"""

import csv
import random
import re
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
from xml.sax.saxutils import quoteattr

import pytest
from click.testing import CliRunner

from canvas_sak import host
from canvas_sak.commands.archive_inbox import archive_inbox
from canvas_sak.commands.collect_reference_info import collect_reference_info
from canvas_sak.commands.derive_assignment_score import derive_assignment_score
from canvas_sak.commands.export_letter_grade import export_letter_grade
from canvas_sak.commands.list_grades import list_grades
from canvas_sak.commands.list_students import list_students
from canvas_sak.commands.message_students import message_students
from canvas_sak.commands.set_letter_grade import set_letter_grade
from canvas_sak.commands.todo import todo
from canvas_sak.commands.upload_assignment_grades import upload_assignment_grades
from canvas_sak.uncanvas import google, repo
from canvas_sak.uncanvas.course import CourseError, now, read_yaml
from canvas_sak.uncanvas.gradebook import (COMMENTS, COUNTS, FIRST_STUDENT, GRADES, IDS, POINTS, ROSTER, RUBRIC_SCORES,
                                           Gradebook, column_name, to_grade, to_value, total)
from canvas_sak.uncanvas.site import build_site
from canvas_sak.uncanvas.student_sheets import date_for
from canvas_sak.uncanvas.sync import sync
from canvas_sak.uncanvas_sak import Uncanvas
from tests import fake_course
from tests.fake_google import FakeGoogle, canvas_scores
from tests.fake_github import git
from tests.local_course import LocalCourse
from tests.test_uncanvas_repo import CREATE, github, uncanvas, write_content  # noqa: F401, two are fixtures

ROSTER_ROWS = [["Ann Ames", "Ann@school.test", "ann", "012345678", "Section A", ""],
               ["Bob Bell", "bob@school.test", "bob", "012345679", "Section B", "Student"],
               ["=Cy(1)", "cy@school.test", "", "", "", "student"],
               ["Tess Tate", "tess@school.test", "tess", "", "Section A", "TA"]]


def nothing_there(method, path, body=None):
    raise repo.GitHubError("Not Found", 404)


@pytest.fixture
def fake(monkeypatch):
    fake = FakeGoogle()
    monkeypatch.setattr(google, "connect", lambda services: google.Google(fake))
    monkeypatch.setattr(google.time, "sleep", lambda seconds: fake.slept.append(seconds))
    fake.slept = []
    host.use_host(Uncanvas())
    yield fake
    host.use_host(None)


@pytest.fixture
def course(fake, tmp_path, monkeypatch):
    """has a gradebook with the students above, and two assignments"""
    monkeypatch.setattr(repo, "call", nothing_there)
    course = LocalCourse(7, tmp_path / "course", groups=("Labs", "Exams"), sections=["Section A", "Section B"])
    course.checkout = SimpleNamespace(name="school/course-7", save=lambda course, message: saved.append(message))
    course.saved = saved = []
    labs, exams = course.get_assignment_groups()
    for name, group, points in ("Lab 1", labs, 10), ("Midterm", exams, 50):
        course.create_assignment({"name": name, "points_possible": points, "published": True, "assignment_group_id": group.id,
                                  "submission_types": ["online_upload"]})
    course.tab = lambda number: fake.sheets[course.settings["gradebook"]][number]
    assert run(sync, course, "--no-dryrun").exit_code == 0
    fill(course, ROSTER, ROSTER_ROWS)
    assert run(sync, course, "--no-dryrun").exit_code == 0
    return course


def run(command, course, *args):
    """each command is a new process, which reads the gradebook again"""
    course.__dict__.pop("_gradebook", None)
    return fake_course.run(command, course, *args)


def fill(course, number, rows, first=1):
    """as somebody does by hand"""
    for row, values in enumerate(rows, first):
        for column, value in enumerate(values):
            course.tab(number).cells.pop((row, column), None)
            if value not in (None, ""):
                course.tab(number).cells[row, column] = value


def command(course, command, *args):
    """Run a command as the program does, which saves at the end"""
    result = run(command, course, *args)
    if course.gradebook.is_changed():
        course.gradebook.save()
    return result


def scores(course):
    """Return {name: {assignment or total: value}}"""
    names, *rows = [row for number, row in enumerate(course.tab(GRADES).table()) if number == 0 or number >= FIRST_STUDENT]
    return {row[0]: dict(zip(names[3:], row[3:])) for row in rows}


def scores_by_name(course):
    """as scores, with the columns in any order"""
    names, *rows = [row for number, row in enumerate(course.tab(GRADES).table()) if number == 0 or number >= FIRST_STUDENT]
    return {row[names.index("Name")]: {name: value for name, value in zip(names, row) if name not in ("Name", "Email", "Section")}
            for row in rows}


def student_sheets(fake):
    """Return {name of the student: what is in their sheet}"""
    return {file["name"].partition(" grades of ")[2]: fake.sheets[id][1].table() for id, file in fake.files.items()
            if " grades of " in file["name"]}


def who_sees(fake):
    """Return {name of the student: who can see their sheet}"""
    return {file["name"].partition(" grades of ")[2]: [p["emailAddress"] for p in file["permissions"] if p["role"] == "reader"]
            for file in fake.files.values() if " grades of " in file["name"]}


def post(course, name, grades, comment=None):
    course.__dict__.pop("_gradebook", None)
    assignment = next(a for a in course.get_assignments() if a.name == name)
    for submission in assignment.get_submissions():
        if submission.user_id.split("@")[0] in grades:
            submission.edit(submission={"posted_grade": grades[submission.user_id.split("@")[0]]}, comment=comment)
    course.gradebook.save()


class TestSync:
    def test_new_gradebook(self, fake, tmp_path):
        course = LocalCourse(7, tmp_path / "course")
        course.checkout = SimpleNamespace(save=lambda course, message: course.saved.append(message))
        course.saved = []
        result = run(sync, course)
        assert "would make" in result.output and not fake.files and not course.saved
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 0 and "no students yet" in result.output
        (id, file), = fake.files.items()
        assert file["name"] == "Course 7 gradebook" and [p["role"] for p in file["permissions"]] == ["owner"]
        assert f"spreadsheets/d/{id}/" in result.output and course.saved
        assert course.reopen().settings["gradebook"] == id
        assert [tab.title for tab in fake.sheets[id].values()] == ["Roster", "Grades", "Comments", "Rubric scores"]
        assert fake.text_tabs == {(id, ROSTER)}
        assert fake.locales == {id: "en_US"}  # in others the formulas need ; instead of ,
        assert fake.sheets[id][ROSTER].table() == [["Name", "Email", "Login", "Student ID", "Section", "Role", "GitHub"]]

    def test_grades(self, course):
        table = course.tab(GRADES).table()
        labs, exams = course.get_assignment_groups()
        lab, midterm = course.get_assignments()
        assert table[0] == ["Name", "Email", "Section", "Current score", "Final score", "Lab 1", "Midterm"]
        assert [row[5:] for row in table[1:FIRST_STUDENT]] == [[lab.id, midterm.id], ["Labs", "Exams"], [labs.id, exams.id], [10, 50]]
        assert [row[:3] for row in table[FIRST_STUDENT:]] == [
            ["Ann Ames", "Ann@school.test", "Section A"], ["Bob Bell", "bob@school.test", "Section B"],
            ["=Cy(1)", "cy@school.test", None]]

    def test_nothing_to_do(self, fake, course):
        before = len(fake.calls)
        assert "up to date" in run(sync, course, "--no-dryrun").output
        assert all(method == "GET" for method, *_ in fake.calls[before:])

    def test_dryrun(self, course):
        fill(course, ROSTER, [["Di Dell", "di@school.test"]], 5)
        before = course.tab(GRADES).table()
        assert "1 new students" in run(sync, course).output and course.tab(GRADES).table() == before
        run(sync, course, "--no-dryrun")
        assert [row[1] for row in course.tab(GRADES).table()][-1] == "di@school.test"

    def test_what_is_there_stays(self, course):
        """also if somebody moved it, removed a student, or has own columns"""
        post(course, "Lab 1", {"ann": 9, "bob": 7})
        grades = course.tab(GRADES)
        rows = grades.table()
        for row in range(len(rows)):  # the last column comes first, and a new one after it
            rows[row][5:] = [rows[row][6], "my notes" if row == 0 else "hm" if row == 6 else None, rows[row][5]]
        rows[5:] = [rows[6], rows[5], rows[7]]
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                grades.cells.pop((row, column), None)
                if value is not None:
                    grades.cells[row, column] = value
        fill(course, ROSTER, [["", "", "", "", "", ""]], 2)
        course.create_assignment({"name": "Lab 2", "points_possible": 5, "published": True})
        assert run(sync, course, "--no-dryrun").exit_code == 0
        assert {name: (row["Lab 1"], row["my notes"], row["Lab 2"]) for name, row in scores(course).items()} == {
            "Ann Ames": (9, None, None), "Bob Bell": (7, "hm", None), "=Cy(1)": (None, None, None)}
        post(course, "Lab 2", {"ann": 4})
        assert scores(course)["Ann Ames"]["Lab 2"] == 4

    @pytest.mark.parametrize("order", [[5, 0, 1, 2, 3, 4, 6], [0, 1, 2, 3, 5, 4, 6], [5, 3, 6, 4, 2, 1, 0]])
    def test_columns_in_any_order(self, course, order):
        """also an assignment in the first column, and a total between two assignments"""
        post(course, "Lab 1", {"ann": 9})
        post(course, "Midterm", {"ann": 50})
        grades = course.tab(GRADES)
        old = dict(grades.cells)
        grades.cells = {(row, order.index(column)): value for (row, column), value in old.items()}
        for _ in range(2):  # what the first one breaks can be seen in the second
            assert run(sync, course, "--no-dryrun").exit_code == 0
        grades = course.tab(GRADES)
        names = [old[0, column] for column in order]
        assert grades.table()[0] == names
        assert scores_by_name(course)["Ann Ames"] == {"Lab 1": 9, "Midterm": 50, "Current score": 98.33, "Final score": 98.33}
        ids = {a.name: a.id for a in course.get_assignments()}
        assert {names[c]: v for c, v in enumerate(grades.table()[IDS]) if isinstance(v, int)} == ids
        for name in "Current score", "Final score":
            formula = grades.cells[FIRST_STUDENT, names.index(name)]["formulaValue"]
            own = {names.index("Current score"), names.index("Final score")}
            for first, last in re.findall(r"\$([A-Z])\$?\d+:\$([A-Z])\$?\d+", formula):
                assert not own & set(range(ord(first) - 65, ord(last) - 64)), formula  # it would need itself

    def test_own_column_between_assignments(self, course):
        """it can have a formula with the total, so the total must not depend on it"""
        grades = course.tab(GRADES)
        grades.cells[0, 7] = "curved"
        grades.cells[FIRST_STUDENT, 7] = {"formulaValue": "=D6+5", "error": "Circular dependency detected"}
        course.create_assignment({"name": "Lab 2", "points_possible": 5, "published": True})
        assert run(sync, course, "--no-dryrun").exit_code == 0
        assert course.tab(GRADES).table()[0][5:] == ["Lab 1", "Midterm", "curved", "Lab 2"]
        formula = course.tab(GRADES).cells[FIRST_STUDENT, 3]["formulaValue"]
        assert "$F6:$G6" in formula and "$I6:$I6" in formula and "H" not in formula

    def test_roster_with_an_error(self, fake, course):
        """it must not look as if the last students were gone"""
        run(sync, course, "--share", "--no-dryrun")
        for place in [place for place in course.tab(ROSTER).cells if place[0] >= 3]:
            del course.tab(ROSTER).cells[place]
        for column in range(3):
            course.tab(ROSTER).cells[3, column] = {"formulaValue": "=IMPORTRANGE(A1)", "error": "no access"}
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "Roster in the gradebook has an error in" in result.output
        assert who_sees(fake)["=Cy(1)"] == ["cy@school.test"]

    def test_own_formulas_at_the_end(self, course):
        """they are not overwritten if they have errors, or show nothing"""
        own = {(FIRST_STUDENT, 7): {"formulaValue": "=1/0", "error": "Division by zero"}, (12, 0): {"formulaValue": '=""', "value": None}}
        course.tab(GRADES).cells.update(own)
        course.create_assignment({"name": "Lab 2", "points_possible": 5, "published": True})
        fill(course, ROSTER, [["Di Dell", "di@school.test"]], 5)
        assert run(sync, course, "--no-dryrun").exit_code == 0
        post(course, "Lab 2", {"ann": 5, "di": 4})
        assert all(course.tab(GRADES).cells[place] == value for place, value in own.items())
        assert course.tab(GRADES).cells[0, 8] == "Lab 2" and course.tab(GRADES).cells[13, 8] == 4

    def test_preview_while_a_total_has_an_error(self, fake, course):
        """sync repairs it, so the preview has to work too"""
        run(sync, course, "--share", "--no-dryrun")
        course.tab(GRADES).cells[FIRST_STUDENT, 3] = {"formulaValue": "=D6", "error": "Circular dependency detected"}
        result = run(sync, course, "--share")
        assert result.exit_code == 0 and "would update the gradebook" in result.output
        assert run(sync, course, "--no-dryrun").exit_code == 0

    def test_errors_that_do_not_matter(self, course):
        """of somebody who left, and in columns that are only for people"""
        post(course, "Lab 1", {"ann": 9, "bob": 7}, comment={"text_comment": "hi"})
        fill(course, ROSTER, [["", "", "", "", "", ""]], 2)
        error = {"formulaValue": "=1/0", "error": "Division by zero"}
        course.tab(GRADES).cells[6, 5] = error
        course.tab(COMMENTS).cells[1, 2] = error
        course.tab(COMMENTS).cells[2, 5] = error
        course.tab(RUBRIC_SCORES).cells.update({(1, 0): "bob@school.test", (1, 3): error})
        post(course, "Midterm", {"ann": 1})
        assert run(list_grades, course, "Lab 1").exit_code == 0
        assert run(sync, course, "--share", "--no-dryrun").exit_code == 0

    def test_formula_with_an_error(self, course):
        """it only matters where it is needed"""
        course.tab(GRADES).cells[FIRST_STUDENT, 5] = {"formulaValue": "=1/0", "error": "Division by zero"}
        assert run(list_students, course).exit_code == 0 and run(list_grades, course, "Midterm").exit_code == 0
        result = run(list_grades, course, "Lab 1")
        assert result.exit_code == 1 and "has an error in F6: Division by zero" in result.output
        course.tab(GRADES).cells[FIRST_STUDENT, 5] = 7
        course.tab(GRADES).cells[FIRST_STUDENT, 3] = {"formulaValue": "=D6", "error": "Circular dependency detected"}
        assert run(sync, course, "--no-dryrun").exit_code == 0 and scores(course)["Ann Ames"]["Current score"] == 70

    def test_only_work_that_has_no_weight(self, course):
        """as canvas, which then has no score, even if nothing with a weight is published yet"""
        labs, exams = course.get_assignment_groups()
        labs.edit(group_weight=0)
        exams.edit(group_weight=100)
        next(a for a in course.get_assignments() if a.name == "Midterm").edit({"published": False})
        post(course, "Lab 1", {"ann": 9})
        assert f"={exams.id})" in course.tab(GRADES).cells[FIRST_STUDENT, 3]["formulaValue"]

    def test_assignments(self, course):
        """only what students can see gets a column, and what has one keeps it"""
        for name, settings in {"draft": {}, "ungraded": {"published": True, "grading_type": "not_graded"},
                               "extra": {"published": True, "omit_from_final_grade": True, "points_possible": 1}}.items():
            course.create_assignment({"name": name, **settings})
        lab = course.get_assignments()[0]
        lab.edit({"published": False, "name": "Lab one"})
        run(sync, course, "--no-dryrun")
        table = course.tab(GRADES).table()
        assert table[0][5:] == ["Lab one", "Midterm", "extra"]
        assert [value is not None for value in table[COUNTS][5:]] == [False, True, False]

    def test_many(self, course):
        """more than what fits in the sheet"""
        for number in range(40):
            course.create_assignment({"name": f"Quiz {number}", "points_possible": 1, "published": True})
        fill(course, ROSTER, [[f"S{number}", f"s{number}@school.test"] for number in range(990)], 5)
        course.tab(ROSTER).rows = 1200
        assert run(sync, course, "--no-dryrun").exit_code == 0
        post(course, "Quiz 39", {"s989": 1})
        assert scores(course)["S989"]["Quiz 39"] == 1

    @pytest.mark.parametrize("permission", [{"type": "anyone", "role": "reader"}, {"type": "domain", "role": "reader", "domain": "school.test"}])
    def test_gradebook_that_others_can_see(self, fake, course, permission):
        fake.files[course.settings["gradebook"]]["permissions"].append(permission)
        fill(course, ROSTER, [["Di Dell", "di@school.test"]], 5)
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "can see the gradebook" in result.output
        assert "Di Dell" not in scores(course)

    def test_grades_for_a_gradebook_that_others_can_see(self, fake, course):
        """the grade commands must not put more in it"""
        fake.files[course.settings["gradebook"]]["permissions"].append({"type": "anyone", "role": "reader"})
        with pytest.raises(CourseError, match="everybody with the link can see the gradebook"):
            post(course, "Lab 1", {"ann": 9})
        assert scores(course)["Ann Ames"]["Lab 1"] is None

    def test_assignment_with_the_name_of_a_column(self, course):
        """its grades must not be taken for the names, wherever it is"""
        for name in "Name", "Email", "Final score":
            course.create_assignment({"name": name, "points_possible": 10, "published": True})
        for number, name in enumerate(["Name", "Email", "Final score"]):
            post(course, name, {"ann": number + 1})
        grades = course.tab(GRADES)
        width = max(column for _, column in grades.cells) + 1
        grades.cells = {(row, (column - 7) % width): value for (row, column), value in grades.cells.items()}
        before = course.tab(GRADES).table()
        assert before[0][:4] == ["Name", "Email", "Final score", "Name"]
        assert run(sync, course, "--no-dryrun").exit_code == 0
        after = course.tab(GRADES).table()
        assert [row[:5] for row in after] == [row[:5] for row in before] and after[FIRST_STUDENT][:3] == [1, 2, 3]

    def test_the_repo_can_not_be_saved(self, fake, tmp_path):
        """nobody would find the sheet again"""
        def save(course, message):
            raise CourseError("no network")
        course = LocalCourse(7, tmp_path / "course")
        course.checkout = SimpleNamespace(save=save)
        assert run(sync, course, "--no-dryrun").exit_code == 1 and not fake.files


    def test_student_with_a_new_address(self, course):
        """nothing is lost, and it says what has to be changed"""
        post(course, "Lab 1", {"bob": 7}, comment={"text_comment": "hi"})
        fill(course, ROSTER, [["Bob Bell", "bell@school.test"]], 2)
        assert "not students in the Roster: bob@school.test" in run(sync, course, "--no-dryrun").output
        assert [(row[1], row[5]) for row in course.tab(GRADES).table()[FIRST_STUDENT:]] == [
            ("Ann@school.test", None), ("bob@school.test", 7), ("cy@school.test", None), ("bell@school.test", None)]
        course.tab(GRADES).cells[6, 1] = "bell@school.test"
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "twice, in rows 7 and 9. delete the row without grades" in result.output
        cells = course.tab(GRADES).cells
        for place in [place for place in cells if place[0] == 8]:
            del cells[place]
        assert "not students in the Roster: bob@school.test" in run(sync, course).output  # the comment still has it
        course.tab(COMMENTS).cells[1, 0] = "bell@school.test"
        assert "not students" not in run(sync, course).output
        bob = next(s for s in course.get_assignments()[0].get_submissions() if s.user_id == "bell@school.test")
        assert bob.score == 7 and [comment["comment"] for comment in bob.submission_comments] == ["hi"]

    def test_gradebook_when_the_calendar_fails(self, fake, course):
        """it still has to be updated"""
        fake.denied = {"calendars": (403, "not for you")}
        fill(course, ROSTER, [["Di Dell", "di@school.test"]], 5)
        result = run(sync, course, "--share", "--no-dryrun")
        assert result.exit_code == 1 and "not for you" in result.output
        assert "Di Dell" in scores(course) and len(student_sheets(fake)) == 4

    def test_gradebook_that_is_made_when_the_calendar_fails(self, fake, tmp_path):
        fake.denied = {"calendars": (403, "not for you")}
        course = LocalCourse(7, tmp_path / "course")
        course.checkout = SimpleNamespace(save=lambda course, message: None)
        assert run(sync, course, "--no-dryrun").exit_code == 1 and course.reopen().settings["gradebook"] in fake.files
        fake.denied = {}
        assert run(sync, course, "--no-dryrun").exit_code == 0 and len(fake.files) == len(fake.calendars) == 1


class TestStudentSheets:
    def test_without_share(self, fake, course):
        assert "3 students can't see their grades yet" in run(sync, course, "--no-dryrun").output
        assert not student_sheets(fake) and not fake.sent

    def test_dryrun(self, fake, course):
        output = run(sync, course, "--share").output
        assert "would share" in output and "Ann Ames, Bob Bell, =Cy(1)" in output and not student_sheets(fake) and not fake.sent

    def test_share(self, fake, course):
        """everybody sees only their own"""
        labs, _ = course.get_assignment_groups()
        course.create_assignment({"name": "secret", "points_possible": 5, "assignment_group_id": labs.id})
        post(course, "Lab 1", {"ann": 9.5, "bob": 7}, comment={"text_comment": "=well\n  done"})
        assert run(sync, course, "--share", "--no-dryrun").exit_code == 0
        assert who_sees(fake) == {"Ann Ames": ["Ann@school.test"], "Bob Bell": ["bob@school.test"], "=Cy(1)": ["cy@school.test"]}
        assert sorted(address for address, *_ in fake.sent) == ["Ann@school.test", "bob@school.test", "cy@school.test"]
        sheets = student_sheets(fake)
        assert sheets["Ann Ames"][0][0] == "Course 7" and sheets["Ann Ames"][1][:2] == ["Score so far", "95%"]
        assert sheets["Ann Ames"][3:] == [["Assignment", "Group", "Due", "Points", "Grade", "Rubric", "Comments"],
                                          ["Lab 1", "Labs", None, 10, 9.5, None, "=well\n  done"],
                                          ["Midterm", "Exams", None, 50, None, None, None]]
        assert sheets["Bob Bell"][4][4] == 7 and sheets["=Cy(1)"][1][1] is None
        for name, others in ("Ann Ames", "Bob"), ("Bob Bell", "Ann"), ("=Cy(1)", "Ann"):
            assert others not in str(sheets[name]) and "secret" not in str(sheets[name])

    def test_run_again(self, fake, course):
        """Google can have another address for a student, but they must not get a mail each time"""
        fill(course, ROSTER, [["Di Dell", "di+x@school.test"]], 5)
        run(sync, course, "--share", "--no-dryrun")
        sent, before = len(fake.sent), len(fake.calls)
        run(sync, course, "--share", "--no-dryrun")
        assert len(fake.sent) == sent == 4 and all(method == "GET" for method, *_ in fake.calls[before:])

    def test_grades_change(self, fake, course):
        """only the sheet of that student is written"""
        run(sync, course, "--share", "--no-dryrun")
        before = student_sheets(fake)
        client = Uncanvas().get_canvas_object()
        client._courses, course.checkout.is_changed = [course], lambda: False
        calls = len(fake.calls)
        next(s for s in course.get_assignments()[0].get_submissions() if s.user_id == "bob@school.test").edit(
            submission={"posted_grade": 3})
        client.save("x")
        after = student_sheets(fake)
        assert {name for name in after if after[name] != before[name]} == {"Bob Bell"} and after["Bob Bell"][4][4] == 3
        assert len([call for call in fake.calls[calls:] if call[1].endswith(":batchUpdate")]) == 2  # and the gradebook

    def test_by_hand(self, fake, course):
        """also for what somebody typed in the gradebook"""
        run(sync, course, "--share", "--no-dryrun")
        course.tab(GRADES).cells[5, 5] = 4
        assert "would update the sheets of 1 students" in run(sync, course).output and student_sheets(fake)["Ann Ames"][4][4] is None
        run(sync, course, "--no-dryrun")
        assert student_sheets(fake)["Ann Ames"][4][4] == 4

    def test_sheets_can_not_be_updated(self, fake, course, capsys):
        """the grades are saved anyway"""
        run(sync, course, "--share", "--no-dryrun")
        client = Uncanvas().get_canvas_object()
        client._courses, course.checkout.is_changed = [course], lambda: False
        course.get_assignments()[0].get_submissions()[0].edit(submission={"posted_grade": 3})
        fake.denied = {"PATCH": (500, "oops")}
        client.save("x")
        assert scores(course)["Ann Ames"]["Lab 1"] == 3 and "uncanvas-sak sync" in capsys.readouterr().err
        fake.denied = {}
        assert "updated the sheets of 1 students" in run(sync, course, "--no-dryrun").output

    def test_somebody_leaves_the_course(self, fake, course):
        run(sync, course, "--share", "--no-dryrun")
        fill(course, ROSTER, [["", "", "", "", "", ""]], 2)
        assert "would stop sharing the sheet of bob@school.test" in run(sync, course).output and who_sees(fake)["Bob Bell"]
        run(sync, course, "--no-dryrun")
        assert who_sees(fake) == {"Ann Ames": ["Ann@school.test"], "Bob Bell": [], "=Cy(1)": ["cy@school.test"]}
        fill(course, ROSTER, ROSTER_ROWS)
        run(sync, course, "--share", "--no-dryrun")
        assert who_sees(fake)["Bob Bell"] == ["bob@school.test"] and len(student_sheets(fake)) == 3

    def test_address_that_does_not_work(self, fake, course):
        """the others still get theirs"""
        fill(course, ROSTER, [["Ann Ames", "nobody@school.test"]], 1)
        output = run(sync, course, "--share", "--no-dryrun").output
        assert "can't share it with Ann Ames" in output and who_sees(fake)["Bob Bell"]

    def test_the_teacher_as_a_student(self, fake, course):
        """to see what students see. it is their own file, so nobody has to share it"""
        fill(course, ROSTER, [["Me", "Prof@school.edu"]], 5)
        run(sync, course, "--share", "--no-dryrun")
        run(sync, course, "--share", "--no-dryrun")
        assert "Me" in student_sheets(fake) and "Prof@school.edu" not in [address for address, *_ in fake.sent]
        assert "can't see their grades" not in run(sync, course).output

    def test_typed_by_hand(self, fake, course):
        rubric = course.create_rubric({"title": "R", "criteria": {"0": {"description": "style", "points": 4, "ratings": {}}}})
        lab = course.get_assignments()[0]
        course.create_rubric_association({"association_id": lab.id, "rubric_id": rubric["rubric"].id})
        fill(course, COMMENTS, [["ann@school.test", lab.id, "", "", "", 0]])
        course.tab(COMMENTS).cells[1, 5] = 0
        fill(course, RUBRIC_SCORES, [["ann@school.test", lab.id, "", lab.rubric[0]["id"], "", "N/A", "late"]])
        assert run(sync, course, "--share", "--no-dryrun").exit_code == 0
        assert student_sheets(fake)["Ann Ames"][4][5:] == ["style: N/A/4 late", "0"]

    def test_interrupted(self, fake, course):
        fake.lost = ["POST .*permissions"]
        assert run(sync, course, "--share", "--no-dryrun").exit_code == 1
        fake.lost = []
        run(sync, course, "--share", "--no-dryrun")
        assert len(student_sheets(fake)) == 3 and len(fake.sent) == 3

    @pytest.mark.parametrize("lost", ["POST .*/drive/v3/files$", "PATCH"])
    def test_interrupted_when_a_sheet_is_made(self, fake, course, lost):
        """nobody gets one that is empty"""
        fake.lost = [lost]
        assert run(sync, course, "--share", "--no-dryrun").exit_code == 1 and not fake.sent
        fake.lost = []
        for _ in range(2):
            assert run(sync, course, "--share", "--no-dryrun").exit_code == 0
        assert len(fake.sent) == 3
        for id, file in fake.files.items():
            if any(permission["role"] == "reader" for permission in file["permissions"]):
                assert fake.sheets[id][1].table()[0][0] == "Course 7"

    def test_what_is_in_it(self, fake, course):
        rubric = course.create_rubric({"title": "R", "criteria": {
            "0": {"description": "style", "points": 4, "ratings": {}}, "1": {"description": "tests", "points": 6, "ratings": {}}}})
        lab, midterm = course.get_assignments()
        course.create_rubric_association({"association_id": lab.id, "rubric_id": rubric["rubric"].id})
        style, tests = (criterion["id"] for criterion in lab.rubric)
        lab.edit({"due_at": "2027-02-01T07:59:59Z"})
        lab.create_override({"course_section_id": course.get_sections()[1].id, "due_at": "2027-02-03T07:59:59Z"})
        midterm.edit({"omit_from_final_grade": True, "grading_type": "percent"})
        for submission in lab.get_submissions()[:2]:
            submission.edit(rubric_assessment={style: {"points": 3.5, "comments": "ok"}, tests: {"points": 6}})
        course.gradebook.save()
        post(course, "Midterm", {"ann": 40})
        run(sync, course, "--share", "--no-dryrun")
        ann, bob = (student_sheets(fake)[name][4:] for name in ("Ann Ames", "Bob Bell"))
        assert ann == [["Lab 1", "Labs", "Jan 31, 2027, 11:59 PM", 10, None, "style: 3.5/4 ok\ntests: 6/6", None],
                       ["Midterm", "Exams (not in the score)", None, 50, "80%", None, None]]
        assert bob[0][2] == "Feb 2, 2027, 11:59 PM"
        lab.get_override(lab.overrides[0]["id"]).edit({"due_at": None})  # no deadline for that section
        run(sync, course, "--no-dryrun")
        ann, bob = (student_sheets(fake)[name][4:] for name in ("Ann Ames", "Bob Bell"))
        assert (ann[0][0], ann[0][2]) == ("Lab 1", "Jan 31, 2027, 11:59 PM") and (bob[0][0], bob[0][2]) == ("Lab 1", None)


    def test_due_date_of_other_sections(self, course):
        """of the one where somebody is a TA, and for some students that are not known"""
        lab = course.get_assignments()[0]
        lab.edit({"due_at": "2027-02-05T08:00:00Z", "overrides": [
            {"course_section_id": course.get_sections()[1].id, "due_at": "2027-02-02T08:00:00Z"}, {"due_at": "2027-02-01T08:00:00Z"}]})
        fill(course, ROSTER, [["Ann Ames", "ann@school.test", "", "", "Section B", "TA"]], 5)
        course.__dict__.pop("_gradebook", None)
        students = course.gradebook.students()
        assert {id.split("@")[0]: date_for(lab, person, "due_at")[8:10] for id, person in students.items()} == {"ann": "05", "bob": "02", "cy": "05"}

    def test_due_date_of_a_student_in_two_sections(self, course):
        """canvas takes the latest one of the sections that have their own, and the general one if there is none"""
        lab, a, b = course.get_assignments()[0], *(section.id for section in course.get_sections())
        ann = SimpleNamespace(enrollments=[{"type": "StudentEnrollment", "course_section_id": id} for id in (a, b)])
        for overrides, expected in [([], "05"), ([{"course_section_id": b, "due_at": "2027-02-02T08:00:00Z"}], "02"),
                                    ([{"course_section_id": b, "due_at": "2027-02-02T08:00:00Z"},
                                      {"course_section_id": a, "due_at": "2027-02-03T08:00:00Z"}], "03"),
                                    ([{"course_section_id": b, "due_at": "2027-02-02T08:00:00Z"},
                                      {"course_section_id": a, "unlock_at": "2027-01-03T08:00:00Z"}], "02")]:
            lab.edit({"due_at": "2027-02-05T08:00:00Z", "overrides": overrides})
            assert date_for(lab, ann, "due_at")[8:10] == expected, overrides


class TestCalendar:
    def events(self, fake, course):
        return sorted((e["summary"], e["start"]["dateTime"], e["description"]) for e in fake.events.get(course.settings["calendar"], {}).values())

    def test_calendar(self, fake, course):
        lab, midterm = course.get_assignments()
        lab.edit({"due_at": "2027-02-01T07:59:59Z"})
        lab.create_override({"course_section_id": course.get_sections()[1].id, "due_at": "2027-02-03T07:59:59Z"})
        course.create_assignment({"name": "Quiz", "due_at": "2027-03-01T08:00:00Z", "published": True, "submission_types": ["online_quiz"]})
        course.create_assignment({"name": "draft", "due_at": "2027-03-01T08:00:00Z"})
        assert "3 new or changed dates, 0 removed" in run(sync, course).output and not self.events(fake, course)
        run(sync, course, "--no-dryrun")
        assert self.events(fake, course) == [
            ("Lab 1", "2027-02-01T07:59:00Z", lab.html_url), ("Lab 1 [Section B]", "2027-02-03T07:59:00Z", lab.html_url),
            ("Quiz", "2027-03-01T08:00:00Z", "")]
        (calendar,) = fake.calendars.values()
        assert calendar["summary"] == "Course 7" and [a["scope"]["type"] for a in calendar["acl"]] == ["default"]
        before = len(fake.calls)
        run(sync, course, "--no-dryrun")
        assert all(method == "GET" for method, *_ in fake.calls[before:])

    def test_changes(self, fake, course):
        lab, midterm = course.get_assignments()
        lab.edit({"due_at": "2027-02-01T08:00:00Z"})
        midterm.edit({"due_at": "2027-03-01T08:00:00Z"})
        run(sync, course, "--no-dryrun")
        events = fake.events[course.settings["calendar"]]
        by_hand = {"summary": "no class", "start": {"date": "2027-03-29"}, "end": {"date": "2027-03-30"}}
        events["x"] = by_hand
        events["twice"] = next(e for e in events.values() if e["summary"] == "Lab 1")  # Google made it, but didn't say so
        lab.edit({"due_at": "2027-02-02T08:00:00Z", "name": "Lab one"})
        midterm.edit({"published": False})
        run(sync, course, "--no-dryrun")
        assert events.pop("x") == by_hand
        assert self.events(fake, course) == [("Lab one", "2027-02-02T08:00:00Z", lab.html_url)]

    def test_it_follows_a_command(self, fake, course, capsys):
        client = Uncanvas().get_canvas_object()
        client._courses, course.checkout.is_changed = [course], lambda: True
        course.get_assignments()[0].edit({"due_at": "2027-02-01T08:00:00Z"})
        client.save("x")
        assert len(self.events(fake, course)) == 1
        fake.denied = {"events": (500, "oops")}
        client.save("x")
        assert "the calendar could not be updated: Google: oops" in capsys.readouterr().err

    @pytest.mark.parametrize("denied", [True, False])
    def test_it_can_not_be_public(self, fake, tmp_path, monkeypatch, denied):
        """a school can forbid it, and help-me-setup says that it is optional"""
        def connect(services):
            if "calendar sharing" in services and not denied:
                raise google.GoogleError("you are not logged in, or not for calendar sharing")
            return google.Google(fake)
        monkeypatch.setattr(google, "connect", connect)
        fake.denied = {"acl": (403, "not allowed")} if denied else {}
        course = LocalCourse(7, tmp_path / "course")
        course.checkout = SimpleNamespace(save=lambda course, message: None)
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 0 and "the students can't see the calendar" in result.output
        assert list(fake.calendars) == [course.reopen().settings["calendar"]]

    def test_interrupted_when_it_is_made(self, fake, tmp_path):
        fake.interrupt = ["acl"]
        course = LocalCourse(7, tmp_path / "course")
        course.checkout = SimpleNamespace(save=lambda course, message: None)
        assert run(sync, course, "--no-dryrun").exit_code == 1 and not fake.calendars

    def test_it_is_deleted(self, fake, course):
        fake.calendars.clear()
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "calendar of the course is gone" in result.output

    def test_link_on_the_web_site(self, course, tmp_path):
        build_site(course, str(tmp_path / "site"), now())
        html = (tmp_path / "site" / "index.html").read_text()
        assert f"embed?src={course.settings['calendar'].replace('@', '%40')}&amp;ctz=America%2FLos_Angeles" in html
        assert course.settings["gradebook"] not in html


class TestMail:
    @pytest.fixture
    def client(self, course):
        client = Uncanvas().get_canvas_object()
        client._courses = [course]
        return client

    def run(self, command, client, *args, input=None):
        with patch(f"{command.callback.__module__}.get_canvas_object", return_value=client), fake_course.new_process():
            return CliRunner().invoke(command, args, input=input)

    def test_message_students(self, fake, client):
        result = self.run(message_students, client, "Course 7", "käse", "--message", "hi\n\n" + "long " * 300, "ann", "bob@school.test")
        assert result.exit_code == 0 and "sent to ann@school.test" in result.output
        assert fake.sent == [(address, "[Course 7] käse", "hi\n\n" + "long " * 300 + "\n") for address in ("ann@school.test", "bob@school.test")]

    def test_nobody_gets_it_if_one_is_not_found(self, fake, client):
        result = self.run(message_students, client, "Course 7", "x", "--message", "hi", "ann", "zoe")
        assert result.exit_code == 2 and "could not find zoe" in result.output and not fake.sent

    def test_mail_fails(self, fake, client):
        fake.lost = ["send"]
        result = self.run(message_students, client, "Course 7", "x", "--message", "hi", "ann", "bob")
        assert result.exit_code == 1 and "ann@school.test may not have been sent" in result.output and len(fake.sent) == 1

    def test_archive_inbox(self, fake, client):
        old, recent = 1700000000000, int(now().timestamp() * 1000)
        for id, subject, dates, labels in [
                ("a", "Re: [Course 7] lab", [old], ["INBOX"]), ("b", "[Course 7] lab", [old, recent], ["INBOX"]),
                ("c", "about course 7", [old], ["INBOX"]), ("d", "[Course 7] x", [old], []), ("e", "lunch", [old], ["INBOX"]),
                ("f", "Fwd: [Course 7] y", [old], ["INBOX", "STARRED"])]:
            fake.threads[id] = {"subject": subject, "dates": dates, "labels": labels}
        inbox = lambda: {id for id, thread in fake.threads.items() if "INBOX" in thread["labels"]}
        assert self.run(archive_inbox, client, "*").exit_code == 0 and len(inbox()) == 5
        result = self.run(archive_inbox, client, "*", "--no-dryrun")
        assert "archiving 2 conversations" in result.output and inbox() == {"b", "c", "e"} and fake.threads["f"]["labels"] == ["STARRED"]
        assert "no conversations" in self.run(archive_inbox, client, "other", "--no-dryrun").output

    def test_todo(self, client, course, tmp_path):
        lab, midterm = course.get_assignments()
        lab.edit({"due_at": "2026-02-01T08:00:00Z"})
        midterm.edit({"due_at": "2099-02-01T08:00:00Z"})
        post(course, "Lab 1", {"ann": 1})
        listed = self.run(todo, client).output
        assert listed == "Course 7\tgrading\tLab 1\t(2 to grade)\tdue: 2026-02-01T08:00:00Z\n"
        (tmp_path / "done").write_text(listed)
        assert self.run(todo, client, "--remove", str(tmp_path / "done")).exit_code == 0 and self.run(todo, client).output == listed
        self.run(todo, client, "--remove", str(tmp_path / "done"), "--no-dryrun")
        assert self.run(todo, client).output == "no todo items\n" and course.reopen().settings["todo_ignored"] == [lab.id]

    def test_todo_without_gradebook(self, client, course):
        del course.settings["gradebook"]
        assert "has no gradebook yet" in self.run(todo, client).output


class TestRoster:
    def test_list_students(self, course):
        output = run(list_students, course, "--id", "--emails", "--sections", "--enrollments").output
        assert output.splitlines() == ["ann\tAnn Ames\tAnn@school.test\tSection A\tStudent", "bob\tBob Bell\tbob@school.test\tSection B\tStudent",
                                       "cy@school.test\t=Cy(1)\tcy@school.test\t\tStudent", "tess\tTess Tate\ttess@school.test\tSection A\tTA"]

    def test_two_sections(self, course):
        fill(course, ROSTER, [["Ann Ames", "ann@school.test", "ann", "012345678", "Section B"]], 5)
        assert "Ann Ames\tSection A, Section B\n" in run(list_students, course, "--sections").output
        run(sync, course, "--no-dryrun")
        assert len(scores(course)) == 3

    @pytest.mark.parametrize("row, message", [(["Di", "", "di"], "row 6 of the Roster in the gradebook has no email that works"),
                                              (["Di", "di@school.test, ed@school.test"], "no email that works"),
                                              (["Di", "di@school.test", "", "", "", "boss"], "the role boss")])
    def test_mistakes(self, course, row, message):
        fill(course, ROSTER, [row], 5)
        result = run(list_students, course)
        assert result.exit_code == 1 and message in result.output

    def test_columns_are_found_by_name(self, course):
        """somebody can move them, or add one"""
        rows = course.tab(ROSTER).table()
        course.tab(ROSTER).cells.clear()
        fill(course, ROSTER, [["pronouns", *reversed(rows[0])], *(["they", *reversed(row)] for row in rows[1:])], 0)
        assert "ann\tAnn Ames\n" in run(list_students, course, "--id").output
        fill(course, ROSTER, [["other"] * 8], 0)
        assert "no column Name" in run(list_students, course).output

    def test_no_gradebook(self, fake, tmp_path):
        result = run(list_students, LocalCourse(7, tmp_path / "course"))
        assert result.exit_code == 1 and "uncanvas-sak sync" in result.output


class TestGrades:
    def test_list_grades(self, course):
        post(course, "Lab 1", {"ann": 9.5, "bob": "70%", "cy": 10.0})
        assert run(list_grades, course, "Lab 1").output.splitlines() == [
            "ann\tAnn Ames\t9.5", "bob\tBob Bell\t7", "cy@school.test\t=Cy(1)\t10"]
        assert run(list_grades, course, "Midterm", "--id", "ann").output == "ann\tAnn Ames\t\n"

    def test_upload_assignment_grades(self, course, tmp_path):
        """the ids of students can start with 0"""
        (tmp_path / "grades.csv").write_text("id,grade\n012345678,8\n012345679,9.5\n999,1\n")
        args = upload_assignment_grades, "Lab 1", "--file", str(tmp_path / "grades.csv"), "--id", "0", "--grade", "1"
        assert "8.0 012345678" in command(course, *args).output and scores(course)["Ann Ames"]["Lab 1"] is None
        assert command(course, *args, "--no-dryrun").exit_code == 0
        assert {name: row["Lab 1"] for name, row in scores(course).items()} == {"Ann Ames": 8, "Bob Bell": 9.5, "=Cy(1)": None}

    def test_only_the_changed_cells_are_written(self, fake, course):
        before = len(fake.calls)
        post(course, "Lab 1", {"bob": 3})
        (_, _, body, _), = [call for call in fake.calls[before:] if call[0] != "GET"]
        request, = body["requests"]
        assert request["updateCells"]["start"] == {"sheetId": GRADES, "rowIndex": 6, "columnIndex": 5}
        assert request["updateCells"]["rows"] == [{"values": [{"userEnteredValue": {"numberValue": 3}}]}]

    def test_the_whole_class(self, course, monkeypatch):
        """the grades of an assignment are only looked up once, not for each student"""
        fill(course, ROSTER, [[f"S{number}", f"s{number}@school.test"] for number in range(50)], 5)
        run(sync, course, "--no-dryrun")
        course.__dict__.pop("_gradebook", None)
        submissions = course.get_assignments()[0].get_submissions()
        calls = []
        grades = Gradebook.grades
        monkeypatch.setattr(Gradebook, "grades", lambda *args: calls.append(args) or grades(*args))
        for submission in submissions:
            submission.edit(submission={"posted_grade": 5})
        course.gradebook.save()
        assert len(calls) == 2 and [row["Lab 1"] for row in scores(course).values()] == [5] * 53

    def test_a_student_is_moved_while_a_command_runs(self, course):
        """the grade still has to go to the right one"""
        submission = course.get_assignments()[0].get_submissions()[0]
        submission.edit(submission={"posted_grade": 9})
        cells = course.tab(GRADES).cells
        for column in range(3):
            cells[5, column], cells[6, column] = cells[6, column], cells[5, column]
        course.gradebook.save()
        assert {name: row["Lab 1"] for name, row in scores(course).items()} == {"Bob Bell": None, "Ann Ames": 9, "=Cy(1)": None}

    def test_a_grade_is_changed_while_a_command_runs(self, course):
        for submission in course.get_assignments()[0].get_submissions():
            submission.edit(submission={"posted_grade": 9})
        course.tab(GRADES).cells[5, 5] = 2
        with pytest.raises(CourseError, match="nothing was saved"):
            course.gradebook.save()
        assert [row["Lab 1"] for row in scores(course).values()] == [2, None, None]

    def test_new_student_and_assignment(self, course):
        """without a sync"""
        fill(course, ROSTER, [["Di Dell", "Di@school.test"]], 5)
        course.create_assignment({"name": "Lab 2", "points_possible": 5, "published": True})
        post(course, "Lab 2", {"di": 4})
        assert scores(course)["Di Dell"]["Lab 2"] == 4

    def test_assignment_that_is_not_published(self, fake, course):
        """it can be graded, but students don't see it, and it doesn't count"""
        labs, _ = course.get_assignment_groups()
        course.create_assignment({"name": "Exam", "points_possible": 5, "assignment_group_id": labs.id})
        post(course, "Exam", {"ann": 4})
        assert scores(course)["Ann Ames"]["Exam"] == 4 and scores(course)["Ann Ames"]["Final score"] == 0
        run(sync, course, "--share", "--no-dryrun")
        assert "Exam" not in [row[0] for row in student_sheets(fake)["Ann Ames"]]

    def test_words_that_somebody_typed(self, course):
        """complete has to count, as when a command posts it"""
        course.get_assignments()[0].edit({"grading_type": "pass_fail"})
        fill(course, GRADES, [[None] * 5 + ["complete"], [None] * 5 + ["Fail"]], FIRST_STUDENT)
        for number, name in enumerate(["Ann Ames", "Bob Bell"], FIRST_STUDENT):
            course.tab(GRADES).cells.update({(number, 0): name, (number, 1): f"{name[:3].lower()}@school.test"})
        run(sync, course, "--no-dryrun")
        assert [row["Lab 1"] for row in scores(course).values()] == [10, 0, None]
        formula = {"formulaValue": '=IF(TRUE,"complete")', "value": "complete"}
        course.tab(GRADES).cells[FIRST_STUDENT, 5] = formula
        # the totals can't count a word, so somebody has to know
        assert "F6 in Grades is a formula that shows a word" in run(sync, course, "--no-dryrun").output
        assert course.tab(GRADES).cells[FIRST_STUDENT, 5] == formula  # it stays
        course.tab(GRADES).cells[FIRST_STUDENT + 1, 5] = {"value": "incomplete"}  # as if it was an array formula
        assert run(sync, course, "--no-dryrun").exit_code == 0
        assert course.tab(GRADES).cells[FIRST_STUDENT + 1, 5] == {"value": "incomplete"}

    def test_letter_grades(self, course, tmp_path):
        course.create_assignment({"name": "Reported Letter Grade", "grading_type": "letter_grade", "points_possible": 0, "published": True})
        result = run(set_letter_grade, course)
        assert result.exit_code == 1 and "uncanvas-sak sync" in result.output  # the totals could be wrong
        run(sync, course, "--no-dryrun")
        post(course, "Lab 1", {"ann": 9, "bob": 10})
        post(course, "Midterm", {"ann": 48})
        output = command(course, set_letter_grade, "--no-dryrun").output
        assert "current_score of 100 != 16.67 for Bob Bell SKIPPED" in output
        assert {name: row["Reported Letter Grade"] for name, row in scores(course).items()} == {
            "Ann Ames": "A", "Bob Bell": None, "=Cy(1)": None}
        command(course, set_letter_grade, "--no-dryrun", "--no-skip-mismatch")
        assert {name: row["Reported Letter Grade"] for name, row in scores(course).items()} == {
            "Ann Ames": "A", "Bob Bell": "F", "=Cy(1)": "F"}
        assert scores(course)["Ann Ames"]["Final score"] == 95
        command(course, export_letter_grade, str(tmp_path / "out.csv"))
        assert (tmp_path / "out.csv").read_text() == "Student ID,Grade\n012345678, A\n012345679, F\n"

    def test_derive_assignment_score(self, course):
        course.create_assignment({"name": "Best", "points_possible": 100, "published": True})
        post(course, "Lab 1", {"ann": 9, "bob": 5})
        post(course, "Midterm", {"ann": 25})
        args = derive_assignment_score, "Best", "--formula", "max(Lab_1, Midterm)", "--use-last-assigned"
        for _ in range(2):  # the second time it has the comments of the first
            result = command(course, *args, "--no-dryrun")
            assert result.exit_code == 0, result.output
        assert {name: row["Best"] for name, row in scores(course).items()} == {"Ann Ames": 90, "Bob Bell": None, "=Cy(1)": None}
        rows = course.tab(COMMENTS).table()
        assert rows[0] == ["Email", "Assignment ID", "Assignment", "Author", "Date", "Comment"]
        assert [(row[0], row[2], row[3], row[5]) for row in rows[1:]] == [
            ("ann@school.test", "Best", "prof@school.edu", "change-score new: 90.0")] * 2

    @pytest.mark.parametrize("typed, name", [
        ("ann-gh", "ann-gh"), ("@ann-gh", "ann-gh"), ("https://github.com/ann-gh/", "ann-gh"), ("GitHub.com/ann_school", "ann_school"),
        ("", None), ("https://github.com/prof/lab1", None), ("ann gh", None), ("ann@school.test", None), (1234, "1234")])
    def test_github_names(self, course, typed, name):
        course.tab(ROSTER).cells[1, 6] = typed
        result = run(list_students, course, "--link", "github")
        assert result.output.splitlines()[-4:][0] == f"Ann Ames\t\t{f'GitHub=https://github.com/{name}' if name else ''}"
        assert ("G2 in the Roster" in result.output) == bool(typed and not name)

    def test_a_gradebook_without_github_names(self, course):
        """as older versions made it"""
        del course.tab(ROSTER).cells[0, 6]
        assert run(list_students, course).exit_code == 0
        assert "would update the gradebook" in run(sync, course).output
        assert run(sync, course, "--no-dryrun").exit_code == 0 and course.tab(ROSTER).cells[0, 6] == "GitHub"
        assert "the gradebook is up to date" in run(sync, course).output

    def test_rubric_with_other_criteria(self, course):
        """a criterion keeps its id, because the scores are found by it. a new one doesn't get the scores of another"""
        def save(*names):
            course.save_rubric(rubric, {"title": "R", "criteria": {
                str(number): {"description": name, "points": 5, "ratings": {}} for number, name in enumerate(names)}})
            return [criterion["id"] for criterion in rubric.data]
        rubric = course.create_rubric({"title": "R"})["rubric"]
        style, tests, more_tests = save("style", "tests", "tests")
        assert len({style, tests, more_tests}) == 3
        docs = save("tests", "docs", "style", "tests")[1]
        assert save("tests", "docs", "style", "tests") == [tests, docs, style, more_tests]
        assert docs not in (style, tests, more_tests)
        save("style")
        course = course.reopen()
        rubric = course.get_rubrics()[0]
        assert save("style", "speed")[0] == style and save("style", "speed")[1] not in (style, tests, more_tests, docs)

    def test_new_criterion_in_an_old_rubric(self, course):
        """they were _1, _2, and so on, which has nothing to do with the other ids of the course"""
        rubric = course.create_rubric({"title": "R"})["rubric"]
        rubric.data = [{"id": f"_{course.settings['next_id'] + n}", "description": str(n), "points": 1, "ratings": []} for n in range(3)]
        course.save_rubric(rubric, {"title": "R", "criteria": {
            str(n): {"description": str(n), "points": 1, "ratings": {}} for n in range(6)}})
        assert len({criterion["id"] for criterion in rubric.data}) == 6

    def test_rubric_scores_next_to_an_error(self, course):
        """in the row of somebody else"""
        rubric = course.create_rubric({"title": "R", "criteria": {"0": {"description": "style", "points": 4, "ratings": {}}}})
        lab = course.get_assignments()[0]
        course.create_rubric_association({"association_id": lab.id, "rubric_id": rubric["rubric"].id})
        course.tab(RUBRIC_SCORES).cells.update({(1, 0): "gone@school.test", (1, 1): lab.id,
                                                (1, 3): {"formulaValue": "=1/0", "error": "Division by zero"}})
        course.__dict__.pop("_gradebook", None)
        ann = next(s for s in lab.get_submissions() if s.user_id == "ann@school.test")
        ann.edit(rubric_assessment={lab.rubric[0]["id"]: {"points": 3}})
        course.gradebook.save()
        assert course.tab(RUBRIC_SCORES).table()[2][5] == 3

    def test_rubric_scores(self, course):
        rubric = course.create_rubric({"title": "R", "criteria": {
            "0": {"description": "style", "points": 4, "ratings": {}}, "1": {"description": "tests", "points": 6, "ratings": {}}}})
        lab = course.get_assignments()[0]
        course.create_rubric_association({"association_id": lab.id, "rubric_id": rubric["rubric"].id})
        style, tests = (criterion["id"] for criterion in lab.rubric)
        ann = lab.get_submissions()[0]
        for points in 3, 4:
            ann.edit(submission={"posted_grade": points + 5}, rubric_assessment={
                style: {"points": points, "comments": "=nice"}, tests: {"points": 5}})
            course.gradebook.save()
        assert run(list_grades, course, "Lab 1", "--rubric", "--id", "ann").output == "ann\tAnn Ames\t9\tstyle=4 tests=5\n"
        assert len(course.tab(RUBRIC_SCORES).table()) == 3 and course.tab(RUBRIC_SCORES).table()[1][4:] == ["style", 4, "=nice"]

    def test_collect_reference_info(self, course):
        post(course, "Lab 1", {"ann": 9, "bob": 5})
        post(course, "Midterm", {"ann": 50})
        assert run(collect_reference_info, course).output == "Ann Ames@Course 7 Labs:++ Exams:+++\n"

    @pytest.mark.parametrize("posted, settings, value, score, grade", [
        (9, {}, 9, 9.0, "9"), ("9.50", {}, 9.5, 9.5, "9.5"), ("85%", {}, 8.5, 8.5, "8.5"), ("", {}, None, None, None), (None, {}, None, None, None),
        ("A-", {"grading_type": "letter_grade"}, "A-", None, "A-"), (8, {"grading_type": "percent"}, 8, 8.0, "80%"),
        ("complete", {"grading_type": "pass_fail"}, 10, 10.0, "complete"),
        ("complete", {"grading_type": "pass_fail", "points_possible": 0}, "complete", None, "complete"),
        ("Fail", {"grading_type": "pass_fail", "points_possible": 0}, "incomplete", None, "incomplete"),
        ("Pass", {"grading_type": "letter_grade"}, "Pass", None, "Pass"), ("pass", {"points_possible": 0}, 0, 0.0, "0"), ("Fail", {"grading_type": "pass_fail"}, 0, 0.0, "incomplete")])
    def test_as_canvas_reads_and_shows_it(self, course, posted, settings, value, score, grade):
        lab = course.get_assignments()[0]
        lab.edit(settings)
        assert to_value(lab, posted) == value and to_grade(lab, value) == (score, grade)


class TestGoogle:
    @pytest.mark.parametrize("status, error", [(429, {}), (403, {"errors": [{"reason": "userRateLimitExceeded"}]})])
    def test_too_many_requests(self, fake, course, status, error):
        refused = [fake.response(status, {"error": {"code": status, "message": "Quota exceeded", **error}})] * 2
        request = fake.request
        fake.request = lambda *args, **kwargs: refused.pop() if refused else request(*args, **kwargs)
        post(course, "Lab 1", {"ann": 1})
        assert scores(course)["Ann Ames"]["Lab 1"] == 1 and fake.slept == list(google.TOO_MANY[:2])

    def test_too_many_requests_for_too_long(self, fake, course):
        fake.denied = {"GET": (429, "Quota exceeded")}
        result = run(list_students, course)
        assert result.exit_code == 1 and "Quota exceeded" in result.output and fake.slept == list(google.TOO_MANY)

    def test_gradebook_is_deleted(self, fake, course):
        fake.sheets.clear()
        result = run(list_students, course)
        assert result.exit_code == 1 and "gone" in result.output

    def test_tab_is_deleted(self, fake, course):
        del fake.sheets[course.settings["gradebook"]][COMMENTS]
        result = run(list_students, course)
        assert result.exit_code == 1 and "no Comments any more" in result.output

    def test_nothing_is_left_if_the_tabs_can_not_be_made(self, fake, tmp_path):
        fake.denied = {"POST .*batchUpdate": (500, "oops")}
        course = LocalCourse(7, tmp_path / "course")
        assert run(sync, course, "--no-dryrun").exit_code == 1 and not fake.files

    def test_connect(self, monkeypatch):
        monkeypatch.undo()
        monkeypatch.setattr(google, "saved_login", lambda: None)
        with pytest.raises(google.GoogleError, match="help-me-setup"):
            google.connect(["files"])
        monkeypatch.setattr(google, "saved_login", lambda: "session")
        monkeypatch.setattr(google, "granted", lambda session, services: ["files"])
        assert google.connect(["files"]).session == "session"
        with pytest.raises(google.GoogleError, match="gmail"):
            google.connect(["files", "gmail"])


def test_a_semester(github, uncanvas, fake, tmp_path):  # noqa: F811
    """the program itself, with what it keeps on GitHub and at Google"""
    def read(name):
        return read_yaml(github.text("school/cs-1", name), name)

    def run(*args):
        code, output = uncanvas(*args)
        assert code == 0, output
        return output
    assert "uncanvas-sak sync" in run(*CREATE, "--section", "A", "--no-dryrun")
    assert "would make a gradebook" in run("sync", "CS 1") and not fake.files and not fake.calendars
    run("sync", "CS 1", "--no-dryrun")
    (gradebook,), (calendar,) = fake.files, fake.calendars
    assert (read("course.yml")["gradebook"], read("course.yml")["calendar"]) == (gradebook, calendar)
    run(*write_content(tmp_path / "content", {
        "assignments/a.md": "title: Lab\npoints: 10\npublished: true\ndue: 2026-02-01-23:59\n\nx\n"}))
    assert [event["summary"] for event in fake.events[calendar].values()] == ["Lab"]  # without a sync
    roster = fake.sheets[gradebook][ROSTER]
    for column, value in enumerate(["Ann Ames", "ann@school.test", "ann", "0123", "A"]):
        roster.cells[1, column] = value
    run("sync", "CS 1", "--share", "--no-dryrun")
    (tmp_path / "grades.csv").write_text("id,grade\n0123,9\n")
    commits = git(github.path("school/cs-1"), "rev-list", "--count", "main")
    output = run("upload-assignment-grades", "CS 1", "Lab", "--file", str(tmp_path / "grades.csv"), "--id", "0", "--grade", "1", "--no-dryrun")
    assert "updated the sheets of 1 students" in output
    assert git(github.path("school/cs-1"), "rev-list", "--count", "main") == commits  # grades are not in the repo
    assert run("list-grades", "CS 1", "Lab") == "ann\tAnn Ames\t9\n"
    assert student_sheets(fake)["Ann Ames"][4][4] == 9 and who_sees(fake) == {"Ann Ames": ["ann@school.test"]}
    assert "ann@school.test" not in git(github.path("school/cs-1"), "log", "-p", "main")


def calculate(directory, rows):
    """Return what a real spreadsheet program makes of the formulas"""
    def cell(value):
        if value is None:
            return "<table:table-cell/>"
        if isinstance(value, str) and value.startswith("="):
            return f"<table:table-cell table:formula={quoteattr('msoxl:' + value)}/>"
        if isinstance(value, str):
            return f'<table:table-cell office:value-type="string"><text:p>{value}</text:p></table:table-cell>'
        return f'<table:table-cell office:value-type="float" office:value="{value}"/>'
    namespaces = " ".join(f'xmlns:{name}="urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"' for name in ("office", "table", "text"))
    lines = "".join(f"<table:table-row>{''.join(map(cell, row))}</table:table-row>" for row in rows)
    (directory / "a.fods").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><office:document {namespaces} xmlns:msoxl="http://schemas.microsoft.com/office/excel/formula" '
        f'office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.spreadsheet"><office:body><office:spreadsheet>'
        f'<table:table table:name="A">{lines}</table:table></office:spreadsheet></office:body></office:document>')
    subprocess.run(["soffice", f"-env:UserInstallation=file://{directory}/profile", "--headless", "--convert-to", "csv",
                    "--outdir", str(directory), str(directory / "a.fods")], capture_output=True, timeout=120, check=True)
    with open(directory / "a.csv", newline="") as fd:
        return list(csv.reader(fd))


@pytest.mark.skipif(not shutil.which("soffice"), reason="there is no spreadsheet program to try the formulas with")
@pytest.mark.parametrize("weighted", [False, True])
def test_formulas(tmp_path, weighted):
    """the totals are the ones of canvas"""
    chance = random.Random(1)
    rows, expected = [], []
    for _ in range(60):  # courses, below each other. each has its own header
        assignments = []
        groups = {id: chance.choice([0, 10, 25, 40, 62.5]) if weighted else None for id in (101, 102, 103)}
        for _ in range(chance.randint(1, 6)):
            group = chance.choice(list(groups))
            assignments.append(chance.choice([None, *[(group, groups[group], chance.choice([0, 5, 10, 12.5]))] * 4]))
        # formulas have the header at the top of the sheet, so they are moved
        top = len(rows)
        header = [[None] * (5 + len(assignments)) for _ in range(FIRST_STUDENT)]
        for column, assignment in enumerate(assignments, 5):
            header[IDS][column] = column
            header[POINTS][column] = assignment[2] if assignment else 3
            header[COUNTS][column] = assignment and assignment[0]
        rows += header
        for _ in range(4):
            scores = [chance.choice([None, None, "A-", 0, *(round(chance.uniform(0, 12), 1) for _ in range(5))]) for _ in assignments]
            last = 4 + len(assignments)
            split = chance.randint(5, last)  # as if there was a total between them
            spans = [(5, last)] if split == last else [(5, split), (split + 1, last)]
            totals = [re.sub(r"(\$[A-Z]+\$?)(\d+)", lambda m: f"{m[1]}{int(m[2]) + top}", total(
                len(rows) - top, spans, {id: weight or 0 for id, weight in groups.items()}, is_final)) for is_final in (False, True)]
            rows.append([None, None, None, *totals, *scores])
            expected.append((len(rows) - 1, canvas_scores(assignments, scores, any(groups.values())), assignments, scores))
    calculated = calculate(tmp_path, rows)
    assert len(expected) == 240 and len({tuple(totals) for _, totals, *_ in expected}) > 100
    for row, totals, assignments, scores in expected:
        found = [float(value) if value else None for value in calculated[row][3:5]]
        assert found == pytest.approx(totals, abs=0.011), (assignments, scores, rows[row][3:5])


def test_column_names():
    assert [column_name(column) for column in (0, 25, 26, 51, 52, 701, 702)] == ["A", "Z", "AA", "AZ", "BA", "ZZ", "AAA"]
