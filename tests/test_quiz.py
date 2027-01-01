"""The command quiz"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from canvas_sak.commands.quiz import quiz
from tests.fake_course import run

START = datetime(2026, 9, 2, 10, tzinfo=timezone.utc)


def event(seconds, text, question=1):
    return SimpleNamespace(event_type="question_answered", created_at_date=START + timedelta(seconds=seconds),
                           event_data=[{"quiz_question_id": str(question), "answer": text}])


@pytest.fixture
def course():
    """Ann typed "beta" in steps, after another answer"""
    events = [event(10, "<p>alpha</p>"), event(20, "be"), event(30, "beta"), event(40, "16", 2)]
    submission = SimpleNamespace(user_id=1, started_at_date=START, get_submission_events=lambda: events)
    questions = [SimpleNamespace(id=id, quiz_group_id=None, position=id, question_text=f"question {id}") for id in (1, 2)]
    return SimpleNamespace(get_users=lambda: [SimpleNamespace(id=1, name="Ann Ames")], get_quizzes=lambda: [
        SimpleNamespace(title="Week 1", get_questions=lambda: questions, get_submissions=lambda: [submission])])


@pytest.mark.parametrize("args, expected", [
    ([], ["alpha", "beta", "16"]), (["--no-final-answer"], ["alpha"]), (["--no-summarize"], ["alpha", "be", "beta", "16"]),
    (["--no-summarize", "--no-final-answer"], ["alpha", "be"])])
def test_which_answers(course, args, expected):
    """as the help says: with --no-final-answer the final answers are skipped, and else they are shown"""
    result = run(quiz, course, "Week", *args)
    assert result.exit_code == 0 and [line.split()[-1] for line in result.output.splitlines()] == expected, result.output
