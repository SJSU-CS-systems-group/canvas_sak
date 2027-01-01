"""Tests that download a course and upload it to another one, or upload it twice"""

import re
from datetime import datetime

import pytest

from canvas_sak.commands.download_canvas_course import download_course_content
from canvas_sak.commands.upload_canvas_course import upload_course_content
from tests.fake_course import HOST, FakeCourse, Item, run, snapshot, write_files
from tests.local_course import LocalCourse


@pytest.fixture(params=["canvas", "uncanvas"])
def make_course(request, tmp_path):
    """every test is run for both: the commands can't tell the difference"""
    return FakeCourse if request.param == "canvas" else lambda id: LocalCourse(id, tmp_path / f"course{id}")


@pytest.fixture
def old(make_course):
    return make_course(1)


@pytest.fixture
def new(make_course):
    return make_course(9)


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

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_file_without_a_title(self, new, content, dryrun):
        """any assignment that is missing can be the one in the file"""
        new.create_assignment({"name": "Lab 5"})
        write_files(content, {"assignments/a.md": "# Lab 3\n\nthree\n",
                              "modules": "# Week 1\n  * Lab 3; Assignment\n  * Lab 4; Assignment\n"
                                         "  * Lab 5; Assignment\n  * a; File; target=course files/a.txt\n"})
        result = upload(new, content, "--all", dryrun=dryrun)
        assert result.exit_code == 1
        assert "not uploaded: Assignment a.md\n" in result.output
        assert "skipping item Lab 3 in Week 1" in result.output
        assert "would create item Lab 3" not in result.output
        # it is known that this one is in b.md
        assert "skipping item Lab 4" not in result.output
        if not dryrun:
            assert [a.name for a in new.assignments] == ["Lab 5", "Lab 4"]
            # only what can be missing because of it
            assert [i.title for i in new.modules[0].items] == ["Lab 4", "Lab 5", "a"]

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
        files.lose_file()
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


DISCUSSIONS = ("--discussions",)


class TestDiscussions:
    def test_same_title(self, old, new, content):
        old.create_discussion_topic(title="Week", message="<p>one</p>")
        old.create_discussion_topic(title="Week", message="<p>two</p>")
        download(old, content, *DISCUSSIONS)
        result = upload(new, content, *DISCUSSIONS)
        assert result.exit_code == 0, result.output
        assert sorted((t.title, t.message) for t in new.topics) == [("Week", "<p>one</p>"), ("Week", "<p>two</p>")]

        before = snapshot(new.topics)
        assert upload(new, content, *DISCUSSIONS).exit_code == 0
        assert snapshot(new.topics) == before
        for dryrun in True, False:
            result = upload(new, content, *DISCUSSIONS, "--force", dryrun=dryrun)
            assert result.exit_code == 1
            message = next(line for line in result.output.splitlines() if "can't match" in line)
            assert all(part in message for part in ["Week.md", "Week-2.md", *(str(t["id"]) for t in before)])
            assert snapshot(new.topics) == before

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_downloaded_by_an_earlier_version(self, new, content, dryrun):
        """without a title. an empty discussion in its place would look like the real one to the next upload"""
        write_files(content, {"modules": "# Week 1\n  * Week; Discussion\n  * talk; Discussion; target=Week 2\n",
                              "discussions/Week.md": "# Week\none\n", "discussions/b.md": "title: Week 2\n\ntwo\n"})
        result = upload(new, content, *DISCUSSIONS, "--modules", dryrun=dryrun)
        assert result.exit_code == 1 and "not uploaded: Discussion Week.md\n" in result.output
        assert "skipping item Week in Week 1" in result.output
        if not dryrun:
            assert [t.title for t in new.topics] == ["Week 2"]
            write_files(content, {"discussions/Week.md": "title: Week\n\none\n"})
            assert upload(new, content, *DISCUSSIONS, "--modules").exit_code == 0
            topic = next(t for t in new.topics if t.title == "Week")
            assert topic.message == "<p>one</p>"
            assert topic.id in [i.content_id for i in new.modules[0].items]

    @pytest.mark.parametrize("graded", [True, False])
    def test_force_keeps_the_grading_type(self, new, content, graded):
        """there is no header for it"""
        new.create_discussion_topic(title="Week", **({"assignment": {"grading_type": "letter_grade"}} if graded else {}))
        write_files(content, {"discussions/a.md": "title: Week\npoints: 5\n\nx\n"})
        assert upload(new, content, *DISCUSSIONS, "--force").exit_code == 0
        assignment, = new.assignments
        assert assignment.points_possible == 5
        assert assignment.grading_type == ("letter_grade" if graded else "points")

    def test_force_updates_the_only_one(self, old, new, content):
        old.create_discussion_topic(title="Week", message="<p>one</p>")
        topic = new.create_discussion_topic(title="Week", message="<p>old</p>")
        download(old, content, *DISCUSSIONS)
        assert upload(new, content, *DISCUSSIONS, "--force").exit_code == 0
        assert topic.message == "<p>one</p>" and len(new.topics) == 1

    @pytest.mark.parametrize("dates", [
        {"delayed_post_at": "2030-01-07T18:00:00Z", "lock_at": "2030-01-14T18:00:00Z"},
        {"delayed_post_at": "2030-01-07T18:00:00Z"}, {"lock_at": "2030-01-14T18:00:00Z"}])
    def test_opening_and_closing_times(self, old, new, content, dates):
        old.create_discussion_topic(title="Week", message="<p>x</p>", **dates)
        download(old, content, *DISCUSSIONS)
        assert upload(new, content, *DISCUSSIONS).exit_code == 0
        topic, = new.topics
        for name in "delayed_post_at", "lock_at":
            assert same_time(getattr(topic, name), dates.get(name))
        # the dates of an assignment would make it graded
        assert topic.assignment_id is None and not new.assignments

    def test_dates_of_a_graded_discussion_are_the_ones_of_its_assignment(self, old, new, content):
        """canvas shows the date of the assignment as the one of the topic too"""
        until = "2030-01-14T18:00:00Z"
        old.create_discussion_topic(title="Week", message="<p>x</p>", lock_at=until, delayed_post_at="2030-01-07T18:00:00Z",
                                    assignment={"points_possible": 2.0, "lock_at": until})
        download(old, content, *DISCUSSIONS)
        text = (content / "discussions/Week.md").read_text()
        assert "until: " in text and "lock_at: " not in text and "publish_at: " in text
        assert upload(new, content, *DISCUSSIONS).exit_code == 0
        assert same_time(new.assignments[0].lock_at, until) and new.topics[0].lock_at is None
        assert same_time(new.topics[0].delayed_post_at, "2030-01-07T18:00:00Z")

    def test_bad_date_does_not_stop_the_others(self, new, content):
        write_files(content, {"discussions/a.md": "title: A\nlock_at: tomorrow\n\nx\n", "discussions/b.md": "title: B\n\nx\n"})
        result = upload(new, content, *DISCUSSIONS)
        assert result.exit_code == 1 and "failed to upload A" in result.output
        assert [t.title for t in new.topics] == ["B"]

    def test_images(self, old, new, content, tmp_path):
        (tmp_path / "x.png").write_text("png")
        id = old.upload(str(tmp_path / "x.png"), parent_folder_path="", name="x.png")[1]["id"]
        old.create_discussion_topic(title="Week", message=f'<p><img src="{HOST}/courses/1/files/{id}/preview" alt="x"></p>')
        download(old, content, *DISCUSSIONS, "--files", "true")
        assert upload(new, content, *DISCUSSIONS).exit_code == 0
        assert f'src="/courses/9/files/{new.files[0].id}/preview"' in new.topics[0].message


def test_announcement_keeps_its_closing_time_and_options(old, new, content):
    old.create_discussion_topic(title="Hi", message="<p>x</p>", is_announcement=True, allow_rating=True,
                                lock_at="2030-01-14T18:00:00Z")
    download(old, content, "--announcements", "true")
    assert upload(new, content, "--announcements", "true").exit_code == 0
    topic, = new.topics
    assert topic.message == "<p>x</p>" and topic.is_announcement
    assert same_time(topic.lock_at, "2030-01-14T18:00:00Z") and str(topic.allow_rating).lower() == "true"


@pytest.mark.parametrize("date", [{}, {"delayed_post_at": "2030-01-07T18:00:00Z"}], ids=["", "with a date"])
def test_announcement_that_is_not_published(old, new, content, date):
    """nobody could see it in the old course"""
    old.create_discussion_topic(title="Draft", message="<p>x</p>", is_announcement=True, published=False, **date)
    old.create_discussion_topic(title="Hi", message="<p>x</p>", is_announcement=True)
    download(old, content, "--announcements", "true")
    result = upload(new, content, "--announcements", "true")
    assert result.exit_code == 0, result.output
    if date and isinstance(old, FakeCourse):
        # canvas also says that it is not published if it is scheduled
        later = next(t for t in new.topics if t.title == "Draft")
        assert same_time(later.delayed_post_at, date["delayed_post_at"])
    else:
        assert [t.title for t in new.topics] == ["Hi"]
        assert "Draft is not published" in result.output


@pytest.mark.parametrize("dryrun", [True, False])
def test_draft_that_is_published_later(new, content, dryrun):
    """only a course of uncanvas-sak can have one"""
    draft = new.create_discussion_topic(title="Exam", message="<p>old</p>", is_announcement=True, published=False)
    write_files(content, {"announcements/a.md": "title: Exam\n\nnew\n"})
    result = upload(new, content, "--announcements", "true", "--force", dryrun=dryrun)
    assert result.exit_code == 0, result.output
    assert (draft.published, draft.message) == ((False, "<p>old</p>") if dryrun else (True, "<p>new</p>"))


def test_draft_with_the_title_of_another_announcement(old, new, content, make_course):
    """the file of the draft is not uploaded, so the other one can only be meant for the other one"""
    for course in old, new:
        for published in True, False:
            course.create_discussion_topic(title="Reminder", message=f"{course is old} {published}", is_announcement=True,
                                           published=published)
    download(old, content, "--announcements", "true")
    third = make_course(8)
    third.create_discussion_topic(title="Reminder", message="draft", is_announcement=True, published=False)
    for course, expected in (new, {(True, "True True"), (False, "False False")}), (third, {(True, "True True"), (False, "draft")}):
        result = upload(course, content, "--announcements", "true", "--force")
        assert result.exit_code == 0, result.output
        topics = course.get_discussion_topics(only_announcements=True)
        assert {(t.published, re.sub("</?p>", "", t.message).strip()) for t in topics} == expected


def test_one_of_two_drafts_is_published(old, content):
    """nothing tells which one it is for"""
    for _ in range(2):
        old.create_discussion_topic(title="Reminder", message="x", is_announcement=True, published=False)
    write_files(content, {"announcements/a.md": "title: Reminder\n\nx\n", "announcements/b.md": "title: Reminder\npublished: false\n\nx\n"})
    result = upload(old, content, "--announcements", "true", "--force")
    assert result.exit_code == 1 and "can't match" in result.output
    assert [topic.published for topic in old.get_discussion_topics(only_announcements=True)] == [False, False]


class TestSettingsOfModules:
    """without them the students can see what they shouldn't, or can't see what they should"""

    UNLOCK = "2030-04-01T17:00:00Z"

    @pytest.mark.parametrize("settings", [
        {}, {"published": False}, {"unlock_at": UNLOCK}, {"unlock_at": UNLOCK, "published": False},
        {"require_sequential_progress": True}, {"require_sequential_progress": True, "published": False}])
    def test_modules(self, old, new, content, settings):
        old.create_module({"name": "Week 1", "published": True, **settings})
        download(old, content, "--modules")
        assert upload(new, content, "--modules").exit_code == 0
        module, = new.modules
        assert module.published == settings.get("published", True)
        assert same_time(module.unlock_at, settings.get("unlock_at"))
        assert module.require_sequential_progress == settings.get("require_sequential_progress", False)

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_prerequisites(self, old, new, content, dryrun):
        """the first module is in the course already, and names can have commas"""
        ids = [old.create_module({"name": name}).id for name in ("Week 1", "Lists, trees", "trees")]
        old.create_module({"name": "Exam", "prerequisite_module_ids": ids[:2]})
        old.create_module({"name": "End", "prerequisite_module_ids": ids[2:]})
        new.create_module({"name": "Week 1"})
        download(old, content, "--modules")
        result = upload(new, content, "--modules", dryrun=dryrun)
        assert result.exit_code == 0, result.output
        names = {module.id: module.name for module in new.modules}
        assert {module.name: [names[id] for id in module.prerequisite_module_ids] for module in new.modules} == (
            {"Week 1": []} if dryrun else
            {"Week 1": [], "Lists, trees": [], "trees": [], "Exam": ["Week 1", "Lists, trees"], "End": ["trees"]})

    @pytest.mark.parametrize("names, prereqs, expected", [
        (["Part 1", "Part 1,2", "2, 3"], "Part 1,2, 3", ["Part 1", "2, 3"]), (["Part 1", "Part 1,2"], "Part 1,2", ["Part 1,2"]),
        (["Week 1 ; sequential"], "Week 1", ["Week 1"]), (["A", "B"], " A , B ", ["A", "B"])])
    def test_names_of_prerequisites(self, new, content, names, prereqs, expected):
        write_files(content, {"modules": "".join(f"# {name}\n" for name in names) + f"# Exam; prereqs={prereqs}\n  * x; SubHeader\n"})
        for _ in range(2):  # the second time they are there
            result = upload(new, content, "--modules")
            assert result.exit_code == 0, result.output
            assert len(new.modules) == len(names) + 1
        ids = {module.id: module.name for module in new.modules}
        assert [ids[id] for id in new.modules[-1].prerequisite_module_ids] == expected

    def test_module_whose_name_ends_with_a_space(self, old, new, content):
        first = old.create_module({"name": "Week 1 ", "require_sequential_progress": True})
        old.create_module({"name": "Week 2", "prerequisite_module_ids": [first.id]})
        new.create_module({"name": "Week 1 "})
        download(old, content, "--modules")
        result = upload(new, content, "--modules")
        assert result.exit_code == 0, result.output
        assert len(new.modules) == 2 and new.modules[1].prerequisite_module_ids == [new.modules[0].id]

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_prerequisite_that_is_not_there(self, new, content, dryrun):
        """without it everybody could open the module. a prerequisite has to be before the module"""
        write_files(content, {"modules": "# Week 1; prereqs=Week 2\n# Week 2\n", "assignments/a.md": "title: Lab\n\nx\n"})
        result = upload(new, content, "--all", dryrun=dryrun)
        assert result.exit_code == 1 and "Week 1" in result.output and "no module Week 2" in result.output
        assert not new.modules and not new.assignments

    @pytest.mark.parametrize("options, published, unlock_at", [
        ("unlock=2030-04-01-10:00; published=true", True, datetime(2030, 4, 1, 10).astimezone().isoformat()),
        ("published=False; sequential; unlock=2030-04-01-10:00", False, datetime(2030, 4, 1, 10).astimezone().isoformat()),
        ("unlock=2030-04-01T10:00", True, datetime(2030, 4, 1, 10).astimezone().isoformat()),
        ("prereqs=", True, None), ("sequential=false", True, None), ("unlock=", True, None)])
    def test_written_by_hand(self, new, content, options, published, unlock_at):
        write_files(content, {"modules": f"# Week 1; {options}\n"})
        assert upload(new, content, "--modules").exit_code == 0
        module, = new.modules
        assert module.published == published and same_time(module.unlock_at, unlock_at)
        assert module.require_sequential_progress == ("sequential;" in options)

    @pytest.mark.parametrize("date", ["tomorrow", "2030-04-01T99:00:00Z"])
    @pytest.mark.parametrize("dryrun", [True, False])
    def test_bad_date(self, new, content, date, dryrun):
        """before anything is uploaded"""
        write_files(content, {"modules": f"# Week 1\n# Week 2; unlock={date}\n", "assignments/a.md": "title: Lab\n\nx\n"})
        result = upload(new, content, "--all", dryrun=dryrun)
        assert result.exit_code == 1 and "Week 2" in result.output and date in result.output
        assert not new.modules and not new.assignments

    def test_items(self, old, new, content, tmp_path):
        (tmp_path / "key.txt").write_text("SECRET")
        id = old.upload(str(tmp_path / "key.txt"), parent_folder_path="", name="key.txt")[1]["id"]
        module = old.create_module({"name": "Week 1", "published": True})
        for published in False, True:
            module.create_module_item({"title": f"key {published}", "type": "File", "content_id": id, "indent": 0,
                                       "published": published})
        download(old, content, "--modules", "--files", "true")
        assert upload(new, content, "--modules", "--files").exit_code == 0
        assert [(item.title, item.published) for item in new.modules[0].items] == [("key False", False), ("key True", True)]

    def test_canvas_only_hides_what_is_there(self, content):
        """its documentation doesn't have published for something new, only for changing it"""
        course = FakeCourse(9)
        create = course.create_module

        def create_module(params):
            module = create({name: value for name, value in params.items() if name != "published"})
            create_item = module.create_module_item

            def create_module_item(params):
                item = create_item({name: value for name, value in params.items() if name != "published"})
                item.edit = lambda module_item: item.update(**module_item)
                return item
            module.create_module_item = create_module_item
            module.edit = lambda module: course.modules[-1].update(**module)
            return module
        course.create_module = create_module
        write_files(content, {"modules": "# A; published=False\n  * x; SubHeader; published=False\n  * y; SubHeader\n"})
        assert upload(course, content, "--modules").exit_code == 0
        module, = course.modules
        assert not module.published and [item.published for item in module.items] == [False, True]


class TestLinksToModules:
    @pytest.fixture(autouse=True)
    def files(self, content):
        text = "title: {}\n\n[w](MODULE[Week 1]) [x](MODULE[Week 2])\n"
        write_files(content, {
            "modules": "# Week 1\n  * a; Page\n# Week 2;published=false\n  * b; Assignment\n",
            **{f"{directory}/x.md": text.format(title) for directory, title in (
                ("pages", "a"), ("assignments", "b"), ("discussions", "c"), ("announcements", "d"))}})

    EVERYTHING = ("--all", "--announcements", "true")

    def bodies(self, course):
        return [course.pages[0].body, course.assignments[0].description, *(topic.message for topic in course.topics)]

    def test_new_course(self, new, content):
        """the modules can only get their items after everything else, but the links need their ids"""
        result = upload(new, content, *self.EVERYTHING)
        assert result.exit_code == 0 and "not found" not in result.output, result.output
        first, second = new.modules
        links = [f"/courses/9/modules/{module.id}" for module in (first, second)]
        bodies = self.bodies(new)
        assert len(bodies) == 4 and all(re.findall('href="(.*?)"', body) == links for body in bodies)
        assert (first.published, second.published) == (True, False)
        assert [[item.title for item in module.get_module_items()] for module in (first, second)] == [["a"], ["b"]]
        assert result.output.count("creating Week 1 module") == 1 and "already present" not in result.output
        # and nothing is made again
        assert upload(new, content, *self.EVERYTHING).exit_code == 0
        assert [len(module.get_module_items()) for module in new.modules] == [1, 1]

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_name_that_is_escaped_in_html(self, new, content, dryrun):
        write_files(content, {"modules": "# Q&A 1\n", "pages/x.md": "title: a\n\n[w](MODULE[Q&A 1]) <a href='MODULE[Q&amp;A 1]'>x</a>\n",
                              **{f"{directory}/x.md": "title: b\n\nx\n" for directory in ("assignments", "discussions")}})
        result = upload(new, content, "--all", dryrun=dryrun)
        assert "not found" not in result.output, result.output
        if not dryrun:
            assert re.findall("href=.(.*?)['\"]", new.pages[0].body) == [f"/courses/9/modules/{new.modules[0].id}"] * 2

    def test_dryrun(self, new, content):
        result = upload(new, content, *self.EVERYTHING, dryrun=True)
        assert result.exit_code == 0 and "not found" not in result.output, result.output
        assert result.output.count("would create Week 1 module") == 1 and "would create item a in Week 1" in result.output
        assert not new.modules

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_module_that_is_nowhere(self, new, content, dryrun):
        write_files(content, {"modules": "# Week 1\n"})
        output = upload(new, content, "--all", dryrun=dryrun).output
        assert "module Week 2 not found" in output and "module Week 1 not found" not in output


def same_time(a, b):
    a, b = (date and datetime.fromisoformat(date.replace("Z", "+00:00")) for date in (a, b))
    return a == b


class TestWithoutModulesFile:
    @pytest.fixture(autouse=True)
    def files(self, content):
        write_files(content, {"assignments/lab.md": "title: Lab\n\nx\n"})

    def test_all(self, new, content):
        """a course doesn't need modules, as it doesn't need anything else"""
        result = upload(new, content, "--all")
        assert result.exit_code == 0 and "no modules file" in result.output
        assert [a.name for a in new.assignments] == ["Lab"] and not new.modules

    def test_modules(self, new, content):
        """it was asked for, so it is a mistake. nothing is uploaded before that is noticed"""
        result = upload(new, content, *ASSIGNMENTS, "--modules")
        assert result.exit_code == 1 and "no modules file" in result.output
        assert not new.assignments

    @pytest.mark.parametrize("name, option, kind", [
        ("modules", "--modules", "file"), ("ASSIGNMENT_RUBRICS.md", "--rubrics", "file"),
        ("rubrics", "--rubrics", "directory"), ("pages", "--pages", "directory"), ("files", "--files", "directory"),
        ("discussions", "--discussions", "directory")])
    @pytest.mark.parametrize("is_link", [False, True])
    def test_something_else(self, new, content, name, option, kind, is_link):
        """nothing is uploaded before that is noticed, and it is not taken for something that isn't there"""
        path = content / name
        if is_link:
            path.symlink_to("gone")
        elif kind == "file":
            path.mkdir()
        else:
            path.write_text("x")
        for args in ("--all",), (*ASSIGNMENTS, option):
            result = upload(new, content, *args)
            assert result.exit_code == 1 and f"{name} in {content} is not a {kind}" in result.output, result.output
            assert not new.assignments
        # it doesn't matter for the others
        assert upload(new, content, *ASSIGNMENTS).exit_code == 0

    @pytest.mark.parametrize("name", ["modules", "announcements"])
    def test_only_something_else(self, new, content, name):
        (content / "wrong").mkdir()
        (content / "wrong" / name).symlink_to("gone")
        result = upload(new, content / "wrong", "--all")
        assert result.exit_code == 1 and f"{name} in {content / 'wrong'} is not a" in result.output

    @pytest.mark.parametrize("dryrun", [False, True])
    def test_wrong_directory(self, new, content, dryrun):
        """nothing to upload at all is not what the user wanted"""
        result = upload(new, content / "typo", "--all", dryrun=dryrun)
        assert result.exit_code != 0 and "does not exist" in result.output
        result = upload(new, content / "assignments", "--all", dryrun=dryrun)
        assert result.exit_code == 1 and "no course content" in result.output


class TestFileNames:
    """download_files replaces the spaces in names, but everything still has to refer to the same file"""

    def add(self, course, tmp_path, *names):
        for name in names:
            source = tmp_path / "x"
            source.write_text(f"content of {name}")
            parent, _, base = name.rpartition("/")
            course.upload(str(source), parent_folder_path=parent, name=base)
        return {f"{f.folder}/{f.display_name}": f.id for f in course.files}

    def refer(self, course, *ids):
        """from an assignment and a module"""
        course.create_assignment({"name": "Lab", "description": "".join(
            f'<a href="{HOST}/courses/{course.id}/files/{id}?wrap=1">x</a>' for id in ids)})
        module = course.create_module({"name": "Week 1"})
        for id in ids:
            module.create_module_item({"title": f"item {id}", "type": "File", "indent": 0, "content_id": id})

    def referred(self, course):
        """the contents of what the assignment and the module refer to"""
        contents = {f.id: f.content.decode() for f in course.files}
        links = re.findall(rf"/courses/{course.id}/files/(\d+)", course.assignments[0].description)
        return [contents.get(int(id)) for id in links], [contents.get(i.content_id) for i in course.modules[0].items]

    @pytest.mark.parametrize("args", [[], ["--force"]])
    def test_upload_twice(self, old, new, content, tmp_path, args):
        ids = self.add(old, tmp_path, "spec 1.pdf", "my pics/a b.png")
        self.refer(old, *ids.values())
        download(old, content, "--all")
        expected = ["content of spec 1.pdf", "content of my pics/a b.png"]
        for _ in range(2):
            result = upload(new, content, "--all", *args)
            assert result.exit_code == 0, result.output
            assert self.referred(new) == (expected, expected)
            assert len(new.files) == 2
        # not in a folder called course_files
        assert {f.folder for f in new.files} == {"course files", "course files/my_pics"}

    def test_upload_to_the_same_course(self, old, content, tmp_path):
        ids = self.add(old, tmp_path, "spec 1.pdf")
        self.refer(old, *ids.values())
        download(old, content, "--all")
        old.clear_modules()
        before = snapshot(old.files)
        result = upload(old, content, "--all", "--force")
        assert result.exit_code == 0
        assert len(old.files) == 1 and self.referred(old) == (["content of spec 1.pdf"],) * 2
        # the name in the course is kept
        assert [f.display_name for f in old.files] == [f["display_name"] for f in before]

    @pytest.mark.parametrize("names", [["a b.txt", "a_b.txt"], ["a_b.txt", "a b.txt"], ["x y/a.txt", "x_y/a.txt"]])
    def test_names_that_become_the_same(self, old, new, content, tmp_path, names):
        ids = self.add(old, tmp_path, *names)
        self.refer(old, *ids.values())
        download(old, content, "--all")
        expected = [f"content of {name}" for name in names]
        for course in new, new, old:
            assert upload(course, content, "--all").exit_code == 0
            assert self.referred(course) == (expected, expected)

    def test_modules_from_before(self, new, content):
        """and from export-to-md: these have the name in the course"""
        write_files(content, {"files/course_files/spec_1.pdf": "pdf",
                              "modules": "# Week 1\n  * spec 1.pdf; File; target=course files/spec 1.pdf\n"})
        assert upload(new, content, "--files", "--modules").exit_code == 0
        assert [f.content for f in new.files] == [b"pdf"]
        assert new.modules[0].items[0].content_id == new.files[0].id

    def test_existing_files(self, new, content):
        write_files(content, {"files/a.txt": "one"})
        assert upload(new, content, "--files").exit_code == 0
        write_files(content, {"files/a.txt": "two"})
        result = upload(new, content, "--files")
        assert "a.txt already exists" in result.output and "--force" in result.output
        assert [f.content for f in new.files] == [b"one"]
        assert "would upload a.txt" in upload(new, content, "--files", "--force", dryrun=True).output
        upload(new, content, "--files", "--force")
        assert [f.content for f in new.files] == [b"two"]

    @pytest.mark.parametrize("args", [[], ["--files"]])
    def test_other_local_file(self, new, content, tmp_path, args):
        """export-to-md keeps the spaces, so both names can be there"""
        self.add(new, tmp_path, "a b.txt")
        write_files(content, {"files/course files/a b.txt": "content of a b.txt", "files/course files/a_b.txt": "other",
                              "assignments/a.md": "title: Lab\n\n[1](<../files/course files/a b.txt>) "
                                                  "[2](<../files/course files/a_b.txt>)\n",
                              "modules": "# Week 1\n  * a; File; target=course files/a b.txt\n"
                                         "  * b; File; target=course files/a_b.txt\n"})
        assert upload(new, content, *ASSIGNMENTS, "--modules", *args).exit_code == 0
        assert self.referred(new) == (["content of a b.txt", "other"],) * 2

    @pytest.mark.parametrize("args", [["--files"], ASSIGNMENTS])
    def test_placeholder_is_replaced(self, new, content, args):
        """the modules make one for a file that isn't there"""
        write_files(content, {"modules": "# Week 1\n  * a; File; target=course files/a.txt\n",
                              "assignments/a.md": "title: Lab\n\n[a](../files/a.txt)\n"})
        assert upload(new, content, "--modules").exit_code == 0
        assert len(new.files) == 1
        write_files(content, {"files/a.txt": "real"})
        assert upload(new, content, *args).exit_code == 0
        assert [f.content for f in new.files] == [b"real"]
        assert new.modules[0].items[0].content_id == new.files[0].id


def test_module_with_a_file_that_is_missing(new, content):
    """the name can be without a folder too"""
    write_files(content, {"modules": "# M\n  * notes.pdf; File\n  * a; File; target=course files/week 1/a.pdf\n"})
    result = upload(new, content, "--modules")
    assert result.exit_code == 0, result.output
    assert sorted(file.display_name for file in new.files) == ["a.pdf", "notes.pdf"]
    assert [item.title for item in new.modules[0].items] == ["notes.pdf", "a"]


@pytest.mark.parametrize("name", ["my notes.pdf", "week 1/my notes.pdf"])
@pytest.mark.parametrize("item", ["{}; File", "notes; File; target={}", "notes; File; target=course files/{}"])
@pytest.mark.parametrize("together", [True, False])
def test_module_with_a_file_that_is_there(new, content, name, item, together):
    """however it is written, it must not be replaced with an empty one"""
    write_files(content, {f"files/{name}": "real", "modules": f"# M\n  * {item.format(name)}\n"})
    if together:
        assert upload(new, content, "--files", "--modules").exit_code == 0
    else:
        assert upload(new, content, "--files").exit_code == 0
        assert upload(new, content, "--modules").exit_code == 0
    file, = new.files
    assert file.content == b"real" and new.modules[0].items[0].content_id == file.id


def test_module_with_a_missing_file_twice(new, content, monkeypatch):
    """the second item refers to the file that was made for the first"""
    uploads = []
    real = new.upload
    monkeypatch.setattr(new, "upload", lambda *args, **kwargs: uploads.append(kwargs) or real(*args, **kwargs))
    write_files(content, {"modules": "# M\n  * notes.pdf; File\n  * again; File; target=course files/notes.pdf\n"})
    assert upload(new, content, "--modules").exit_code == 0
    assert len(uploads) == 1
    file, = new.files
    assert [item.content_id for item in new.modules[0].items] == [file.id, file.id]


class TestRubricFailures:
    RUBRIC = "Lab Rubric (10 pts)\n* Works (10 pts)\n  - Full (10 pts)\n  - None (0 pts)\n"

    @pytest.fixture(autouse=True)
    def files(self, content, new):
        write_files(content, {"rubrics/Lab.md": self.RUBRIC, "ASSIGNMENT_RUBRICS.md": "Lab Rubric (10 pts)\n  - Lab\n",
                              "assignments/lab.md": "title: Lab\n\nx\n", "modules": ""})
        self.attached = []
        new.create_rubric = lambda rubric: {"rubric": Item(id=77)}
        new.create_rubric_association = lambda rubric_association: self.attached.append(rubric_association)

    def fail(self, **kwargs):
        raise Exception("boom")

    def test_works(self, new, content):
        """in a new course, where a dry run can't find the assignments yet"""
        assert upload(new, content, "--all", dryrun=True).exit_code == 0
        assert not self.attached
        assert upload(new, content, "--all").exit_code == 0
        assert len(self.attached) == 1

    def test_create_fails(self, new, content):
        new.create_rubric = self.fail
        result = upload(new, content, "--all")
        assert result.exit_code == 1 and "not uploaded: Rubric Lab Rubric\n" in result.output
        assert not self.attached and [a.name for a in new.assignments] == ["Lab"]

    def test_attach_fails(self, new, content):
        new.create_rubric_association = self.fail
        result = upload(new, content, "--all")
        assert result.exit_code == 1 and "not uploaded: Rubric Lab Rubric for Lab\n" in result.output

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_what_is_skipped(self, new, content, dryrun):
        """like assignments that can't be matched"""
        new.create_assignment({"name": "Same"})
        new.create_assignment({"name": "Same"})
        write_files(content, {
            "rubrics/b.md": self.RUBRIC.replace("Works", "Other"),  # the same title
            "rubrics/c.md": self.RUBRIC.replace("Lab", "Third"),
            "rubrics/d.md": self.RUBRIC.replace("Lab", "Fourth"),
            "rubrics/e.md": "Fifth Rubric (10 pts)\nWorks: 10 points\n",
            "ASSIGNMENT_RUBRICS.md": "Third Rubric (10 pts)\n  - Same\nFourth Rubric (10 pts)\n  - Lab\n"
                                     "Nope (1 pts)\n  - Lab\n"})
        result = upload(new, content, "--all", dryrun=dryrun)
        assert result.exit_code == 1
        line = next(line for line in result.output.splitlines() if line.startswith("not uploaded"))
        assert line == "not uploaded: Rubric Lab Rubric, Rubric Nope, Rubric Third Rubric for Same, Rubric e.md"

    def test_missing_assignment(self, new, content):
        write_files(content, {"ASSIGNMENT_RUBRICS.md": "Lab Rubric (10 pts)\n  - Lab 9\n"})
        result = upload(new, content, "--all")
        assert result.exit_code == 1 and "not uploaded: Rubric Lab Rubric for Lab 9" in result.output
