"""code-similarity of canvas-sak"""

from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from canvas_sak.commands.code_similarity import code_similarity


@pytest.mark.parametrize("names", [
    ["Ann Ames", "Ann Ames"], ["Ann", "Ann-2", "Ann"], ["Ann", "Ann", "Ann-2"]])
def test_names_that_are_there_twice(tmp_path, monkeypatch, names):
    """as a student who is in two courses. what they handed in the first time was lost"""
    (tmp_path / "config.ini").write_text("[MOSS]\nuserid = 1\n")
    assignment = SimpleNamespace(get_submissions=lambda: [SimpleNamespace(
        user_id=5, attachments=[SimpleNamespace(filename="main.c", url="https://canvas.test/1")])])
    courses = [SimpleNamespace(name=name, get_users=lambda name=name: [SimpleNamespace(id=5, name=name)]) for name in names]
    for name, value in {"config_ini": str(tmp_path / "config.ini"), "get_canvas_object": lambda: None, "get_courses": lambda *args: courses,
                        "get_assignment": lambda *args: assignment, "fetch_attachment": lambda url: b"int a;"}.items():
        monkeypatch.setitem(code_similarity.callback.__globals__, name, value)
    result = CliRunner().invoke(code_similarity, ["CS 1", "Lab", "c", "--multiple"])
    assert result.exit_code == 0 and f"would upload {len(names)} files to MOSS" in result.output, result.output
