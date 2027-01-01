"""code-similarity of canvas-sak"""

from types import SimpleNamespace

from click.testing import CliRunner

from canvas_sak.commands.code_similarity import code_similarity


def test_student_in_two_courses(tmp_path, monkeypatch):
    """what they handed in the first time was lost, because it has the same name"""
    (tmp_path / "config.ini").write_text("[MOSS]\nuserid = 1\n")
    assignment = SimpleNamespace(get_submissions=lambda: [SimpleNamespace(
        user_id=5, attachments=[SimpleNamespace(filename="main.c", url="https://canvas.test/1")])])
    courses = [SimpleNamespace(name=name, get_users=lambda: [SimpleNamespace(id=5, name="Ann Ames")]) for name in ("CS 1 fall", "CS 1 spring")]
    for name, value in {"config_ini": str(tmp_path / "config.ini"), "get_canvas_object": lambda: None, "get_courses": lambda *args: courses,
                        "get_assignment": lambda *args: assignment, "fetch_attachment": lambda url: b"int a;"}.items():
        monkeypatch.setitem(code_similarity.callback.__globals__, name, value)
    result = CliRunner().invoke(code_similarity, ["CS 1", "Lab", "c", "--multiple"])
    assert result.exit_code == 0 and "would upload 2 files to MOSS" in result.output, result.output
