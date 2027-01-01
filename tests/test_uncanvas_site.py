"""Tests for the web site of a course. everything on it is public"""

import datetime
import os
import posixpath
import re
from urllib.parse import unquote, urljoin, urlparse

import pytest
from bs4 import BeautifulSoup

from canvas_sak.uncanvas.course import CourseError
from canvas_sak.uncanvas.site import MARKER, build_site
from tests.fake_course import write_files
from tests.local_course import LocalCourse

NOW = datetime.datetime(2026, 3, 1, 12, tzinfo=datetime.timezone.utc)
PAST, FUTURE = "2026-02-01T18:00:00Z", "2026-04-01T17:00:00Z"
ID = 7


@pytest.fixture
def course(tmp_path):
    return LocalCourse(ID, tmp_path / "course", sections=["Section A", "Section B"])


@pytest.fixture
def build(course, tmp_path):
    def build(now=NOW):
        """Return {path: text}, after checking that every link goes somewhere"""
        out = tmp_path / "site"
        build.messages = build_site(course.reopen(), str(out), now)
        site = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file() and p.name != MARKER}
        for path, content in site.items():
            if path.endswith(".html") and path != "404.html":
                soup = BeautifulSoup(content, "html.parser")
                for tag in soup.find_all(["a", "img", "link"]):
                    url = urlparse(urljoin(f"https://site.test/{path}", tag.get("href") or tag.get("src")))
                    if url.netloc == "site.test":
                        target = unquote(url.path)[1:]
                        assert target in site, f"{path} has a link to {target}"
                        if url.fragment:
                            assert f'id="{url.fragment}"' in site[target].decode()
        return {path: content.decode(errors="replace") for path, content in site.items()}
    return build


def add_file(course, tmp_path, name="a.pdf", content="pdf"):
    (tmp_path / "source").write_text(content)
    folder, _, base = name.rpartition("/")
    return course.upload(str(tmp_path / "source"), folder, base)[1]["id"]


def add_module(course, *targets, **settings):
    module = course.create_module({"name": f"Week {len(course.get_modules()) + 1}", **settings})
    for target in targets:
        kind = type(target).__name__
        item = {"title": f"item {target.id}", "type": kind, "indent": 0}
        module.create_module_item({**item, "page_url": target.url} if kind == "Page" else {**item, "content_id": target.id})
    return module


class TestWhatIsNotShown:
    """SECRET must not be anywhere, and a title that says SECRET neither"""

    def check(self, site):
        assert not [path for path, text in site.items() if "SECRET" in (path + text).upper()]

    @pytest.mark.parametrize("settings", [{"published": False}, {"published": True, "publish_at": FUTURE},
                                          {"published": False, "publish_at": FUTURE}])
    def test_pages(self, course, build, settings):
        secret = course.create_page({"title": "SECRET", "body": "SECRET", "front_page": True, **settings})
        course.create_page({"title": "a", "published": True, "body": f'<a href="{secret.url}">answers</a>'})
        site = build()
        page = site["pages/a.html"]
        assert "answers" in page and "not available" in page
        self.check(site)

    def test_scheduled_page_appears(self, course, build):
        course.create_page({"title": "a", "published": False, "publish_at": FUTURE, "body": "x"})
        assert "pages/a.html" not in build()
        assert "pages/a.html" in build(datetime.datetime(2026, 4, 1, 17, tzinfo=datetime.timezone.utc))

    def test_assignments(self, course, build):
        course.create_assignment({"name": "SECRET", "description": "SECRET"})
        # the students can see that there is one, and when
        course.create_assignment({"name": "Lab", "published": True, "unlock_at": FUTURE, "description": "SECRET"})
        site = build()
        self.check(site)
        lab, = (text for path, text in site.items() if path.startswith("assignments/"))
        assert "Lab" in lab and "Apr 1, 2026, 10:00 AM" in lab

    def test_assignment_that_a_section_can_see_already(self, course, build):
        lab = course.create_assignment({"name": "Lab", "published": True, "unlock_at": FUTURE, "description": "do it"})
        lab.create_override({"course_section_id": course.get_sections()[0].id, "unlock_at": PAST})
        assert any("do it" in text for text in build().values())

    @pytest.mark.parametrize("own, first, second, is_open", [
        # every section has its own date, so the one of the assignment is for nobody
        (None, {"unlock_at": FUTURE}, {"unlock_at": FUTURE}, False),
        (PAST, {"unlock_at": FUTURE}, {"unlock_at": FUTURE}, False),
        (FUTURE, {"unlock_at": FUTURE}, {"unlock_at": PAST}, True),
        # the second section has the one of the assignment
        (None, {"unlock_at": FUTURE}, None, True),
        (FUTURE, {"unlock_at": FUTURE}, None, False),
        (None, {"unlock_at": FUTURE}, {"due_at": FUTURE}, True),
        (FUTURE, {"due_at": FUTURE}, {"due_at": FUTURE}, False),
        # always available for that section
        (FUTURE, {"unlock_at": None}, None, True)])
    def test_dates_of_sections(self, course, build, own, first, second, is_open):
        course.settings["sections"] = [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]
        lab = course.create_assignment({"name": "Lab", "published": True, "unlock_at": own, "description": "SECRET"})
        for section, dates in (1, first), (2, second):
            if dates:
                lab.create_override({"course_section_id": section, **dates})
        site = build()
        assert any("SECRET" in text for text in site.values()) == is_open
        assert ("Apr 1, 2026, 10:00 AM" in site["assignments.html"]) == (not is_open)

    def test_announcements(self, course, build):
        course.create_discussion_topic(title="SECRET", message="SECRET", is_announcement=True, delayed_post_at=FUTURE)
        course.create_discussion_topic(title="hello", message="x", is_announcement=True, delayed_post_at=PAST)
        site = build()
        self.check(site)
        assert "hello" in site["announcements.html"]

    @pytest.mark.parametrize("settings", [{"unlock_at": FUTURE}, {"published": False}])
    def test_modules(self, course, build, settings):
        """canvas locks what is only in modules that are locked"""
        page = course.create_page({"title": "a", "published": True, "body": "SECRET"})
        lab = course.create_assignment({"name": "Lab", "published": True, "description": "SECRET"})
        both = course.create_page({"title": "both", "published": True, "body": "for everybody"})
        add_module(course, page, lab, both, published=True).edit(settings)
        add_module(course, both, published=True)
        site = build()
        self.check(site)
        assert "pages/a.html" not in site and "for everybody" in site["pages/both.html"]
        assert ("Week 1" in site["modules.html"]) == ("unlock_at" in settings)

    def test_files(self, course, build, tmp_path):
        """in canvas only the students of the course can look around in the files"""
        shown = add_file(course, tmp_path, "shown 1.pdf", "for students")
        hidden = add_file(course, tmp_path, "key.pdf", "SECRET")
        in_module = add_file(course, tmp_path, "in module.pdf", "module")
        add_file(course, tmp_path, "answers.pdf", "SECRET")
        course.create_page({"title": "a", "published": True, "body": f'<a href="/courses/{ID}/files/{shown}?wrap=1">x</a>'})
        course.create_page({"title": "b", "body": f'<a href="/courses/{ID}/files/{hidden}">x</a>'})
        add_module(course, course.get_file(in_module))
        locked = add_module(course, course.get_file(hidden))
        locked.edit({"unlock_at": FUTURE})
        site = build()
        self.check(site)
        assert site["files/shown 1.pdf"] == "for students" and site["files/in module.pdf"] == "module"
        assert "key.pdf" not in " ".join(site) and "answers.pdf" in " ".join(build.messages)

    @pytest.mark.parametrize("kind", ["Page", "File"])
    def test_unpublished_items_of_modules(self, course, build, tmp_path, kind):
        """they don't show it, and they don't open it either"""
        target = course.create_page({"title": "a", "published": True, "body": "SECRET"}) if kind == "Page" else \
            course.get_file(add_file(course, tmp_path, "key.pdf", "SECRET"))
        add_module(course, target).items[0].published = False
        course.save_modules()
        add_module(course, target, unlock_at=FUTURE)
        site = build()
        self.check(site)
        assert f"item {target.id}" in site["modules.html"] and "key.pdf" not in " ".join(site)

    @pytest.mark.parametrize("module", [{}, {"unlock_at": FUTURE}, {"published": False}])
    @pytest.mark.parametrize("kind", ["Page", "Assignment", "File"])
    def test_only_unpublished_items(self, course, build, tmp_path, module, kind):
        """it is still in a module, so it isn't open for everybody"""
        course.create_page({"title": "a", "published": True})
        if kind == "Page":
            target = course.create_page({"title": "b", "published": True, "body": "SECRET"})
        elif kind == "Assignment":
            target = course.create_assignment({"name": "b", "published": True, "description": "SECRET"})
        else:
            target = course.get_file(add_file(course, tmp_path, "key.pdf", "SECRET"))
            course.get_page("a").edit({"body": f'<a href="/courses/{ID}/files/{target.id}">x</a>'})
        add_module(course, target, **module).items[0].published = False
        course.save_modules()
        self.check(build())

    def test_links_to_modules_in_other_case(self, course, build):
        """canvas doesn't care about it either"""
        page = course.create_page({"title": "exam info", "published": True, "body": "SECRET"})
        add_module(course, page, unlock_at=FUTURE).items[0].page_url = "Exam-Info"
        course.save_modules()
        self.check(build())

    def test_graded_discussions(self, course, build):
        topic = course.create_discussion_topic(title="SECRET", message="SECRET", assignment={"points_possible": 5})
        assert course.get_assignment(topic.assignment_id).published
        add_module(course, course.get_assignment(topic.assignment_id))
        site = build()
        self.check(site)
        assert f"item {topic.assignment_id}" not in site["modules.html"]

    def test_other_things_with_the_same_id(self, course, build):
        """ids are only used once, but somebody can write them by hand"""
        locked = course.create_page({"title": "a", "published": True, "body": "SECRET"})
        add_module(course, locked, unlock_at=FUTURE)
        write_files(course.directory, {"assignments/x.html": f"---\nid: {locked.id}\nname: x\npublished: true\n---\n"})
        add_module(course.reopen(), next(a for a in course.reopen().get_assignments()))
        self.check(build())

    @pytest.mark.parametrize("path", ["files/handout.txt", "announcements/news.html", "pages/a.html"])
    def test_links_to_other_files(self, course, build, path):
        """they are followed when GitHub builds the site, so anything in the repo could be public"""
        write_files(course.directory, {"notes.txt": "SECRET", "files/x.txt": "x", "announcements/x.html": "", "pages/x.html": ""})
        os.symlink("../notes.txt", os.path.join(course.directory, path))
        with pytest.raises(CourseError, match=f"{path} is a link"):
            build()

    def test_a_link_to_a_directory(self, course, build, tmp_path):
        write_files(tmp_path / "outside", {"a.html": "---\npublished: true\n---\nSECRET"})
        os.symlink(tmp_path / "outside", os.path.join(course.directory, "pages"))
        with pytest.raises(CourseError, match="is a link"):
            build()

    def test_what_is_not_there_yet(self, course, build):
        """quizzes and discussions come later"""
        quiz = course.create_quiz({"title": "SECRET", "description": "SECRET", "published": True})
        topic = course.create_discussion_topic(title="SECRET", message="SECRET")
        add_module(course, quiz, topic)
        site = build()
        self.check(site)
        assert f"item {quiz.id}" not in site["modules.html"]

    def test_comments(self, course, build):
        """canvas removes them, so they can have something that is not for the students"""
        course.create_page({"title": "a", "published": True, "body": "<p>x<!-- SECRET --></p><!-- SECRET\n -->"})
        site = build()
        self.check(site)
        assert "<p>x</p>" in site["pages/a.html"]

    def test_prerequisites(self, course, build):
        """a web site doesn't know what a student has done, so the instructor has to know"""
        first = add_module(course)
        course.create_module({"name": "Second", "published": True, "prerequisite_module_ids": [first.id]})
        course.create_module({"name": "Third", "published": True, "require_sequential_progress": True})
        assert "Second" in build()["modules.html"]
        message, = (m for m in build.messages if "prerequisites" in m)
        assert message.endswith("Second, Third")

    def test_the_repo_is_not_in_the_site(self, course, build):
        write_files(course.directory, {"notes.txt": "SECRET", ".github/workflows/site.yml": "SECRET", "pages/x.txt": "SECRET"})
        self.check(build())


class TestAvailabilityDate:
    """the students can see that something is coming, and when"""
    SOON, LATER = "2026-03-10T17:00:00Z", "2026-04-01T17:00:00Z"
    SOON_TEXT, LATER_TEXT = "available Mar 10, 2026, 10:00 AM", "available Apr 1, 2026, 10:00 AM"

    @pytest.fixture
    def shown(self, course, build):
        def shown(assignment):
            """Return what is said about it in the list, in the modules, and on its page"""
            site = {path: BeautifulSoup(text, "html.parser") for path, text in build().items() if path.endswith(".html")}
            def text(tag):
                return " ".join(tag.get_text(" ").split())
            row, = (text(tr) for tr in site["assignments.html"].find_all("tr") if assignment.name in tr.get_text())
            items = [text(li) for li in site["modules.html"].main.find_all("li") if f"item {assignment.id}" in li.get_text()]
            return row, items, text(site[assignment.path].main)
        return shown

    @pytest.fixture
    def lab(self, course):
        return course.create_assignment({"name": "Lab", "published": True, "description": "do it"})

    def test_assignment(self, course, shown, lab):
        lab.edit({"unlock_at": self.LATER})
        add_module(course, lab)
        row, (item,), page = shown(lab)
        assert self.LATER_TEXT in row and self.LATER_TEXT in item and self.LATER_TEXT in page and "do it" not in page

    def test_not_when_it_is_there(self, course, shown, lab):
        lab.edit({"unlock_at": PAST})
        add_module(course, lab)
        row, (item,), page = shown(lab)
        assert "available" not in row and "available" not in item and "do it" in page

    def test_only_in_a_locked_module(self, course, shown, lab):
        add_module(course, lab, unlock_at=self.LATER)
        add_module(course, lab, unlock_at=self.SOON)
        row, items, page = shown(lab)
        assert self.SOON_TEXT in row and self.SOON_TEXT in page
        # the second module says it already
        assert self.SOON_TEXT in items[0] and "available" not in items[1]

    @pytest.mark.parametrize("module, own, text", [(SOON, LATER, LATER_TEXT), (LATER, SOON, LATER_TEXT)])
    def test_the_later_one(self, course, shown, lab, module, own, text):
        lab.edit({"unlock_at": own})
        add_module(course, lab, unlock_at=module)
        row, items, page = shown(lab)
        assert text in row and text in page

    def test_first_section(self, course, shown, lab):
        lab.edit({"unlock_at": self.LATER})
        lab.create_override({"course_section_id": course.get_sections()[0].id, "unlock_at": self.SOON})
        assert self.SOON_TEXT in shown(lab)[0]

    def test_no_date(self, course, shown, lab):
        """nobody knows when the module will be published"""
        add_module(course, lab, published=False)
        row, _, page = shown(lab)
        assert "not available yet" in row and "not available yet" in page


class TestLinks:
    @pytest.mark.parametrize("settings", [{}, {"unlock_at": FUTURE}])
    def test_module_item_with_an_address_on_the_web_site(self, course, build, tmp_path, settings):
        add_file(course, tmp_path, "a b.txt", "hello")
        course.create_page({"title": "hidden", "body": "x"})
        module = add_module(course, **settings)
        for url in f"{course.site}/files/a%20b.txt", f"{course.site}/pages/hidden.html", " https://x.test/?a=1&b=2":
            module.create_module_item({"title": url, "type": "ExternalUrl", "indent": 0, "external_url": url, "new_tab": True})
        site = build()
        links = [a["href"] for a in BeautifulSoup(site["modules.html"], "html.parser").find(id=f"module-{module.id}").find_all("a")]
        assert links == ([] if settings else ["files/a%20b.txt", "https://x.test/?a=1&b=2"])
        assert ("files/a b.txt" in site) == (not settings)

    def test_address_on_the_web_site(self, course, build, tmp_path):
        """somebody copies it from the browser. that can be the only link to a file"""
        add_file(course, tmp_path, "week 1/a.txt", "hello")
        locked = course.get_file(add_file(course, tmp_path, "key.txt", "SECRET"))
        add_module(course, locked, unlock_at=FUTURE)
        course.create_page({"title": "b", "published": True, "body": '<p id="part">x</p>'})
        course.create_page({"title": "hidden", "body": "SECRET"})
        links = ["files/week%201/a.txt", "files/key.txt", "pages/b.html#part", "pages/hidden.html", "modules.html", "files/gone.txt"]
        body = "".join(f'<a href="{course.site}/{link}">{link}</a>' for link in links) + f'<a href="{course.site}2/files/key.txt">other</a>'
        course.create_page({"title": "a", "published": True, "body": body})
        site = build()
        soup = BeautifulSoup(site["pages/a.html"], "html.parser").main
        assert {a.get_text(): a["href"] for a in soup.find_all("a")} == {
            "files/week%201/a.txt": "../files/week%201/a.txt", "pages/b.html#part": "b.html#part",
            # it can't be said what these are
            "modules.html": f"{course.site}/modules.html", "files/gone.txt": f"{course.site}/files/gone.txt",
            "other": f"{course.site}2/files/key.txt"}
        assert site["files/week 1/a.txt"] == "hello" and not any("SECRET" in text for text in site.values())

    @pytest.mark.parametrize("url", ["https://example.com]", "http://[your-ip:8080/x"])
    def test_what_is_not_a_url(self, course, tmp_path, url):
        """announcement post makes the first one from a text in brackets"""
        course.create_page({"title": "a", "published": True, "body": f'<a href="{url}">hello</a>'})
        course.create_module({"name": "M"}).create_module_item({"title": "there", "type": "ExternalUrl", "external_url": url})
        build_site(course, str(tmp_path / "site"), NOW)
        assert "hello" in (tmp_path / "site/pages/a.html").read_text()
        modules = (tmp_path / "site/modules.html").read_text()
        assert "there" in modules and url not in modules

    @pytest.fixture
    def link(self, course, build):
        def link(url, kind="page"):
            """Return where a link on a page or assignment goes, relative to the site. None if it isn't a link"""
            body = f'<p><a href="{url}">text</a></p>'
            if kind == "page":
                path = course.create_page({"title": "from", "published": True, "body": body}).path
            else:
                path = course.create_assignment({"name": "from", "published": True, "description": body}).path
            a = BeautifulSoup(build()[path], "html.parser").main.find("a", string="text")
            if not a:
                return None
            return a["href"] if "://" in a["href"] else posixpath.normpath(
                posixpath.join(posixpath.dirname(path), a["href"]))
        return link

    @pytest.fixture(autouse=True)
    def content(self, course):
        course.create_page({"title": "Study Guide", "published": True, "body": '<h2 id="part-2">Part 2</h2>'})
        self.lab = course.create_assignment({"name": "Lab 1", "published": True})
        self.module = add_module(course)

    @pytest.mark.parametrize("url, kind", [("study-guide", "page"), ("Study-Guide", "page"), ("../pages/study-guide", "assignment"),
                                           (f"/courses/{ID}/pages/study-guide", "page")])
    def test_page(self, link, url, kind):
        assert link(url, kind) == "pages/study-guide.html"

    def test_others(self, link):
        assert link(f"/courses/{ID}/assignments/{self.lab.id}") == self.lab.path
        assert link(f"/courses/{ID}/pages/study-guide#part-2") == "pages/study-guide.html#part-2"
        assert link(f"/courses/{ID}/modules/{self.module.id}") == f"modules.html#module-{self.module.id}"
        assert link(f"/courses/{ID}/modules") == "modules.html" and link(f"/courses/{ID}") == "index.html"

    @pytest.mark.parametrize("url", ["https://x.test/courses/7/pages/a?b=1&amp;c=2#d", "mailto:a@b.test", "#there"])
    def test_what_stays(self, course, build, url):
        body = f'<p id="there">1 &lt; 2 <a href="{url}">text</a><br>é</p>'
        course.create_page({"title": "from", "published": True, "body": body})
        assert body in build()["pages/from.html"]

    @pytest.mark.parametrize("url", ["nope", "/courses/8/pages/study-guide", "/courses/7/files/99", "/login", "javascript:x()"])
    def test_what_goes_nowhere(self, link, build, url):
        assert link(url) is None
        assert any("from" in message and url in message for message in build.messages)

    def test_images(self, course, build, tmp_path):
        id = add_file(course, tmp_path, "a b/ü#.png")
        course.create_page({"title": "a", "published": True, "body": (
            f'<img src="/courses/{ID}/files/{id}/preview" alt="shot"><img src="/courses/{ID}/files/99/preview" alt="gone">')})
        site = build()
        assert site["files/a b/ü#.png"] == "pdf"
        assert re.findall('<img[^>]*>', site["pages/a.html"]) == ['<img alt="shot" src="../files/a%20b/%C3%BC%23.png"/>'] \
            and "gone" in site["pages/a.html"]


class TestContent:
    def test_empty_course(self, build):
        site = build()
        assert set(site) == {"index.html", "modules.html", "assignments.html", "pages.html", "announcements.html",
                             "404.html", "style.css"}
        assert "Course 7" in site["index.html"]

    def test_link_to_a_part_of_the_front_page(self, course, build):
        body = '<h2 id="when">When</h2><a href="#when">a</a><a href=" #when ">b</a>'
        course.create_page({"title": "Welcome", "published": True, "front_page": True, "body": body})
        soup = BeautifulSoup(build()["index.html"], "html.parser")
        assert [a["href"].strip() for a in soup.main.find_all("a") if a.get_text() in "ab"] == ["#when"] * 2

    def test_front_page(self, course, build):
        course.create_page({"title": "Welcome", "published": True, "front_page": True, "body": "<p>hi there</p>"})
        assert "hi there" in build()["index.html"]

    def test_text_is_escaped(self, course, build):
        name = '<script>"x"</script> & co'
        course.create_page({"title": name, "published": True})
        lab = course.create_assignment({"name": name, "published": True})
        course.create_discussion_topic(title=name, message="x", is_announcement=True, delayed_post_at=PAST)
        module = add_module(course, lab)
        module.edit({"name": name})
        module.create_module_item({"title": name, "type": "SubHeader", "indent": 0})
        module.create_module_item({"title": name, "type": "ExternalUrl", "indent": 0, "external_url": 'https://x.test/"><script>'})
        site = build()
        assert not [path for path, text in site.items() if "<script" in text]
        assert "&lt;script&gt;" in site["modules.html"]

    def test_assignment(self, course, build):
        course.create_assignment_group(name="Projects", group_weight=40)
        lab = course.create_assignment({
            "name": "Lab", "published": True, "points_possible": 12.5, "due_at": "2026-03-09T06:59:00Z",
            "lock_at": "2026-03-11T06:59:00Z", "assignment_group_id": course.get_assignment_groups()[1].id})
        lab.create_override({"course_section_id": course.get_sections()[1].id, "due_at": "2026-03-10T06:59:00Z"})
        rubric = course.create_rubric({"title": "R", "criteria": {"0": {
            "description": "Works", "points": 5.0, "long_description": "vector<T> & more\nof it", "ratings": {
            "0": {"description": "Full", "points": 5.0, "long_description": "all <of> it"}}}}})["rubric"]
        course.create_rubric_association({"rubric_id": rubric.id, "association_id": lab.id})
        site = build()
        for text in site[lab.path], site["assignments.html"]:
            assert "Mar 8, 2026, 11:59 PM" in text and "12.5 points" in text
        assert "Section B" in site[lab.path] and "Mar 9, 2026, 11:59 PM" in site[lab.path]
        assert "all &lt;of&gt; it" in site[lab.path] and "vector&lt;T&gt; &amp; more<br>of it" in site[lab.path]
        assert "Projects" in site["assignments.html"] and "40%" in site["assignments.html"]

    @pytest.mark.parametrize("groups", [True, False])
    def test_assignment_without_a_group(self, course, build, groups):
        """somebody made it by hand"""
        write_files(course.directory, {"assignments/a.html": "---\nname: Homework\npublished: true\n---\n"})
        if not groups:
            course.settings["assignment_groups"] = []
            course.get_assignment_groups().clear()
            course.save_settings()
        assert "Homework" in build()["assignments.html"]

    def test_small_files(self, course, build, tmp_path):
        """only a file that upload-course-content made in place of a missing one is not shown"""
        real, stub = (add_file(course, tmp_path, name, content) for name, content in (("real", "0"), ("stub", " ")))
        add_module(course, course.get_file(real), course.get_file(stub))
        site = build()
        assert site["files/real"] == "0" and "files/stub" not in site

    def test_hidden_navigation(self, course, build):
        """what is linked is still there"""
        page = course.create_page({"title": "a", "published": True})
        add_module(course, page)
        next(tab for tab in course.get_tabs() if tab.id == "pages").update(hidden=True)
        site = build()
        assert "pages.html" not in site and "pages/a.html" in site and ">Pages<" not in site["index.html"]

    @pytest.mark.parametrize("front_page", [True, False])
    def test_files_of_a_hidden_list_of_modules(self, course, build, tmp_path, front_page):
        """nobody can see that they are there, unless the modules are on the front page"""
        add_module(course, course.get_file(add_file(course, tmp_path, "notes.txt", "SECRET")))
        topic = course.create_discussion_topic(title="News", message="x", is_announcement=True)
        if front_page:
            course.create_page({"title": "Welcome", "published": True, "front_page": True, "body": "hi"})
        for tab in course.get_tabs():
            if tab.id != "home":
                tab.update(hidden=True)
        site = build()
        assert ("files/notes.txt" in site) == (not front_page)
        assert topic.path in site and "modules.html" not in site

    @pytest.mark.parametrize("image", ["", "{site}/files/my%20%23banner.png", "files/my #banner.png", "/files/my #banner.png",
                                       "/courses/{course}/files/{id}"])
    def test_image(self, course, build, tmp_path, image):
        """somebody can write the path of the file in course.yml"""
        id = add_file(course, tmp_path, "my #banner.png")
        image = image.format(site=course.site, course=course.id, id=id)
        course.update({"image_url": image} if image else {"image_id": id})
        site = build()
        assert "files/my #banner.png" in site and 'src="files/my%20%23banner.png"' in site["index.html"]

    def test_image_that_is_somewhere_else(self, course, build):
        course.update({"image_url": "https://x.test/a?b=1&c=2"})
        assert 'src="https://x.test/a?b=1&amp;c=2"' in build()["index.html"]

    @pytest.mark.parametrize("image", [12345, "files/typo.png", "/files/typo.png", "typo.png"])
    def test_image_that_is_not_there(self, course, build, image):
        course.update({"image_id": image})
        assert "banner" not in BeautifulSoup(build()["index.html"], "html.parser").main.decode()
        assert any("the image of the course" in message and "not in the course" in message for message in build.messages)


class TestOutput:
    def test_what_is_gone_is_removed(self, course, build):
        page = course.create_page({"title": "a", "published": True})
        assert "pages/a.html" in build()
        page.edit({"published": False})
        assert "pages/a.html" not in build()

    def test_other_directories_are_not_touched(self, course, tmp_path):
        write_files(tmp_path / "site", {"thesis.txt": "mine"})
        with pytest.raises(Exception, match="not a site"):
            build_site(course, str(tmp_path / "site"), NOW)
        assert (tmp_path / "site" / "thesis.txt").read_text() == "mine"

    def test_current_directory(self, course, tmp_path, monkeypatch):
        """it is still the current directory of the shell after that"""
        (tmp_path / "here").mkdir()
        monkeypatch.chdir(tmp_path / "here")
        for _ in range(2):
            build_site(course, ".", NOW)
            assert os.path.exists("index.html") and os.path.samefile(".", tmp_path / "here")

    def test_a_link_as_the_directory(self, course, tmp_path):
        (tmp_path / "real").mkdir()
        (tmp_path / "link").symlink_to(tmp_path / "real")
        for _ in range(2):
            build_site(course, str(tmp_path / "link"), NOW)
            assert (tmp_path / "link").is_symlink() and (tmp_path / "real" / "index.html").exists()

    def test_same_input_same_output(self, build):
        assert build() == build()
