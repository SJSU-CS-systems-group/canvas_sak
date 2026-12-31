"""Tests for running the commands on something other than canvas"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from canvas_sak import core, host
from canvas_sak.commands import *  # noqa: registers every host_call
from canvas_sak.commands.download_submissions import fetch_submissions
from canvas_sak.commands.min_grade_analyzer import get_canvas_object


@pytest.fixture
def other_host():
    calls = []
    fake = SimpleNamespace(**{name: lambda *args, name=name: calls.append((name, args)) or name
                              for name in host.host_calls})
    host.use_host(fake)
    yield calls
    host.use_host(None)


def test_another_host_replaces_the_calls(other_host):
    # both the function and the copy that a command imported
    assert core.get_canvas_object() == get_canvas_object() == "get_canvas_object"
    assert fetch_submissions("canvas", "assignment") == "fetch_submissions"
    assert other_host[-1] == ("fetch_submissions", ("canvas", "assignment"))


def test_the_host_calls_are_known():
    """a new one needs an implementation in every host"""
    assert host.host_calls == {
        "get_canvas_object", "fetch_attachment", "check_setup", "fetch_submissions", "fetch_weighted_scores",
        "fetch_group_scores", "update_rubric", "upload_comment_file", "delete_comment", "import_qti",
        "ignore_todo_item", "web_site"}


def test_nothing_else_bypasses_canvasapi():
    """so that every other host can run the commands"""
    import ast
    import pathlib
    import re
    found = {}
    for path in pathlib.Path(core.__file__).parent.rglob("*.py"):
        text = path.read_text()
        for node in ast.parse(text).body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                found[node.name] = re.findall(r"\.graphql\(|\._requester|Uploader\(|requests\.\w+\(|access_token|canvas_url",
                                              ast.get_source_segment(text, node))
    # links can go anywhere. what it needs to know about canvas comes from web_site
    assert set(found.pop("check_external_link")) == {"requests.head(", "requests.get("}
    assert {name for name, uses in found.items() if uses} <= host.host_calls


@pytest.mark.parametrize("site", ["https://pages.test", None])
def test_validate_links_of_another_host(site):
    """None is canvas"""
    from canvas_sak.commands.validate_course_setup import validate_course_setup
    from tests.fake_course import FakeCourse, run
    course = FakeCourse(1)
    course.create_assignment({"name": "Lab", "published": True, "due_at": "2026-01-01T00:00:00Z", "description": (
        '<a href="/courses/2/pages/a">a</a> <a href="{0}/courses/2/pages/b">b</a> <a href="https://x.test/c">c</a>'
        '<a href="{0}/courses/1/pages/gone">d</a>').format(site or "https://canvas.test")})
    requested = {}

    def head(url, headers, **kwargs):
        requested[url] = headers
        response = MagicMock(status_code=200)
        response.__enter__.return_value = response
        return response

    if site:
        host.use_host(SimpleNamespace(web_site=lambda: (site, {"X-Key": "k"})))
        headers = {"X-Key": "k"}
    else:
        site, headers = "https://canvas.test", {"Authorization": "Bearer t"}
    try:
        with patch("requests.head", head), patch.multiple(core, canvas_url="https://canvas.test", access_token="t"):
            result = run(validate_course_setup, course, "--no-check-until")
    finally:
        host.use_host(None)
    assert requested == {f"{site}/courses/2/pages/a": headers, f"{site}/courses/2/pages/b": headers,
                         "https://x.test/c": {}}
    assert "/courses/1/pages/gone - not found" in result.output and "1 issue(s) found across 1" in result.output
