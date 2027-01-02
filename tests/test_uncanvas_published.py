"""What doesn't say whether it is published is published with the module that shows it, as canvas does it when somebody publishes
a module. the web site is public, so nothing else is"""

import os

import pytest

from canvas_sak import host
from canvas_sak.commands.upload_canvas_course import upload_course_content
from canvas_sak.uncanvas.course import now
from canvas_sak.uncanvas.site import Site
from canvas_sak.uncanvas_sak import Uncanvas
from tests.fake_course import run, write_files
from tests.local_course import LocalCourse

MODULES = "# Week 1\n  * Guide; Page\n  * Lab; Assignment\n"


@pytest.fixture
def course(tmp_path):
    host.use_host(Uncanvas())
    yield LocalCourse(7, tmp_path / "course")
    host.use_host(None)


@pytest.fixture
def upload(course, tmp_path):
    """Returns a function that uploads files, and returns {title: published} of the pages and assignments"""
    def upload(files, *options):
        write_files(tmp_path / "content", files)
        result = run(upload_course_content, course, "--source", str(tmp_path / "content"), "--no-dryrun", *(options or ["--all"]))
        assert result.exit_code == 0, result.output
        upload.output = result.output
        return states(course)
    return upload


def states(course):
    """as another process sees it"""
    course = course.reopen()
    return {**{page.title: page.published for page in course.get_pages()}, **{a.name: a.published for a in course.get_assignments()}}


def content(guide="", lab="", modules=MODULES):
    return {"modules": modules, "pages/guide.md": f"title: Guide\n{guide}\nread this", "assignments/lab.md": f"title: Lab\n{lab}\ndo this"}


def test_with_a_module(course, upload):
    assert upload(content()) == {"Guide": True, "Lab": True}
    site = Site(course.reopen(), now())
    assert all(map(site.is_available, [*site.course.get_pages(), *site.course.get_assignments()]))


def test_one_after_the_other(upload):
    """the pages and the modules don't have to come from the same command"""
    assert upload(content(), "--pages", "--assignments", "true") == {"Guide": False, "Lab": False}
    assert upload(content(), "--modules") == {"Guide": True, "Lab": True}


def test_what_the_file_says(upload):
    assert upload(content("published: false\n", "published: false\n")) == {"Guide": False, "Lab": False}
    assert upload(content("published: true\n", "published: true\n"), "--all", "--force") == {"Guide": True, "Lab": True}


def test_later_date(course, upload):
    assert upload(content("publish_at: 2099-01-31-08:00\n")) == {"Guide": False, "Lab": True}
    page, = course.reopen().get_pages()
    assert page.publish_at and not Site(course.reopen(), now()).is_listed(page)
    with open(os.path.join(course.directory, page.path)) as fd:
        assert "published" not in fd.read()  # or it would stay hidden without the date
    page.edit(wiki_page={"publish_at": "2020-01-31T08:00:00Z"})
    page, = course.reopen().get_pages()
    assert page.published and Site(page.course, now()).is_listed(page)
    page.edit(wiki_page={"publish_at": None})
    assert states(course) == {"Guide": True, "Lab": True}


@pytest.mark.parametrize("modules", [
    "# Week 1;published=False\n  * Guide; Page\n  * Lab; Assignment\n",
    "# Week 1; published: false\n  * Guide; Page\n  * Lab; Assignment\n",  # as in the headers of a page
    "# Week 1\n  * Guide; Page;published=False\n  * Lab; Assignment;published=False\n",
    "# Week 1\n  * Something; SubHeader\n"])
def test_not_shown(upload, modules):
    """there is no module that shows it, so somebody has to say that it is public"""
    assert upload(content(modules=modules)) == {"Guide": False, "Lab": False}


def test_module_is_changed_later(course, upload):
    """no command does that, so it is done in the repo. the pages follow, as in canvas"""
    def change(old, new):
        path = os.path.join(course.directory, "modules.yml")
        with open(path) as fd:
            text = fd.read()
        assert old in text
        with open(path, "w") as fd:
            fd.write(text.replace(old, new, 1))
        return states(course)
    upload(content(modules=MODULES.replace("Week 1", "Week 1;published=False")))
    assert change("published: false", "published: true") == {"Guide": True, "Lab": True}
    assert change("published: true", "published: false") == {"Guide": False, "Lab": False}


def test_in_the_repo(course, upload):
    """the file only says what somebody said, or an upload without modules would decide it for later"""
    upload(content())
    for document in *course.get_pages(), *course.get_assignments():
        with open(os.path.join(course.directory, document.path)) as fd:
            assert "published" not in fd.read()


def test_without_a_text(upload):
    """an exam can have only points and a date"""
    assert upload({"modules": "# Week 1\n  * Exam; Assignment\n", "assignments/exam.md": "title: Exam\npoints: 50\n"}) == {"Exam": True}


def test_module_that_is_hidden_only_in_the_file(course, upload):
    """the module stays as it is, so what is new in it would be public"""
    upload({"modules": "# Week 1\n"})
    write = content(modules=MODULES.replace("Week 1", "Week 1;published=False"))
    assert upload(write) == {"Guide": False, "Lab": False}
    assert upload.output.count("but not published") == 2
    upload(write)
    assert "Week 1 module already present. it stays published" in upload.output and "but not published" not in upload.output
    assert [item.published for item in course.reopen().get_modules()[0].get_module_items()] == [False, False]


def test_front_page(upload):
    """canvas has no front page that is not published"""
    files = {"pages/home.md": "title: Home\nfront_page: true\n\nhello", "pages/draft.md": "title: Draft\n\nnot yet"}
    assert upload(files) == {"Home": True, "Draft": False}
    assert upload({"pages/home.md": "title: Home\nfront_page: true\npublished: false\n\nhello"}, "--pages", "--force")["Home"] is False


def test_what_is_not_there_yet(course, upload):
    """the modules make something empty for it, which students must not see. it is published when it is uploaded"""
    assert upload({"modules": MODULES}) == {"Guide": False, "Lab": False}
    course.get_assignments()[0].edit(assignment={"due_at": "2099-01-31T08:00:00Z", "rubric_id": 5})  # as other commands do
    assert states(course) == {"Guide": False, "Lab": False}
    assert upload(content(), "--all", "--force") == {"Guide": True, "Lab": True}


def test_by_hand(course, upload):
    """what somebody changed in the repo stays"""
    upload(content())
    path = os.path.join(course.directory, course.get_pages()[0].path)
    with open(path) as fd:
        text = fd.read()
    with open(path, "w") as fd:
        fd.write(text.replace("title: Guide\n", "title: Guide\npublished: false\n"))
    other = course.reopen()
    other.create_module({"name": "Week 2"}).create_module_item({"title": "Guide", "type": "Page", "page_url": "guide"})
    assert states(course)["Guide"] is False
