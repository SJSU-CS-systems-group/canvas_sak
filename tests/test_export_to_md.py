"""Tests for the export-to-md command, which turns a canvas export (.imscc)
into the directory layout used by {upload,download}-course-content"""

import datetime
import os
import zipfile
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from canvas_sak import core
from canvas_sak.commands.export_to_md import (export_to_md, html_to_md, normalize_html,
                                              utc_to_local)
from canvas_sak.commands.upload_canvas_course import (DISCUSSION_KEYWORDS, create_modules, parse_headers,
                                                      prepare_page, upload_modules)
from canvas_sak.md2fhtml import md2htmlstr

NS = 'xmlns="http://canvas.instructure.com/xsd/cccv1p0"'
TEMPLATE = '<div class="b" style="color:red;"><h1>$heading</h1></div><div class="c">$body</div>'


def page(ident, title, body, state="active", extra=""):
    return (f'<html><head><title>{title}</title><meta name="identifier" content="{ident}"/>'
            f'<meta name="workflow_state" content="{state}"/>{extra}</head><body>{body}</body></html>')


def topic(title, text):
    return (f'<topic xmlns="http://www.imsglobal.org/xsd/imsccv1p1/imsdt_v1p1"><title>{title}</title>'
            f'<text texttype="text/html">{text}</text></topic>')


def item(kind, title, ref="", extra="", state="active", indent=0):
    return (f'<item identifier="i"><content_type>{kind}</content_type><workflow_state>{state}</workflow_state>'
            f'<title>{title}</title><identifierref>{ref}</identifierref>{extra}<indent>{indent}</indent></item>')


FILES = {
    "imsmanifest.xml": """<manifest xmlns="http://www.imsglobal.org/xsd/imsccv1p1/imscp_v1p1"><resources>
        <resource identifier="gfile" type="webcontent" href="web_resources/pics/a b.png"/>
        <resource identifier="gquiz" type="imsqti_xmlv1p2/imscc_xmlv1p1/assessment"/>
        </resources></manifest>""",
    "course_settings/assignment_groups.xml":
        f'<assignmentGroups {NS}><assignmentGroup identifier="ggrp"><title>Labs</title></assignmentGroup></assignmentGroups>',
    "course_settings/module_meta.xml": f"""<modules {NS}>
        <module identifier="gm1"><title>Week 1: Intro</title><workflow_state>active</workflow_state>
          <require_sequential_progress>true</require_sequential_progress><items>
          {item("WikiPage", "Welcome", "gpage")}
          {item("WikiPage", "Read me", "gpage", indent=1)}
          {item("ExternalUrl", "Site; one", "x", "<url>https://e.com/?a=1&amp;b=2</url><new_tab>true</new_tab>")}
          {item("ContextModuleSubHeader", "Things")}
          {item("Attachment", "a b.png", "gfile")}
          {item("DiscussionTopic", "Talk: One", "gtopic")}
          {item("Quizzes::Quiz", "Quiz 1", "gquiz", state="unpublished")}
          {item("Assignment", "Lab 1", "gasg")}
          </items></module>
        <module identifier="gm2"><title>Later</title><workflow_state>unpublished</workflow_state>
          <unlock_at>2026-09-09T20:00:00</unlock_at>
          <prerequisites><prerequisite type="context_module"><title>Week 1: Intro</title><identifierref>gm1</identifierref></prerequisite></prerequisites>
          <items/></module></modules>""",
    "wiki_content/welcome.html": page("gpage", "Welcome", """
        <p>Hi <strong>all</strong>, see <a href="$CANVAS_OBJECT_REFERENCE$/modules/gm2">later</a>,
        <a href="$WIKI_REFERENCE$/pages/gstyled">styled</a> and
        <a href="$CANVAS_OBJECT_REFERENCE$/assignments/gasg">lab</a></p>
        <p><img src="$IMS-CC-FILEBASE$/pics/a%20b.png?canvas_download=1" alt="pic"></p>""",
        extra='<meta name="front_page" content="true"/>'),
    "wiki_content/styled.html": page(
        "gstyled", "Styled", '<div class="b" style="color:red;"><h1>Big &amp; bold</h1></div>'
        '<div class="c"><ul>\n<li>one</li>\n<li>two</li>\n</ul></div>', state="unpublished"),
    "web_resources/pics/a b.png": "PNGDATA",
    "gasg/lab-1.html": '<html><head><title>Assignment: Lab 1</title></head><body><h2>Do it</h2></body></html>',
    "gasg/assignment_settings.xml": f"""<assignment identifier="gasg" {NS}><title>Lab 1</title>
        <due_at>2026-09-23T20:00:00</due_at><lock_at/><unlock_at/>
        <assignment_group_identifierref>ggrp</assignment_group_identifierref>
        <workflow_state>published</workflow_state><points_possible>10.0</points_possible>
        <submission_types>online_text_entry</submission_types></assignment>""",
    "gquiz/assessment_meta.xml": f'<quiz identifier="gquiz" {NS}><title>Quiz 1</title></quiz>',
    "gtopic.xml": topic("Talk: One", "&lt;p&gt;title: not a header&lt;/p&gt;"),
    "gtopicmeta.xml": f"""<topicMeta identifier="gtopicmeta" {NS}><topic_id>gtopic</topic_id><title>Talk: One</title>
        <type>topic</type><workflow_state>active</workflow_state><allow_rating>true</allow_rating>
        <only_graders_can_rate>false</only_graders_can_rate>
        <assignment identifier="ga2"><title>Talk: One</title><due_at>2026-09-09T20:00:00</due_at>
        <assignment_group_identifierref>ggrp</assignment_group_identifierref>
        <points_possible>1.5</points_possible></assignment></topicMeta>""",
    "gann.xml": topic("Class/cancelled", "&lt;p&gt;sorry&lt;/p&gt;"),
    "gannmeta.xml": f"""<topicMeta identifier="gannmeta" {NS}><topic_id>gann</topic_id><title>Class/cancelled</title>
        <type>announcement</type><workflow_state>active</workflow_state></topicMeta>""",
}


@pytest.fixture
def export(tmp_path):
    path = tmp_path / "course.imscc"
    with zipfile.ZipFile(path, "w") as z:
        for name, content in FILES.items():
            z.writestr(name, content)
    return path


def run(export, target, *args):
    result = CliRunner().invoke(export_to_md, [str(export), "--target", str(target), *args])
    assert result.exit_code == 0, result.output
    return result.output


@pytest.fixture
def exported(export, tmp_path):
    target = tmp_path / "out"
    run(export, target, "--no-dryrun")
    return target


def test_dryrun_is_default_and_writes_nothing(export, tmp_path):
    output = run(export, tmp_path / "out")
    assert "would write" in output
    assert "dryrun" in output
    assert not (tmp_path / "out").exists()


def test_modules(exported):
    unlock = utc_to_local("2026-09-09T20:00:00")
    assert (exported / "modules").read_text() == f"""\
# Week 1: Intro; published=True; sequential
  * Welcome; Page
    * Read me; Page; target=Welcome
  * Site, one; ExternalUrl; newtab=True; url=https://e.com/?a=1&b=2
  * Things; SubHeader
  * a b.png; File; target=course files/pics/a b.png
  * Talk: One; Discussion
  * Quiz 1; Quiz; published=False
  * Lab 1; Assignment
# Later; published=False; unlock={unlock}; prereqs=Week 1: Intro
"""


def test_modules_are_accepted_by_upload(exported):
    course = MagicMock()
    record = core.ResourceRecord(7, "welcome", "Page", "Welcome", False)
    names = {k: record for k in ("PageWelcome", "Filecourse files/pics/a b.png", "DiscussionTalk: One",
                                 "QuizQuiz 1", "AssignmentLab 1")}
    with patch.dict(core.rr4name, names, clear=True), patch.dict(core.course_modules, {}, clear=True):
        create_modules(course, str(exported / "modules"), dryrun=False)
        upload_modules(course, str(exported / "modules"), dryrun=False)
    assert [c.args[0]["published"] for c in course.create_module.call_args_list] == [True, False]
    items = [c.args[0] for c in course.create_module.return_value.create_module_item.call_args_list]
    assert len(items) == 8
    assert items[1]["indent"] == 1 and items[1]["page_url"] == "welcome"
    assert items[2]["external_url"] == "https://e.com/?a=1&b=2" and items[2]["new_tab"]


def test_page(exported):
    text = (exported / "pages" / "welcome.md").read_text()
    parsed = prepare_page(text, str(exported))
    assert parsed["title"] == "Welcome"
    assert parsed["published"] == "true"
    assert parsed["front_page"] == "true"
    # modules use the macro upload resolves, pages are relative to each other
    assert 'href="MODULE[Later]"' in parsed["body"]
    assert 'href="styled"' in parsed["body"]
    assert 'href="../assignments/lab-1.md"' in parsed["body"]
    # images sit next to the page, at their path in the course files
    assert 'src="pics/a b.png"' in parsed["body"]
    assert (exported / "pages" / "pics" / "a b.png").read_text() == "PNGDATA"


def test_unresolvable_link_is_reported(export, tmp_path):
    output = run(export, tmp_path / "out")
    assert "../assignments/lab-1.md" in output


def test_original_url_is_used_when_the_export_has_it(tmp_path):
    files = dict(FILES)
    files["gasg/lab-1.html"] = ('<html><body><p><a href="$CANVAS_OBJECT_REFERENCE$/discussion_topics/gtopic" '
                                'data-api-endpoint="https://x.edu/api/v1/courses/1/discussion_topics/5">t</a></p>'
                                '</body></html>')
    path = tmp_path / "c.imscc"
    with zipfile.ZipFile(path, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    assert "1 link points to the original course" in run(path, tmp_path / "out", "--no-dryrun")
    assert ("[t](https://x.edu/courses/1/discussion_topics/5)"
            in (tmp_path / "out/assignments/lab-1.md").read_text())


def test_styled_page_keeps_html(exported):
    parsed = prepare_page((exported / "pages" / "styled.md").read_text(), str(exported))
    assert parsed["published"] == "false"
    assert '<div class="b" style="color:red;">' in parsed["body"]


def test_template_recovers_variables_and_body(export, tmp_path):
    template = tmp_path / "week.html"
    template.write_text(TEMPLATE)
    target = tmp_path / "out"
    run(export, target, "--no-dryrun", "--template", str(template))
    assert (target / "pages" / "styled.md").read_text() == """\
title: Styled
template: templates/week.html
published: false
heading: Big & bold

* one
* two
"""
    parsed = prepare_page((target / "pages" / "styled.md").read_text(), str(target))
    assert "<h1>Big &amp; bold</h1>" in parsed["body"]
    # pages that don't match the template are untouched
    assert "template:" not in (target / "pages" / "welcome.md").read_text()


def test_discussion(exported):
    # same filename that download-course-content uses
    text = (exported / "discussions" / "Talk;_One.md").read_text()
    headers, body = parse_headers(text, DISCUSSION_KEYWORDS)
    assert headers == {"title": "Talk: One", "published": "true", "points": "1.5",
                       "assignment_group": "Labs", "due": utc_to_local("2026-09-09T20:00:00"),
                       "allow_rating": "true"}
    assert md2htmlstr(body) == "<p>title: not a header</p>"


def test_announcement_is_not_a_discussion(exported):
    assert os.listdir(exported / "discussions") == ["Talk;_One.md"]
    assert (exported / "announcements" / "Class-cancelled.md").read_text() == \
        "title: Class/cancelled\npublished: true\n\nsorry\n"


def test_assignment(exported):
    assert (exported / "assignments" / "lab-1.md").read_text() == f"""\
title: Lab 1
points: 10
assignment_group: Labs
submission_types: online_text_entry
due: {utc_to_local("2026-09-23T20:00:00")}
published: true

## Do it
"""


def test_files_and_quiz_without_questions(export, exported, tmp_path):
    assert (exported / "files" / "course files" / "pics" / "a b.png").read_text() == "PNGDATA"
    assert "quizzes/quiz-1.md: the export does not have the questions" in run(export, tmp_path / "other")


def test_course_without_modules(tmp_path):
    """upload-course-content --all reads the modules file unconditionally"""
    path = tmp_path / "c.imscc"
    with zipfile.ZipFile(path, "w") as z:
        for name, content in FILES.items():
            if "module_meta" not in name:
                z.writestr(name, content)
    run(path, tmp_path / "out", "--no-dryrun")
    assert (tmp_path / "out" / "modules").read_text() == ""
    course = MagicMock()
    create_modules(course, str(tmp_path / "out" / "modules"), dryrun=False)
    upload_modules(course, str(tmp_path / "out" / "modules"), dryrun=False)
    course.create_module.assert_not_called()


def test_syllabus(tmp_path):
    path = tmp_path / "c.imscc"
    body = ('<h2>Rules</h2><p>be nice, do <a href="$CANVAS_OBJECT_REFERENCE$/assignments/gasg">lab</a> '
            '<a href="$IMS-CC-FILEBASE$/pics/a%20b.png">pic</a></p>')
    with zipfile.ZipFile(path, "w") as z:
        for name, content in FILES.items():
            z.writestr(name, content)
        z.writestr("course_settings/syllabus.html", f"<html><head><title>Syllabus</title></head><body>{body}</body></html>")
    output = run(path, tmp_path / "out", "--no-dryrun")
    # links are relative to the target directory, where the syllabus is
    assert (tmp_path / "out" / "syllabus.md").read_text() == (
        "title: Syllabus\n\n## Rules\n\nbe nice, do [lab](assignments/lab-1.md) "
        "[pic](<files/course files/pics/a b.png>)\n")
    assert "upload-course-content doesn't upload the syllabus" in output


def test_empty_syllabus_is_not_written(tmp_path):
    path = tmp_path / "c.imscc"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("imsmanifest.xml", FILES["imsmanifest.xml"])
        z.writestr("course_settings/syllabus.html", "<html><head><title>Syllabus</title></head><body> </body></html>")
    assert "upload the syllabus" not in run(path, tmp_path / "out", "--no-dryrun")
    assert not (tmp_path / "out" / "syllabus.md").exists()


def test_existing_files_are_kept_unless_forced(export, exported):
    lab = exported / "assignments" / "lab-1.md"
    lab.write_text("mine")
    assert "already exists" in run(export, exported, "--no-dryrun")
    assert lab.read_text() == "mine"
    run(export, exported, "--no-dryrun", "--force")
    assert lab.read_text() != "mine"


def test_paths_cannot_escape_the_target(tmp_path):
    path = tmp_path / "evil.imscc"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("imsmanifest.xml", FILES["imsmanifest.xml"])
        z.writestr("web_resources/../../../evil.txt", "x")
    output = run(path, tmp_path / "a" / "b", "--no-dryrun")
    assert "evil.txt" in output
    assert not list(tmp_path.rglob("evil.txt"))


def test_not_an_export(tmp_path):
    path = tmp_path / "x.imscc"
    path.write_text("nope")
    result = CliRunner().invoke(export_to_md, [str(path)])
    assert result.exit_code == 2


def test_utc_to_local_is_the_due_dates_format():
    expected = datetime.datetime(2026, 9, 23, 20, tzinfo=datetime.timezone.utc).astimezone()
    assert utc_to_local("2026-09-23T20:00:00") == expected.strftime("%Y-%m-%d-%H:%M")
    assert utc_to_local("2026-09-23T20:00:00Z") == expected.strftime("%Y-%m-%d-%H:%M")


@pytest.mark.parametrize("html, md", [
    ("<p>a\nb</p>", "a b"),
    ("<p>a<br>b</p>", "a\nb"),
    ("<p>x <em>y</em> <strong>z</strong> <code>a_b*c</code></p>", "x *y* **z** `a_b*c`"),
    ("<p>snake_case and 2 &lt; 3</p>", "snake_case and 2 &lt; 3"),
    ('<p><a href="https://e.com/a b">t</a></p>', "[t](<https://e.com/a b>)"),
    ('<p dir="ltr"><a href="u" title="A &amp; b" target="_blank" data-published="true">t</a></p>', '[t](u "A & b")'),
    ('<p><a href="u" title="t.txt">t.txt</a></p>', "[t.txt](u)"),
    ('<ul><li style="font-weight: 400;"><span style="font-weight: 400;">a</span></li></ul>', "* a"),
    # here it does something
    ('<h2>a <span style="font-weight: 400;">b</span></h2>', '## a <span style="font-weight:400">b</span>'),
    ("<h2>T</h2><p>a</p><hr>", "## T\n\na\n\n---"),
    ("<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>", "* a\n    * b\n* c"),
    ("<ol><li>a</li><li>b</li></ol>", "1. a\n2. b"),
    ("<pre><code>x\n\n  y\n</code></pre>", "```\nx\n\n  y\n```"),
    ("<p>H<sub>2</sub>O</p>", "H<sub>2</sub>O"),
    ("<table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>",
     "| a | b |\n| --- | --- |\n| 1 | 2 |"),
])
def test_html_to_md(html, md):
    assert html_to_md(html) == md


@pytest.mark.parametrize("html", [
    "<p>use --force and *not* a_b _c_ [x](y) `q` \\ &amp;lt; #1</p>",
    "<p># not a heading</p><p>1. not a list</p><p>- nor this</p><p>&gt; nor this</p>",
    "<ol><li>a</li><li><p>b</p><pre><code>x = 1\n\ny = 2\n</code></pre><p>after</p></li></ol>",
    "<ul><li>a</li></ul><ul><li>b</li></ul>",
    '<ol start="3"><li>c</li></ol>',
    "<blockquote><p>q</p><ul><li>a</li></ul></blockquote>",
    '<p style="color:red">styled</p>',
    '<table><tr><td colspan="2">wide</td></tr></table>',
    '<p><iframe src="https://e.com/v" width="5"></iframe></p>',
    "<pre><code>```\nfence\n```\n</code></pre>",
    "<p><code>a`b</code> and <strong>bold </strong>text</p>",
    '<p><img src="a.png" alt="x" width="30"></p>',
    "<p>a -- b &lt;script&gt; &amp;amp;</p>",
    "bare text <strong>x</strong><p>para</p>",
])
def test_html_survives_the_round_trip(html):
    assert normalize_html(md2htmlstr(html_to_md(html))) == normalize_html(html)
