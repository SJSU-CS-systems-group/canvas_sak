"""Tests for the assignments, discussions, and announcements of {download,upload}-course-content"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from canvas_sak import core
from canvas_sak.commands.download_canvas_course import (download_announcements, download_assignments,
                                                        download_discussions)
from canvas_sak.commands.set_due_dates import parse_date
from canvas_sak.commands.upload_canvas_course import (upload_announcements, upload_assignments,
                                                      upload_course_content, upload_discussions)
from canvas_sak.xml_util import utc_to_local

LAB = """\
title: Lab: 1/2
points: 20
assignment_group: Labs
submission_types: online_upload,online_url
available: 2026-08-24-13:00
due: 2026-08-31-13:00
until: 2026-09-01-13:00
published: false

do **this**
"""


@pytest.fixture
def records():
    names = {}
    with patch.dict(core.rr4name, names, clear=True), patch.dict(core.rr4id, {}, clear=True), \
            patch.dict(core.rr4url, {}, clear=True):
        yield core.rr4name


def make_course(assignments=(), topics=()):
    course = MagicMock(id=1)
    course.get_assignment_groups.return_value = [SimpleNamespace(name="Labs", id=3)]
    course.get_assignments.return_value = list(assignments)
    course.get_discussion_topics.return_value = list(topics)
    course.create_assignment.return_value = SimpleNamespace(id=5, html_url="http://x/5")
    return course


def write(tmp_path, name, text):
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(text)


class TestUploadAssignments:
    @pytest.fixture(autouse=True)
    def files(self, tmp_path, records):
        write(tmp_path, "assignments/lab.md", LAB)
        self.source = str(tmp_path / "assignments")

    def upload(self, course, dryrun=False, force=False):
        upload_assignments(course, self.source, dryrun, force)

    def test_create(self, records):
        course = make_course()
        self.upload(course)
        assert course.create_assignment.call_args.args == ({
            "name": "Lab: 1/2", "points_possible": 20.0, "grading_type": "points", "assignment_group_id": 3,
            "submission_types": ["online_upload", "online_url"], "published": False,
            "unlock_at": parse_date("2026-08-24-13:00"), "due_at": parse_date("2026-08-31-13:00"),
            "lock_at": parse_date("2026-09-01-13:00"), "description": "<p>do <strong>this</strong></p>"},)
        # the modules find it, instead of making an empty one
        assert records["AssignmentLab: 1/2"].id == 5

    def test_dryrun(self, capsys):
        course = make_course()
        self.upload(course, dryrun=True)
        course.create_assignment.assert_not_called()
        assert "would create Lab: 1/2 from lab.md" in capsys.readouterr().err

    def test_existing_needs_force(self):
        lab = make_assignment(edit=MagicMock())
        course = make_course([lab])
        self.upload(course)
        self.upload(course, force=True, dryrun=True)
        lab.edit.assert_not_called()
        self.upload(course, force=True)
        lab.edit.assert_called_once()
        edited = lab.edit.call_args.kwargs["assignment"]
        assert edited["points_possible"] == 20.0
        # it could be a letter grade, which the headers don't say
        assert "grading_type" not in edited
        course.create_assignment.assert_not_called()

    def test_unknown_group(self, tmp_path, capsys):
        write(tmp_path, "assignments/lab.md", LAB.replace("Labs", "Nope"))
        course = make_course()
        self.upload(course)
        course.create_assignment.assert_not_called()
        assert "failed to upload Lab: 1/2 from lab.md: assignment group not found: Nope" in capsys.readouterr().err

    def test_other_files(self, tmp_path, capsys):
        write(tmp_path, "assignments/lab-tests.zip", "zip")
        write(tmp_path, "assignments/notes.md", "# notes\n")
        course = make_course()
        self.upload(course)
        assert course.create_assignment.call_count == 1
        assert "notes.md does not have a title" in capsys.readouterr().err

    def test_images_and_module_links(self, tmp_path):
        write(tmp_path, "assignments/lab.md", "title: Lab\n\n![i](shot.png) [m](MODULE[Week 1])\n")
        write(tmp_path, "assignments/shot.png", "png")
        course = make_course()
        week = MagicMock(id=8)
        week.name = "Week 1"
        course.get_modules.return_value = [week]
        course.upload.return_value = (True, {"id": 77, "url": "http://x/77"})
        self.upload(course)
        description = course.create_assignment.call_args.args[0]["description"]
        assert 'src="/courses/1/files/77/preview"' in description
        assert 'href="/courses/1/modules/8"' in description
        # not mixed up with the images of the pages
        assert course.upload.call_args.kwargs == {"parent_folder_path": "assignments", "name": "shot.png"}

    def test_image_from_an_export(self, tmp_path):
        """export-to-md refers to the image in the files directory, which --files uploads to the same place"""
        write(tmp_path, "assignments/lab.md", "title: Lab\n\n![i](<../files/course files/pics/a b.png>)\n")
        write(tmp_path, "files/course files/pics/a b.png", "png")
        course = make_course()
        course.upload.return_value = (True, {"id": 77, "url": "http://x/77"})
        self.upload(course)
        assert course.upload.call_args.kwargs == {"parent_folder_path": "pics", "name": "a b.png"}
        assert "/courses/1/files/77/preview" in course.create_assignment.call_args.args[0]["description"]

    def test_bad_header(self, tmp_path, capsys):
        write(tmp_path, "assignments/bad.md", "title: Bad\ndue: tomorrow\n\nx\n")
        course = make_course()
        self.upload(course)
        assert [c.args[0]["name"] for c in course.create_assignment.call_args_list] == ["Lab: 1/2"]
        assert "failed to upload Bad" in capsys.readouterr().err

    def test_failure_does_not_stop_the_others(self, tmp_path, capsys):
        write(tmp_path, "assignments/z.md", "title: Z\n\nz\n")
        course = make_course()
        course.create_assignment.side_effect = [Exception("boom"), SimpleNamespace(id=6, html_url="http://x/6")]
        self.upload(course)
        assert course.create_assignment.call_count == 2
        assert "boom" in capsys.readouterr().err


def make_assignment(**kwargs):
    return SimpleNamespace(**{
        "id": 5, "name": "Lab: 1/2", "points_possible": 20.0, "assignment_group_id": 3, "published": False,
        "submission_types": ["online_upload", "online_url"], "unlock_at": "2026-08-24T20:00:00Z",
        "due_at": "2026-08-31T20:00:00Z", "lock_at": None, "description": "<p>do <strong>this</strong></p>", **kwargs})


class TestDownloadAssignments:
    def test_download_and_upload_again(self, tmp_path, records):
        course = make_course([make_assignment()])
        target = str(tmp_path / "assignments")
        download_assignments(course, target, dryrun=True)
        assert not list(tmp_path.iterdir())
        download_assignments(course, target, dryrun=False)
        assert [p.name for p in (tmp_path / "assignments").iterdir()] == ["Lab;_1-2.md"]
        course = make_course()
        upload_assignments(course, target, dryrun=False, force=False)
        uploaded = course.create_assignment.call_args.args[0]
        assert uploaded["name"] == "Lab: 1/2" and uploaded["points_possible"] == 20.0
        assert uploaded["published"] is False and uploaded["assignment_group_id"] == 3
        assert uploaded["submission_types"] == ["online_upload", "online_url"]
        assert uploaded["description"] == "<p>do <strong>this</strong></p>"
        assert "lock_at" not in uploaded

    def test_existing_file_is_kept(self, tmp_path):
        write(tmp_path, "assignments/Lab;_1-2.md", "mine")
        download_assignments(make_course([make_assignment()]), str(tmp_path / "assignments"), dryrun=False)
        assert (tmp_path / "assignments" / "Lab;_1-2.md").read_text() == "mine"

    def test_quizzes_and_discussions_are_not_assignments(self, tmp_path):
        course = make_course([make_assignment(submission_types=["online_quiz"]),
                              make_assignment(submission_types=["discussion_topic"])])
        download_assignments(course, str(tmp_path / "assignments"), dryrun=False)
        assert not list(tmp_path.iterdir())

    def test_no_description_or_points(self, tmp_path):
        course = make_course([make_assignment(description=None, points_possible=None, due_at=None, unlock_at=None,
                                              published=True)])
        download_assignments(course, str(tmp_path / "assignments"), dryrun=False)
        assert (tmp_path / "assignments" / "Lab;_1-2.md").read_text() == (
            "title: Lab: 1/2\nassignment_group: Labs\nsubmission_types: online_upload,online_url\n"
            "published: true\n\n")


    def test_description_from_canvas(self, tmp_path):
        """canvas adds the style of the institution, and pages have the url of this course"""
        html = ('<link rel="stylesheet" href="https://x.com/a.css"><p>see <a href="https://x.com/courses/1/pages/week-1" '
                'data-api-returntype="Page">week 1</a> and <a href="https://x.com/courses/2/pages/other">other</a></p>'
                '<script src="https://x.com/a.js"></script>')
        download_assignments(make_course([make_assignment(description=html)]), str(tmp_path / "a"), dryrun=False)
        assert (tmp_path / "a" / "Lab;_1-2.md").read_text().split("\n\n", 1)[1] == (
            "see [week 1](../pages/week-1) and [other](https://x.com/courses/2/pages/other)\n")

    def test_title_is_not_changed(self, tmp_path, records):
        """uploading finds the assignment by its title"""
        course = make_course([make_assignment(name="Lab  1", edit=MagicMock())])
        download_assignments(course, str(tmp_path / "a"), dryrun=False)
        upload_assignments(course, str(tmp_path / "a"), dryrun=False, force=True)
        course.create_assignment.assert_not_called()
        course.get_assignments()[0].edit.assert_called_once()


def make_discussion(**kwargs):
    return SimpleNamespace(**{"id": 9, "title": "Week 1: Compute", "message": "<p>say <strong>hi</strong></p>",
                              "assignment_id": None, "allow_rating": False, "only_graders_can_rate": False,
                              "published": True, **kwargs})


class TestDiscussions:
    def transfer(self, tmp_path, *topics, assignments=()):
        """Return the text of each downloaded file, and the params of each discussion made from them"""
        target = tmp_path / "discussions"
        download_discussions(make_course(assignments, topics), str(target), dryrun=False)
        course = make_course()
        course.create_discussion_topic.side_effect = lambda **params: SimpleNamespace(
            id=1, html_url="http://x/1", title=params["title"])
        upload_discussions(course, str(target), dryrun=False, force=False)
        return ({p.name: p.read_text() for p in target.iterdir()},
                [c.kwargs for c in course.create_discussion_topic.call_args_list])

    def test_download_and_upload_again(self, tmp_path, records):
        files, uploads = self.transfer(tmp_path, make_discussion())
        assert files == {"Week_1;_Compute.md": "title: Week 1: Compute\npublished: true\n\nsay **hi**\n"}
        assert uploads == [{"title": "Week 1: Compute", "published": "true", "discussion_type": "threaded",
                            "message": "<p>say <strong>hi</strong></p>"}]

    def test_graded(self, tmp_path, records):
        graded = make_assignment(id=7, points_possible=1.0, submission_types=["discussion_topic"])
        files, uploads = self.transfer(tmp_path, make_discussion(assignment_id=7, allow_rating=True, published=False),
                                       assignments=[make_assignment(), graded])
        assert "submission_types" not in files["Week_1;_Compute.md"]
        assert uploads[0]["assignment"] == {
            "points_possible": 1.0, "grading_type": "points", "assignment_group_id": 3,
            "unlock_at": parse_date(utc_to_local(graded.unlock_at)), "due_at": parse_date(utc_to_local(graded.due_at))}
        assert uploads[0]["allow_rating"] == "true" and "only_graders_can_rate" not in uploads[0]
        assert uploads[0]["published"] == "false"
        assert uploads[0]["message"] == "<p>say <strong>hi</strong></p>"

    def test_same_title_and_no_message(self, tmp_path, records):
        files, uploads = self.transfer(tmp_path, make_discussion(message=None), make_discussion(id=10))
        assert set(files) == {"Week_1;_Compute.md", "Week_1;_Compute-2.md"}
        assert sorted((u["title"], u["message"]) for u in uploads) == [
            ("Week 1: Compute", ""), ("Week 1: Compute", "<p>say <strong>hi</strong></p>")]

    def test_download_dryrun_and_existing_file(self, tmp_path):
        course = make_course(topics=[make_discussion()])
        download_discussions(course, str(tmp_path / "discussions"), dryrun=True)
        assert not list(tmp_path.iterdir())
        write(tmp_path, "discussions/Week_1;_Compute.md", "mine")
        download_discussions(course, str(tmp_path / "discussions"), dryrun=False)
        assert (tmp_path / "discussions" / "Week_1;_Compute.md").read_text() == "mine"

    def test_file_without_a_title(self, tmp_path, records, capsys):
        """such as the ones that were downloaded by earlier versions"""
        write(tmp_path, "discussions/a.md", "# Week 1\nhi\n")
        write(tmp_path, "discussions/b.md", "title: Week 2\n\nhi\n")
        course = make_course()
        course.create_discussion_topic.return_value = SimpleNamespace(id=1, html_url="http://x/1", title="Week 2")
        upload_discussions(course, str(tmp_path / "discussions"), dryrun=False, force=False)
        assert [c.kwargs["title"] for c in course.create_discussion_topic.call_args_list] == ["Week 2"]
        assert "a.md does not have a title header" in capsys.readouterr().err


class TestAnnouncements:
    def topic(self, **kwargs):
        return MagicMock(**{"id": 9, "title": "Hi", "message": "<p>hello</p>", "delayed_post_at": None,
                            "lock_at": None, **kwargs})

    def test_create(self, tmp_path):
        write(tmp_path, "announcements/a.md", "title: Hi\npublish_at: 2026-08-24-13:00\n\nhello\n")
        course = make_course()
        source = str(tmp_path / "announcements")
        upload_announcements(course, source, dryrun=True, force=False)
        course.create_discussion_topic.assert_not_called()
        upload_announcements(course, source, dryrun=False, force=False)
        assert course.create_discussion_topic.call_args.kwargs == {
            "title": "Hi", "message": "<p>hello</p>", "is_announcement": True,
            "delayed_post_at": parse_date("2026-08-24-13:00")}
        course.get_discussion_topics.assert_called_with(only_announcements=True)

    def test_existing_needs_force(self, tmp_path):
        write(tmp_path, "announcements/a.md", "title: Hi\n\nbye\n")
        topic = self.topic()
        course = make_course(topics=[topic])
        for force in False, True:
            upload_announcements(course, str(tmp_path / "announcements"), dryrun=False, force=force)
            assert topic.update.called == force
        topic.update.assert_called_once_with(title="Hi", message="<p>bye</p>")
        course.create_discussion_topic.assert_not_called()

    def test_unpublished_is_not_posted(self, tmp_path, capsys):
        write(tmp_path, "announcements/a.md", "title: Hi\npublished: false\n\nhello\n")
        course = make_course()
        upload_announcements(course, str(tmp_path / "announcements"), dryrun=False, force=True)
        course.create_discussion_topic.assert_not_called()
        assert "Hi is not published" in capsys.readouterr().err

    def test_download(self, tmp_path):
        course = make_course(topics=[self.topic(), self.topic(title="Later", delayed_post_at="2026-08-24T20:00:00Z")])
        download_announcements(course, str(tmp_path / "announcements"), dryrun=False)
        course.get_discussion_topics.assert_called_with(only_announcements=True)
        assert (tmp_path / "announcements" / "Hi.md").read_text() == "title: Hi\n\nhello\n"
        assert "publish_at: 2026-08-24-" in (tmp_path / "announcements" / "Later.md").read_text()

    def test_same_title(self, tmp_path, capsys):
        """every reminder is called Reminder"""
        first, second = self.topic(id=1, message="<p>one</p>"), self.topic(id=2, message="<p>two</p>")
        course = make_course(topics=[second, first])
        source = tmp_path / "announcements"
        download_announcements(course, str(source), dryrun=False)
        assert {p.name: p.read_text().split()[-1] for p in source.iterdir()} == {"Hi.md": "one", "Hi-2.md": "two"}
        upload_announcements(course, str(source), dryrun=False, force=True)
        assert not first.update.called and not second.update.called
        assert "can't match Hi-2.md, Hi.md" in capsys.readouterr().err


@pytest.mark.parametrize("args, posted", [
    (["--all"], False), (["--all", "--announcements", "true"], True), (["--announcements", "true"], True)])
def test_announcements_have_to_be_asked_for(args, posted, tmp_path, records):
    """posting last year's announcements notifies every student"""
    write(tmp_path, "announcements/a.md", "title: Hi\n\nhello\n")
    write(tmp_path, "modules", "")
    write(tmp_path, "assignments/lab.md", LAB)
    course = make_course()
    path = "canvas_sak.commands.upload_canvas_course"
    with patch(f"{path}.get_canvas_object"), patch(f"{path}.get_course", return_value=course), \
            patch(f"{path}.map_course_resource_records"):
        result = CliRunner().invoke(upload_course_content, ["C", *args, "--no-dryrun", "--source", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert course.create_discussion_topic.called == posted
    assert course.create_assignment.called == ("--all" in args)
    assert ("--announcements true" in result.output) == (not posted)
