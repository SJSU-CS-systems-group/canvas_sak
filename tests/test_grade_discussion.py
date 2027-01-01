"""Tests for grade-discussion with what canvas has. tests/test_uncanvas_discussions.py has the ones for Google"""

import datetime
from types import SimpleNamespace

import pytest

from canvas_sak.commands.grade_discussion import grade_discussion
from tests.fake_course import run

TEXT = "<p>the network drops messages because somebody forgot the cable</p>"


class Student(SimpleNamespace):
    __hash__ = object.__hash__


@pytest.mark.parametrize("is_due", [True, False])
def test_due_date(is_due):
    """canvas has no due_at_date for an assignment without a due date"""
    due = datetime.datetime(2026, 9, 5, tzinfo=datetime.timezone.utc)
    student = Student(user_id=5, grade=None, discussion_entries=[
        {"created_at": f"2026-09-0{day}T10:00:00Z", "message": TEXT} for day in (4, 6)])
    student.edit = lambda submission: setattr(student, "grade", submission["posted_grade"])
    assignment = SimpleNamespace(name="Week 1", get_submissions=lambda: [student], **({"due_at_date": due} if is_due else {}))
    course = SimpleNamespace(name="CS", get_course_level_assignment_data=lambda: [{"title": "Week 1", "assignment_id": 1}],
                             get_assignment=lambda id: assignment)
    result = run(grade_discussion, course, "Week", "--no-dryrun")
    assert result.exit_code == 0, result.output
    assert student.grade == (1 if is_due else 2)
