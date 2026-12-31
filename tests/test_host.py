"""Tests for running the commands on something other than canvas"""

from types import SimpleNamespace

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
        "ignore_todo_item"}


def test_nothing_else_bypasses_canvasapi():
    """so that every other host can run the commands"""
    import pathlib
    import re
    found = set()
    for path in pathlib.Path(core.__file__).parent.rglob("*.py"):
        function = None
        for line in path.read_text().splitlines():
            if line.startswith("def "):
                function = re.match(r"def (\w+)", line).group(1)
            if re.search(r"\.graphql\(|\._requester|requests\.(post|put|delete)\(|Uploader\(", line):
                found.add(function)
    assert found <= host.host_calls
