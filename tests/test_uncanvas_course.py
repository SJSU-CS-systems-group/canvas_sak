"""Tests for courses that are kept as files, with the commands that work on them"""

import os
from datetime import datetime, timedelta, timezone

import pytest

from canvas_sak import host
from canvas_sak.commands.announcement import post
from canvas_sak.commands.download_canvas_course import download_course_content
from canvas_sak.commands.list_due_dates import list_due_dates
from canvas_sak.commands.rubrics import format_rubric_definition, parse_rubric_definitions, rubrics
from canvas_sak.commands.set_course_image import set_course_image
from canvas_sak.commands.set_due_dates import set_due_dates
from canvas_sak.commands.settings_navigation import list_navigation, update_navigation
from canvas_sak.commands.update_assignment import update_assignment
from canvas_sak.commands.update_assignment_groups import update_assignment_groups
from canvas_sak.commands.upload_canvas_course import upload_course_content
from canvas_sak.commands.validate_course_setup import validate_course_setup
from canvas_sak.uncanvas.course import CourseError, parse_utc, read_yaml, to_utc, write_yaml
from canvas_sak.uncanvas_sak import Uncanvas
from tests.fake_course import run, write_files
from tests.local_course import LocalCourse


@pytest.fixture
def course(tmp_path):
    return LocalCourse(7, tmp_path / "course", sections=["Section A", "Section B"])


def files(course):
    """{path: content} of everything in the course"""
    return {os.path.relpath(os.path.join(parent, name), course.directory): open(os.path.join(parent, name), "rb").read()
            for parent, _, names in os.walk(course.directory) for name in names}


def everything(course):
    return [thing.values() for things in (
        course.get_assignments(), course.get_pages(), course.get_discussion_topics(), course.get_modules(),
        course.get_discussion_topics(only_announcements=True), course.get_quizzes(), course.get_rubrics(),
        course.get_assignment_groups()) for thing in things] + [(f.id, f.path) for f in course.get_files()]


@pytest.mark.parametrize("body", ["<p>a</p>", "", "\n", "a\r\nb\n\n", "---\nid: 5\n---\n", "é\u2028\t𝒳", "a: b\n---\nc"])
def test_text_stays_as_it_is(course, body):
    page = course.create_page({"title": "Week 1: Intro", "body": body})
    assert course.reopen().get_page(page.url).body == body


def test_everything_is_there_for_the_next_command(course, tmp_path):
    source = tmp_path / "x"
    source.write_text("x")
    file = course.upload(str(source), "a b", "ü #1.txt")[1]
    assignment = course.create_assignment({"name": "Lab: 1/2 \"x\"", "points_possible": 10, "published": "true",
                                           "due_at": "2026-02-01T23:59:00-08:00", "submission_types": ["online_upload"]})
    course.create_page({"title": "Yes", "publish_at": "2026-02-01T23:59:00-08:00"})
    course.create_quiz({"title": "2026-01-01"})
    course.create_discussion_topic(title="no", message="m", assignment={"points_possible": 3})
    course.create_discussion_topic(title="News", message="m", is_announcement=True)
    module = course.create_module({"name": "Week 1", "published": True})
    module.create_module_item({"title": "t", "type": "File", "indent": 1.0, "content_id": file["id"]})
    module.create_module_item({"title": "u", "type": "ExternalUrl", "indent": 0, "external_url": "https://x.test"})
    rubric = course.create_rubric({"title": "R", "criteria": {"0": {"description": "c", "points": 2.0, "long_description": "",
                                   "ratings": {"0": {"description": "r", "points": 2.0, "long_description": "l"}}}}})["rubric"]
    course.create_rubric_association({"rubric_id": rubric.id, "association_id": assignment.id, "use_for_grading": True})
    again = course.reopen()
    assert everything(again) == everything(course)
    assert again.get_assignments()[0].due_at == "2026-02-02T07:59:00Z"
    assert again.get_assignments()[0].published is True and again.get_pages()[0].published is False
    assert again.get_discussion_topics()[0].assignment_id == again.get_assignments()[1].id
    # nothing is used twice
    ids = [thing["id"] if isinstance(thing, dict) else thing[0] for thing in everything(again)]
    ids += [item.id for item in again.get_modules()[0].items]
    assert len(set(ids)) == len(ids) and max(ids) < again.settings["next_id"]


@pytest.mark.parametrize("update", [False, True])
def test_text_of_a_rubric_stays_as_it_is(course, tmp_path, monkeypatch, update):
    """canvas keeps the one of a criterion as html, but not the one of a rating"""
    monkeypatch.setattr(host, "_host", Uncanvas())
    text = ("R (2 pts)\n* code (2 pts): implement vector<T> & \"x\"\n\n  - it's &lt;b&gt;, not <b>\n"
            "  - full (2 pts): a<b>\n  - none (0 pts)\n")
    source, target = tmp_path / "content", tmp_path / "again"
    if update:
        write_files(source, {"rubrics/R.md": "R (2 pts)\n* old (2 pts): x\n"})
        assert run(upload_course_content, course, "--rubrics", "--no-dryrun", "--source", str(source)).exit_code == 0
    write_files(source, {"rubrics/R.md": text})
    result = run(upload_course_content, course, "--rubrics", "--force", "--no-dryrun", "--source", str(source))
    assert result.exit_code == 0, result.output
    assert run(download_course_content, course.reopen(), "--rubrics", "--no-dryrun", "--target", str(target)).exit_code == 0
    downloaded, = (target / "rubrics").iterdir()
    assert parse_rubric_definitions(downloaded.read_text().splitlines()) == parse_rubric_definitions(text.splitlines())
    # somebody can read and change it on GitHub
    assert "implement vector<T> & \"x\"" in (tmp_path / "course" / "rubrics.yml").read_text()
    assert "implement vector<T> & \"x\"" in downloaded.read_text() and "it's &lt;b&gt;, not <b>" in downloaded.read_text()


class TestMadeByHand:
    """somebody can edit the files on GitHub too"""

    def test_rubric(self, course, tmp_path):
        """also one that was made before canvas's way to keep the text was known"""
        write_files(course.directory, {"rubrics.yml":
            "- title: R\n  data:\n  - {description: a, points: 1, long_description: implement vector<T>}\n"
            "  - {description: b, points: 1, long_description: 5}\n  - {description: c, points: 1, long_description: }\n"})
        output = run(rubrics, course.reopen(), "R").output
        assert "* a (1 pts): implement vector<T>\n" in output and "* b (1 pts): 5\n" in output and "* c (1 pts)\n" in output
        again = course.reopen()
        again.save_rubrics()
        assert "implement vector<T>" in (tmp_path / "course" / "rubrics.yml").read_text()

    def test_file_without_settings(self, course):
        write_files(course.directory, {"pages/hello.html": "<p>hi</p>", "assignments/lab.html": "---\nname: Lab\n---\nx"})
        before = files(course)
        again = course.reopen()
        page, = again.get_pages()
        assert (page.title, page.url, page.body, page.published) == ("hello", "hello", "<p>hi</p>", False)
        assert again.get_assignments()[0].id != page.id
        # looking doesn't change anything
        assert files(course) == before
        # but the ids have to stay once something can refer to them
        module = again.create_module({"name": "Week 1"})
        module.create_module_item({"title": "Lab", "type": "Assignment", "indent": 0, "content_id": again.get_assignments()[0].id})
        last = course.reopen()
        assert last.get_modules()[0].items[0].target().name == "Lab" and last.get_page("hello").id == page.id

    def test_ids_are_not_used_twice(self, course):
        """whatever the next change is, everything keeps the id that something could refer to"""
        def ids(course):
            things = [*course.get_pages(), *course.get_assignments(), *course.get_modules(), *course.get_files(),
                      *course.get_rubrics(), *(item for module in course.get_modules() for item in module.items)]
            return {getattr(thing, "path", None) or getattr(thing, "title", None) or thing.name: thing.id for thing in things}

        lab = course.create_assignment({"name": "Lab"})
        write_files(course.directory, {
            "pages/a.html": "a", "files/x.txt": "x", "modules.yml": "- name: M\n  items:\n  - title: I\n",
            "rubrics.yml": "- title: R\n"})
        before = ids(course.reopen())
        again = course.reopen()  # it has only looked at the assignments
        again.get_assignment(lab.id).create_override({"course_section_id": again.get_sections()[0].id, "due_at": "2026-02-01"})
        last = course.reopen()
        assert ids(last) == before and len(set(before.values())) == len(before) == 6
        override = last.get_assignment(lab.id).overrides[0]["id"]
        assert last.create_page({"title": "new"}).id > max(override, *before.values()) and override not in before.values()

    def test_id_that_is_written_by_hand(self, course):
        write_files(course.directory, {"pages/a.html": "---\nid: 5000\n---\n"})
        assert course.reopen().create_page({"title": "b"}).id > 5000

    @pytest.mark.parametrize("files", [
        {"pages/a.html": "x", "pages/b.html": "---\nid: {}\n---\n"},
        {"announcements/z.html": "---\nid: {}\n---\n", "discussions/a.html": "x"},
        {"pages/a.html": "x", "assignments/a.html": "---\noverrides:\n- id: {}\n---\n"},
        {"pages/a.html": "x", "modules.yml": "- name: M\n  id: 1\n  items:\n  - id: {}\n"},
        {"pages/a.html": "x", "rubrics.yml": "- id: {}\n"},
        {"pages/a.html": "x", "files.yml": "{}: x.txt\n", "files/x.txt": "x"}])
    def test_ids_that_are_taken_already(self, course, files):
        """by something that is read later than what has no id yet"""
        next_id = course.reopen().settings["next_id"]
        write_files(course.directory, {path: text.replace("{}", str(next_id)) for path, text in files.items()})
        again = course.reopen()
        things = [*again.get_pages(), *again.get_discussion_topics(), *again.get_discussion_topics(only_announcements=True)]
        assert next_id not in [thing.id for thing in things if "id:" not in files[thing.path]]
        assert again.create_page({"title": "new"}).id > next_id

    def test_draft_of_an_announcement(self, course):
        """it is posted when it is published. without a date it would be the last one in the list"""
        write_files(course.directory, {"announcements/a.html": "---\ntitle: Exam\npublished: false\n---\nx"})
        draft, = course.reopen().get_discussion_topics(only_announcements=True)
        assert draft.posted_at is None
        draft.update(message="y")
        assert draft.posted_at is None
        draft.update(published=True)
        posted, = course.reopen().get_discussion_topics(only_announcements=True)
        assert posted.published and abs(datetime.now(timezone.utc) - parse_utc(posted.posted_at)) < timedelta(minutes=1)
        draft.update(message="z")
        assert draft.posted_at == posted.posted_at

    def test_draft_whose_date_is_removed(self, course):
        date = to_utc(datetime.now(timezone.utc) + timedelta(days=30))
        draft = course.create_discussion_topic(title="Exam", message="x", is_announcement=True, delayed_post_at=date, published=False)
        draft.update(published=True, delayed_post_at=None)
        assert parse_utc(draft.posted_at) <= datetime.now(timezone.utc)

    @pytest.mark.parametrize("days, posted_now", [(30, True), (-30, False)])
    def test_schedule_of_an_announcement_that_is_removed(self, course, tmp_path, days, posted_now):
        date = to_utc(datetime.now(timezone.utc) + timedelta(days=days))
        course.create_discussion_topic(title="Exam", message="x", is_announcement=True, delayed_post_at=date)
        write_files(tmp_path / "content", {"announcements/a.md": "title: Exam\npublish_at:\n\nnew\n"})
        result = run(upload_course_content, course.reopen(), "--announcements", "true", "--force", "--no-dryrun",
                     "--source", str(tmp_path / "content"))
        assert result.exit_code == 0, result.output
        topic, = course.reopen().get_discussion_topics(only_announcements=True)
        assert topic.delayed_post_at is None
        expected = datetime.now(timezone.utc) if posted_now else parse_utc(date)
        assert abs(expected - parse_utc(topic.posted_at)) < timedelta(minutes=1)

    @pytest.mark.parametrize("value, text", [("5", "5"), ("0", "0"), ("2.50", "2.5"), ("yes", "True"), ("no", "False")])
    def test_rubric_with_texts_that_look_like_something_else(self, course, value, text):
        texts = f"description: {value}, long_description: {value}"
        write_files(course.directory, {
            "rubrics.yml": f"- title: R\n  data:\n  - {{{texts}, points: 1, ratings: [{{{texts}, points: 1}}]}}\n"})
        rubric, = course.reopen().get_rubrics()
        assert format_rubric_definition(rubric.title, 1, rubric.data)[1:] == [
            f"* {text} (1 pts): {text}", f"  - {text} (1 pts): {text}"]

    def test_many_files_without_ids(self, course):
        write_files(course.directory, {f"pages/p{number}.html": f"text {number}" for number in range(1200)})
        again = course.reopen()
        again.create_page({"title": "new"})
        ids = [page.id for page in course.reopen().get_pages()]
        assert len(set(ids)) == len(ids) == 1201 and max(ids) < read_yaml(files(course)["course.yml"].decode(), "")["next_id"]
        assert b"text 7" in files(course)["pages/p7.html"] and b"id: " in files(course)["pages/p7.html"]

    def test_copied_file(self, course):
        page = course.create_page({"title": "a"})
        with open(os.path.join(course.directory, page.path)) as fd:
            write_files(course.directory, {"pages/b.html": fd.read()})
        with pytest.raises(CourseError, match=f"pages/a.html and pages/b.html have the same id, {page.id}.*remove"):
            course.reopen().get_pages()

    def test_sections_and_groups_without_ids(self, course):
        settings = read_yaml(files(course)["course.yml"].decode(), "course.yml")
        settings.update(sections=[{"name": "A"}, {"name": "B"}], assignment_groups=[{"name": "G"}])
        write_files(course.directory, {"course.yml": write_yaml(settings)})
        again = course.reopen()
        lab = again.create_assignment({"name": "Lab"})
        lab.create_override({"course_section_id": again.get_sections()[1].id, "due_at": "2026-02-01"})
        last = course.reopen()
        assert last.get_assignments()[0].assignment_group_id == last.get_assignment_groups()[0].id
        assert last.get_assignments()[0].overrides[0]["course_section_id"] == last.get_sections()[1].id
        assert last.get_assignments()[0].overrides[0]["title"] == "B"

    def test_lists_that_are_empty(self, course):
        write_files(course.directory, {"modules.yml": "- name: M\n  items:\n", "rubrics.yml": "- title: R\n  data:\n"})
        again = course.reopen()
        assert again.get_modules()[0].items == [] and again.get_rubrics()[0].data == []

    def test_names_that_are_numbers(self, course):
        settings = read_yaml(files(course)["course.yml"].decode(), "course.yml")
        write_files(course.directory, {"course.yml": write_yaml({**settings, "sections": [{"id": 1, "name": 0}, {"id": 2}]}),
                                       "assignments/a.html": "---\noverrides:\n- course_section_id: 1\n- title: 0\n---\n"})
        again = course.reopen()
        assert [section.name for section in again.get_sections()] == ["0", "2"]
        assert [override["title"] for override in again.get_assignments()[0].overrides] == ["0", "0"]

    @pytest.mark.parametrize("name", ["body", "path", "course", "self"])
    def test_settings_with_any_name(self, course, name):
        write_files(course.directory, {"pages/a.html": f"---\ntitle: a\n{name}: x\n---\ntext"})
        page = course.reopen().get_page("a")
        assert page.body == "text"
        page.edit({"title": "b"})
        assert f"{name}: x" in files(course)["pages/a.html"].decode()

    def test_module_items_without_a_target(self, course):
        write_files(course.directory, {"modules.yml": "- name: M\n  items:\n  - {title: a, type: Page}\n  - {title: b, type: File}\n",
                                       "pages/a.html": "", "files/x": "x"})
        assert [item.target() for item in course.reopen().get_modules()[0].items] == [None, None]

    @pytest.mark.parametrize("date, utc", [
        ("2026-02-01T10:00", "2026-02-01T18:00:00Z"), ("2026-07-01 10:00:00", "2026-07-01T17:00:00Z"),
        ("2026-02-01", "2026-02-01T08:00:00Z"), ("2026-02-01T10:00:00-05:00", "2026-02-01T15:00:00Z"), ("", None)])
    def test_dates(self, course, date, utc):
        write_files(course.directory, {"pages/a.html": f"---\npublish_at: {date}\n---\n"})
        assert course.reopen().get_pages()[0].publish_at == utc

    @pytest.mark.parametrize("text, body", [
        ("---\r\ntitle: T\r\npublished: false\r\n---\r\na\r\nb", "a\r\nb"), ("\ufeff---\ntitle: T\npublished: false\n---\nx", "x"),
        ("---\ntitle: T\npublished: false\n---", ""), ("--- \ntitle: T\npublished: false\n---  \n---\nx", "---\nx")])
    def test_settings_are_found(self, course, text, body):
        """other editors, and Windows, write them differently. announcements are published without them"""
        write_files(course.directory, {"announcements/a.html": text})
        topic, = course.reopen().get_discussion_topics(only_announcements=True)
        assert (topic.title, topic.published, topic.message) == ("T", False, body)

    def test_overrides(self, course):
        section = course.get_sections()[0]
        write_files(course.directory, {"assignments/a.html": (
            f"---\nname: A\noverrides:\n- course_section_id: {section.id}\n  unlock_at: 2027-02-01\n---\n")})
        again = course.reopen()
        override, = again.get_assignments()[0].overrides
        assert override["unlock_at"] == "2027-02-01T08:00:00Z" and override["title"] == section.name
        again.get_assignments()[0].get_override(override["id"]).edit({"due_at": "2027-02-02"})
        assert course.reopen().get_assignments()[0].overrides == [{**override, "due_at": "2027-02-02T08:00:00Z"}]

    @pytest.mark.parametrize("path, content, message", [
        ("announcements/a.html", "---\npublished: false\n\nx", "announcements/a.html is not usable"),
        ("pages/a.html", "---\npublish_at: soon\n---\n", "publish_at is not a date: soon"),
        ("pages/a.html", "---\na: [\n---\n", "pages/a.html is not usable"),
        ("pages/a.html", "---\njust text\n---\n", "pages/a.html is not usable"),
        ("pages/a.html", "---\nid: intro\n---\n", "id: intro is not usable"),
        ("files.yml", "intro: a.txt\n", "id: intro is not usable"),
        ("pages/a.html", "---\nid: no\n---\n", "id: False is not usable"),
        ("course.yml", "name: x\n", "id, next_id is missing"), ("course.yml", "", "id, name, next_id is missing")])
    def test_mistakes(self, course, path, content, message):
        write_files(course.directory, {path: content})
        with pytest.raises(CourseError, match=message):
            again = course.reopen()
            again.get_pages(), again.get_discussion_topics(only_announcements=True)

    def test_what_is_not_known_is_kept(self, course):
        write_files(course.directory, {"pages/a.html": "---\nid: 5\ntitle: a\nowner: me\n---\nx"})
        course.reopen().get_page("a").edit(wiki_page={"title": "b"})
        assert "owner: me" in files(course)["pages/a.html"].decode()

    def test_files(self, course):
        write_files(course.directory, {"files/a/b.txt": "b"})
        file, = course.reopen().get_files()
        assert (str(file), file.folder) == ("b.txt", "course files/a")
        assert [str(folder) for folder in course.reopen().get_folders()] == ["course files", "course files/a"]


def test_the_assignment_of_a_discussion_follows_it(course):
    topic = course.create_discussion_topic(title="a", message="", assignment={"points_possible": 5})
    topic.update(title="b", published=False)
    assignment = course.reopen().get_assignment(topic.assignment_id)
    assert (assignment.name, assignment.published, assignment.points_possible) == ("b", False, 5)


def test_names_that_only_differ_in_case(course, tmp_path):
    """on some computers that is the same file, and GitHub has to find it"""
    ids = {}
    for folder, name in ("", "A.txt"), ("", "a.txt"), ("Docs", "b.txt"), ("docs", "c.txt"), ("docs/New", "d.txt"):
        (tmp_path / "x").write_text(name)
        ids[name] = course.upload(str(tmp_path / "x"), folder, name)[1]["id"]
    again = course.reopen()
    there = [path for path in files(course) if path.startswith("files/")]
    assert sorted("files/" + file.path for file in again.get_files()) == sorted(there)
    for name in "a.txt", "b.txt", "c.txt", "d.txt":
        with open(again.get_file(ids[name]).local) as fd:
            assert fd.read() == name


def test_settings_that_are_not_known(course, capsys):
    page = course.create_page({"colour": "red", "title": "a"})
    assert page.title == "a" and "does not have colour" in capsys.readouterr().err


def test_the_date_of_an_announcement(course):
    topic = course.create_discussion_topic(title="a", message="", is_announcement=True, delayed_post_at="2026-02-01")
    topic.update(delayed_post_at="2026-03-01")
    assert topic.posted_at == topic.delayed_post_at == "2026-03-01T08:00:00Z"


class TestPages:
    def test_names(self, course):
        titles = {"Week 1: Intro": "week-1-intro", "week 1 intro": "week-1-intro-2", "a/b? <c>": "ab-c", "???": "page",
                  "../x": "x", "Über uns": "über-uns"}
        assert [course.create_page({"title": title}).url for title in titles] == list(titles.values())

    def test_one_front_page(self, course):
        first, second = (course.create_page({"title": title, "front_page": "true"}) for title in ("a", "b"))
        assert [page.front_page for page in course.reopen().get_pages()] == [False, True]
        first.edit(wiki_page={"front_page": True})
        assert [page.front_page for page in course.reopen().get_pages()] == [True, False]

    def test_unpublishing_ends_the_schedule(self, course):
        page = course.create_page({"title": "a", "publish_at": "2020-01-01T00:00:00Z"})
        page.edit(wiki_page={"title": "a", "body": "x"})
        assert page.publish_at
        page.edit(wiki_page={"published": "false"})
        assert page.publish_at is None and page.published is False


@pytest.mark.parametrize("folder, name", [("..", "x"), ("a/../..", "x"), ("", ".."), (".git", "x"), ("", "a/../../x"),
                                          ("", "..\\..\\x"), ("", ".git\\config"), ("a\\..\\..", "x")])
def test_files_stay_in_the_course(course, tmp_path, folder, name):
    (tmp_path / "x").write_text("x")
    with pytest.raises(CourseError):
        course.upload(str(tmp_path / "x"), folder, name)


class TestCommands:
    def test_due_dates(self, course, tmp_path):
        course.create_assignment({"name": "Lab 1"})
        dates = tmp_path / "dates"
        dates.write_text("Lab 1\tavailable=2026-02-01-09:00,due=2026-02-08-23:59\n"
                         "Lab 1 [Section B]\tdue=2026-02-09-23:59\nLab 1 [Nope]\tdue=2026-02-09-23:59\n")
        before = files(course)
        run(set_due_dates, course, str(dates))
        assert files(course) == before
        for _ in range(2):  # the second time it changes the override
            result = run(set_due_dates, course, str(dates), "--no-dryrun")
            assert "section not found: Nope" in result.output
            assert run(list_due_dates, course.reopen()).output == dates.read_text().rpartition("Lab 1 [Nope]")[0]
        assert "updating override" in result.output

    def test_update_assignment(self, course):
        assert run(update_assignment, course, "Essay", "--create", "--points", "5", "--peer-reviews").exit_code == 0
        result = run(update_assignment, course, "Essay", "--published", "--submission-types", "online_url,on_paper")
        assert result.exit_code == 0 and "Points Possible: 5.0" in result.output and "Assignment Group: Labs" in result.output
        essay, = course.reopen().get_assignments()
        assert essay.published and essay.submission_types == ["online_url", "on_paper"]
        assert "no peer reviews" in run(update_assignment, course, "Essay", "--peer-reviews").output

    def test_assignment_groups(self, course, tmp_path):
        for name in "Lab 1", "Quiz 1":
            course.create_assignment({"name": name})
        groups = tmp_path / "groups"
        groups.write_text("Labs: 60%\nLab 1\n\nQuizzes: 40%\nQuiz 1\n\n")
        assert run(update_assignment_groups, course, str(groups), "--no-dryrun").exit_code == 0
        assert run(update_assignment_groups, course.reopen()).output == f"found Course 7\n{groups.read_text()}"

    def test_navigation(self, course):
        assert run(update_navigation, course, "modules", "Assign", "--no-dryrun").exit_code == 0
        output = run(list_navigation, course.reopen()).output
        assert output.endswith("visible:\n    Home\n    Modules\n    Assignments\nhidden:\n    Announcements\n    Discussions\n    Pages\n")

    def test_rubrics(self, course, tmp_path):
        course.create_assignment({"name": "Lab 1"})
        text = "Lab Rubric (10 pts)\n* Works (10 pts): all\n  of it\n  - Full (10 pts)\n  - None (0 pts): 0 < 1 & \"x\"\n"
        rubric, associations = tmp_path / "rubric", tmp_path / "associations"
        rubric.write_text(text)
        associations.write_text("Lab Rubric (10 pts)\n  - Lab 1\n")
        assert run(rubrics, course, "Lab Rubric", "--update-with", str(rubric), "--no-dryrun").exit_code == 0
        assert run(rubrics, course, "--update-with", str(associations), "--no-dryrun").exit_code == 0
        assert run(rubrics, course.reopen(), "Lab Rubric").output == text
        assert associations.read_text() in run(rubrics, course.reopen()).output

    def test_image(self, course, tmp_path):
        (tmp_path / "banner.png").write_text("png")
        run(set_course_image, course, str(tmp_path / "banner.png"))
        again = course.reopen()
        assert again.get_file(again.image).display_name == "banner.png"
        run(set_course_image, course, "https://x.test/a.png")
        assert course.reopen().image == "https://x.test/a.png"
        run(set_course_image, course, "--remove")
        assert course.reopen().image is None

    def test_announcement(self, course):
        run(post, course, "--subject", "No class", "--message", "see https://x.test/a")
        topic, = course.reopen().get_discussion_topics(only_announcements=True)
        assert topic.title == "No class" and 'href="https://x.test/a"' in topic.message and topic.posted_at

    def test_validate(self, course, tmp_path):
        write_files(tmp_path / "content", {
            "pages/a.md": "title: A\npublished: true\n\n[b](b) [gone](/courses/7/assignments/1)\n",
            "assignments/l.md": "title: Lab\npublished: true\n\nx\n", "modules": "# Week 1\n  * A; Page\n  * B; Page\n"})
        assert run(upload_course_content, course, "--all", "--no-dryrun", "--source", str(tmp_path / "content")).exit_code == 0
        output = run(validate_course_setup, course.reopen(), "--no-external-links").output
        assert '"Lab" - missing due date' in output and "/courses/7/assignments/1 - not found" in output
        assert 'references unpublished Page: "B"' in output
