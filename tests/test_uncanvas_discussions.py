"""Discussions: a Google group for the course, with a thread for each of them. Google is a fake, and the students are made up"""
# ruff: noqa: F811, the fixtures have the names of the parameters

import datetime
import re

import pytest
from bs4 import BeautifulSoup

from canvas_sak.commands.grade_discussion import grade_discussion
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import now, to_utc
from canvas_sak.uncanvas.discussions import own_text
from canvas_sak.uncanvas.gradebook import ROSTER
from canvas_sak.uncanvas.site import build_site
from canvas_sak.uncanvas.sync import sync
from tests.fake_google import payload_of
from tests.test_uncanvas_gradebook import command, course, fake, fill, run, scores  # noqa: F401, two are fixtures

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
    for would, did in ("would post", "posted"), ("would add", "added"), ("would remove", "removed"), ("would make the group", "made the group"):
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
        for text in map(own_text.__globals__["decode"], mail["payload"]["parts"]):
            assert "broke" in text and "SECRET" not in text and "pages/other" not in text
            assert "https://pages.test/course7/pages/notes.html" in text and topic.html_url in text
        assert list(course.reopen().settings["threads"]) == [topic.id]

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

    def test_unknown_address(self, fake, course, discuss):
        discuss()
        fake.reply("ann@gmail.test", at(-2), TEXT)
        fake.reply(TESS, at(-2), TEXT)
        output = command(course, grade_discussion, "Week", "--no-dryrun").output
        assert "ann@gmail.test" in output and "tess" not in output.lower()

    def test_not_posted(self, fake, course, discuss):
        """nobody must get 0 because of that"""
        discuss("Other")
        course.create_discussion_topic(title="Week 1", message="x", assignment={"points_possible": 2, "due_at": at(-1)})
        update(course)
        del course.settings["threads"][course.get_discussion_topics()[1].id]
        course.save_settings()
        result = run(grade_discussion, course, "Week", "--no-dryrun")
        assert result.exit_code == 1 and "was not posted" in result.output and grades(course)["Ann"] is None

    def test_other_assignments(self, course):
        result = run(grade_discussion, course, "Lab 1")
        assert result.exit_code == 2 and "doesn't appear to be a discussion" in result.output


QUOTE = "On Fri, Jan 1, 2027 at 3:04 PM Ann Ames <ann@school.test> wrote:"
FOOTER = ("-- \nYou received this message because you are subscribed to the Google Groups \"cs-1\" group.\nTo unsubscribe from this group and stop "
          "receiving emails from it, send an email to cs-1+unsubscribe@school.edu.\nTo view this discussion visit https://groups.google.com/a/b.\n")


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
        "mine\nOn Fri, Jan 1, 2027 at 3:04 PM Ann Ames\n<ann7@school.test> wrote:\n> QUOTED\n",
        "mine\nOn Fri, Jan 1, 2027 at 3:04 PM 'Ann Ames' via cs-1-discussions <\ncs-1@school.edu> wrote:\n> QUOTED\n",
        "mine\n\n-- \nBob Bell\nQUOTED\n", "mine\n\n-----Original Message-----\nFrom: QUOTED\nQUOTED\n",
        "mine\n________________________________\nFrom: Ann\nSent: Friday\nQUOTED\n", "mine\r\n\r\nFrom: Ann\r\nSent: Friday\r\nQUOTED\r\n"])
    def test_text(self, text):
        assert self.read(text.format(QUOTE=QUOTE, FOOTER=FOOTER)) == "mine"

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
