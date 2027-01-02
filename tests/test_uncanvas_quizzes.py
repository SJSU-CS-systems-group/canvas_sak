"""Quizzes with uncanvas-sak: each one is a form of the fake Google"""
# ruff: noqa: F811, the fixtures have the names of the parameters

import html
import json
import os
import subprocess
import sys
import zipfile

import pytest

from canvas_sak.commands.update_assignment import update_assignment
from canvas_sak.commands.upload_canvas_course import upload_course_content
from canvas_sak.commands.upload_qti_quiz import upload_qti_quiz
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import now
from canvas_sak.uncanvas.gradebook import ROSTER
from canvas_sak.uncanvas.quizzes import plain_text
from canvas_sak.uncanvas.site import Site
from canvas_sak.uncanvas.sync import sync
from tests.test_quiz_to_text2qti import equal, esc, number, question
from tests.test_uncanvas_gradebook import course, fake, fill, run  # noqa: F401, two are fixtures

LATER, PAST = "2999-01-01T00:00:00Z", "2026-01-01T00:00:00Z"
CHOICE = question("multiple_choice_question", "<p>Which call makes a <code>socket</code>?</p>", ["bind", "sockets", "listen"], equal(1), "2.0")


def group(pick, points, *items):
    return (f"<section ident='g'><selection_ordering><selection><selection_number>{pick}</selection_number><selection_extension>"
            f"<points_per_item>{points}</points_per_item></selection_extension></selection></selection_ordering>{''.join(items)}</section>")


@pytest.fixture
def package(tmp_path):
    """Returns a function that makes a file as canvas and text2qti do"""
    def package(*items, title="Week 1", dates="", banks=None, description="<p>read <b>chapter 1</b></p>", **settings):
        fields = "".join(f"<{name}>{value}</{name}>" for name, value in {"quiz_type": "assignment", "show_correct_answers": "true", **settings}.items())
        path = tmp_path / "quiz.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("imsmanifest.xml", "<manifest/>")
            z.writestr("g1/assessment_meta.xml", f"<quiz xmlns='http://canvas.instructure.com/xsd/cccv1p0'><title>{title}</title><description>"
                       f"{esc(description)}</description>{fields}<assignment>{dates}</assignment></quiz>")
            z.writestr("g1/g1.xml", f"<questestinterop><assessment ident='g1' title='{title}'><section ident='root_section'>{''.join(items)}"
                       "</section></assessment></questestinterop>")
            z.writestr("banks.xml", "<questestinterop>" + "".join(
                f"<objectbank ident='{name}'>{''.join(questions)}</objectbank>" for name, questions in (banks or {}).items()) + "</questestinterop>")
        return str(path)
    return package


def upload(course, path, code=0):
    """Returns the assignment of the quiz, and the output"""
    result = run(upload_qti_quiz, course, path)
    assert result.exit_code == code, result.output
    return course.get_assignments()[-1], result.output


def form_of(fake, assignment):
    return fake.files[assignment.form["id"]]


def site_of(course):
    """Return {path: html} as GitHub builds it, which has no other state than the repo"""
    site = Site(course.reopen(), now())
    site.build()
    return site.pages


def questions(fake, assignment):
    """[(title, what it asks)]"""
    return [(item["title"], item.get("questionItem", {}).get("question")) for item in form_of(fake, assignment)["items"]]


def state(fake, assignment):
    form = form_of(fake, assignment)
    return "open" if form["accepting"] else "closed" if form["published"] else "hidden"


class TestUpload:
    def test_what_is_made(self, fake, course, package):
        path = package(CHOICE, question("essay_question", "<p>Explain it.</p>", points="3.0"), dates=(
            "<unlock_at>2026-09-01T07:00:00</unlock_at><due_at>2026-09-08T07:00:00</due_at><lock_at></lock_at>"))
        assignment, output = upload(course, path)
        (quiz,) = course.get_quizzes()
        assert (assignment.name, assignment.points_possible, assignment.submission_types, assignment.published) == ("Week 1", 5, ["online_quiz"], False)
        assert (assignment.unlock_at, assignment.due_at, assignment.lock_at) == ("2026-09-01T07:00:00Z", "2026-09-08T07:00:00Z", None)
        assert (quiz.title, quiz.question_count, quiz.id) == ("Week 1", 2, assignment.quiz_id) and quiz.assignment is assignment
        form = form_of(fake, assignment)
        assert form["title"] == form["name"] == "Course 7: Week 1" and "read chapter 1" in form["description"]
        assert form["settings"] == {"emailCollectionType": "VERIFIED", "quizSettings": {"isQuiz": True}}
        assert form["items"][0]["title"] == "Which call makes a socket?"
        assert google.edit_url(assignment.form["id"]) in output and "sync" in output
        # only the user can see it
        assert state(fake, assignment) == "hidden" and [p["type"] for p in form["permissions"]] == ["user"]

    def test_closed_before_it_has_questions(self, fake, course, package):
        """a new form is open for everybody with the link, and students must not find a quiz early"""
        fake.calls.clear()
        upload(course, package(CHOICE))
        calls = [(url.rpartition(":")[2], json.dumps(body)) for method, url, body, _ in fake.calls if method == "POST" and "forms" in url]
        closed = next(i for i, (kind, body) in enumerate(calls) if kind == "setPublishSettings" and '"isPublished": false' in body)
        assert all("createItem" not in body for _, body in calls[:closed]) and "createItem" in calls[-1][1]

    def test_questions_are_not_in_the_repo(self, course, package):
        """not everybody who can see the repo of a course may see the answers"""
        upload(course, package(CHOICE, question("short_answer_question", "<p>What is DNS?</p>", condition=equal("domain name system"))))
        text = "".join(open(os.path.join(directory, name), encoding="utf-8").read() for directory, _, names in os.walk(course.directory) for name in names)
        assert "Week 1" in text and not [word for word in ("socket", "listen", "DNS", "domain") if word in text]

    def test_choices(self, fake, course, package):
        feedback = {"general_fb": "<p>see page 3</p>", "correct_fb": "<p>yes</p>", "general_incorrect_fb": "<p>no</p>"}
        assignment, _ = upload(course, package(
            question("multiple_choice_question", "<p>a</p>", ["x", "<b>y</b>"], equal(1), "2.0", feedback=feedback),
            question("multiple_answers_question", "<p>b</p>", ["x", "y", "z"], f"<and>{equal(0, 2)}<not>{equal(1)}</not></and>"),
            question("true_false_question", "<p>c</p>", ["True", "False"], equal(0)), shuffle_answers="true"))
        (_, one), (_, several), (_, true) = questions(fake, assignment)
        assert one["choiceQuestion"] == {"type": "RADIO", "options": [{"value": "x"}, {"value": "y"}], "shuffle": True}
        assert one["grading"] == {"pointValue": 2, "correctAnswers": {"answers": [{"value": "y"}]},
                                  "whenRight": {"text": "yes\nsee page 3"}, "whenWrong": {"text": "no\nsee page 3"}}
        assert several["choiceQuestion"]["type"] == "CHECKBOX" and several["grading"]["correctAnswers"]["answers"] == [{"value": "x"}, {"value": "z"}]
        assert true["choiceQuestion"]["shuffle"] is False

    def test_written_answers(self, fake, course, package):
        assignment, output = upload(course, package(
            question("short_answer_question", "<p>a</p>", condition=equal("dns", "domain  name system")),
            question("numerical_question", "<p>b</p>", condition=number("16.0", "16.0", "16.0")),
            question("numerical_question", "<p>c</p>", condition=number("3.14", "3.13", "3.15")),
            question("essay_question", "<p>d</p>", points="5", feedback={"general_fb": "<p>thanks</p>"}),
            question("text_only_question", "<p>read this</p><p>and that</p>")))
        keys = [q and [answer["value"] for answer in q["grading"].get("correctAnswers", {}).get("answers", [])] for _, q in questions(fake, assignment)]
        assert keys == [DNS, ["16", "16.0"], [], [], None]
        assert "question 2: Google compares numbers as text" in output
        essay, text = form_of(fake, assignment)["items"][3:]
        assert essay["questionItem"]["question"] == {"textQuestion": {"paragraph": True}, "questionId": essay["questionItem"]["question"]["questionId"],
                                                     "grading": {"pointValue": 5, "generalFeedback": {"text": "thanks"}}}
        assert text == {"title": "read this", "description": "and that", "textItem": {}}
        assert "question 3: you have to grade it in the form, because Google can't grade a range of numbers: 3.13 to 3.15" in output
        assert "question 4: you have to grade" in output and assignment.points_possible == 8

    @pytest.mark.parametrize("points, shown, scale", [(("0.5", "2.0"), [1, 4], 2), (("0.25", "1"), [1, 4], 4), (("1.0", "3.0"), [1, 3], 1), (("0.3", "0"), [3, 0], 10),
                                                       (("0.125", "0.2"), [5, 8], 40)])
    def test_parts_of_a_point(self, fake, course, package, points, shown, scale):
        """Google only has whole points"""
        assignment, output = upload(course, package(*(
            question("essay_question", "<p>a</p>", points=p) for p in points)))
        assert [q["grading"]["pointValue"] for _, q in questions(fake, assignment)] == shown
        assert assignment.points_possible == sum(map(float, points)) and assignment.form["scale"] == scale
        assert (f"{scale} times" in output) == (f"{scale} times" in form_of(fake, assignment)["description"]) == (scale > 1)

    @pytest.mark.parametrize("module", [{}, {"unlock_at": LATER}])
    def test_quiz_that_a_module_has_already(self, fake, course, package, module):
        """upload-course-content makes an empty quiz for it. as another quiz it would open before the module"""
        stub = course.create_quiz({"title": "Week 1", "description": ""})
        course.create_quiz({"title": "Week 2", "description": ""})
        course.create_module({"name": "One", **module}).create_module_item({"type": "Quiz", "content_id": stub.id, "title": "Week 1"})
        assignment, _ = upload(course, package(CHOICE))
        assert assignment.quiz_id == stub.id and len(course.get_quizzes()) == 2 and stub.question_count == 1
        assignment.edit({"published": True})
        run(sync, course, "--no-dryrun")
        assert state(fake, assignment) == ("hidden" if module else "open")
        # the next one with that title is another quiz, as in canvas
        assert upload(course, package(CHOICE))[0].quiz_id != stub.id

    @pytest.mark.parametrize("there, title, is_same", [
        ("Quiz 2 -- TCP", "Quiz 2 – TCP", True), ("Week 2:  Sockets", "Week 2: Sockets", True), ("the &quot;big&quot; one", "the “big” one", True),
        ("Ann's quiz", "Ann’s Quiz", True), ("Week 1", "Week 11", False), ("C", "C++", False)])
    def test_title_that_is_written_in_another_way(self, course, package, there, title, is_same):
        """text2qti changes it. a module has the one that somebody typed"""
        stub = course.create_quiz({"title": html.unescape(there), "description": ""})
        assignment, output = upload(course, package(CHOICE, title=title))
        assert (assignment.quiz_id == stub.id) == is_same and ("has no questions yet" in output) != is_same
        # the other files of the course have the title that was typed
        assert (assignment.name == html.unescape(there)) == is_same

    @pytest.mark.parametrize("item, is_same", [("Quiz 2 -- TCP", True), ("Quiz 3", False)])
    def test_module_that_comes_later(self, fake, course, package, tmp_path, item, is_same):
        """it must find the quiz that is there, or the quiz opens before the module"""
        assignment, _ = upload(course, package(CHOICE, title="Quiz 2 – TCP"))
        assignment.edit({"published": True})
        (tmp_path / "modules").write_text(f"# Week 2; unlock=2999-03-01-09:00\n  * {item}; Quiz\n")
        result = run(upload_course_content, course, "--modules", "--source", str(tmp_path), "--no-dryrun")
        assert result.exit_code == 0, result.output
        ((quiz,),) = [module.items for module in course.get_modules()]
        assert quiz.title == item and (quiz.content_id == assignment.quiz_id) == is_same and len(course.get_quizzes()) == (1 if is_same else 2)
        run(sync, course, "--no-dryrun")
        assert state(fake, assignment) == ("hidden" if is_same else "open")

    @pytest.mark.parametrize("content, text", [
        ('see <a href="$IMS-CC-FILEBASE$/data.csv">data.csv</a>', "a link to something in canvas"), ('see <a href="$WIKI_REFERENCE$/pages/a">a</a>', "a link to something in canvas"),
        ('<iframe src="https://x.test/v"></iframe>', "embedded media"), ("<video src='x'></video>", "embedded media"),
        ('see <a href="https://x.test/a">a</a> or <a href="mailto:a@x.test">b</a>', None)])
    def test_links_and_media(self, fake, course, package, content, text):
        assignment, output = upload(course, package(question("essay_question", f"<p>{content}</p>"), description=f"<p>{content}</p>"))
        assert ("question 1: has " + text in output and "the description has " + text in output) if text else "which is not" not in output
        assert "$" not in questions(fake, assignment)[0][0]

    @pytest.mark.parametrize("top", ["", "quiz/"])
    def test_quiz_that_is_there_twice(self, course, tmp_path, top):
        """as in an export of a course. one of them doesn't have all of the questions"""
        def qti(*items):
            return f"<questestinterop><assessment title='A'><section>{''.join(items)}</section></assessment></questestinterop>"
        with zipfile.ZipFile(tmp_path / "q.zip", "w") as z:
            z.writestr(f"{top}g1/assessment_meta.xml", "<quiz><title>Real</title></quiz>")
            z.writestr(f"{top}g1/assessment_qti.xml", qti(CHOICE))
            z.writestr(f"{top}non_cc_assessments/g1.xml.qti", qti(CHOICE, CHOICE))
        upload(course, str(tmp_path / "q.zip"))
        assert [(quiz.title, quiz.question_count) for quiz in course.get_quizzes()] == [("Real", 2)]

    def test_all_right_answers(self, fake, course, package):
        """canvas writes them as more than one condition"""
        def several(kind, *conditions):
            item = question(kind, f"<p>{kind}</p>", condition=conditions[0])
            first = item[item.index('<respcondition continue="No">'):item.index("</resprocessing>")]
            return item.replace("</resprocessing>", "".join(first.replace(conditions[0], c) for c in conditions[1:]) + "</resprocessing>")
        assignment, output = upload(course, package(several("short_answer_question", equal("dns"), equal("domain name system")),
                                                    several("numerical_question", number("5", "5", "5"), number("7", "7", "7"))))
        keys = [[answer["value"] for answer in q["grading"].get("correctAnswers", {}).get("answers", [])] for _, q in questions(fake, assignment)]
        assert keys == [DNS, []] and "question 2: you have to grade it in the form" in output

    @pytest.mark.parametrize("answer, keys", [("17179869184", ["17179869184", "17179869184.0"]), ("3.14159265359", ["3.14159265359"]), ("-2", ["-2", "-2.0"]), ("6.022e23", ["6.022e+23"])])
    def test_long_numbers(self, fake, course, package, answer, keys):
        assignment, _ = upload(course, package(question("numerical_question", "<p>a</p>", condition=number(answer, answer, answer))))
        assert [key["value"] for key in questions(fake, assignment)[0][1]["grading"]["correctAnswers"]["answers"]] == keys

    def test_replace(self, course, package):
        """nothing of the old one may stay, only what the modules know"""
        old, _ = upload(course, package(CHOICE, quiz_type="practice_quiz", hide_results="always", allowed_attempts="3"))
        old.edit({"published": True})
        os.remove(os.path.join(course.directory, old.path))
        assert [(quiz.id, quiz.published) for quiz in course.reopen().get_quizzes()] == [(old.quiz_id, False)]
        course.get_assignments().remove(old)
        new, _ = upload(course, package(CHOICE, quiz_type=""))
        assert (new.quiz_id, new.grading_type, new.published) == (old.quiz_id, "points", False)
        (quiz,) = course.reopen().get_quizzes()
        assert (quiz.quiz_type, quiz.hide_results, quiz.allowed_attempts, quiz.published) == ("assignment", None, 1, False)

    def test_points_of_a_bank_that_is_not_there(self, course, package):
        """Google only has whole points"""
        assert "3 questions of 33 points are missing" in upload(course, package(group(3, "0.3333")))[1]

    def test_address_in_capital_letters(self, fake, course, package):
        content = '<p><a href="HTTPS://x.test/a">a</a> <img src=" HTTPS://x.test/b.png"/></p>'
        assignment, output = upload(course, package(question("essay_question", content), description=content))
        assert assignment.description == content and "a link to something" not in output and "web site" not in output
        assert questions(fake, assignment)[0][0].startswith("a (HTTPS://x.test/a)")

    def test_tag_as_an_answer(self, fake, course, package):
        item = question("multiple_choice_question", "<p>a</p>", ["<img src='a.png'>", "b"], equal(0))
        assignment, output = upload(course, package(item.replace('"0"><material><mattext texttype="text/html"', '"0"><material><mattext texttype="text/plain"')))
        assert questions(fake, assignment)[0][1]["choiceQuestion"]["options"][0]["value"] == "<img src='a.png'>" and "an image" not in output

    def test_upper_and_lower_case(self, fake, course, package):
        """canvas doesn't look at it, and Google does"""
        items = [question("short_answer_question", "<p>a</p>", condition=f'<varequal respident="response1" case="No">{text}</varequal>')
                 for text in ("domain name System", "TCP", "80")]
        assignment, output = upload(course, package(*items))
        assert [[key["value"] for key in item["grading"]["correctAnswers"]["answers"]] for _, item in questions(fake, assignment)] == [
            ["domain name System", "domain name system", "DOMAIN NAME SYSTEM", "Domain name system", "Domain Name System"], ["TCP", "tcp", "Tcp"], ["80"]]
        assert "questions 1, 2: Google compares upper and lower case" in output

    @pytest.mark.parametrize("condition", ['<varequal respident="response1"/>', equal("about 16"), number(None, "", "3"), equal("inf"), equal("NaN")])
    def test_number_that_is_none(self, fake, course, package, condition):
        assignment, output = upload(course, package(question("numerical_question", "<p>a</p>", condition=condition), CHOICE))
        assert "correctAnswers" not in questions(fake, assignment)[0][1]["grading"] and "question 1: you have to grade it" in output

    def test_more_than_one_right_choice(self, fake, course, package):
        """as after a regrade. Google must not say that one of them is wrong"""
        item = question("multiple_choice_question", "<p>a</p>", ["x", "y"], equal(0))
        item = item.replace("</resprocessing>", f"<respcondition><conditionvar>{equal(1)}</conditionvar><setvar>100</setvar></respcondition></resprocessing>")
        assignment, output = upload(course, package(item))
        assert "correctAnswers" not in questions(fake, assignment)[0][1]["grading"] and "question 1: you have to grade it" in output

    def test_group_that_is_too_small(self, course, package):
        assignment, output = upload(course, package(group(3, "2.0", question("essay_question", "<p>a</p>"))))
        assert assignment.points_possible == 6 and "2 questions of 2 points are missing" in output

    @pytest.mark.parametrize("type", ["survey", "graded_survey"])
    def test_questions_of_a_survey(self, fake, course, package, type):
        """they have no points, or students would see that they didn't get them"""
        assignment, output = upload(course, package(CHOICE, question("essay_question", "<p>a</p>", points="0.5"), quiz_type=type, points_possible="10.0"))
        assert [asked["grading"]["pointValue"] for _, asked in questions(fake, assignment)] == [0, 0] and assignment.form["scale"] == 1
        assert ("everybody who answers gets all of the points" in output) == (type == "graded_survey")

    def test_points_of_a_survey(self, course, package):
        """canvas gives all of them to everybody who answers, and the questions have none"""
        item = question("essay_question", "<p>a</p>", points="0.0")
        assert upload(course, package(item, quiz_type="graded_survey", points_possible="5.0"))[0].points_possible == 5
        assert upload(course, package(item, quiz_type="assignment", points_possible="5.0"))[0].points_possible == 0

    def test_description(self, fake, course, package):
        assignment, output = upload(course, package(CHOICE, description=(
            '<p>use <img src="$IMS-CC-FILEBASE$/a.png" alt="a map"> and <img src="https://x.test/b.png"> if <img class="equation_image" '
            'src="/equation_images/n" data-equation-content="n &gt; 0" alt="LaTeX: n &gt; 0"></p>')))
        assert assignment.description == '<p>use [image: a map] and <img src="https://x.test/b.png"/> if n &gt; 0</p>'
        assert "use [image: a map] and [image] if n > 0" in form_of(fake, assignment)["description"] and "the description has an image" in output

    @pytest.mark.parametrize("image, text", [
        ('src="https://x.test/b.png"', "the description has an image, which is not in the form"),
        ('src="$IMS-CC-FILEBASE$/a.png"', "the description has an image, which is not in the form, and not on the web site"),
        ('data-equation-content="n"', None)])
    def test_image_in_the_description(self, course, package, image, text):
        lines = upload(course, package(CHOICE, description=f"<p>a <img {image}></p>"))[1].splitlines()
        assert [line.split(". ")[0] for line in lines if "image" in line] == ([text] if text else [])

    def test_bank_that_is_not_there(self, course, package):
        """canvas leaves it out of the file of a quiz"""
        assignment, output = upload(course, package(CHOICE, (
            "<section ident='g'><selection_ordering><selection><sourcebank_ref>b</sourcebank_ref><selection_number>2</selection_number>"
            "<selection_extension><points_per_item>1.5</points_per_item></selection_extension></selection></selection_ordering></section>")))
        assert assignment.points_possible == 5 and assignment.form["scale"] == 2 and "2 questions of 3 points" in output

    @pytest.mark.parametrize("items, text", [
        ([question("essay_question", '<p>a <img class="equation_image" data-equation-content="V" alt=""> b <img src="x.png" alt=""></p>')], "question 1: has an image"),
        ([CHOICE, question("text_only_question", '<p>look: <img src="x.png"></p>'), CHOICE], "question 2: the text before it has an image"),
        ([question("essay_question", "<p>a</p>", feedback={"general_fb": '<img src="x.png">'})], "question 1: has an image"),
        ([question("essay_question", '<p><img class="equation_image" data-equation-content="V" alt=""></p>')], None)])
    def test_images(self, course, package, items, text):
        output = upload(course, package(*items))[1]
        assert text in output if text else "image" not in output

    def test_meta_next_to_the_quiz(self, course, tmp_path):
        with zipfile.ZipFile(tmp_path / "q.zip", "w") as z:
            z.writestr("quiz.xml", f"<questestinterop><assessment title='A&#10;B'><section>{CHOICE}</section></assessment></questestinterop>")
            z.writestr("assessment_meta.xml", "<quiz><show_correct_answers>false</show_correct_answers></quiz>")
        assignment, output = upload(course, str(tmp_path / "q.zip"))
        assert assignment.name == "A B" and "Release grades" in output

    def test_points_that_google_can_not_have(self, fake, course, package):
        assignment, output = upload(course, package(*(question("essay_question", "<p>a</p>", points=p) for p in ("0.3333", "1"))))
        assert assignment.form["scale"] == 100 and "question 1: 0.3333 points are 0.33 in the form" in output

    @pytest.mark.parametrize("attempts, text", [("1", "allows 1 attempt, but"), ("3", "allows 3 attempts, but"), ("-1", None), ("", "allows 1 attempt, but")])
    def test_attempts(self, course, package, attempts, text):
        output = upload(course, package(CHOICE, allowed_attempts=attempts))[1]
        assert text in output if text else "attempt" not in output
        assert course.get_quizzes()[0].allowed_attempts == int(attempts or 1)

    def test_group_picks_at_random(self, fake, course, package):
        """a form can't pick others for each student, but the rest of a group must have a chance"""
        names = [f"q{i}" for i in range(40)]
        path = package(group(10, "2.0", *(question("essay_question", f"<p>{name}</p>") for name in names)))
        picks = []
        for _ in range(3):
            assignment, output = upload(course, path)
            picks.append([title for title, _ in questions(fake, assignment)])
            assert assignment.points_possible == 20 and "10 of 40 questions" in output and "at random" in output
        assert all(len(set(pick)) == 10 and pick == sorted(pick, key=names.index) for pick in picks)  # in the order of the file
        assert len(set(map(tuple, picks))) > 1

    def test_group(self, fake, course, package, monkeypatch):
        monkeypatch.setattr("canvas_sak.uncanvas.quizzes.random.sample", lambda things, count: list(things)[:count])
        def ask(name):
            return question("essay_question", f"<p>{name}</p>")
        assignment, output = upload(course, package(
            group(3, "3.0", ask("a"), question("text_only_question", "<p>t</p>"), ask("b"), ask("c")),
            "<section ident='g'><selection_ordering><selection><sourcebank_ref>bank1</sourcebank_ref><selection_number>1</selection_number>"
            "<selection_extension><points_per_item>2.0</points_per_item></selection_extension></selection></selection_ordering></section>",
            banks={"bank0": [ask("x")], "bank1": [ask("d"), ask("e")]}))
        assert [(title, q and q["grading"]["pointValue"]) for title, q in questions(fake, assignment)] == [("a", 3), ("t", None), ("b", 3), ("d", 2)]
        assert assignment.points_possible == 8 and "everybody gets the same questions" in output

    def test_what_a_form_can_not_have(self, fake, course, package):
        """nothing gets lost without a word"""
        assignment, output = upload(course, package(
            CHOICE, question("file_upload_question", "<p>your diagram</p>", points="4"),
            question("matching_question", "<p>match</p>"), question("multiple_choice_question", "<p>a</p>", ["x", "y"]),
            question("multiple_choice_question", '<p>what is <img src="$IMS-CC-FILEBASE$/a.png" alt="a map"></p>', ["<i>x</i>", "x"], equal(0)),
            question("short_answer_question", "<p>b</p>", condition=equal("c"), feedback={"correct_fb": "<p>yes</p>"}),
            question("multiple_choice_question", "<p>c</p>", ["x", "y"], equal(0), feedback={"1_fb": "<p>not y</p>"}),
            time_limit="30", one_question_at_a_time="true"))
        titles = [title for title, _ in questions(fake, assignment)]
        assert titles == ["Which call makes a socket?", "a", "what is [image: a map]", "b", "c"]
        for text in ("question 2: a program can't make a question for files", "question 3", "matching_question", "question 4: you have to grade it in the form, because it is a question with 2 choices of which 0 are correct",
                     "question 5: has an image", "the same answer more than once", "questions 6, 7: the feedback", "30 minutes", "one question at a time"):
            assert text in output
        # the ones that the user adds by hand count too
        assert assignment.points_possible == 11

    @pytest.mark.parametrize("settings, is_hidden", [({}, False), ({"show_correct_answers": "false"}, True), ({"hide_results": "always"}, True),
                                                     ({"show_correct_answers_at": "2026-02-05T18:00:00"}, True), ({"show_correct_answers_last_attempt": "true"}, True),
                                                     ({"hide_correct_answers_at": "2026-02-05T18:00:00"}, True), ({"one_time_results": "true"}, True),
                                                     ({"one_time_results": "false", "show_correct_answers_last_attempt": "false", "hide_results": ""}, False)])
    def test_answers_that_students_must_not_see(self, course, package, settings, is_hidden):
        assert ("Release grades" in upload(course, package(CHOICE, **settings))[1]) == is_hidden

    @pytest.mark.parametrize("type, is_survey", [("survey", True), ("graded_survey", True), ("assignment", False)])
    def test_questions_without_a_right_answer(self, fake, course, package, type, is_survey):
        assignment, output = upload(course, package(
            question("multiple_choice_question", "<p>a</p>", ["x", "y"]), question("multiple_answers_question", "<p>b</p>", ["x", "y"]),
            question("true_false_question", "<p>c</p>", ["True", "False"], feedback={"general_fb": "<p>thanks</p>"}), question("short_answer_question", "<p>d</p>"),
            question("numerical_question", "<p>e</p>"), question("essay_question", "<p>f</p>"),
            question("multiple_choice_question", "<p>g</p>"), quiz_type=type))
        assert [(title, len(q.get("choiceQuestion", {}).get("options", []))) for title, q in questions(fake, assignment)] == [
            ("a", 2), ("b", 2), ("c", 2), ("d", 0), ("e", 0), ("f", 0)]
        assert not any("correctAnswers" in q["grading"] for _, q in questions(fake, assignment))
        assert "question 7: a form can't have" in output  # it has nothing to choose from
        grading = questions(fake, assignment)[2][1]["grading"]
        assert (grading["whenRight"], grading["whenWrong"]) == ({"text": "thanks"}, {"text": "thanks"})
        assert ("you have to grade" in output) != is_survey and ("questions 1, 2, 3: you have to grade it" in output) != is_survey

    @pytest.mark.parametrize("type, counts", [("assignment", True), ("graded_survey", True), ("practice_quiz", False), ("survey", False)])
    def test_types(self, course, package, type, counts):
        assignment, _ = upload(course, package(CHOICE, quiz_type=type))
        assert (assignment.grading_type == "points") == counts and course.get_quizzes()[0].quiz_type == type
        assert assignment.points_possible == (None if type == "survey" else 2)
        assignment.edit({"published": True})
        output = run(sync, course).output
        assert ("1 new assignments" in output) == counts

    @pytest.mark.parametrize("name, content", [
        ("__MACOSX/g1/._assessment_meta.xml", b"\x00\x05\x16\x07"),  # what a mac knows about the files
        ("web_resources/labs/broken.xml", b"<a><b></a>"),  # a file of the course. it can also be a quiz for another program
        ("web_resources/quiz.xml", b"<questestinterop><assessment title='Other'/></questestinterop>")])
    def test_other_files(self, course, package, name, content):
        path = package(CHOICE)
        with zipfile.ZipFile(path, "a") as z:
            z.writestr(name, content)
        upload(course, path)
        assert [a.name for a in course.get_assignments() if a.quiz_id] == ["Week 1"]

    def test_directory(self, course, tmp_path):
        assert "is a directory" in upload(course, str(tmp_path), 2)[1]

    @pytest.mark.parametrize("description, shown", [
        ('<a href="$IMS-CC-FILEBASE$/a.png"><img src="https://x.test/a.png"/></a>', '<img src="https://x.test/a.png"/>'),
        ('<video><source src="https://x.test/a.mp4"/></video>', '<video><source src="https://x.test/a.mp4"/></video>'),
        ('<object data="https://x.test/a.pdf"></object>', '<object data="https://x.test/a.pdf"></object>'), ('<object data="a.pdf">a</object>', "a"),
        ('<svg><circle r="2"></circle></svg>', '<svg><circle r="2"></circle></svg>'),
        ("<p>good luck</p><!-- the answer is 16 -->", "<p>good luck</p>")])  # everybody who can see the repo could read it
    def test_what_the_site_can_show(self, course, package, description, shown):
        assert upload(course, package(CHOICE, description=description))[0].description == shown

    @pytest.mark.parametrize("content", [None, {"a.txt": "x"}, {"g1/g1.xml": "<questestinterop><asses"}, {"g1/g1.xml": "<html/>"}])
    def test_not_a_quiz(self, fake, course, tmp_path, content):
        path, count = tmp_path / "q.zip", len(fake.files)
        if content is None:
            path.write_text("hi")
        else:
            with zipfile.ZipFile(path, "w") as z:
                for name, text in content.items():
                    z.writestr(name, text)
        output = upload(course, str(path), 1)[1]
        assert "q.zip" in output and len(fake.files) == count and not course.get_quizzes()

    def test_interrupted(self, fake, course, package):
        """no form is left that nobody knows about"""
        before = set(fake.files)
        for lost in ":setPublishSettings", ":batchUpdate":
            fake.lost = [f"POST https://forms.*{lost}"]
            upload(course, package(CHOICE), 1)
            assert set(fake.files) == before and not course.get_quizzes()

    def test_repo_can_not_be_changed(self, fake, course, package, monkeypatch):
        def save(course, message):
            raise google.GoogleError("no network")
        before = set(fake.files)
        course.checkout.save = save
        upload(course, package(CHOICE), 1)
        assert set(fake.files) == before

    def test_text2qti(self, fake, course, tmp_path):
        """a file that the real program makes"""
        pytest.importorskip("text2qti")
        (tmp_path / "quiz.txt").write_text("Quiz title: Ports\nshuffle answers: true\n\nPoints: 2\n1. How many bits has a port?\na) 8\n*b) 16\n\n2. Pi?\n= 3.14 +- 0.01\n\n3. Why?\n____\n")
        subprocess.run([sys.executable, "-c", "from text2qti.cmdline import main; main()", "quiz.txt"], cwd=tmp_path, check=True, capture_output=True, input=b"")
        assignment, _ = upload(course, str(tmp_path / "quiz.zip"))
        assert [title for title, _ in questions(fake, assignment)] == ["How many bits has a port?", "Pi?", "Why?"] and assignment.points_possible == 4


# the answers "dns" and "domain name system"
DNS = ["dns", "DNS", "Dns", "domain name system", "DOMAIN NAME SYSTEM", "Domain name system", "Domain Name System"]


@pytest.mark.parametrize("content, text", [
    ("<p>a  b</p>\n<p>c<br>d</p>", "a b\nc\nd"), ("<p>run</p><pre>if x:\n    y()\n</pre><p>now</p>", "run\nif x:\n    y()\nnow"),
    ("2<sup>16</sup> and x<sub>i</sub> and 2<sup>n+1</sup>", "2^16 and x_i and 2^(n+1)"), ("<ul><li>a</li><li>b</li></ul>", "- a\n- b"), ("<pre>a&#13;b&#13;\nc</pre>", "a\nb\nc"),
    ('<img class="equation_image" data-equation-content="\\frac{1}{2}" alt="LaTeX: x">', "\\frac{1}{2}"), ('<img data-equation-content="V" alt="">', "V"), ("a &lt; b &amp;&amp; c", "a < b && c"),
    ('see <a href="https://x.test/a">this</a>', "see this (https://x.test/a)"), ("a<!-- b -->c", "ac"),
    ("<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>", "a | b\nc | d"), ("", "")])
def test_plain_text(content, text):
    assert plain_text(content) == text


class TestSync:
    @pytest.fixture
    def quiz(self, course, package):
        return upload(course, package(CHOICE))[0]

    def sync(self, course):
        """the preview must say what then happens"""
        preview, result = run(sync, course), run(sync, course, "--no-dryrun")
        assert preview.exit_code == result.exit_code == 0, preview.output + result.output
        assert ("would open the quiz" in preview.output, "would close the quiz" in preview.output) == (
            "opened the quiz" in result.output, "closed the quiz" in result.output)
        return result.output

    @pytest.mark.parametrize("published, dates, expected", [
        (False, {}, "hidden"), (True, {}, "open"), (True, {"unlock_at": LATER}, "hidden"), (True, {"unlock_at": PAST}, "open"),
        (True, {"due_at": PAST}, "open"), (True, {"unlock_at": PAST, "lock_at": LATER}, "open"), (False, {"unlock_at": PAST}, "hidden")])
    def test_open(self, fake, course, quiz, published, dates, expected):
        quiz.edit({"published": published, **dates})
        assert ("opened the quiz Week 1" in self.sync(course)) == (expected == "open") and state(fake, quiz) == expected
        assert any(p.get("view") == "published" for p in form_of(fake, quiz)["permissions"]) == (expected == "open")
        calls = len([call for call in fake.calls if "setPublishSettings" in call[1]])
        assert "the quiz" not in self.sync(course) and len([call for call in fake.calls if "setPublishSettings" in call[1]]) == calls

    def test_close(self, fake, course, quiz):
        quiz.edit({"published": True})
        self.sync(course)
        quiz.edit({"lock_at": PAST})
        assert "closed the quiz Week 1" in self.sync(course) and state(fake, quiz) == "closed"
        quiz.edit({"lock_at": LATER})  # somebody gets more time
        assert "opened" in self.sync(course) and state(fake, quiz) == "open"
        quiz.edit({"unlock_at": LATER})  # it was a mistake
        assert "closed" in self.sync(course) and state(fake, quiz) == "hidden"
        quiz.edit({"unlock_at": None, "published": False})
        assert "the quiz" not in self.sync(course) and state(fake, quiz) == "hidden"

    def test_over_before_it_was_open(self, fake, course, quiz):
        quiz.edit({"published": True, "lock_at": PAST})
        assert "the quiz" not in self.sync(course) and state(fake, quiz) == "hidden"

    def test_sections(self, fake, course, quiz):
        """there is one form, so it is open from the first section until the last one"""
        a, b = course.get_sections()
        quiz.edit({"published": True, "unlock_at": LATER, "lock_at": PAST})
        quiz.create_override({"course_section_id": a.id, "unlock_at": PAST, "lock_at": PAST})
        self.sync(course)
        assert state(fake, quiz) == "hidden"
        quiz.create_override({"course_section_id": b.id, "unlock_at": LATER, "lock_at": LATER})
        self.sync(course)
        assert state(fake, quiz) == "open"

    def test_section_with_a_later_due_date(self, fake, course, quiz):
        """the until of the others is not for them"""
        quiz.edit({"published": True, "due_at": PAST, "lock_at": PAST})
        quiz.create_override({"course_section_id": course.get_sections()[1].id, "due_at": LATER})
        self.sync(course)
        assert state(fake, quiz) == "open"

    def test_published_by_hand(self, fake, course, quiz):
        """as somebody does who changes its settings. Google then lets nobody answer it"""
        quiz.edit({"published": True})
        form_of(fake, quiz).update(published=True, accepting=True)
        assert "opened the quiz" in self.sync(course) and any(p.get("view") == "published" for p in form_of(fake, quiz)["permissions"])
        assert "the quiz" not in self.sync(course)

    def test_other_submission_type(self, course, quiz):
        quiz.edit({"published": True, "submission_types": ["online_url"]})
        self.sync(course)

    def test_mistake_in_the_gradebook(self, fake, course, quiz):
        """a quiz must still close on time"""
        quiz.edit({"published": True})
        self.sync(course)
        quiz.edit({"lock_at": PAST})
        fill(course, ROSTER, [["Dan Dee"]], 5)  # without an email
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "closed the quiz Week 1" in result.output and state(fake, quiz) == "closed"

    def test_quiz_that_is_not_in_the_course_any_more(self, fake, course, quiz):
        """somebody removed its files. nobody would close its form"""
        quiz.edit({"published": True})
        self.sync(course)
        os.remove(os.path.join(course.directory, quiz.path))
        course.get_assignments().remove(quiz)
        assert "closed the form of a quiz that is not in the course any more" in self.sync(course) and state(fake, quiz) == "hidden"
        assert "not in the course any more" not in self.sync(course)
        del fake.files[quiz.form["id"]]
        self.sync(course)

    def test_form_that_is_not_in_the_settings(self, course, quiz):
        quiz.edit({"published": True})
        del course.settings["forms"][quiz.id]
        assert "the quiz Week 1 has no form" in self.sync(course)

    def test_gone(self, fake, course, quiz):
        """the other parts of sync still work"""
        quiz.edit({"published": True})
        del fake.files[quiz.form["id"]]
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 0 and "the form of the quiz Week 1 is gone" in result.output

    def test_no_form_to_hand_in(self, fake, course, quiz):
        quiz.edit({"published": True})
        count = len(fake.files)
        self.sync(course)
        assert len(fake.files) == count


class TestSite:
    def test_link(self, course, package):
        quiz, _ = upload(course, package(CHOICE))
        module = course.create_module({"name": "Week 1"})
        module.create_module_item({"type": "Quiz", "content_id": quiz.quiz_id, "title": "the first quiz"})
        quiz.edit({"published": True, "unlock_at": LATER, "due_at": LATER})
        early = site_of(course)
        assert "Week 1" in early["assignments.html"] and "take the quiz" not in early[quiz.path] and quiz.form["url"] not in "".join(early.values())
        quiz.edit({"unlock_at": None})
        pages = site_of(course)
        assert f'<a href="{quiz.form["url"]}">take the quiz Week 1</a>' in pages[quiz.path] and "chapter 1" in pages[quiz.path]
        assert "the first quiz" in pages["modules.html"] and quiz.path in pages["modules.html"]
        quiz.edit({"published": False})
        assert quiz.path not in site_of(course) and "the first quiz" not in site_of(course)["modules.html"]

    def test_quiz_without_a_form(self, course):
        """as for a module that refers to one that is not there yet"""
        quiz = course.create_quiz({"title": "Later", "description": ""})
        assert quiz.assignment is None and "Later" not in "".join(site_of(course).values())


def test_not_published_with_a_module(course, package):
    """as a page is, because publishing it opens the form"""
    quiz, _ = upload(course, package(CHOICE))
    quiz.edit({"description": "read chapter 1"})
    module = course.create_module({"name": "Week 1"})
    module.create_module_item({"title": "Week 1", "type": "Assignment", "content_id": quiz.id})
    module.create_module_item({"title": "Week 1", "type": "Quiz", "content_id": quiz.quiz_id})
    assert [q.published for q in course.reopen().get_quizzes()] == [False]


def test_published_by_hand_in_the_repo(course, package):
    """only in the file of the assignment. that one counts"""
    quiz, _ = upload(course, package(CHOICE))
    path = os.path.join(course.directory, quiz.path)
    with open(path, encoding="utf-8") as fd:
        text = fd.read()
    with open(path, "w", encoding="utf-8") as fd:
        fd.write(text.replace("published: false", "published: true").replace("name: Week 1", "name: Week One"))
    assert [(q.title, q.published) for q in course.reopen().get_quizzes()] == [("Week One", True)]


def test_publish(course, package):
    quiz, _ = upload(course, package(CHOICE))
    assert run(update_assignment, course, "Week 1", "--published", "--attempts", "2").exit_code == 0 and quiz.published
    assert [(q.published, q.allowed_attempts) for q in course.get_quizzes()] == [(True, 2)]
    with open(os.path.join(course.directory, course.get_quizzes()[0].path), encoding="utf-8") as fd:
        assert "published: true" in fd.read()
