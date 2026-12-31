"""Tests that download a course and upload it to another one, or upload it twice"""

import re

import pytest

from canvas_sak.commands.download_canvas_course import download_course_content
from canvas_sak.commands.upload_canvas_course import upload_course_content
from tests.fake_course import HOST, FakeCourse, run, snapshot, write_files


@pytest.fixture
def old():
    return FakeCourse(1)


@pytest.fixture
def new():
    return FakeCourse(9)


@pytest.fixture
def content(tmp_path):
    return tmp_path / "content"


def download(course, content, *args):
    result = run(download_course_content, course, "--no-dryrun", "--target", str(content), *args)
    assert result.exit_code == 0, result.output
    return result


def upload(course, content, *args, dryrun=False):
    return run(upload_course_content, course, "--dryrun" if dryrun else "--no-dryrun", "--source", str(content), *args)


ASSIGNMENTS = ("--assignments", "true")


class TestFailures:
    """a failed file must not be hidden by what the modules make in its place"""

    @pytest.fixture(autouse=True)
    def files(self, content):
        write_files(content, {
            "modules": "# Week 1\n  * Lab 3; Assignment\n  * read; Assignment; target=Lab 3\n  * Lab 4; Assignment\n",
            "assignments/a.md": "title: Lab 3\nassignment_group: Nope\n\nthree\n",
            "assignments/b.md": "title: Lab 4\nassignment_group: Labs\n\nfour\n"})

    def test_module_does_not_make_an_empty_assignment(self, new, content):
        result = upload(new, content, "--all")
        assert result.exit_code == 1
        assert "assignment group not found: Nope" in result.output
        assert [a.name for a in new.assignments] == ["Lab 4"]
        assert [i.title for i in new.modules[0].items] == ["Lab 4"]

        write_files(content, {"assignments/a.md": "title: Lab 3\nassignment_group: Labs\n\nthree\n"})
        result = upload(new, content, "--all")
        assert result.exit_code == 0, result.output
        assert {a.name: a.description for a in new.assignments} == {"Lab 3": "<p>three</p>", "Lab 4": "<p>four</p>"}
        lab3 = next(a for a in new.assignments if a.name == "Lab 3")
        assert [i.content_id for i in new.modules[0].items if i.title in ("Lab 3", "read")] == [lab3.id] * 2

    def test_dryrun(self, new, content):
        result = upload(new, content, "--all", dryrun=True)
        assert result.exit_code == 1
        assert "would create item Lab 4" in result.output
        assert "would create item Lab 3" not in result.output and "would create item read" not in result.output

    def test_failed_update_keeps_the_module_item(self, new, content):
        """the assignment is there, although it could not be updated"""
        new.create_assignment({"name": "Lab 3", "description": "old"})
        result = upload(new, content, "--all", "--force")
        assert result.exit_code == 1
        assert [i.title for i in new.modules[0].items] == ["Lab 3", "read", "Lab 4"]

    def test_failed_discussion(self, new, content):
        write_files(content, {"modules": "# Week 1\n  * Week; Discussion\n",
                              "discussions/a.md": "title: Week\npoints: 1\nassignment_group: Nope\n\nx\n"})
        assert upload(new, content, "--discussions", "--modules").exit_code == 1
        assert not new.topics and not new.modules[0].items


class TestSameTitle:
    @pytest.fixture(autouse=True)
    def courses(self, old, content):
        old.create_assignment({"name": "Lab", "description": "<p>one</p>"})
        old.create_assignment({"name": "Lab", "description": "<p>two</p>"})
        download(old, content, *ASSIGNMENTS)
        assert {p.name for p in (content / "assignments").iterdir()} == {"Lab.md", "Lab-2.md"}

    def test_both_are_created(self, new, content):
        result = upload(new, content, *ASSIGNMENTS)
        assert result.exit_code == 0, result.output
        assert sorted(a.description for a in new.assignments) == ["<p>one</p>", "<p>two</p>"]
        assert "modules and rubrics can only refer to one of them" in result.output

        before = snapshot(new.assignments)
        result = upload(new, content, *ASSIGNMENTS)
        assert result.exit_code == 0 and "already exists" in result.output
        assert snapshot(new.assignments) == before

    @pytest.mark.parametrize("in_course, files, args", [
        (2, 2, ["--force"]), (2, 1, ["--force"]), (1, 2, ["--force"]),
        (1, 2, []),  # one of them is missing, but which?
    ])
    @pytest.mark.parametrize("dryrun", [True, False])
    def test_ambiguous(self, new, content, in_course, files, args, dryrun):
        for i in range(in_course):
            new.create_assignment({"name": "Lab", "description": f"mine {i}"})
        if files == 1:
            (content / "assignments" / "Lab-2.md").unlink()
        write_files(content, {"assignments/z.md": "title: Other\n\nx\n"})
        before = snapshot(new.assignments)
        result = upload(new, content, *ASSIGNMENTS, *args, dryrun=dryrun)
        assert result.exit_code == 1
        assert snapshot(new.assignments)[:in_course] == before
        # the others are not affected
        assert [a.name for a in new.assignments[in_course:]] == ([] if dryrun else ["Other"])
        message = next(line for line in result.output.splitlines() if "can't match" in line)
        assert "Lab.md" in message and ("Lab-2.md" in message) == (files == 2)
        assert all(str(a["id"]) in message for a in before)

    def test_quiz_with_the_same_title_is_not_overwritten(self, new, content):
        """canvas has an assignment for each quiz"""
        (content / "assignments" / "Lab-2.md").unlink()
        quiz = new.create_assignment({"name": "Lab", "description": "quiz", "submission_types": ["online_quiz"]})
        assert upload(new, content, *ASSIGNMENTS, "--force").exit_code == 0
        assert quiz.description == "quiz" and quiz.submission_types == ["online_quiz"]
        assert [a.description for a in new.assignments] == ["quiz", "<p>one</p>"]


class TestFiles:
    """the description refers to files of the course that it comes from"""

    @pytest.fixture
    def files(self, old, tmp_path):
        ids = {}
        for name in "pics/Q&A shot.png", "spec 1.pdf":
            source = tmp_path / "x"
            source.write_text(name)
            parent, _, base = name.rpartition("/")
            ids[name] = old.upload(str(source), parent_folder_path=parent, name=base)[1]["id"]
        image, pdf = ids.values()
        old.create_assignment({"name": "Lab", "description": (
            f'<p><img src="{HOST}/courses/1/files/{image}/preview" alt="shot" data-api-endpoint="{HOST}/api/v1/courses/1/x">'
            f' <a class="instructure_file_link" href="{HOST}/courses/1/files/{pdf}?wrap=1">spec</a>'
            f' <a href="{HOST}/courses/2/files/{pdf}">other course</a></p>')})
        return old

    @pytest.mark.parametrize("args", [["--files"], []])
    def test_transfer(self, files, new, content, args):
        download(files, content, *ASSIGNMENTS, "--files", "true")
        assert (content / "files/course_files/pics/Q&A_shot.png").exists()
        result = upload(new, content, *ASSIGNMENTS, *args)
        assert result.exit_code == 0, result.output
        ids = {f.content.decode(): f.id for f in new.files}
        assert len(new.files) == 2  # each once, although --files uploads them too
        description = new.assignments[0].description
        assert f'src="/courses/9/files/{ids["pics/Q&A shot.png"]}/preview"' in description
        assert f'href="/courses/9/files/{ids["spec 1.pdf"]}?wrap=1"' in description
        assert re.findall(r"courses/(\d+)", description).count("1") == 0
        assert "/courses/2/files/" in description

    def test_upload_dryrun(self, files, new, content):
        download(files, content, *ASSIGNMENTS, "--files", "true")
        result = upload(new, content, *ASSIGNMENTS, dryrun=True)
        assert result.exit_code == 0 and not new.files
        assert "would upload" in result.output

    def test_file_that_is_not_in_the_course(self, files, content):
        files.files.pop(0)
        result = download(files, content, *ASSIGNMENTS, "--files", "true")
        text = (content / "assignments/Lab.md").read_text()
        assert f"{HOST}/courses/1/files/" in text and "../files/course_files/spec_1.pdf" in text
        assert re.search(r"Lab: .*/courses/1/files/\d+/preview is not in the files of the course", result.output)

    def test_files_that_are_not_downloaded(self, files, content):
        result = download(files, content, *ASSIGNMENTS)
        assert "Lab needs files/course_files/spec_1.pdf, which is not there. use --files true" in result.output

    def test_link_to_another_page_is_not_a_file(self, new, content):
        write_files(content, {"assignments/a.md": "title: A\n\n[b](b.md) [c](../pages/c) [d](#d)\n",
                              "assignments/b.md": "title: B\n\nb\n"})
        assert upload(new, content, *ASSIGNMENTS).exit_code == 0
        assert not new.files
        assert 'href="b.md"' in new.assignments[0].description
