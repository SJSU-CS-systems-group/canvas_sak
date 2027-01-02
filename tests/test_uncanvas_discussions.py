"""Discussions: a Google group for the course, with a thread for each of them. Google is a fake, and the students are made up"""
# ruff: noqa: F811, the fixtures have the names of the parameters

import datetime
import os
import re

import pytest
from bs4 import BeautifulSoup

from canvas_sak.commands.grade_discussion import grade_discussion
from canvas_sak.commands.update_assignment import update_assignment
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import now, to_utc
from canvas_sak.uncanvas.discussions import decode, own_text
from canvas_sak.uncanvas.gradebook import ROSTER
from canvas_sak.uncanvas.site import build_site
from canvas_sak.uncanvas.sync import sync
from tests.fake_google import checked, payload_of
from tests.local_course import LocalCourse
from tests.test_uncanvas_gradebook import ROSTER_ROWS, command, course, fake, fill, run, scores  # noqa: F401, two are fixtures

GROUP = "cs-1-discussions@school.edu"
ANN, BOB, CY, TESS = "Ann@school.test", "bob@school.test", "cy@school.test", "tess@school.test"
TEXT = "the network drops messages because somebody forgot the cable"


def at(hours):
    """Return the date in this many hours"""
    return to_utc(now() + datetime.timedelta(hours=hours))


def update(course, *args):
    """Run sync. the preview must change nothing, and say what then happens"""
    fake = google.saved_login()
    before, settings = len(fake.calls), course.reopen().settings
    preview = run(sync, course, *args)
    assert preview.exit_code == 0, preview.output
    assert all(method == "GET" for method, *_ in fake.calls[before:]) and course.reopen().settings == settings
    result = command(course, sync, "--no-dryrun", *args)
    assert result.exit_code == 0, result.output
    for would, did in ("would post", "posted"), ("would mail", "mailed"), ("would add", "added"), ("would remove", "removed"), ("would make the group", "made the group"):
        assert re.findall(rf"(?m)^{did}.*", result.output) == [
            line.replace(would, did) for line in re.findall(rf"(?m)^{would}.*", preview.output)]
    return result.output


@pytest.fixture
def discuss(fake, course):
    """Returns a function that makes a graded discussion, and posts it, 9 hours ago"""
    def discuss(title="Week 1", message="<p>what broke?</p>", points=2, **dates):
        topic = course.create_discussion_topic(title=title, message=message, assignment={
            "points_possible": points, "submission_types": ["discussion_topic"], "due_at": at(-1), **dates})
        if not course.settings.get("group"):
            update(course)
        update(course)
        course.settings["threads"][topic.id]["posted"] = at(-9)
        course.save_settings()
        fake.mails[-1]["internalDate"] = str(int((now().timestamp() - 9 * 3600) * 1000))
        return topic
    return discuss


def members(fake, address=GROUP):
    name, = [name for name, group in fake.groups.items() if group["groupKey"]["id"] == address]
    return {email for email, _ in fake.members[name].values()}


def grades(course, name="Week 1"):
    return {student.partition(" ")[0]: values[name] for student, values in scores(course).items()}


def set_header(mail, name, value):
    next(header for header in mail["payload"]["headers"] if header["name"].lower() == name.lower())["value"] = value


class TestGroup:
    def test_no_discussions(self, fake, course):
        """then the course needs no group"""
        course.create_discussion_topic(title="Later", message="x", published=False)
        update(course)
        assert fake.groups == fake.existing_groups and "group" not in course.reopen().settings

    def test_new_group(self, fake, course):
        course.create_discussion_topic(title="Week 1", message="x")
        output = update(course)
        assert f"made the group {GROUP}" in output and course.reopen().settings["group"]["address"] == GROUP
        assert "https://groups.google.com/a/school.edu/g/cs-1-discussions/settings" in output
        for setting in "Who can view conversations", "Conversation history", "Post replies to", "Allow external members":
            assert setting in output
        # what is posted before that isn't kept, and doesn't get to everybody
        assert not fake.mails and "run this again" in output
        output = update(course)
        assert members(fake) == {"prof@school.edu", ANN, BOB, CY, TESS} and len(fake.mails) == 1 and "settings" not in output
        calls = len(fake.calls)
        assert GROUP not in update(course) and all(method == "GET" for method, *_ in fake.calls[calls:])

    def test_another_address(self, fake, course):
        course.create_discussion_topic(title="Week 1", message="x")
        update(course, "--group", "CS1@school.edu")
        update(course)
        assert ANN in members(fake, "cs1@school.edu")
        result = run(sync, course, "--group", GROUP, "--no-dryrun")
        assert result.exit_code == 1 and "has the group cs1@school.edu already" in result.output

    def test_address_that_does_not_work(self, fake, course):
        course.create_discussion_topic(title="Week 1", message="x")
        result = run(sync, course, "--group", "cs1", "--no-dryrun")
        assert result.exit_code == 1 and "cs1 is not an address" in result.output

    def test_group_of_something_else(self, fake, course):
        """who is in it must not be removed"""
        course.create_discussion_topic(title="Week 1", message="x")
        client = google.connect(["groups"])
        group = client.create_group(GROUP, "x", "customers/C01")
        client.add_member(group, "friend@school.edu")
        for args in (), ("--no-dryrun",):
            result = run(sync, course, *args)
            assert result.exit_code == 1 and f"there is a group {GROUP} already" in result.output and "--group" in result.output
        assert "friend@school.edu" in members(fake)

    def test_group_that_is_hidden(self, fake, course):
        """Google then says that there is none, until somebody wants to make it"""
        course.create_discussion_topic(title="Week 1", message="x")
        fake.hidden_groups = [{"groupKey": {"id": GROUP}}]
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and f"there is a group {GROUP} already" in result.output and "--group" in result.output

    def test_group_that_does_not_show_who_is_in_it(self, fake, course):
        course.create_discussion_topic(title="Week 1", message="x")
        fake.private_members = {google.connect(["groups"]).create_group(GROUP, "x", "customers/C01")}
        for args in (), ("--no-dryrun",):
            result = run(sync, course, *args)
            assert result.exit_code == 1 and f"there is a group {GROUP} already" in result.output and "--group" in result.output

    def test_group_of_another_course(self, fake, course, tmp_path):
        """it can have the same name in another organization. each would remove the students of the other"""
        course.create_discussion_topic(title="Week 1", message="x")
        update(course)
        other = LocalCourse(8, tmp_path / "other")
        other.checkout = course.checkout
        other.saved = []
        other.create_discussion_topic(title="Week 1", message="x")
        result = run(sync, other, "--no-dryrun")
        assert result.exit_code == 1 and "another course" in result.output and "--group" in result.output
        assert "group" not in other.reopen().settings

    @pytest.mark.parametrize("roles, is_fine", [(["OWNER", "MEMBER"], True), (["MANAGER", "MEMBER"], True), (["MEMBER"], False)])
    def test_group_from_the_school(self, fake, course, roles, is_fine):
        """somebody else manages it too"""
        course.create_discussion_topic(title="Week 1", message="x")
        group = google.connect(["groups"]).create_group(GROUP, "x", "customers/C01")
        fake.members[group] = {"1": ("it@school.edu", ["OWNER", "MEMBER"]), "2": ("Prof@school.edu", roles)}
        result = run(sync, course, "--no-dryrun")
        assert (result.exit_code == 0) == is_fine and is_fine or "you have to be an owner or manager" in result.output
        if is_fine:
            update(course)
            assert members(fake) == {"it@school.edu", "Prof@school.edu", ANN, BOB, CY, TESS}

    @pytest.mark.parametrize("is_error", [True, False])
    def test_group_that_can_not_be_marked(self, fake, course, is_error):
        """without the mark another course could use it too"""
        course.create_discussion_topic(title="Week 1", message="x")
        group = google.connect(["groups"]).create_group(GROUP, "x", "customers/C01")
        fake.members[group] = {"2": ("prof@school.edu", ["OWNER", "MEMBER"])}
        fake.changing = {"error": {"code": 9, "message": "not now"}} if is_error else {"name": "operations/1"}
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and ("not now" if is_error else "not finished") in result.output
        assert "group" not in course.reopen().settings

    def test_group_of_another_teacher(self, fake, course):
        """who has no students in it yet"""
        course.create_discussion_topic(title="Week 1", message="x")
        group = google.connect(["groups"]).create_group(GROUP, "x", "customers/C01")
        fake.members[group] = {"1": ("other@school.edu", ["OWNER", "MEMBER"])}
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and f"there is a group {GROUP} already" in result.output and "--group" in result.output

    def test_group_that_was_made_by_hand(self, fake, course):
        """for a school where only some people can make one, or if the answer of Google got lost"""
        course.create_discussion_topic(title="Week 1", message="x")
        google.connect(["groups"]).create_group(GROUP, "x", "customers/C01")
        assert f"use the group {GROUP}" in run(sync, course).output
        assert run(sync, course, "--no-dryrun").exit_code == 0
        update(course)
        assert ANN in members(fake)

    def test_group_that_is_gone(self, fake, course, discuss):
        discuss()
        fake.groups.pop(course.reopen().settings["group"]["id"])
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and f"the group {GROUP} is gone" in result.output and "course.yml" in result.output

    def test_not_logged_in_for_it(self, fake, course):
        """everything else is still done"""
        fake.credentials.scopes = [*google.SCOPES["files"], *google.SCOPES["calendar"]]
        course.create_discussion_topic(title="Week 1", message="x")
        course.create_assignment({"name": "Lab 9", "published": True, "due_at": at(1)})
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "help-me-setup" in result.output
        assert any("Lab 9" in str(event) for events in fake.events.values() for event in events.values())


class TestMembers:
    def test_who_leaves(self, fake, course, discuss):
        discuss()
        fill(course, ROSTER, [["Zoe", "zoe@school.test"]], first=2)
        output = update(course)
        assert "added to the group: zoe@school.test" in output and "removed from the group: bob@school.test" in output
        assert members(fake) == {"prof@school.edu", ANN, CY, TESS, "zoe@school.test"}

    @pytest.mark.parametrize("is_error", [True, False])
    def test_who_can_not_be_removed(self, fake, course, discuss, is_error):
        """they would get what is posted after that"""
        discuss()
        course.create_discussion_topic(title="Week 2", message="x")
        fill(course, ROSTER, [["Zoe", "zoe@school.test"]], first=2)
        fake.removing = {"error": {"code": 9, "message": "not now"}} if is_error else {"name": "operations/1"}
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and "removed from" not in result.output and len(fake.mails) == 1
        assert ("not now" if is_error else "bob@school.test") in result.output

    def test_managers_stay(self, fake, course, discuss):
        discuss()
        group = course.reopen().settings["group"]["id"]
        fake.members[group]["77"] = ("dean@school.edu", ["MEMBER", "MANAGER"])
        update(course)
        assert "dean@school.edu" in members(fake)

    def test_empty_roster(self, fake, course, discuss):
        discuss()
        before = members(fake)
        for row in range(1, 5):
            fill(course, ROSTER, [[None] * 6], first=row)
        result = run(sync, course, "--no-dryrun")
        assert "no students yet" in result.output and members(fake) == before

    @pytest.mark.parametrize("is_empty", [True, False])
    def test_nobody_to_post_to(self, fake, course, is_empty):
        """who gets in later doesn't get the mail"""
        course.create_discussion_topic(title="Week 1", message="x")
        update(course)
        if is_empty:
            fill(course, ROSTER, [[None] * 6] * 4)
        else:
            fake.allows_outside = False
        for args in (), ("--no-dryrun",):
            result = run(sync, course, *args)
            # the preview can't know who Google doesn't take
            assert result.exit_code == 0 and ("when somebody is in the group" in result.output or not is_empty and not args)
        assert not fake.mails
        fake.allows_outside = True
        fill(course, ROSTER, ROSTER_ROWS)
        update(course)
        assert len(fake.mails) == 1

    def test_other_address(self, fake, course, discuss):
        """Google can show another address of the same person"""
        fake.aliases = {ANN.lower(): "ann.ames@school.test"}
        discuss()
        assert "ann.ames@school.test" in members(fake)
        assert "the group" not in update(course) and "ann.ames@school.test" in members(fake)

    def test_from_outside(self, fake, course, discuss):
        fake.allows_outside = False
        course.create_discussion_topic(title="Week 1", message="x")
        update(course)
        output = run(sync, course, "--no-dryrun").output
        assert "Allow external members" in output and ANN in output and BOB in output and "/settings" in output
        assert members(fake) == {"prof@school.edu"} and "added" not in output

    def test_somebody_without_an_account(self, fake, course, discuss):
        """the others still get in"""
        fill(course, ROSTER, [["No", "nobody@school.test"]], first=5)
        course.create_discussion_topic(title="Week 1", message="x")
        update(course)
        output = run(sync, course, "--no-dryrun").output
        assert "nobody@school.test" in output and "does not exist" in output and ANN in members(fake)


class TestPosts:
    def test_mail(self, fake, course):
        course.create_page({"title": "Notes", "published": True, "body": "x"})
        page, = course.get_pages()
        course.create_discussion_topic(
            title="Week 1:  Käse & co", message=f'<p>what <b>broke</b>?<!-- SECRET --> <a href="/courses/7/pages/{page.url}">notes</a> '
            '<a href="/courses/7/pages/other">other</a></p>')
        update(course)
        update(course)
        mail, = fake.mails
        headers = {h["name"]: h["value"] for h in mail["payload"]["headers"]}
        assert headers["To"] == headers["Reply-To"] == GROUP and headers["Subject"] == "Week 1: Käse & co"
        topic, = course.get_discussion_topics()
        for text in map(decode, mail["payload"]["parts"]):
            assert "broke" in text and "SECRET" not in text and "pages/other" not in text
            assert "https://pages.test/course7/pages/notes.html" in text and topic.html_url in text
        assert list(course.reopen().settings["threads"]) == [topic.id]

    def test_due_dates(self, fake, course, discuss):
        """a section can have its own"""
        discuss("One", due_at="2026-09-05T18:00:00Z")
        topic = course.create_discussion_topic(title="Two", message="x", assignment={"due_at": at(3)})
        course.get_assignment(topic.assignment_id).create_override({"course_section_id": course.get_sections()[0].id, "due_at": at(9)})
        update(course)
        one, two = (decode(mail["payload"]["parts"][0]) for mail in fake.mails)
        assert "due Sep 5, 2026, 11:00 AM" in one and "due" not in two

    def test_dates_of_the_last_semester(self, fake, course, discuss):
        """set-due-dates only changes the ones of the assignment"""
        discuss("Other")
        course.create_discussion_topic(title="Week 1", message="x", delayed_post_at=at(-9000), lock_at=at(-8000), assignment={"due_at": at(5)})
        update(course)
        assert len(fake.mails) == 2

    def test_available_earlier_than_planned(self, fake, course, discuss):
        """the date of the assignment counts, as the one when it closes. without one, the one of the discussion does"""
        discuss("Other")
        for title, dates in ("One", {"unlock_at": at(-1)}), ("Two", {"unlock_at": at(5)}), ("Three", {}):
            course.create_discussion_topic(title=title, message="x", delayed_post_at=at(50), assignment={"due_at": at(9), **dates})
        section = course.get_sections()[0].id
        for title, date in ("Four", at(-1)), ("Five", None):  # a section that can start right away, and the others have a date or not
            topic = course.create_discussion_topic(title=title, message="x", delayed_post_at=at(50), assignment={"due_at": at(9), "unlock_at": date})
            course.get_assignment(topic.assignment_id).create_override({"course_section_id": section, "unlock_at": None, "due_at": at(8)})
        update(course)
        assert [mail["subject"] for mail in fake.mails] == ["Other", "One", "Four"]

    def test_published_with_its_assignment(self, fake, course, discuss):
        """there is no command to change a discussion"""
        discuss("Other")
        course.create_discussion_topic(title="Week 1", message="x", published=False, assignment={"points_possible": 2})
        update(course)
        assert len(fake.mails) == 1 and run(update_assignment, course, "Week 1", "--published").exit_code == 0
        update(course)
        assert len(fake.mails) == 2
        # also if somebody does it on GitHub
        path = os.path.join(course.directory, course.get_discussion_topics()[1].assignment.path)
        with open(path) as fd:
            text = fd.read()
        with open(path, "w") as fd:
            fd.write(text.replace("published: true", "published: false"))
        assert not course.reopen().get_discussion_topics()[1].published

    @pytest.mark.parametrize("settings", [
        {"delayed_post_at": at(5)}, {"published": False}, {"lock_at": at(-5)}, {"assignment": {"unlock_at": at(5)}},
        {"assignment": {"unlock_at": at(-9), "due_at": at(-7), "lock_at": at(-5)}}])
    def test_not_open(self, fake, course, discuss, settings):
        discuss("Other")
        topic = course.create_discussion_topic(title="Week 1", message="x", **settings)
        update(course)
        assert len(fake.mails) == 1
        topic.update({"published": True, "delayed_post_at": at(-1), "lock_at": None, **(
            {"assignment": {"unlock_at": at(-1), "lock_at": None}} if "assignment" in settings else {})})
        assert "posted the discussion Week 1" in update(course) and len(fake.mails) == 2

    def test_module_that_is_closed(self, fake, course, discuss):
        discuss("Other")
        topic = course.create_discussion_topic(title="Week 1", message="x")
        module = course.create_module({"name": "Week 1", "unlock_at": at(5), "published": True})
        module.create_module_item({"title": "x", "type": "Discussion", "content_id": topic.id, "indent": 0})
        update(course)
        assert len(fake.mails) == 1

    def test_answer_of_google_that_gets_lost(self, fake, course, discuss):
        """the students must not get it twice"""
        discuss("Other")
        course.create_discussion_topic(title="Week 1", message="x")
        fake.lost = ["messages/send"]
        result = run(sync, course, "--no-dryrun")
        assert result.exit_code == 1 and len(fake.mails) == 2
        fake.lost = []
        command(course, sync, "--no-dryrun")
        assert len(fake.mails) == 2 and len(course.reopen().settings["threads"]) == 2

    def test_same_title(self, fake, course, discuss):
        discuss("Other")
        for _ in range(2):
            course.create_discussion_topic(title="Week 1", message="x")
        update(course)
        assert len(fake.mails) == 3


class TestGrades:
    def test_points(self, fake, course, discuss):
        discuss()
        fake.reply(ANN, at(-5), TEXT)
        fake.reply(ANN, at(-4), TEXT)
        fake.reply(ANN, at(-3), TEXT)
        fake.reply(BOB, at(-3), TEXT, number=1)
        fake.reply(CY, at(-3), "yes, I agree")
        preview = command(course, grade_discussion, "Week").output
        assert "ann@school.test 2" in preview and grades(course) == {"Ann": None, "Bob": None, "=Cy(1)": None}
        assert command(course, grade_discussion, "Week", "--no-dryrun").exit_code == 0
        assert grades(course) == {"Ann": 2, "Bob": 1, "=Cy(1)": 0}

    def test_late(self, fake, course, discuss):
        discuss()
        fake.reply(ANN, at(-0.5), TEXT)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert "skipping discussion from ann@school.test" in output and grades(course)["Ann"] == 0

    def test_no_due_date(self, fake, course, discuss):
        discuss(due_at=None)
        fake.reply(ANN, at(-0.5), TEXT)
        assert command(course, grade_discussion, "Week", "--no-dryrun").exit_code == 0 and grades(course)["Ann"] == 1

    def test_dates_of_sections(self, fake, course, discuss):
        """Ann is in Section A, Bob in Section B, and Cy in none"""
        topic = discuss()
        first, second = course.get_sections()
        assignment = course.get_assignment(topic.assignment_id)
        assignment.create_override({"course_section_id": first.id, "due_at": at(-0.1)})
        override = assignment.create_override({"course_section_id": second.id, "due_at": at(3)})
        for email in ANN, BOB, CY:
            fake.reply(email, at(-0.5), TEXT)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        # a grade for somebody who still has time would look final
        assert grades(course) == {"Ann": 1, "Bob": None, "=Cy(1)": 0} and "is not due for bob@school.test yet" in output
        due = assignment.due_at
        assignment.edit({"due_at": at(5)})  # which is only the one of who is in no section
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert grades(course) == {"Ann": 1, "Bob": None, "=Cy(1)": 0} and "bob@school.test, cy@school.test yet" in output
        assignment.edit({"due_at": due})
        assignment.get_override(override["id"]).edit({"due_at": None})
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 0}

    def test_same_title(self, fake, course, discuss):
        """one post must not count for both"""
        discuss()
        discuss()
        fake.reply(ANN, at(-2), TEXT, number=1)
        fake.reply(BOB, at(-2), TEXT, number=1, is_linked=False)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        ids = [topic.assignment_id for topic in course.get_discussion_topics()]
        assert [course.gradebook.grades(id)["ann@school.test"] for id in ids] == [0, 1]
        assert [course.gradebook.grades(id)["bob@school.test"] for id in ids] == [0, 0]
        assert "more than one discussion" in output and "bob@school.test" in output

    def test_not_due(self, fake, course, discuss):
        discuss(due_at=at(1))
        fake.reply(ANN, at(-0.5), TEXT)
        assert "not due" in command(course, grade_discussion, "Week", "--no-dryrun").output and grades(course)["Ann"] is None

    def test_other_programs(self, fake, course, discuss):
        """the subject tells what it belongs to, or what it answers"""
        discuss("Week 10")
        discuss()
        fake.reply(ANN, at(-2), TEXT, number=1, subject="my question")
        fake.reply(BOB, at(-2), TEXT, number=1, subject="AW: RE: [cs-1-discussions] week 1", is_linked=False)
        fake.reply(CY, at(-2), TEXT, number=0)
        command(course, grade_discussion, "Week 1", "--no-dryrun")
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 0} and grades(course, "Week 10") == {"Ann": 0, "Bob": 0, "=Cy(1)": 1}

    def test_only_to_the_instructor(self, fake, course, discuss):
        """nobody else can see it, so it is not part of the discussion"""
        discuss()
        fake.reply(ANN, at(-2), TEXT, is_direct=True)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert grades(course)["Ann"] == 0 and "only to you" in output and "ann@school.test" in output

    def test_what_the_instructor_deleted(self, fake, course, discuss):
        discuss()
        fake.reply(ANN, at(-2), TEXT, labels=["TRASH"])
        fake.reply(BOB, at(-2), TEXT, labels=["SPAM"])
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 0}

    def test_answer_to_an_answer(self, fake, course, discuss):
        """some programs only say which message they answer, and not where that one belongs"""
        discuss()
        fake.reply(CY, at(-3), TEXT, subject="my question")
        fake.reply(BOB, at(-2.5), TEXT, number=1, subject="another one")
        fake.reply(ANN, at(-2), TEXT, number=2, subject="and mine")
        fake.reply(TESS, at(-2), TEXT, subject="lunch", is_linked=False)
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 1}
        assert len(course.get_discussion_topics()[0].entries) == 3

    def test_answer_that_is_there_before_what_it_answers(self, fake, course, discuss):
        discuss()
        fake.reply(CY, at(-2), TEXT, subject="my question")
        fake.reply(BOB, at(-2.5), TEXT, number=1, subject="another one")
        fake.reply(ANN, at(-3), TEXT, number=2, subject="and mine")
        one, two = (fake.mails[fake.reply(TESS, at(-2), TEXT, subject="x", is_linked=False)] for _ in range(2))
        for mail, other in (one, two), (two, one):  # which can't be, but must not go on forever
            mail["payload"]["headers"].append({"name": "In-Reply-To", "value": other["message_id"]})
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 1}

    def test_titles_with_brackets(self, fake, course, discuss):
        """they look like what a group puts in front of the subject"""
        for title in "[Week 1] Reflection", "[Week 2] Reflection", "Reflection":
            discuss(title)
        for email, number, subject in ((ANN, 0, "Re: [cs-1] [Week 1] Reflection"), (BOB, 1, "[Week 2]  reflection"),
                                       (CY, 2, "AW: [cs-1] Re: Reflection")):
            fake.reply(email, at(-2), TEXT, number=number, subject=subject, is_linked=False)
        output = command(course, grade_discussion, "Reflection", "--no-dryrun").output
        assert "more than one" not in output
        assert [grades(course, title) for title in ("[Week 1] Reflection", "[Week 2] Reflection", "Reflection")] == [
            {"Ann": 1, "Bob": 0, "=Cy(1)": 0}, {"Ann": 0, "Bob": 1, "=Cy(1)": 0}, {"Ann": 0, "Bob": 0, "=Cy(1)": 1}]

    def test_new_title(self, fake, course, discuss):
        """what was posted still has the old one"""
        topic = discuss()
        fake.reply(ANN, at(-2), TEXT, is_linked=False)
        topic.assignment.edit({"name": "Introductions"})
        command(course, grade_discussion, "Intro", "--no-dryrun")
        assert grades(course, "Introductions")["Ann"] == 1

    def test_to_the_instructor_and_the_group(self, fake, course, discuss):
        """Gmail only keeps one of the two, which can be the one that didn't come through the group"""
        discuss()
        for email, name in (ANN, "Cc"), (BOB, "To"):
            fake.reply(email, at(-2), TEXT, is_direct=True, subject=f"from {email}")
            value = f"x@school.test, Class <{GROUP.upper()}>"
            if name == "To":
                set_header(fake.mails[-1], name, value)
            else:
                fake.mails[-1]["payload"]["headers"] += [{"name": name, "value": value}]
        fake.reply(CY, at(-2), TEXT, is_direct=True)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 0}
        assert "only to you" in output and CY in output and ANN not in output and BOB not in output

    @pytest.mark.parametrize("is_first", [True, False])
    def test_sent_again_to_the_group(self, fake, course, discuss, is_first):
        """with the same id as the one that only went to the instructor"""
        discuss()
        for is_direct in (True, False) if is_first else (False, True):
            number = fake.reply(ANN, at(-2), TEXT, is_direct=is_direct)
            set_header(fake.mails[number], "Message-ID", "<same@mail.test>")
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course)["Ann"] == 1

    def test_odd_ids(self, fake, course, discuss):
        discuss()
        for email in ANN, BOB:
            set_header(fake.mails[fake.reply(email, at(-2), TEXT)], "Message-ID", "")
        fake.reply(TESS, at(-2), TEXT, subject="my question")
        fake.reply(CY, at(-2), TEXT, number=3, subject="another one")
        set_header(fake.mails[3], "Message-ID", f"\r\n {fake.mails[3]['message_id']} (of my phone)")
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 1}

    def test_sender_that_the_group_did_not_write(self, fake, course, discuss):
        discuss()
        mail = fake.mails[fake.reply("other@mail.test", at(-2), TEXT, is_direct=True)]
        mail["payload"]["headers"] += [{"name": "Cc", "value": GROUP}, {"name": "X-Original-Sender", "value": ANN}]
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert grades(course)["Ann"] == 0 and "other@mail.test" in output

    def test_posted_but_not_saved(self, fake, course, discuss):
        """sync finds what it sent, but not after the discussion is closed"""
        topic = discuss()
        fake.reply(ANN, at(-2), TEXT)
        del course.settings["threads"]
        course.save_settings()
        topic.assignment.edit({"lock_at": at(-0.5)})
        update(course)
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert len(fake.mails) == 2 and grades(course) == {"Ann": 1, "Bob": 0, "=Cy(1)": 0}

    def test_long_text(self, fake, course, discuss):
        """Gmail only says where it is"""
        discuss()
        fake.reply(ANN, at(-2), TEXT, html=f"<p>{TEXT}</p>")
        fake.reply(BOB, at(-2), TEXT)
        for mail in fake.mails[1:]:
            for part in mail["payload"].get("parts") or [mail["payload"]]:
                part["body"] = {"attachmentId": fake.keep(part["body"]["data"]), "size": 9}
        command(course, grade_discussion, "Week", "--no-dryrun")
        assert grades(course) == {"Ann": 1, "Bob": 1, "=Cy(1)": 0}

    def test_unknown_address(self, fake, course, discuss):
        discuss()
        fake.reply("ann@gmail.test", at(-2), TEXT)
        fake.reply(TESS, at(-2), TEXT)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert "ann@gmail.test" in output and "tess" not in output.lower()

    def test_not_posted(self, fake, course, discuss):
        """nobody must get 0 because of that"""
        discuss("Other")
        course.create_discussion_topic(title="Week 1", message="x", assignment={"points_possible": 2, "due_at": at(-1), "lock_at": at(-0.5)})
        update(course)
        result = run(grade_discussion, course, "Week", "--no-dryrun")
        assert result.exit_code == 1 and "was not posted" in result.output and grades(course)["Ann"] is None

    def test_other_assignments(self, course):
        result = run(grade_discussion, course, "Lab 1")
        assert result.exit_code == 2 and "doesn't appear to be a discussion" in result.output


QUOTE = "On Fri, Jan 1, 2027 at 3:04 PM Ann Ames <ann@school.test> wrote:"
FOOTER = ("-- \nYou received this message because you are subscribed to the Google Groups \"cs-1\" group.\nTo unsubscribe from this group and stop "
          "receiving emails from it, send an email to cs-1+unsubscribe@school.edu.\nTo view this discussion visit https://groups.google.com/a/b.\n")


class TestSenders:
    """every line of a mail can be made up by who sends it, but not the one of Gmail, which is above them"""

    def grade(self, course):
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        return {name: grade for name, grade in grades(course).items() if grade}, output

    def add(self, mail, **headers):
        """at the end, as who sends it can only write something below what Gmail writes"""
        mail["payload"]["headers"] += [{"name": name.replace("_", "-"), "value": value} for name, value in headers.items()]

    @pytest.mark.parametrize("is_to_group", [True, False])
    def test_who_pretends_to_be_the_group(self, fake, course, discuss, is_to_group):
        discuss()
        mail = fake.mails[fake.reply(BOB, at(-2), TEXT, is_direct=True)]
        name, _, domain = GROUP.partition("@")
        self.add(mail, List_ID=f"<{name}.{domain}>", X_Original_Sender=ANN, X_Original_Authentication_Results=checked(ANN),
                 Authentication_Results=checked(GROUP, envelope=f"{name}+bncBC1@{domain}"), Return_Path=f"<{name}+bncBC1@{domain}>")
        if is_to_group:
            set_header(mail, "To", GROUP)
        graded, output = self.grade(course)
        assert graded == ({"Bob": 1} if is_to_group else {}) and ("only to you" in output and BOB in output) != is_to_group
        assert ANN.lower() not in output

    @pytest.mark.parametrize("envelope", [GROUP.replace("@", "+bnc1@") + ".evil.test", "x" + GROUP.replace("@", "+bnc1@"), GROUP,
                                          f'"a; spf=pass smtp.mailfrom={GROUP.replace("@", "+bnc1@")} b"@evil.test'])
    def test_envelope_like_the_one_of_the_group(self, fake, course, discuss, envelope):
        discuss()
        mail = fake.mails[fake.reply(ANN, at(-2), TEXT)]
        set_header(mail, "Authentication-Results", checked("bob@evil.test", envelope=envelope))
        assert self.grade(course)[0] == {}

    def test_envelope_that_is_made_up(self, fake, course, discuss):
        discuss()
        mail = fake.mails[fake.reply(ANN, at(-2), TEXT)]
        set_header(mail, "Authentication-Results", checked("bob@evil.test", "softfail", envelope=GROUP.replace("@", "+bnc1@")))
        assert self.grade(course)[0] == {}

    @pytest.mark.parametrize("is_direct", [True, False])
    @pytest.mark.parametrize("result", ["fail", "softfail", "none"])
    def test_made_up_address(self, fake, course, discuss, is_direct, result):
        """the group passes it on too"""
        discuss()
        mail = fake.mails[fake.reply(ANN, at(-2), TEXT, is_direct=is_direct, result=result)]
        set_header(mail, "To", GROUP)
        self.add(mail, Authentication_Results=checked(ANN))
        graded, output = self.grade(course)
        assert graded == {} and "may not be from" in output and ANN.lower() in output

    def test_other_domain(self, fake, course, discuss):
        """Bob is who he says, but not Ann"""
        discuss()
        for is_direct in True, False:
            mail = fake.mails[fake.reply(ANN, at(-2), TEXT, is_direct=is_direct)]
            set_header(mail, "To", GROUP)
            set_header(mail, "Authentication-Results" if is_direct else "X-Original-Authentication-Results", checked("bob@other.test"))
        graded, output = self.grade(course)
        assert graded == {} and "may not be from" in output and ANN.lower() in output

    @pytest.mark.parametrize("server, counts", [
        ("gmr-mx.google.com", True), ("mx.google.com", True), ("mr.google.com", True), ("mx.google.com.evil.test", False),
                                                ("evil-mx.google.com", False)])
    def test_other_servers_of_google(self, fake, course, discuss, server, counts):
        """groups can have their own"""
        discuss()
        set_header(fake.mails[fake.reply(ANN, at(-2), TEXT)], "X-Original-Authentication-Results", checked(ANN).replace("mx.google.com", server))
        graded, output = self.grade(course)
        assert graded == ({"Ann": 1} if counts else {}) and (ANN.lower() in output) != counts

    @pytest.mark.parametrize("results, counts", [
        ("dkim=pass header.i=@students.school.test; spf=pass smtp.mailfrom=x@students.school.test; dmarc=fail header.from=school.test", False),
        ("dkim=pass header.i=@school.test; spf=softfail smtp.mailfrom=x@other.test; dmarc=pass header.from=school.test", True),
        ("dkim=pass header.i=@school.test; spf=fail smtp.mailfrom=x@other.test", True),
        ("dkim=pass header.i=@students.school.test; spf=none smtp.mailfrom=x@other.test", True),
        ('dkim=fail reason="signature; verification (failed)" header.i=@other.test; spf=pass smtp.mailfrom=ann@school.test', True),
        ('dkim=fail reason="bad \\"v\\" tag" header.i=@other.test; spf=pass smtp.mailfrom=ann@school.test', True),
        ('spf=pass smtp.mailfrom="a; dkim=pass header.i=@school.test"@other.test', False), ('spf=pass smtp.mailfrom="ann@school.test', False),
        ('spf=pass smtp.mailfrom="a\\"; dkim=pass header.i=@school.test; b=\\""@other.test', False),
        ("dkim=fail header.i=@school.test; spf=pass smtp.mailfrom=ann@school.test", True), ("dkim=pass header.i=@other.test", False)])
    def test_results_that_differ(self, fake, course, discuss, results, counts):
        """the one of dmarc is about the address that the others see. a domain doesn't have to have it"""
        discuss()
        set_header(fake.mails[fake.reply(ANN, at(-2), TEXT)], "X-Original-Authentication-Results", f"mx.google.com; {results}")
        assert self.grade(course)[0] == ({"Ann": 1} if counts else {})

    @pytest.mark.parametrize("is_direct", [True, False])
    def test_results_in_quotes(self, fake, course, discuss, is_direct):
        """a value with one of some characters has to have them"""
        discuss()
        mail = fake.mails[fake.reply(ANN, at(-2), TEXT, is_direct=is_direct)]
        set_header(mail, "To", GROUP)
        for header in mail["payload"]["headers"]:
            if header["name"].endswith("Authentication-Results"):
                header["value"] = header["value"].replace("header.b=oQqOFZsh", 'header.b="oQ/OF+="')
        graded, output = self.grade(course)
        assert graded == {"Ann": 1} and ANN.lower() not in output

    def test_second_original_sender(self, fake, course, discuss):
        """nobody knows which one is from the group"""
        discuss()
        self.add(fake.mails[fake.reply(BOB, at(-2), TEXT)], X_Original_Sender=ANN)
        graded, output = self.grade(course)
        assert graded == {} and "may not be from" in output

    def test_sender_that_the_group_shows(self, fake, course, discuss):
        """it only replaces the one of who doesn't allow others to send in their name"""
        discuss()
        mail = fake.mails[fake.reply(BOB, at(-2), TEXT)]
        set_header(mail, "From", f"Bob <{BOB}>")
        set_header(mail, "X-Original-Sender", ANN)
        assert self.grade(course)[0] == {"Bob": 1}

    @pytest.mark.parametrize("result, is_direct, counts", [
        ("pass", False, True), ("none", False, True), ("none", True, True), ("fail", False, False), ("softfail", True, False)])
    def test_address_at_the_school(self, fake, course, discuss, result, is_direct, counts):
        """nobody has seen yet what Google writes for these, so without a clear result they count, but are listed"""
        fill(course, ROSTER, [["Ann", "ann@school.edu"]])
        discuss()
        set_header(fake.mails[fake.reply("ann@school.edu", at(-2), TEXT, is_direct=is_direct, result=result)], "To", GROUP)
        graded, output = self.grade(course)
        assert graded == ({"Ann": 1} if counts else {})
        assert ("ann@school.edu" in output) == (result != "pass") and ("may not be from" in output) == (not counts)

    @pytest.mark.parametrize("is_direct", [True, False])
    @pytest.mark.parametrize("results", [
        checked("bob@other.test").replace("dmarc=pass", "dmarc=none"), "mx.google.com; dkim=fail header.i=@school.edu; spf=none smtp.mailfrom=x@other.test",
        "mx.google.com; dkim=none; spf=softfail smtp.mailfrom=ann@school.edu",
        "mx.google.com; dkim=neutral (body hash did not verify) header.i=@school.edu; spf=none smtp.mailfrom=ann@school.edu",
        "mx.google.com; spf=permerror smtp.mailfrom=ann@school.edu", "mx.google.com; spf=none (no SPF) smtp.mailfrom=x@other.test; dmarc=none",
        "mr.google.com; dkim=pass header.i=@other-edu.20230601.gappssmtp.com", "mx.google.com; dkim=pass header.i=@school-edu.gappssmtp.com.other.test"])
    @pytest.mark.parametrize("email", ["ann@school.edu", "ann@my.school.edu"])
    def test_address_at_the_school_from_outside(self, fake, course, discuss, is_direct, results, email):
        """a school doesn't have to have DMARC. then the results are only about the real sender"""
        fill(course, ROSTER, [["Ann", email]])
        discuss()
        mail = fake.mails[fake.reply(email, at(-2), TEXT, is_direct=is_direct)]
        set_header(mail, "To", GROUP)
        set_header(mail, "Authentication-Results" if is_direct else "X-Original-Authentication-Results", results)
        graded, output = self.grade(course)
        assert graded == {} and "may not be from" in output and email in output

    @pytest.mark.parametrize("results", ["mx.google.com; arc=none", "mx.google.com; dkim=none; spf=none smtp.mailfrom=ann@school.edu; dmarc=none"])
    @pytest.mark.parametrize("email", ["ann@school.edu", "ann@my.school.edu"])
    def test_address_at_the_school_without_results(self, fake, course, discuss, results, email):
        """students can have a part of the school's domain"""
        fill(course, ROSTER, [["Ann", email]])
        discuss()
        set_header(fake.mails[fake.reply(email, at(-2), TEXT)], "X-Original-Authentication-Results", results)
        graded, output = self.grade(course)
        assert graded == {"Ann": 1} and email in output and "may not be from" not in output

    @pytest.mark.parametrize("email", ["ann@school.edu", "ann@my.school.edu"])
    def test_mail_inside_of_the_school(self, fake, course, discuss, email):
        """which Gmail may not check at all"""
        fill(course, ROSTER, [["Ann", email]])
        discuss()
        mail = fake.mails[fake.reply(email, at(-2), TEXT, is_direct=True)]
        set_header(mail, "To", GROUP)
        mail["payload"]["headers"] = [h for h in mail["payload"]["headers"] if h["name"] != "Authentication-Results"]
        graded, output = self.grade(course)
        assert graded == {"Ann": 1} and email in output and "may not be from" not in output

    @pytest.mark.parametrize("is_direct", [True, False])
    @pytest.mark.parametrize("email", ["ann@school.edu", "ann@my.school.edu", "ann@other.test"])
    def test_signature_of_google_for_a_school(self, fake, course, discuss, email, is_direct):
        """it uses a domain of its own for who hasn't set up a key"""
        fill(course, ROSTER, [["Ann", email]])
        discuss()
        mail = fake.mails[fake.reply(email, at(-2), TEXT, is_direct=is_direct)]
        set_header(mail, "To", GROUP)
        set_header(mail, "Authentication-Results" if is_direct else "X-Original-Authentication-Results",
                   f"mr.google.com; dkim=pass header.i=@{email.partition('@')[2].replace('.', '-')}.20230601.gappssmtp.com header.s=20230601")
        graded, output = self.grade(course)
        assert graded == {"Ann": 1} and email not in output

    def test_post_on_the_web_site_of_the_group(self, fake, course, discuss):
        """which is no mail, so there may be nothing to check"""
        discuss()
        mail = fake.mails[fake.reply(ANN, at(-2), TEXT)]
        mail["payload"]["headers"] = [h for h in mail["payload"]["headers"] if h["name"] != "X-Original-Authentication-Results"]
        graded, output = self.grade(course)
        assert graded == {"Ann": 1} and ANN.lower() in output and "may not be from" not in output

    @pytest.mark.parametrize("email, result", [(BOB, "pass"), (ANN, "fail")])
    def test_id_of_somebody_else(self, fake, course, discuss, email, result):
        """everybody in the group sees the ids. Gmail only has the copy of Ann's answer that was sent directly"""
        discuss()
        first = fake.mails[fake.reply(ANN, at(-3), TEXT, is_direct=True, subject="my question")]
        set_header(first, "To", GROUP)
        answer = fake.mails[fake.reply(CY, at(-2.5), TEXT, subject="re: my question")]
        set_header(answer, "References", first["message_id"])
        set_header(answer, "In-Reply-To", first["message_id"])
        set_header(fake.mails[fake.reply(email, at(-2), "lunch", subject="lunch", is_linked=False, result=result)], "Message-ID", first["message_id"])
        graded, _ = self.grade(course)
        assert graded == {"Ann": 1, "=Cy(1)": 1}

    def test_same_id_by_accident(self, fake, course, discuss):
        """as some scripts do"""
        discuss()
        for email in ANN, BOB:
            set_header(fake.mails[fake.reply(email, at(-2), TEXT)], "Message-ID", "<1@script.test>")
        assert self.grade(course)[0] == {"Ann": 1, "Bob": 1}

    def test_group_in_capital_letters(self, fake, course, discuss):
        """somebody can write it into course.yml by hand"""
        discuss()
        course.settings["group"]["address"] = GROUP.upper()
        course.save_settings()
        fake.reply(ANN, at(-2), TEXT)
        graded, output = self.grade(course)
        assert graded == {"Ann": 1} and ANN.lower() not in output

    def test_normal_answers(self, fake, course, discuss):
        """say nothing about it"""
        discuss()
        fake.reply(ANN, at(-2), TEXT)
        set_header(fake.mails[fake.reply(BOB, at(-2), TEXT, is_direct=True)], "To", GROUP)
        graded, output = self.grade(course)
        assert graded == {"Ann": 1, "Bob": 1} and ANN.lower() not in output and BOB not in output


class TestOwnText:
    """quoted text, signatures, and what Google adds are not what the student wrote"""

    def read(self, text, html=None):
        import email.message
        message = email.message.EmailMessage()
        message.set_content(text)
        if html:
            message.add_alternative(html, subtype="html")
            message.add_attachment("SECRET", filename="notes.txt")
        return " ".join(BeautifulSoup(own_text(payload_of(message)), "html.parser").get_text(" ").split())

    @pytest.mark.parametrize("text", [
        "mine\n\n{QUOTE}\n\n> QUOTED\n> > QUOTED\n\n{FOOTER}",
        "{QUOTE}\n> QUOTED\n\nmine\n\n{FOOTER}", "> QUOTED\nmine\n", "mine\n\n{FOOTER}",
        "mine\n\nOn Fri, Jan 1, 2027 at 3:04 PM 'Ann Ames' via cs-1-discussions <\ncs-1@school.edu> wrote:\n\n> QUOTED\n",
        "mine\n\nAm Fr., 1. Jan. 2027 um 15:04 Uhr schrieb Ann <ann@school.test>:\n\n> QUOTED\n",
        "mine\n{QUOTE}\n> QUOTED\n", "mine\nOn Friday Ann wrote:\n> QUOTED\n",
        "mine\nOn Fri, Jan 1, 2027 at 3:04 PM Ann Ames Of Section B\n<ann7@school.test> wrote:\n> QUOTED\n",
        "mine\nOn Fri, Jan 1, 2027 at 3:04 PM 'Ann Ames' via cs-1-discussions <\ncs-1@school.edu> wrote:\n> QUOTED\n",
        "mine\n\nTo unsubscribe from QUOTED group and stop receiving emails from it, send an email to cs-1-discussions+unsubscribe@school.edu.\n",
        "{QUOTE}\n\n> QUOTED\n>\n> To unsubscribe from QUOTED group, send an\n> email to cs-1-discussions+unsubscribe@school.edu.\n>\n\nmine\n",
        "To unsubscribe from QUOTED group, send an email to cs-1-discussions+unsubscribe@school.edu.\nTo view QUOTED visit https://x\n\nmine\n",
        "mine\n\nTo unsubscribe from QUOTED group and stop receiving emails from it, send an\nemail to cs-1-discussions+unsubscribe@school.edu.\n",
        "mine\n\nTo unsubscribe from QUOTED group and stop receiving emails from it, send an email to\ncs-1-discussions+unsubscribe@school.edu.\n",
        "mine\n{FOOTER}", "mine\n \n{FOOTER}", "mine\nTo unsubscribe from QUOTED group, send an email to cs-1+unsubscribe@school.edu.\n",
        "mine\n \nTo unsubscribe from QUOTED group, send an email to cs-1+unsubscribe@school.edu.\n", "mine\n--\nQUOTED\ncs-1+unsubscribe@school.edu\n",
        "mine\n\n-- \nBob Bell\nQUOTED\n", "mine\n\n-----Original Message-----\nFrom: QUOTED\nQUOTED\n",
        "mine\n________________________________\nFrom: Ann\nSent: Friday\nQUOTED\n", "mine\r\n\r\nFrom: Ann\r\nSent: Friday\r\nQUOTED\r\n"])
    def test_text(self, text):
        assert self.read(text.format(QUOTE=QUOTE, FOOTER=FOOTER)) == "mine"

    @pytest.mark.parametrize("text", [
        "cable 42\nOn Friday Ann wrote:\n> QUOTED\n", "cable 42\nAnn <ann@school.test> writes:\n> QUOTED\n",
        "From: here to there\ncable 42\n\nFrom: Ann\nSent: Friday\nQUOTED\n",
        "Question 1:\n--\ncable 42\n-- \nYou received QUOTED\nTo unsubscribe, send an email to cs-1+unsubscribe@school.edu.\n",
        "the network drops messages because somebody forgot the cable 42, and nobody saw it\nTo unsubscribe, mail cs-1+unsubscribe@school.edu.\n",
        "Question 1:\n--\ncable 42\n\nTo unsubscribe from QUOTED group, send an email to cs-1+unsubscribe@school.edu.\n",
        "Question 1:\n--\ncable 42\n\n-- \nYou received QUOTED\nTo unsubscribe, send an email to cs-1+unsubscribe@school.edu.\nTo view QUOTED\n",
        "in 2024 it was cable 42\n\nOn Friday Ann wrote:\n> QUOTED\n", "in 2024 it was cable 42\nOn Friday Ann wrote:\n> QUOTED\n",
        "at 10:30 it was cable 42\nand\nAnn <ann@school.test> wrote:\n> QUOTED\n"])
    def test_text_that_looks_like_an_introduction(self, text):
        own = self.read(text)
        assert "cable 42" in own and "QUOTED" not in own and "Ann" not in own

    @pytest.mark.parametrize("charset", ["utf-8", "iso-8859-1", "utf-16", "iso-2022-jp", "x-unknown"])
    @pytest.mark.parametrize("is_converted", [True, False])
    def test_charset(self, charset, is_converted):
        """in case that Gmail says another one than the text has"""
        import base64
        text = {"iso-2022-jp": "\u65e5\u672c", "x-unknown": "mine"}.get(charset, "caf\u00e9 mine")
        data = text.encode("utf-8" if is_converted or charset == "x-unknown" else charset)
        part = {"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": f'text/plain; charset="{charset}"'}],
                "body": {"data": base64.urlsafe_b64encode(data).decode().rstrip("=")}}
        assert own_text(part) == text

    @pytest.mark.parametrize("charset", ["charset=base64", "charset=hex", "charset=zlib", "charset=quopri", "charset*=base64''AAAA", "charset*=x", "charset="])
    @pytest.mark.parametrize("data", [b"AAAA\0", b"\xff mine", b"\x1b"])
    def test_charset_that_is_none(self, charset, data):
        """one student must not stop the command for all of them"""
        import base64
        own_text({"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": f"text/plain; {charset}"}],
                  "body": {"data": base64.urlsafe_b64encode(data).decode()}})

    @pytest.mark.parametrize("name", ["old.eml", None])
    def test_attached_mail(self, name):
        """what is in it was written by somebody else, or for something else"""
        import email.message
        attached, message = email.message.EmailMessage(), email.message.EmailMessage()
        attached.set_content("QUOTED")
        attached.add_alternative("<p>QUOTED</p>", subtype="html")
        message.set_content("mine")
        message.add_attachment(attached, **({"filename": name} if name else {}))
        message.add_attachment("<p>QUOTED</p>", subtype="html", **({"filename": "a.html"} if name else {}))
        assert own_text(payload_of(message)).strip() == "mine"

    @pytest.mark.parametrize("divider", ["-- ", "--"])
    def test_long_signature(self, divider):
        """in a process of its own, because nothing else can stop a search that takes forever"""
        import multiprocessing
        line = "Department of Computer Science, College of Science and Engineering, One Washington Square"
        text = "\n".join(["mine", "", divider, *[line] * 5, "", "To unsubscribe, send an email to cs-1+unsubscribe@school.edu.", ""])
        process = multiprocessing.Process(target=self.read, args=(text,), daemon=True)
        process.start()
        process.join(10)
        is_done = process.exitcode == 0
        process.kill()
        assert is_done and self.read(text).startswith("mine") and "unsubscribe" not in self.read(text)

    def test_only_a_footer(self):
        html = '<div class="gmail_signature">Bob</div><div>To unsubscribe from this group, send an email to cs-1+unsubscribe@school.edu.</div>'
        assert self.read("x", html) == ""

    def test_what_looks_like_a_quote(self):
        text = "On the other hand, a < b is true.\nFrom: here to there -- that is:\n\n* mine <b>\n"
        assert self.read(text) == " ".join(text.split())

    @pytest.mark.parametrize("html", [
        '<div>mine</div><br><div class="gmail_quote"><div class="gmail_attr">QUOTED wrote:<br></div><blockquote class="gmail_quote">QUOTED</blockquote></div>',
        '<div class="gmail_quote"><div class="gmail_attr">QUOTED</div><blockquote class="gmail_quote">QUOTED</blockquote><div>mine</div></div>',
        '<div>mine</div><br clear="all"><span class="gmail_signature_prefix">-- </span><br><div class="gmail_signature">QUOTED</div>',
        '<body>mine<br><blockquote type="cite"><div>On Jan 1 Ann wrote:</div>QUOTED</blockquote></body>',
        '<p>mine</p><div class="moz-cite-prefix">On 1/1/27 Ann wrote:</div><blockquote type="cite">QUOTED</blockquote>',
        '<div>mine</div><div id="appendonsend"></div><hr><div id="divRplyFwdMsg">From: QUOTED</div><div>QUOTED</div>',
        '<div>mine</div><div id="ms-outlook-mobile-signature">QUOTED</div><hr><div id="divRplyFwdMsg">QUOTED</div><div>QUOTED</div>',
        '<div class="WordSection1"><p>mine</p><div><div style="border-top:solid"><p><b>From:</b> Ann<br><b>Sent:</b> QUOTED</p></div></div>'
        '<p>QUOTED</p>QUOTED</div>QUOTED',
        '<div dir="ltr">mine</div><div dir="ltr"><br>On Jan 1, 2027, at 3:04 PM, Ann Ames &lt;<a href="mailto:a@school.test">a@school.test</a>&gt;\n'
        'wrote:<br><br></div><blockquote type="cite">QUOTED</blockquote>',
        '<div>mine<br>On Fri, Jan 1, 2027 Ann wrote:<br><blockquote class="gmail_quote">QUOTED</blockquote></div>',
        '<div>mine</div>\n<div>\n-----Original Message-----\n</div>\n<div>QUOTED</div>', '<div>mine</div><div>____________________ </div>QUOTED',
        '<div dir="ltr">mine</div>\n\n<p></p>\n\nTo unsubscribe from this group and stop receiving emails from it, send an email to '
        '<a href="mailto:cs-1-discussions+unsubscribe@school.edu">cs-1-discussions+unsubscribe@school.edu</a>.<br>\n',
        '<body>mine<div class="moz-signature">-- <br>QUOTED</div><div>To unsubscribe, send an email to cs-1+unsubscribe@school.edu.</div></body>',
        '<div>mine</div><div class="gmail_signature">QUOTED</div><div>To unsubscribe from this group, send an email to cs-1+unsubscribe@school.edu.</div>',
        '<style>QUOTED</style><div>mine</div><p></p>\n\n-- <br />\nYou received this message because QUOTED<br />\nTo unsubscribe <a href="mailto:cs-1+unsubscribe@school.edu">cs-1+unsubscribe@school.edu</a>.<br />\n'])
    def test_html(self, html):
        assert self.read("QUOTED", html) == "mine"

    def test_html_that_students_write(self):
        html = '<div>mine</div><blockquote style="margin:0">a book says</blockquote><div>-- and more</div><p><b>From:</b> here to there</p>'
        assert self.read("x", html) == "mine a book says -- and more From: here to there"

    def test_nothing(self):
        assert own_text({"mimeType": "image/png", "filename": "a.png", "body": {"attachmentId": "x"}}) == ""


class TestSite:
    def build(self, course, tmp_path):
        out = tmp_path / "site"
        build_site(course.reopen(), str(out), now())
        return {path.relative_to(out).as_posix(): path.read_text() for path in out.rglob("*.html")}

    def test_graded(self, fake, course, discuss, tmp_path):
        topic = discuss(message="<p>what broke?</p>")
        assignment = course.get_assignment(topic.assignment_id)
        module = course.create_module({"name": "First", "published": True})
        module.create_module_item({"title": "talk", "type": "Discussion", "content_id": topic.id, "indent": 0})
        course.create_page({"title": "a", "published": True, "body": f'<a href="/courses/7/discussion_topics/{topic.id}">it</a>'})
        site = self.build(course, tmp_path)
        page = site[assignment.path]
        id = fake.mails[0]["message_id"].strip("<>").replace("@", "%40")
        assert "what broke?" in page and f"https://groups.google.com/a/school.edu/d/msgid/cs-1-discussions/{id}" in page and "Due" in page
        for source in "modules.html", "assignments.html", "discussions.html", "pages/a.html":
            assert assignment.path.partition("/")[2] in site[source], source

    def test_not_graded(self, fake, course, tmp_path):
        topic = course.create_discussion_topic(title="Hello", message="<p>who are you?</p>")
        site = self.build(course, tmp_path)
        assert "who are you?" in site[topic.path] and "groups.google.com" not in site[topic.path]
        assert topic.path in site["discussions.html"] and "discussions.html" in site["index.html"]
        update(course)
        update(course)
        assert "groups.google.com" in self.build(course, tmp_path)[topic.path]

    def test_no_discussions(self, course, tmp_path):
        site = self.build(course, tmp_path)
        assert "discussions.html" not in site and "discussions.html" not in site["index.html"]

    def test_not_yet(self, course, tmp_path):
        """the title of a graded one is there, as for the other assignments"""
        for name, settings in ("a", {"delayed_post_at": at(5)}), ("b", {"published": False}):
            course.create_discussion_topic(title=f"HIDDEN {name}", message="SECRET", **settings)
        course.create_discussion_topic(title="Graded", message="SECRET", assignment={"points_possible": 2, "unlock_at": at(5)})
        course.create_discussion_topic(title="Delayed", message="SECRET", delayed_post_at=at(5), assignment={"points_possible": 2})
        site = self.build(course, tmp_path)
        assert not [path for path, text in site.items() if "SECRET" in text or "HIDDEN" in text]
        assert "Graded" in site["assignments.html"]
