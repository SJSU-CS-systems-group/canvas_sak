"""Tests for grade-discussion with what canvas has. tests/test_uncanvas_discussions.py has the ones for Google"""

import datetime
from types import SimpleNamespace

import pytest

from canvas_sak.commands.grade_discussion import grade_discussion
from tests.fake_course import run

TEXT = "<p>the network drops messages because somebody forgot the cable</p>"

TOMORROW = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(1)


class Student(SimpleNamespace):
    __hash__ = object.__hash__


def day(number):
    return datetime.datetime(2026, 9, number, tzinfo=datetime.timezone.utc)


@pytest.mark.parametrize("due, own, grade", [
    (day(5), {}, 1), (None, {}, 2), (day(5), {"cached_due_date": "x", "cached_due_date_date": day(7)}, 2),
    (day(7), {"cached_due_date": "x", "cached_due_date_date": day(5)}, 1), (day(5), {"cached_due_date": None}, 2),
    (day(5), {"cached_due_date": "x", "cached_due_date_date": TOMORROW}, None), (TOMORROW, {}, None),
    (TOMORROW, {"cached_due_date": "x", "cached_due_date_date": day(5)}, 1)])
def test_due_date(due, own, grade):
    """canvas has no due_at_date for an assignment without a due date. cached_due_date is the one of the student, who can have another"""
    student = Student(user_id=5, grade=None, discussion_entries=[
        {"created_at": f"2026-09-0{day}T10:00:00Z", "message": TEXT} for day in (4, 6)], **own)
    student.edit = lambda submission: setattr(student, "grade", submission["posted_grade"])
    assignment = SimpleNamespace(name="Week 1", get_submissions=lambda: [student], **({"due_at_date": due} if due else {}))
    course = SimpleNamespace(name="CS", get_course_level_assignment_data=lambda: [{"title": "Week 1", "assignment_id": 1}],
                             get_assignment=lambda id: assignment)
    result = run(grade_discussion, course, "Week", "--no-dryrun")
    assert result.exit_code == 0, result.output
    assert student.grade == grade
