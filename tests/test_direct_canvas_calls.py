"""What the commands that need more than canvasapi's objects do on canvas"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from canvas_sak.commands.code_similarity import code_similarity
from canvas_sak.commands.collect_reference_info import collect_reference_info
from canvas_sak.commands.download_submissions import download_submissions
from canvas_sak.commands.min_grade_analyzer import min_grade_analyzer
from canvas_sak.commands.upload_qti_quiz import upload_qti_quiz


def make_canvas(*results, finished=False):
    end = datetime.now(timezone.utc) + timedelta(days=-1 if finished else 1)
    course = MagicMock(id=1, start_at_date=end - timedelta(days=90), end_at_date=end)
    course.name = "FA26: CS-1 Sec 01"
    course.get_course_level_assignment_data.return_value = [{"title": "Lab 1", "assignment_id": 5}]
    course.get_assignment.return_value = MagicMock(id=5)
    course.get_assignment.return_value.name = "Lab 1"
    canvas = MagicMock()
    canvas.get_courses.return_value = [course]
    canvas.graphql.side_effect = list(results)
    return canvas, course


def run(command, canvas, *args):
    with patch(f"{command.callback.__module__}.get_canvas_object", return_value=canvas):
        result = CliRunner().invoke(command, args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result


def nodes(*items):
    return {"nodes": list(items)}


def test_min_grade_analyzer():
    canvas, _ = make_canvas(
        {"data": {"course": {
            "enrollmentsConnection": nodes({"grades": {"currentScore": 55.0}, "user": {"name": "Ada"}},
                                           {"grades": {"currentScore": 95.0}, "user": {"name": "Bob"}}),
            "assignmentGroupsConnection": nodes({"groupWeight": 100, "name": "Labs", "id": "7"},
                                                {"groupWeight": 0, "name": "Ungraded", "id": "8"})}}},
        {"data": {"assignmentGroup": {"assignmentsConnection": nodes({"id": "5", "name": "Lab 1"},
                                                                     {"id": "6", "name": "Lab 2"})}}},
        {"data": {"assignment": {"name": "Lab 1", "pointsPossible": 10, "submissionsConnection": nodes(
            {"score": 0, "user": {"name": "Ada"}}, {"score": 9, "user": {"name": "Bob"}})}}},
        {"data": {"assignment": {"name": "Lab 2", "pointsPossible": 10, "submissionsConnection": nodes(
            {"score": 9, "user": {"name": "Ada"}}, {"score": None, "user": {"name": "Bob"}})}}},
        finished=True)
    assert run(min_grade_analyzer, canvas, "CS-1").stdout == "Ada@55.0@45.0(F) 70.0(C)\n"


def test_collect_reference_info():
    def edge(score, name):
        return {"node": {"currentScore": score, "enrollment": {"user": {"name": name}}}}
    canvas, _ = make_canvas({"data": {"course": {"assignmentGroupsConnection": nodes(
        {"name": "Labs", "gradesConnection": {"edges": [edge(96, "Bob"), edge(85, "Ada"), edge(None, "Cy")]}},
        {"name": "Exams", "gradesConnection": {"edges": [edge(91, "Bob"), edge(50, "Ada")]}},
        {"name": "Ungraded stuff", "gradesConnection": {"edges": [edge(100, "Ada")]}})}}}, finished=True)
    assert run(collect_reference_info, canvas, "CS-1").stdout == (
        "Ada@FA26:CS-1 Labs:+\nBob@FA26:CS-1 Labs:+++ Exams:++\n")


@pytest.fixture
def download():
    """requests.get returns the url as the content, and an error for urls with missing in them"""
    def get(url, **kwargs):
        response = MagicMock(status_code=404 if "missing" in url else 200, content=url.encode())
        response.iter_content.return_value = [url.encode()]
        response.__enter__.return_value = response
        return response
    with patch("requests.get", get):
        yield


def test_download_submissions(tmp_path, monkeypatch, download):
    monkeypatch.chdir(tmp_path)
    submission = {"attachments": [{"url": "http://x/a", "displayName": "a.py"},
                                  {"url": "http://x/missing", "displayName": "b.py"}],
                  "user": {"name": "Ada L"},
                  "commentsConnection": nodes({"comment": "nice", "attachments": [
                      {"url": "http://x/c", "displayName": "c.txt"}]})}
    data = {"data": {"assignment": {"submissionsConnection": nodes(submission)}}}
    canvas, _ = make_canvas(data)
    assert "1 submissions to download" in run(download_submissions, canvas, "CS-1", "Lab 1").output
    assert not list(tmp_path.iterdir())
    canvas, _ = make_canvas(data)
    assert "error 404 fetching http://x/missing" in run(download_submissions, canvas, "CS-1", "Lab 1",
                                                        "--no-dryrun").output
    directory = tmp_path / "Lab_1" / "Ada_L"
    assert {p.name: p.read_text() for p in directory.iterdir()} == {
        "submission1.py": "http://x/a", "comment1.txt": "nice", "comment1attachment1.txt": "http://x/c"}


def test_code_similarity(tmp_path, monkeypatch, download):
    import canvas_sak.commands.code_similarity as module
    config = tmp_path / "canvas_sak.ini"
    config.write_text("[MOSS]\nuserid=1\n")
    monkeypatch.setattr(module, "config_ini", str(config))
    canvas, course = make_canvas()
    course.get_users.return_value = [SimpleNamespace(id=3, name="Ada L")]
    course.get_assignment.return_value.get_submissions.return_value = [
        SimpleNamespace(user_id=3, attachments=[SimpleNamespace(filename="my a.py", url="http://x/a")]),
        SimpleNamespace(user_id=4, attachments=[SimpleNamespace(filename="b.py", url="http://x/b")])]
    with patch("mosspy.Moss"):
        result = run(code_similarity, canvas, "CS-1", "Lab 1", "py")
    assert "Ada_L/my_a.py" in result.output
    assert "would upload 1 files to MOSS" in result.output


@pytest.mark.parametrize("states, args, exit_code, message", [
    (["running", "completed"], [], 0, "quiz import completed successfully"),
    (["failed"], [], 1, "quiz import failed"),
    ([], ["--no-wait"], 0, "migration started with id 9"),
])
def test_upload_qti_quiz(tmp_path, states, args, exit_code, message):
    qti = tmp_path / "quiz.zip"
    qti.write_bytes(b"zip")
    canvas, course = make_canvas()
    course.create_content_migration.return_value = SimpleNamespace(
        id=9, pre_attachment={"upload_url": "http://upload", "upload_params": {"k": "v"}})
    course.get_content_migration.side_effect = [SimpleNamespace(id=9, workflow_state=s) for s in states]
    with patch("requests.post", return_value=SimpleNamespace(status_code=201)) as post:
        result = run(upload_qti_quiz, canvas, "CS-1", str(qti), "--poll-interval", "0", *args)
    assert result.exit_code == exit_code
    assert message in result.output
    assert post.call_args.args == ("http://upload",)
    assert post.call_args.kwargs["data"] == {"k": "v"}
