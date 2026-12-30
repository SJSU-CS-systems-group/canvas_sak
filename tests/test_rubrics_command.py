"""Tests of the rubrics command itself, against a mocked course"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from canvas_sak.commands.download_canvas_course import download_rubrics
from canvas_sak.commands.rubrics import rubrics

CRITERIA = [{"description": "Works", "points": 10.0, "long_description": "it&#39;s right",
             "ratings": [{"description": "Full", "points": 10.0}]}]
DEFINITION = "Lab Rubric (10 pts)\n* Works (10 pts): it's right\n  - Full (10 pts)\n"
ASSOCIATIONS = "Lab Rubric (10 pts)\n  - Lab 1\nOld Rubric (5 pts)\n  (no assignments)\n"


@pytest.fixture
def course():
    course = MagicMock(id=1)
    course.name = "C"
    course.get_rubrics.return_value = [SimpleNamespace(id=7, title="Lab Rubric", points_possible=10.0),
                                       SimpleNamespace(id=8, title="Old Rubric", points_possible=5.0)]
    course.get_assignments.return_value = [
        SimpleNamespace(id=5, name="Lab 1", rubric_settings={"id": 7}), SimpleNamespace(id=6, name="Lab 2"),
        SimpleNamespace(id=9, name="Essay", rubric_settings={"id": 8})]
    associations = {7: [{"association_type": "Assignment", "association_id": 5}], 8: []}
    course.get_rubric.side_effect = lambda id, **kwargs: SimpleNamespace(data=CRITERIA, associations=associations[id])
    return course


def run(course, *args, stdin=None):
    path = "canvas_sak.commands.rubrics"
    with patch(f"{path}.get_canvas_object"), patch(f"{path}.get_course", return_value=course):
        return CliRunner().invoke(rubrics, ["C", *args], input=stdin)


def attached(course):
    return [(c.kwargs["rubric_association"]["rubric_id"], c.kwargs["rubric_association"]["association_id"])
            for c in course.create_rubric_association.call_args_list]


def test_the_listing_is_what_download_writes(course, tmp_path):
    assert run(course).stdout == ASSOCIATIONS
    download_rubrics(course, str(tmp_path), dryrun=False)
    assert (tmp_path / "ASSIGNMENT_RUBRICS.md").read_text() == ASSOCIATIONS


def test_the_definition_is_what_download_writes(course, tmp_path):
    assert run(course, "Lab").stdout == DEFINITION
    download_rubrics(course, str(tmp_path), dryrun=False)
    assert (tmp_path / "rubrics" / "Lab_1.md").read_text() == DEFINITION


def test_a_rubric_that_cannot_be_fetched_does_not_hide_the_others(course):
    fetch = course.get_rubric.side_effect

    def fail_for_7(id, **kwargs):
        if id == 7:
            raise Exception("boom")
        return fetch(id)
    course.get_rubric.side_effect = fail_for_7
    result = run(course)
    assert result.stdout == "Old Rubric (5 pts)\n  (no assignments)\n"
    assert "Lab Rubric" in result.stderr and "boom" in result.stderr


def test_attach_matches_partial_names_and_replaces(course):
    lines = "Lab Rubric (10 pts)\n - lab 2\n - Essay\n - Lab\n - Nope\n"
    result = run(course, "--update-with", "-", stdin=lines)
    assert attached(course) == []
    assert "would attach Lab Rubric to Lab 2" in result.stderr
    result = run(course, "--update-with", "-", "--no-dryrun", stdin=lines)
    assert attached(course) == [(7, 6), (7, 9)]
    assert "Lab 1" in result.stderr and "Nope not found" in result.stderr


def test_attach_makes_an_attached_rubric_used_for_grading(course):
    course.get_assignments.return_value[0].use_rubric_for_grading = False
    run(course, "--update-with", "-", "--no-dryrun", stdin="Lab Rubric (10 pts)\n - Lab 1\n")
    assert attached(course) == [(7, 5)]


def test_update_and_create(course):
    run(course, "Lab", "--update-with", "-", stdin=DEFINITION)
    course._requester.request.assert_not_called()
    result = run(course, "Lab", "--update-with", "-", "--no-dryrun", stdin=DEFINITION)
    assert course._requester.request.call_args.args == ("PUT", "courses/1/rubrics/7")
    assert "1 criteria, 10 pts" in result.stderr
    run(course, "New", "--update-with", "-", "--no-dryrun", stdin=DEFINITION.replace("Lab", "New"))
    assert course.create_rubric.call_args.kwargs["rubric"]["title"] == "New Rubric"
