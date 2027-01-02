"""Announcements: the students get them as a mail from the Google group of the course. Google is a fake, and the students are made up"""
# ruff: noqa: F811, the fixtures have the names of the parameters

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from canvas_sak.commands.announcement import list_announcements, post
from canvas_sak.commands.grade_discussion import grade_discussion
from canvas_sak.commands.upload_canvas_course import upload_course_content
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.discussions import decode
from canvas_sak.uncanvas.sync import sync
from canvas_sak.uncanvas_sak import Uncanvas
from tests.fake_course import write_files
from tests.test_uncanvas_discussions import ANN, BOB, CY, GROUP, TEXT, at, discuss, grades, members, update  # noqa: F401, one is a fixture
from tests.test_uncanvas_gradebook import command, course, fake, run  # noqa: F401, two are fixtures


def announce(course, title="No class", message="<p>the room is <b>wet</b></p>", **settings):
    return course.create_discussion_topic(title=title, message=message, is_announcement=True, **settings)


@pytest.fixture
def save(course, capsys):
    """Returns a function that does what the program does after a command, and returns what it says"""
    def save():
        client = Uncanvas().get_canvas_object()
        client._courses, course.checkout.is_changed = [course], lambda: True
        capsys.readouterr()
        client.save("x")
        return "".join(capsys.readouterr())
    return save


@pytest.fixture
def group(fake, course):
    """The students have been in the group for 9 hours"""
    announce(course, "Old", posted_at=at(-10))
    update(course)
    update(course)
    course.settings["group"]["since"] = at(-9)
    course.save_settings()
    assert ANN in members(fake) and not fake.mails


def comments(course):
    client = Uncanvas().get_canvas_object()
    client._courses = [course]
    with patch("canvas_sak.commands.announcement.get_canvas_object", return_value=client):
        result = CliRunner().invoke(list_announcements, [course.name, "--comments"])
    assert result.exit_code == 0, result.output
    return result.output


def subjects(fake):
    return [mail["subject"] for mail in fake.mails]


class TestMail:
    def test_right_away(self, fake, course, group, save):
        """as canvas does it"""
        result = run(post, course, "--subject", "No  class", "--message", "the room is *wet*, see https://x.test/a")
        assert result.exit_code == 0 and "not notified" not in result.output and not fake.mails
        assert "mailed the announcement No  class" in save()
        mail, = fake.mails
        headers = {h["name"]: h["value"] for h in mail["payload"]["headers"]}
        assert headers["To"] == headers["Reply-To"] == GROUP and headers["Subject"] == "No class"
        topic = course.get_discussion_topics(only_announcements=True)[1]
        for text in map(decode, mail["payload"]["parts"]):
            assert "wet" in text and "https://x.test/a" in text and topic.html_url in text and "everybody in Course 7" in text
            assert "discussion" not in text.replace(topic.html_url, "")
        assert list(course.reopen().settings["threads"]) == [topic.id]
        assert "mailed" not in save() and "mailed" not in update(course) and len(fake.mails) == 1

    def test_scheduled(self, fake, course, group, save):
        topic = announce(course, delayed_post_at=at(5))
        assert "mailed" not in save() and "mailed" not in update(course) and not fake.mails
        topic.update(delayed_post_at=at(-1))
        assert "mailed the announcement No class" in update(course) and subjects(fake) == ["No class"]

    @pytest.mark.parametrize("settings", [
        {"published": False}, {"posted_at": at(-10)}, {"delayed_post_at": at(-10)}, {"posted_at": None}, {"lock_at": at(-1)}])
    def test_not_for_the_students_now(self, fake, course, group, save, settings):
        """what is older than the group is from the last semester, or they know it already"""
        announce(course, **settings)
        assert "mailed" not in save() and "mailed" not in update(course) and not fake.mails

    def test_date_in_the_future(self, fake, course, group, save):
        """somebody can write only this one on GitHub"""
        topic = announce(course, posted_at=at(5))
        assert "mailed" not in save() and "mailed" not in update(course) and not fake.mails
        topic.posted_at = at(-1)
        topic.save()
        save()
        assert subjects(fake) == ["No class"]

    def test_draft_that_is_published(self, fake, course, group, save):
        topic = announce(course, published=False, posted_at=at(-10))
        topic.update(published=True)
        save()
        assert subjects(fake) == ["No class"]

    def test_text_that_changes(self, fake, course, group, save):
        topic = announce(course)
        save()
        topic.update(message="x")
        save()
        assert len(fake.mails) == 1

    def test_upload(self, fake, course, group, save, tmp_path):
        write_files(tmp_path, {"announcements/a.md": "title: A\n\nx\n", "announcements/b.md": "title: B\n\nx\n"})
        for _ in range(2):
            result = run(upload_course_content, course, "--announcements", "true", "--no-dryrun", "--force", "--source", str(tmp_path))
            assert result.exit_code == 0, result.output
            save()
            assert sorted(subjects(fake)) == ["A", "B"]

    def test_discussions_wait_for_sync(self, fake, course, group, save):
        course.create_discussion_topic(title="Week 1", message="x")
        announce(course)
        save()
        assert subjects(fake) == ["No class"]
        update(course)
        assert subjects(fake) == ["No class", "Week 1"]

    def test_other_commands(self, fake, course, group, save):
        """they don't need the group"""
        course.get_assignments()[0].edit({"name": "Lab one"})
        before = len(fake.calls)
        save()
        assert not [url for _, url, *_ in fake.calls[before:] if "groups" in url or "gmail" in url]


class TestWithoutMail:
    def test_no_group(self, fake, course, save):
        output = run(post, course, "--subject", "No class", "--message", "x").output
        assert "not notified of what is posted before uncanvas-sak sync makes one" in output  # which is also right for a scheduled one
        assert "group" not in save() and not fake.mails

    def test_scheduled_before_there_is_a_group(self, fake, course, save):
        """as somebody does who prepares the whole semester"""
        topic = announce(course, delayed_post_at=at(5))
        update(course)
        update(course)
        topic.update(delayed_post_at=at(-0.5))
        course.settings["group"]["since"] = at(-1)
        save()
        assert subjects(fake) == ["No class"]

    def test_group_for_announcements(self, fake, course):
        """a course doesn't need a discussion to get one. what was there before isn't mailed"""
        announce(course, posted_at=at(-1))
        assert f"made the group {GROUP}" in update(course)
        update(course)
        assert ANN in members(fake) and not fake.mails

    def test_draft_needs_no_group(self, fake, course):
        announce(course, published=False)
        update(course)
        assert "group" not in course.reopen().settings

    def test_nobody_in_the_group(self, fake, course, save):
        """who gets in later doesn't get the mail"""
        announce(course, "Old", posted_at=at(-10))
        update(course)
        course.settings["group"]["since"] = at(-9)
        announce(course)
        assert "No class: this is posted when somebody is in the group" in save() and not fake.mails
        update(course)
        assert subjects(fake) == ["No class"]

    def test_group_that_only_has_somebody_who_manages_it(self, fake, course, group, save):
        name, = [name for name, group in fake.groups.items() if group["groupKey"]["id"] == GROUP]
        fake.members[name] = {"1": ("prof@school.edu", {"MEMBER", "OWNER"}), "2": ("friend@school.edu", {"MEMBER", "MANAGER"})}
        announce(course)
        assert "when somebody is in the group" in save() and not fake.mails

    def test_group_without_a_date(self, fake, course, group, save):
        """from a version that only had discussions"""
        del course.settings["group"]["since"]
        course.save_settings()
        course._warned.clear()  # as in a new process
        assert "not notified" in run(post, course, "--subject", "Week 2", "--message", "x").output and "mailed" not in save()
        assert "the group would get the announcements from now on" in run(sync, course).output
        assert "the group gets the announcements from now on" in update(course) and "from now on" not in update(course)
        assert at(-0.1) < course.reopen().settings["group"]["since"] <= at(0) and not fake.mails
        topic, = [topic for topic in course.get_discussion_topics(only_announcements=True) if topic.title == "Week 2"]
        topic.posted_at, course.settings["group"]["since"] = at(-2), at(-1)
        topic.save()
        announce(course)
        save()
        assert subjects(fake) == ["No class"]

    def test_mail_that_fails(self, fake, course, group, save):
        """the announcement is on the web site, and sync can do the rest"""
        announce(course)
        fake.denied = {"messages/send": (500, "oops")}
        output = save()
        assert "could not be updated: Google: oops" in output and "uncanvas-sak sync" in output
        fake.denied = {}
        update(course)
        assert subjects(fake) == ["No class"]

    def test_answer_of_google_that_gets_lost(self, fake, course, group, save):
        """the students must not get it twice"""
        announce(course)
        fake.lost = ["messages/send"]
        assert "could not be updated" in save() and len(fake.mails) == 1
        fake.lost = []
        assert command(course, sync, "--no-dryrun").exit_code == 0
        assert len(fake.mails) == 1 and len(course.reopen().settings["threads"]) == 1

    @pytest.mark.parametrize("has_discussion", [True, False])
    @pytest.mark.parametrize("is_allowed", [True, False])
    def test_school_without_groups(self, fake, course, has_discussion, is_allowed):
        """only discussions need them. the web site has the announcements"""
        announce(course)
        if has_discussion:
            course.create_discussion_topic(title="Week 1", message="x")
        if is_allowed:
            fake.denied = {"cloudidentity": (403, "not at this school")}
        else:
            fake.credentials.scopes = [scope for scope in fake.credentials.scopes if scope not in google.SCOPES["groups"]]
        # a preview can't know it, if the login is for groups
        for args in [("--no-dryrun",)] if is_allowed else [(), ("--no-dryrun",)]:
            result = run(sync, course, *args)
            assert result.exit_code == has_discussion, result.output
            assert ("not at this school" if is_allowed else "not for groups") in result.output
            assert ("don't get announcements as a mail" in result.output) != has_discussion


class TestComments:
    def test_list(self, fake, course, group, save):
        announce(course, posted_at=at(-3))
        save()
        fake.reply(ANN, at(-2), "I'm sick & can't come")
        fake.reply(BOB, at(-1), "me too", number=1)
        fake.reply(CY, at(-1), "lunch?", subject="lunch", is_linked=False)
        # the old one was never mailed, so nobody could answer it
        output = comments(course)
        assert "Old\n" in output and "No class\n  Ann Ames: I'm sick & can't come\n  Bob Bell: me too\n" in output
        assert "failed" not in output and "lunch" not in output

    def test_no_group(self, fake, course):
        announce(course)
        output = comments(course)
        assert "No class" in output and "failed" not in output

    def test_discussion_with_the_same_title(self, fake, course, group, discuss):
        """some programs don't say what a mail answers. then it counts for the discussion"""
        discuss()
        course.settings["group"]["since"] = at(-9)
        announce(course, "Week 1")
        update(course)
        assert subjects(fake) == ["Week 1", "Week 1"]
        fake.reply(ANN, at(-2), TEXT, is_linked=False)
        fake.reply(BOB, at(-2), TEXT, number=1)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert grades(course) == {"Ann": 1, "Bob": 0, "=Cy(1)": 0} and "more than one" not in output
        announcement, = course.get_discussion_topics(only_announcements=True)[1:]
        course.settings["threads"][announcement.id]["posted"] = at(-3)  # or the answers would be older
        listed = comments(course)
        assert "  Bob Bell: " in listed and "Ann Ames" not in listed

    def test_answers_are_not_part_of_a_discussion(self, fake, course, group, discuss):
        topic = discuss()
        course.settings["group"]["since"] = at(-9)
        announce(course, "Read this")
        update(course)
        assert subjects(fake) == ["Week 1", "Read this"]
        fake.reply(ANN, at(-2), TEXT, number=1)
        fake.reply(BOB, at(-2), TEXT, number=0)
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course) == {"Ann": 0, "Bob": 1, "=Cy(1)": 0} and len(topic.entries) == 1
