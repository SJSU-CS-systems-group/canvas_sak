"""The scores of quizzes: from a form of the fake Google into the gradebook"""
# ruff: noqa: F811, the fixtures have the names of the parameters

import re

import pytest

from canvas_sak.commands.quiz import quiz as quiz_command
from canvas_sak.commands.set_fudge_points import set_fudge_points
from canvas_sak.commands.update_quiz import update_quiz
from canvas_sak.uncanvas.course import CourseError
from canvas_sak.uncanvas.gradebook import GRADES, QUIZ_SCORES, ROSTER
from canvas_sak.uncanvas.sync import sync
from tests.test_quiz_to_text2qti import equal, question
from tests.test_uncanvas_gradebook import command, course, fake, run, scores  # noqa: F401, two are fixtures
from tests.test_uncanvas_quizzes import CHOICE, form_of, package, upload  # noqa: F401, one is a fixture

ANN, BOB, CY, TESS = "Ann@school.test", "bob@school.test", "cy@school.test", "tess@school.test"
RIGHT, WRONG = "sockets", "bind"
SHORT = question("short_answer_question", "<p>What is DNS?</p>", condition=equal("domain name system"), points="3.0")
ESSAY = question("essay_question", "<p>Explain it.</p>", points="5.0")


@pytest.fixture
def make(course, package):
    """Returns a function that makes a quiz that is open"""
    def make(*items, edit=None, **settings):
        assignment, _ = upload(course, package(*items, **{"allowed_attempts": "-1", **settings}))
        assignment.edit({"published": True, **(edit or {})})
        update(course)
        return assignment
    return make


def update(course, *args):
    """Run sync. the preview must say what then happens, and change nothing"""
    before = [dict(course.tab(number).cells) for number in (GRADES, QUIZ_SCORES)]
    preview = run(sync, course)
    assert preview.exit_code == 0 and before == [course.tab(number).cells for number in (GRADES, QUIZ_SCORES)], preview.output
    assert not course.gradebook.is_changed()
    result = command(course, sync, "--no-dryrun", *args)
    assert result.exit_code == 0, result.output
    for would, did in ("would put", "put"), ("would take back", "took back"), ("would note", "noted"):
        pattern = r"\b{} (?:new answers of )?\d+ \w+ (?:of|to)\b"
        assert re.findall(pattern.format(would), preview.output) == [
            line.replace(did, would, 1) for line in re.findall(pattern.format(did), result.output)]
    return result.output


def column(course, name="Week 1"):
    """Return {name of the student: what is in the gradebook}"""
    return {student.partition(" ")[0]: values[name] for student, values in scores(course).items()}


def rows(course):
    """Return {(email, name of the column): value} of the tab with the scores"""
    names, *lines = course.tab(QUIZ_SCORES).table() or [[]]
    return {(line[0], name): value for line in lines for name, value in zip(names, line)}


class TestSync:
    def test_scores(self, fake, course, make):
        quiz = make(CHOICE, SHORT)
        id = quiz.form["id"]
        assert column(course) == {"Ann": None, "Bob": None, "=Cy(1)": None}
        fake.answer(id, ANN, "2026-09-02T10:00:00Z", RIGHT, "dns?")
        fake.answer(id, BOB, "2026-09-02T10:00:00.5Z", WRONG, None)
        output = update(course)
        assert "put 2 scores of Week 1 in the gradebook" in output
        assert column(course) == {"Ann": 2, "Bob": 0, "=Cy(1)": None}
        assert rows(course)[ANN.lower(), "Score"] == 2 and rows(course)[ANN.lower(), "Answers"] == 1
        calls = len(fake.calls)
        assert "scores of" not in update(course) and not any("batchUpdate" in url for _, url, *_ in fake.calls[calls:])

    def test_points_that_are_not_whole(self, fake, course, make):
        quiz = make(CHOICE.replace(">2.0<", ">0.5<"), SHORT)
        assert quiz.form["scale"] == 2
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT, "DNS")
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", RIGHT, "domain name system")
        update(course)
        assert column(course) == {"Ann": 0.5, "Bob": 3.5, "=Cy(1)": None}

    @pytest.mark.parametrize("policy, attempts, expected", [
        ("", "-1", 5), ("keep_highest", "-1", 5), ("keep_latest", "-1", 2), ("keep_average", "-1", 2.33), ("keep_highest", "1", 0),
        ("keep_latest", "2", 5), ("keep_average", "2", 2.5)])
    def test_more_than_one_answer(self, fake, course, make, policy, attempts, expected):
        """Google lets them answer as often as they want, and doesn't say which one comes first"""
        quiz = make(CHOICE, SHORT, scoring_policy=policy, allowed_attempts=attempts)
        for time, *texts in (("2026-09-02T12:00:00Z", RIGHT, None), ("2026-09-02T10:00:00Z", WRONG, "x"), ("2026-09-02T11:00:00Z", RIGHT, "domain name system")):
            fake.answer(quiz.form["id"], ANN, time, *texts)
        output = update(course)
        assert column(course)["Ann"] == expected
        assert ("ann@school.test answered Week 1 more often than the" in output) == (attempts != "-1")

    def test_who_does_not_count(self, fake, course, make):
        quiz = make(CHOICE, edit={"due_at": "2026-09-03T00:00:00Z", "lock_at": "2026-09-04T00:00:00Z"})
        form_of(fake, quiz).update(published=True, accepting=True, permissions=[{"type": "anyone", "view": "published"}])
        for email, time in (ANN, "2026-09-03T10:00:00Z"), (BOB, "2026-09-04T00:00:01Z"), (TESS, "2026-09-02T10:00:00Z"), ("x@other.test", "2026-09-02T10:00:00Z"):
            fake.answer(quiz.form["id"], email, time, RIGHT)
        output = update(course)
        assert column(course) == {"Ann": 2, "Bob": None, "=Cy(1)": None}
        assert "Week 1 was handed in after the deadline, which doesn't count: bob@school.test" in output
        assert "not in the Roster as students: tess@school.test, x@other.test" in output

    def test_to_grade_by_hand(self, fake, course, make):
        """Google reports nothing for it, and also for 0 points"""
        quiz = make(CHOICE, ESSAY)
        id = quiz.form["id"]
        for email, text in (ANN, "because"), (BOB, None), (CY, "so"):
            fake.answer(id, email, "2026-09-02T10:00:00Z", RIGHT, text)
        output = update(course)
        assert column(course) == {"Ann": None, "Bob": 2, "=Cy(1)": None}
        assert "ann@school.test, cy@school.test" in output and f"https://docs.google.com/forms/d/{id}/edit#responses" in output and "feedback" in output
        fake.grade(id, ANN, 1, 4)
        fake.grade(id, CY, 1, 0, "this is wrong")
        output = update(course)
        assert column(course) == {"Ann": 6, "Bob": 2, "=Cy(1)": 2} and "feedback" not in output

    def test_grade_that_changes_later(self, fake, course, make):
        """as if somebody adds a right answer in the form"""
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "the DNS")
        update(course)
        fake.grade(quiz.form["id"], ANN, 0, 3)
        update(course)
        assert column(course)["Ann"] == 3

    def test_changed_by_hand(self, fake, course, make):
        """a grade that somebody typed in the gradebook is not replaced, until they delete it"""
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "DNS")
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", "DNS")
        update(course)
        names = course.tab(GRADES).table()[0]
        course.tab(GRADES).cells[5, names.index("Week 1")] = 2.5
        output = update(course)
        assert column(course)["Ann"] == 2.5 and "changed by hand" in output and "ann@school.test" in output and "bob@school.test" not in output
        fake.grade(quiz.form["id"], ANN, 0, 1)
        update(course)
        assert column(course)["Ann"] == 2.5
        del course.tab(GRADES).cells[5, names.index("Week 1")]
        assert "changed by hand" not in update(course) and column(course)["Ann"] == 1

    def test_changed_by_hand_to_what_the_form_gives_later(self, fake, course, make):
        """it is still the one that somebody typed"""
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "DNS")
        update(course)
        course.tab(GRADES).cells[5, course.tab(GRADES).table()[0].index("Week 1")] = 2
        for score, is_said in (2, False), (3, True):
            fake.grade(quiz.form["id"], ANN, 0, score)
            assert ("changed by hand" in update(course)) == is_said and column(course)["Ann"] == 2

    @pytest.mark.parametrize("policy, first, second", [("keep_highest", 6, 6), ("keep_latest", None, 3), ("keep_average", None, 4.5)])
    @pytest.mark.parametrize("is_between", [True, False])
    def test_next_attempt_that_is_not_graded(self, fake, course, make, policy, first, second, is_between):
        """the same, whether sync ran between the attempts or not"""
        quiz = make(CHOICE, ESSAY, scoring_policy=policy)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT, "why")
        fake.grade(quiz.form["id"], ANN, 1, 4)
        if is_between:
            update(course)
            assert column(course)["Ann"] == 6
        fake.answer(quiz.form["id"], ANN, "2026-09-02T11:00:00Z", RIGHT, "because")
        output = update(course)
        assert column(course)["Ann"] == first and "somebody has to grade the answers to Week 1 of ann@school.test" in output
        assert ("took back 1 scores of Week 1" in output) == (is_between and first is None)
        fake.grade(quiz.form["id"], ANN, 1, 1)
        assert "has to grade" not in update(course) and column(course)["Ann"] == second

    def test_by_hand_while_it_is_not_graded(self, fake, course, make):
        quiz = make(ESSAY, scoring_policy="keep_latest")
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "why")
        update(course)
        course.tab(GRADES).cells[5, course.tab(GRADES).table()[0].index("Week 1")] = 2
        update(course)
        assert column(course)["Ann"] == 2

    @pytest.mark.parametrize("type, expected", [("graded_survey", 4), ("survey", None), ("practice_quiz", None)])
    def test_types(self, fake, course, make, type, expected):
        """everybody who answers a survey gets all of the points"""
        quiz = make(SHORT, ESSAY, quiz_type=type, points_possible="4.0")
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", None, "why")
        output = update(course)
        assert scores(course)["Ann Ames"].get("Week 1") == expected and "feedback" not in output

    def test_survey_that_has_no_points(self, fake, course, make):
        quiz = make(ESSAY, quiz_type="graded_survey")
        quiz.edit({"points_possible": None})
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "why")
        assert "has to grade" not in update(course) and column(course)["Ann"] == 0

    @pytest.mark.parametrize("how", ["deleted", "late"])
    def test_answer_that_does_not_count_any_more(self, fake, course, make, how):
        """if somebody empties the form, the grades must not get lost"""
        quiz = make(CHOICE)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT)
        fake.answer(quiz.form["id"], BOB, "2026-09-01T10:00:00Z", RIGHT)
        assert "no answer that counts" not in update(course)
        if how == "deleted":
            form_of(fake, quiz)["responses"].clear()
        else:
            quiz.edit({"lock_at": "2026-09-02T00:00:00Z"})
        output = update(course)
        who = "ann@school.test" + (", bob@school.test" if how == "deleted" else "")
        assert f"these have a score for Week 1, but no answer that counts any more: {who}. it stays" in output and column(course) == {"Ann": 2, "Bob": 2, "=Cy(1)": None}
        place = 5, course.tab(GRADES).table()[0].index("Week 1")
        course.tab(GRADES).cells[place] = 0  # somebody decides what it is
        assert "any more: ann@school.test" not in update(course) and column(course)["Ann"] == 0
        del course.tab(GRADES).cells[place]
        assert "any more: ann@school.test" not in update(course) and column(course)["Ann"] is None

    def test_survey_that_becomes_a_quiz(self, fake, course, make):
        """its questions have no points yet"""
        quiz = make(SHORT, quiz_type="graded_survey", points_possible="4.0")
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "domain name system")
        update(course)
        output = run(update_quiz, course, "Week", "--quiz-type", "assignment").output
        assert "its questions have no points" in output
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", "domain name system")
        assert "its questions have no points" in update(course) and column(course) == {"Ann": 4, "Bob": None, "=Cy(1)": None}
        command(course, set_fudge_points, "Week", "1", "--no-dryrun")
        assert column(course) == {"Ann": 5, "Bob": None, "=Cy(1)": None}
        form_of(fake, quiz)["items"][0]["questionItem"]["question"]["grading"]["pointValue"] = 3
        for email in ANN, BOB:
            fake.grade(quiz.form["id"], email, 0, 3)
        assert "no points" not in update(course) and column(course) == {"Ann": 4, "Bob": 4, "=Cy(1)": None}

    def test_who_left_the_course(self, fake, course, make):
        quiz = make(CHOICE)
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", RIGHT)
        update(course)
        for place in range(6):
            course.tab(ROSTER).cells.pop((2, place), None)
        output = update(course)
        assert "these have grades or comments, but are not students in the Roster: bob@school.test" in output and column(course)["Bob"] == 2

    def test_gradebook_that_has_no_tab_for_them(self, fake, course, make):
        """an older version made it"""
        quiz = make(CHOICE)
        del fake.sheets[course.settings["gradebook"]][QUIZ_SCORES]
        assert run(sync, course, "--no-dryrun").exit_code == 0 and QUIZ_SCORES not in fake.sheets[course.settings["gradebook"]]
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT)
        assert run(sync, course).exit_code == 0 and QUIZ_SCORES not in fake.sheets[course.settings["gradebook"]]
        assert command(course, sync, "--no-dryrun").exit_code == 0
        assert column(course)["Ann"] == 2 and rows(course)[ANN.lower(), "Score"] == 2 and course.tab(QUIZ_SCORES).table()[0][0] == "Email"

    def test_sheets_of_the_students(self, fake, course, make):
        quiz = make(CHOICE)
        update(course, "--share")
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT)
        update(course)
        sheet = next(fake.sheets[id][1].table() for id, file in fake.files.items() if file["name"].endswith("grades of Ann Ames"))
        assert any("Week 1" in row and 2 in row for row in sheet)

    def test_formula_that_somebody_typed(self, fake, course, make):
        """also if it gives the same number, or nothing"""
        quiz = make(SHORT)
        for email in ANN, BOB:
            fake.answer(quiz.form["id"], email, "2026-09-02T10:00:00Z", "DNS")
            fake.grade(quiz.form["id"], email, 0, 2)
        update(course)
        place = course.tab(GRADES).table()[0].index("Week 1")
        formulas = {(5, place): {"formulaValue": "=1+1", "value": 2}, (6, place): {"formulaValue": '=""', "value": ""}}
        course.tab(GRADES).cells.update(formulas)
        for email in ANN, BOB:
            fake.grade(quiz.form["id"], email, 0, 3)
        assert "changed by hand" in update(course) and {cell: course.tab(GRADES).cells[cell] for cell in formulas} == formulas

    def test_preview_of_an_answer_without_a_score(self, fake, course, make):
        quiz = make(ESSAY)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "why")
        assert "would note new answers of 1 students to Week 1" in run(sync, course).output
        assert "noted new answers of 1 students to Week 1" in update(course) and "new answers" not in update(course)

    @pytest.mark.parametrize("value", ["one", True])
    def test_mistake_in_the_fudge_points(self, fake, course, make, value):
        quiz = make(CHOICE)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT)
        update(course)
        course.tab(QUIZ_SCORES).cells[1, course.tab(QUIZ_SCORES).table()[0].index("Fudge points")] = value
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and f"row 2 of Quiz scores in the gradebook has Fudge points that are not a number: {value}" in result.output

    def test_grading_type(self, fake, course, make):
        """somebody decides that it doesn't count, with update-assignment"""
        quiz = make(CHOICE)
        quiz.edit({"grading_type": "not_graded"})
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT)
        assert "scores of" not in update(course) and column(course)["Ann"] is None

    def test_not_published_any_more(self, fake, course, make):
        quiz = make(CHOICE)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT)
        quiz.edit({"published": False})
        assert "scores of" not in update(course)

    def test_form_that_is_gone(self, fake, course, make):
        quiz = make(CHOICE)
        del fake.files[quiz.form["id"]]
        assert "the form of the quiz Week 1 is gone" in update(course)


class TestFudgePoints:
    def test_set(self, fake, course, make):
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "DNS")
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", "domain name system")
        update(course)
        assert "ann@school.test 0" in run(set_fudge_points, course, "Week").output
        assert "would update fudge points for ann@school.test from 0 to 1.5" in command(course, set_fudge_points, "Week", "1.5").output
        assert column(course) == {"Ann": 0, "Bob": 3, "=Cy(1)": None}
        command(course, set_fudge_points, "Week", "1.5", "--no-dryrun")
        assert column(course) == {"Ann": 1.5, "Bob": 4.5, "=Cy(1)": None}
        assert "ann@school.test 1.5" in run(set_fudge_points, course, "Week").output
        # they stay when the score changes, and nobody gets less by mistake
        fake.grade(quiz.form["id"], ANN, 0, 1)
        update(course)
        assert column(course)["Ann"] == 2.5
        assert "skipping ann@school.test with 1.5 points" in command(course, set_fudge_points, "Week", "1", "--no-dryrun").output
        command(course, set_fudge_points, "Week", "0", "--no-dryrun", "--decrease")
        assert column(course) == {"Ann": 1, "Bob": 3, "=Cy(1)": None}

    def test_changed_at_the_same_time(self, fake, course, make):
        """in the sheet, after sync read it, and before it saves"""
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "DNS")
        update(course)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T11:00:00Z", "DNS")
        course.__dict__.pop("_gradebook", None)
        for submission in course.get_quizzes()[0].get_submissions():
            submission.put()
        place = 1, course.tab(QUIZ_SCORES).table()[0].index("Fudge points")
        course.tab(QUIZ_SCORES).cells[place] = 2
        with pytest.raises(CourseError, match="somebody changed the fudge points of ann@school.test for Week 1 at the same time, so nothing was saved"):
            course.gradebook.save()
        assert course.tab(QUIZ_SCORES).cells[place] == 2
        update(course)
        assert column(course)["Ann"] == 2

    def test_formula_at_the_same_time(self, fake, course, make):
        """it gives the same number as the grade that it replaces"""
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "domain name system")
        update(course)
        fake.grade(quiz.form["id"], ANN, 0, 1)
        course.__dict__.pop("_gradebook", None)
        for submission in course.get_quizzes()[0].get_submissions():
            submission.put()
        place, formula = (5, course.tab(GRADES).table()[0].index("Week 1")), {"formulaValue": "=1+2", "value": 3}
        course.tab(GRADES).cells[place] = formula
        with pytest.raises(CourseError, match="somebody changed the grade of ann@school.test for Week 1 at the same time"):
            course.gradebook.save()
        assert course.tab(GRADES).cells[place] == formula

    def test_before_sync(self, fake, course, make):
        """the score goes into the gradebook with them"""
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", "domain name system")
        command(course, set_fudge_points, "Week", "1", "--no-dryrun")
        assert column(course)["Bob"] == 4

    def test_not_graded_yet(self, fake, course, make):
        quiz = make(ESSAY)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "why")
        command(course, set_fudge_points, "Week", "1", "--no-dryrun")
        assert column(course)["Ann"] is None and rows(course)[ANN.lower(), "Fudge points"] == 1
        fake.grade(quiz.form["id"], ANN, 0, 2)
        update(course)
        assert column(course)["Ann"] == 3

    @pytest.mark.parametrize("changes", [{"published": False}, {"grading_type": "not_graded"}])
    def test_quiz_that_does_not_count(self, fake, course, make, changes):
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", "domain name system")
        quiz.edit(changes)
        output = command(course, set_fudge_points, "Week", "1", "--no-dryrun").output
        assert column(course)["Bob"] is None and rows(course)[BOB, "Fudge points"] == 1 and "not published, or not graded" in output
        quiz.edit({"published": True, "grading_type": "points"})
        update(course)
        assert column(course)["Bob"] == 4

    def test_grade_that_was_changed_by_hand(self, fake, course, make):
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "DNS")
        update(course)
        course.tab(GRADES).cells[5, course.tab(GRADES).table()[0].index("Week 1")] = 2
        output = command(course, set_fudge_points, "Week", "1", "--no-dryrun").output
        assert column(course)["Ann"] == 2 and "changed by hand" in output


class TestQuiz:
    def test_answers(self, fake, course, make):
        quiz = make(CHOICE, question("multiple_answers_question", "<p>Which?</p>", ["x", "y", "z"], equal(0, 2)), ESSAY)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", WRONG, None, "first")
        fake.answer(quiz.form["id"], ANN, "2026-09-02T11:00:00Z", RIGHT, ["x", "z"], "second\nline")
        fake.answer(quiz.form["id"], BOB, "2026-09-02T10:00:00Z", WRONG, None, None)
        result = run(quiz_command, course, "Week", "--for-student", "ann")
        assert "    1 00:00 Ann Ames sockets" in result.output and "    2 00:00 Ann Ames x, z" in result.output
        assert "    3 00:00 Ann Ames second line" in result.output and "first" not in result.output and "Bob" not in result.output
        assert "1 00:00 Bob Bell bind Which call makes a socket?" in run(quiz_command, course, "Week", "--show-question").output

    def test_question_that_was_deleted(self, fake, course, make):
        """Google still has the answers to it"""
        quiz = make(CHOICE, ESSAY)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", RIGHT, "why")
        del form_of(fake, quiz)["items"][0]
        result = run(quiz_command, course, "Week")
        assert result.exit_code == 0 and "    1 00:00 Ann Ames why" in result.output and RIGHT not in result.output

    def test_nobody(self, course, make):
        make(CHOICE)
        assert run(quiz_command, course, "Week").exit_code == 0

    def test_no_form(self, course):
        course.create_quiz({"title": "Later", "description": ""})
        result = run(quiz_command, course, "Later")
        assert result.exit_code == 1 and "Later has no form" in str(result.output)


class TestUpdateQuiz:
    def test_shown(self, course, make):
        make(CHOICE, SHORT, quiz_type="assignment", allowed_attempts="2")
        output = run(update_quiz, course, "Week").output
        for line in "Points Possible: 5", "Allowed Attempts: 2", "Quiz Type: assignment", "Time Limit: None", "Published: True", "Question Count: 2":
            assert line in output, output

    def test_attempts(self, fake, course, make):
        quiz = make(CHOICE)
        for time, text in ("2026-09-02T10:00:00Z", WRONG), ("2026-09-02T11:00:00Z", RIGHT):
            fake.answer(quiz.form["id"], ANN, time, text)
        update(course)
        assert column(course)["Ann"] == 2
        assert "Limit to 1 response" in run(update_quiz, course, "Week", "--attempts", "1").output
        update(course)
        assert column(course)["Ann"] == 0
        assert "can answer a form as often" not in run(update_quiz, course, "Week", "--attempts", "-1").output

    @pytest.mark.parametrize("args, is_warned", [
        (["--view-responses", "never"], True), (["--view-responses", "once"], True), (["--hide-correct-answers"], True),
        (["--view-responses", "always"], False), (["--show-correct-answers"], False), ([], False)])
    def test_what_students_can_see(self, course, make, args, is_warned):
        quiz = make(CHOICE)
        output = run(update_quiz, course, "Week", *args).output
        assert ("Release grades" in output and f"https://docs.google.com/forms/d/{quiz.form['id']}/edit" in output) == is_warned

    def test_type(self, fake, course, make):
        quiz = make(SHORT)
        fake.answer(quiz.form["id"], ANN, "2026-09-02T10:00:00Z", "DNS")
        update(course)
        run(update_quiz, course, "Week", "--quiz-type", "practice_quiz")
        assert quiz.grading_type == "not_graded"
        fake.grade(quiz.form["id"], ANN, 0, 3)
        update(course)
        assert column(course)["Ann"] == 0
        run(update_quiz, course, "Week", "--quiz-type", "graded_survey")
        update(course)
        assert quiz.grading_type == "points" and column(course)["Ann"] == 3

    def test_quiz_without_points(self, course, make):
        """the questions have some, but it would not count for anything"""
        quiz = make(SHORT, quiz_type="practice_quiz")
        quiz.edit({"points_possible": None})
        result = run(update_quiz, course, "Week", "--quiz-type", "assignment")
        assert result.exit_code == 0 and "has no points yet. give it some with update-assignment --points" in result.output

    def test_survey_without_points(self, course, make):
        quiz = make(SHORT, quiz_type="survey")
        output = run(update_quiz, course, "Week", "--quiz-type", "assignment").output
        assert quiz.points_possible is None and "update-assignment" in output and "--points" in output

    def test_form_that_is_gone(self, fake, course, make):
        quiz = make(SHORT, quiz_type="survey")
        del fake.files[quiz.form["id"]]
        result = run(update_quiz, course, "Week", "--quiz-type", "assignment")
        assert result.exit_code == 0 and "the form of the quiz Week 1 is gone" in result.output and course.get_quizzes()[0].quiz_type == "assignment"

    def test_quiz_without_a_form(self, course):
        course.create_quiz({"title": "Later", "description": ""})
        result = run(update_quiz, course, "Later", "--attempts", "2", "--hide-correct-answers")
        assert result.exit_code == 0 and "Allowed Attempts: 2" in result.output and "Points Possible: None" in result.output
