"""The gradebook of uncanvas-sak. Google is a fake, and the students are made up"""

import csv
import random
import shutil
import subprocess
from types import SimpleNamespace
from xml.sax.saxutils import quoteattr

import pytest

from canvas_sak.commands.collect_reference_info import collect_reference_info
from canvas_sak.commands.derive_assignment_score import derive_assignment_score
from canvas_sak.commands.export_letter_grade import export_letter_grade
from canvas_sak.commands.list_grades import list_grades
from canvas_sak.commands.list_students import list_students
from canvas_sak.commands.set_letter_grade import set_letter_grade
from canvas_sak.commands.upload_assignment_grades import upload_assignment_grades
from canvas_sak import host
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import CourseError
from canvas_sak.uncanvas.gradebook import (COMMENTS, COUNTS, FIRST_STUDENT, GRADES, IDS, POINTS, ROSTER, RUBRIC_SCORES,
                                           column_name, to_grade, to_value, total)
from canvas_sak.uncanvas.sync import sync
from canvas_sak.uncanvas_sak import Uncanvas
from tests import fake_course
from tests.fake_google import FakeGoogle, canvas_scores
from tests.local_course import LocalCourse

ROSTER_ROWS = [["Ann Ames", "Ann@school.test", "ann", "012345678", "Section A", ""],
               ["Bob Bell", "bob@school.test", "bob", "012345679", "Section B", "Student"],
               ["=Cy(1)", "cy@school.test", "", "", "", "student"],
               ["Tess Tate", "tess@school.test", "tess", "", "Section A", "TA"]]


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
def course(fake, tmp_path):
    """has a gradebook with the students above, and two assignments"""
    course = LocalCourse(7, tmp_path / "course", groups=("Labs", "Exams"), sections=["Section A", "Section B"])
    course.checkout = SimpleNamespace(save=lambda course, message: saved.append(message))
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


def post(course, name, grades, comment=None):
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
        assert fake.sheets[id][ROSTER].table() == [["Name", "Email", "Login", "Student ID", "Section", "Role"]]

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

    def test_the_repo_can_not_be_saved(self, fake, tmp_path):
        """nobody would find the sheet again"""
        def save(course, message):
            raise CourseError("no network")
        course = LocalCourse(7, tmp_path / "course")
        course.checkout = SimpleNamespace(save=save)
        assert run(sync, course, "--no-dryrun").exit_code == 1 and not fake.files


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
        fill(course, ROSTER, [["a", "b", "c", "d", "e", "f", "g"]], 0)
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
        ("complete", {"grading_type": "pass_fail"}, 10, 10.0, "complete"), ("Fail", {"grading_type": "pass_fail"}, 0, 0.0, "incomplete")])
    def test_as_canvas_reads_and_shows_it(self, course, posted, settings, value, score, grade):
        lab = course.get_assignments()[0]
        lab.edit(settings)
        assert to_value(lab, posted) == value and to_grade(lab, value) == (score, grade)


class TestGoogle:
    def test_too_many_requests(self, fake, course):
        refused = [fake.response(429, {"error": {"code": 429, "message": "Quota exceeded"}})] * 2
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
        # formulas look for the header at the top of the sheet, so this moves them
        top = len(rows)
        header = [[None] * (5 + len(assignments)) for _ in range(FIRST_STUDENT)]
        for column, assignment in enumerate(assignments, 5):
            header[IDS][column] = column
            header[POINTS][column] = assignment[2] if assignment else 3
            header[COUNTS][column] = assignment and assignment[0]
        rows += header
        for _ in range(4):
            scores = [chance.choice([None, None, "A-", 0, *(round(chance.uniform(0, 12), 1) for _ in range(5))]) for _ in assignments]
            weights = {a[0]: a[1] or 0 for a in assignments if a}
            totals = []
            for is_final in False, True:
                formula = total(len(rows) - top, 5, 4 + len(assignments), weights, is_final)
                for name in (COUNTS, POINTS, len(rows) - top):  # the rows, from the last one
                    dollar = "" if name == len(rows) - top else "$"
                    for column in {column_name(5), column_name(4 + len(assignments))}:
                        formula = formula.replace(f"${column}{dollar}{name + 1}:", f"${column}{dollar}@{name + top + 1}:")
                        for end in ",)*=><+":
                            formula = formula.replace(f":${column}{dollar}{name + 1}{end}", f":${column}{dollar}@{name + top + 1}{end}")
                totals.append(formula.replace("@", ""))
            rows.append([None, None, None, *totals, *scores])
            expected.append((len(rows) - 1, canvas_scores(assignments, scores), assignments, scores))
    calculated = calculate(tmp_path, rows)
    assert len(expected) == 240 and len({tuple(totals) for _, totals, *_ in expected}) > 100
    for row, totals, assignments, scores in expected:
        found = [float(value) if value else None for value in calculated[row][3:5]]
        assert found == pytest.approx(totals, abs=0.011), (assignments, scores, rows[row][3:5])


def test_column_names():
    assert [column_name(column) for column in (0, 25, 26, 51, 52, 701, 702)] == ["A", "Z", "AA", "AZ", "BA", "ZZ", "AAA"]
