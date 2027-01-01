"""The web site of a course.

build_site() only reads the files of the course, and the time. It runs in a workflow of the repo of the course.
Everything that it writes is public, so whatever the students can't see yet is left out."""

import os
import posixpath
import shutil
import tempfile
from html import escape
from urllib.parse import quote, unquote, urljoin, urlparse

from bs4 import BeautifulSoup, Comment

from canvas_sak.commands.rubrics import html_to_text
from canvas_sak.commands.upload_canvas_course import is_plain_assignment
from canvas_sak.uncanvas.course import TABS, AssignmentGroup, CourseError, latest, online_types, parse_utc, show_date, until
from canvas_sak.xml_util import format_points

STYLE = os.path.join(os.path.dirname(__file__), "site.css")
# a directory that has this is a site, and can be replaced
MARKER = ".uncanvas-site"

# the links in the content are the ones of canvas. this is only used to resolve the relative ones
BASE = "https://course.invalid"


def all_topics(course):
    return course.get_discussion_topics(only_announcements=True) + course.get_discussion_topics()


def dates_that_show_something(course):
    """Yield the dates when something appears on the site, in UTC"""
    for page in course.get_pages():
        yield page.publish_at
    for topic in all_topics(course):
        yield topic.delayed_post_at
    for module in course.get_modules():
        yield module.unlock_at
    for assignment in course.get_assignments():
        yield assignment.unlock_at
        for override in assignment.overrides:
            yield override.get("unlock_at")


def has_page(assignment):
    """Whether it is on the site. quizzes without a form are not there yet"""
    return is_plain_assignment(assignment) or bool(assignment.quiz_id and assignment.form or assignment.discussion)


def page_owner(thing):
    """Return what has the page for something: a quiz, and a graded discussion, have the one of their assignment"""
    return type(thing).__name__ in ("Quiz", "Discussion") and thing.assignment or thing


def parse_url(url, base=""):
    """Return the parts of a url, or None if it isn't one"""
    try:
        return urlparse(urljoin(base, url))
    except ValueError:
        return None


class Site:
    def __init__(self, course, now):
        self.course = course
        self.now = now
        self.pages = {}  # path: html
        self.files = {}  # path: File. only what something on the site refers to
        self.messages = []
        self.tabs = {tab.id: tab.label for tab in course.get_tabs() if not tab.hidden or tab.id == "home"}
        # what is in a module is only available when one of its modules is. an item that is not published doesn't open
        # it, but it is not for everybody because of that: then the list is empty
        self.in_modules = {}
        for module in course.get_modules():
            for item in module.items:
                target = page_owner(item.target())
                if target:
                    self.in_modules.setdefault((type(target), target.id), []).extend([module] if item.published else [])
        self.discussions = [topic for topic in course.get_discussion_topics() if self.is_listed(page_owner(topic))]
        if not self.discussions:
            self.tabs.pop("discussions", None)

    # what the students can see

    def is_past(self, date):
        return not date or parse_utc(date) <= self.now

    def is_open(self, module):
        return module.published and self.is_past(module.unlock_at)

    def is_listed(self, thing):
        """Whether the students can see that it is there"""
        kind = type(thing).__name__
        if kind == "File":
            return not thing.is_stub()
        if kind == "Page":
            return self.is_past(thing.publish_at) if thing.publish_at else thing.published
        if kind == "Announcement":
            return thing.published and self.is_past(thing.delayed_post_at)
        if kind == "Discussion":
            return thing.published and self.is_past(self.posts(thing))
        return kind == "Assignment" and thing.published and has_page(thing)

    def dates(self, assignment):
        """Return the own dates of each section, which are empty for those that have the ones of the assignment"""
        sections = {section.id for section in self.course.get_sections()}
        is_for_others = not sections or sections.difference(override.get("course_section_id") for override in assignment.overrides)
        return [*assignment.overrides, *([{}] if is_for_others else [])]

    def opens(self, assignment):
        """Return the date when the first section can see it, or None. everybody can see what is on the site"""
        dates = [dates.get("unlock_at", assignment.unlock_at) for dates in self.dates(assignment)]
        return min(dates) if all(dates) else None

    def posts(self, topic):
        """Return the own date of a discussion, or None. the one of its assignment is the one that set-due-dates changes, so it counts"""
        has_dates = topic.assignment and (topic.assignment.unlock_at or self.opens(topic.assignment))
        return None if has_dates else topic.delayed_post_at

    def closes(self, assignment):
        """Return the date when the last section can't hand it in any more, or None"""
        return latest([until(assignment, dates) for dates in self.dates(assignment)])

    def is_available(self, thing):
        """Whether the students can see what is in it"""
        thing = page_owner(thing)
        modules = self.in_modules.get((type(thing), thing.id))
        if not self.is_listed(thing) or modules is not None and not any(self.is_open(module) for module in modules):
            return False
        if type(thing).__name__ != "Assignment":
            return True
        return self.is_past(self.opens(thing)) and not (thing.discussion and not self.is_listed(thing.discussion))

    def availability(self, thing, module=None):
        """Return what the students are told if they can't see what is in it yet. a module that it is in has its
        own date, which isn't repeated"""
        if self.is_available(thing):
            return ""
        dates = []
        if type(thing).__name__ == "Assignment" and self.opens(thing):
            dates.append(self.opens(thing))
        if type(thing).__name__ == "Assignment" and thing.discussion and self.posts(thing.discussion):
            dates.append(self.posts(thing.discussion))
        modules = self.in_modules.get((type(thing), thing.id))
        if modules is not None:
            opening = [m.unlock_at for m in modules if m.published]
            if not opening:
                return self.note("not available yet")  # nobody knows when the module will be published
            if all(opening):
                dates.append(min(opening))
        date = max(dates, default=None)
        if module and date == module.unlock_at:
            return ""
        return self.note(f"available {self.date(date)}" if date else "not available yet")

    @staticmethod
    def note(html):
        return f'<small class="locked">{html}</small>'

    # links

    def path(self, thing):
        """Return where something is on the site, or None if it isn't"""
        thing = page_owner(thing)
        if type(thing).__name__ == "File":
            if not self.is_available(thing):
                return None
            path = f"files/{thing.path}"
            self.files[path] = thing
            return path
        # an assignment has a page with its dates before it is available, and a discussion can be in a module that isn't open
        shown = self.is_listed(thing) if type(thing).__name__ in ("Assignment", "Discussion") else self.is_available(thing)
        return thing.path if shown else None

    def find(self, path):
        """Return what a path of canvas in this course is: (whether it exists, where it is on the site, the
        part of that page)"""
        kind, _, rest = path.strip("/").partition("/")
        name = unquote(rest.split("/")[0])
        if not rest or kind == "modules":
            if kind == "modules" and rest:
                module = next((m for m in self.course.get_modules() if str(m.id) == name), None)
                shown = module and module.published and "modules" in self.tabs
                return bool(module), "modules.html" if shown else None, f"module-{name}"
            tab = "discussions" if kind == "discussion_topics" else kind or "home"
            return tab in TABS, ("index.html" if tab == "home" else f"{tab}.html") if tab in self.tabs else None, ""
        things = {"pages": lambda: [p for p in self.course.get_pages() if p.url.lower() == name.lower()],
                  "assignments": lambda: [a for a in self.course.get_assignments() if str(a.id) == name],
                  "files": lambda: [f for f in self.course.get_files() if str(f.id) == name],
                  "quizzes": lambda: [q for q in self.course.get_quizzes() if str(q.id) == name],
                  "discussion_topics": lambda: [t for t in all_topics(self.course) if str(t.id) == name]}.get(kind, list)()
        return bool(things), self.path(page_owner(things[0])) if things else None, ""

    def find_address(self, full):
        """Return what has this address on the web site, or None. somebody can copy it from the browser"""
        site = urlparse(self.course.site + "/")
        if full.netloc.lower() != site.netloc.lower() or not full.path.startswith(site.path):
            return None
        path = unquote(full.path[len(site.path):])
        if path.startswith("files/"):
            return next((file for file in self.course.get_files() if f"files/{file.path}" == path), None)
        course = self.course
        return next((thing for things in (course.get_pages(), course.get_assignments(), all_topics(course))
                     for thing in things if thing.path == path), None)

    def resolve(self, url, source, base):
        """Return the url for the site, or None if there is nothing. base is where canvas has the source"""
        url = url.strip()
        full = parse_url(url, BASE + base)
        if not full:
            self.messages.append(f"{source.title}: {url} is not a link that works")
            return None
        if full.scheme in ("http", "https", "mailto", "tel", "data") and full.netloc != urlparse(BASE).netloc:
            thing = self.find_address(full)
            if not thing:
                return url
            path = self.path(thing)
            return path and self.relative(path, source.path) + (f"#{full.fragment}" if full.fragment else "")
        if url.startswith("#"):
            return url
        root = f"/courses/{self.course.id}"
        exists, path, part = False, None, ""
        if full.netloc and (full.path == root or full.path.startswith(root + "/")):
            exists, path, part = self.find(full.path[len(root):])
        if path is None:
            if not exists:
                self.messages.append(f"{source.title}: {url} is not in the course")
            return None
        part = full.fragment or part
        return self.relative(path, source.path) + (f"#{part}" if part else "")

    @staticmethod
    def relative(path, source):
        return quote(posixpath.relpath(path, posixpath.dirname(source) or "."))

    def body(self, html, source, base):
        """Return the html of the content of the source with the links of the site"""
        soup = BeautifulSoup(html or "", "html.parser")
        # canvas removes them too, so there can be something in them that is not for the students
        comments = soup.find_all(string=lambda text: isinstance(text, Comment))
        for comment in comments:
            comment.extract()
        changed = bool(comments)
        for tag, name in [(tag, name) for tag in soup.find_all(True) for name in ("href", "src") if tag.get(name)]:
            url = self.resolve(tag[name], source, base)
            if url == tag[name]:
                continue
            changed = True
            if url:
                tag[name] = url
                continue
            if tag.name == "a":
                tag.name = "span"
                tag.attrs = {}
            else:
                tag.replace_with(tag := soup.new_tag("span", string=tag.get("alt") or tag.get("title") or "file"))
            tag["class"] = "unavailable"
            tag["title"] = "not available"
        return str(soup) if changed else html or ""

    # html

    def date(self, date):
        return f'<time datetime="{date}">{show_date(date, self.course.zone)}</time>'

    def link(self, path, text, source):
        return f'<a href="{escape(self.relative(path, source))}">{escape(text)}</a>'

    def add(self, path, title, content, tab=None, heading=True):
        """Add a page to the site"""
        navigation = "".join(
            f'<li{" class=current" if id == tab else ""}>'
            f'{self.link("index.html" if id == "home" else f"{id}.html", label, path)}</li>'
            for id, label in self.tabs.items())
        if self.course.settings.get("calendar"):
            address = (f"https://calendar.google.com/calendar/embed?src={quote(self.course.settings['calendar'], safe='')}"
                       f"&ctz={quote(self.course.time_zone, safe='')}")
            navigation += f'<li><a href="{escape(address)}">Calendar</a></li>'
        name = escape(self.course.name)
        full_title = name if title == self.course.name else f"{escape(title)} · {name}"
        self.pages[path] = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{full_title}</title>
<link rel="stylesheet" href="{self.relative("style.css", path)}">
</head>
<body>
<a class="skip" href="#content">skip to the content</a>
<header><p class="course">{name}</p><nav aria-label="course"><ul>{navigation}</ul></nav></header>
<main id="content">
{f"<h1>{escape(title)}</h1>" if heading else ""}
{content}
</main>
<footer>times are {escape(self.course.time_zone.replace("_", " "))} time · updated {self.date(self.now.strftime("%Y-%m-%dT%H:%M:%SZ"))}</footer>
</body>
</html>
"""

    def facts(self, assignment):
        """Return the [(name, html)] of an assignment"""
        facts = []
        if assignment.points_possible is not None:
            points = format_points(assignment.points_possible)
            facts.append(("Points", f"{points} point{'' if points == '1' else 's'}"))
        for name, date in ("Available", assignment.unlock_at), ("Due", assignment.due_at), ("Until", assignment.lock_at):
            if date:
                facts.append((name, self.date(date)))
        return facts

    def add_assignment(self, assignment):
        course = self.course
        content = "<dl class=facts>" + "".join(
            f"<div><dt>{name}</dt><dd>{html}</dd></div>" for name, html in self.facts(assignment)) + "</dl>"
        if assignment.overrides:
            content += "<table><tr><th>Section</th><th>Available</th><th>Due</th><th>Until</th></tr>" + "".join(
                f"<tr><td>{escape(override['title'])}</td>" + "".join(
                    f"<td>{self.date(override[name]) if override.get(name) else ''}</td>"
                    for name in ("unlock_at", "due_at", "lock_at")) + "</tr>"
                for override in assignment.overrides) + "</table>"
        if self.is_available(assignment):
            if assignment.discussion:
                content += self.topic_body(assignment.discussion, assignment.path) + self.thread_link(assignment.discussion)
            else:
                source = _Source(assignment.name, assignment.path)
                content += self.body(assignment.description, source, f"/courses/{course.id}/assignments/{assignment.id}")
            rubric = assignment.find_rubric()
            content += self.rubric(rubric) if rubric else ""
            action = "take the quiz" if assignment.quiz_id else "hand in" if online_types(assignment) else ""
            if assignment.form and action:
                content += f'<p><a href="{escape(assignment.form["url"])}">{action} {escape(assignment.name)}</a></p>'
        else:
            content += f"<p>the description is {self.availability(assignment)}</p>"
        self.add(assignment.path, assignment.name, content, "assignments")

    def rubric(self, rubric):
        def text(entry, more):
            more = escape(more or "").replace("\n", "<br>")
            return escape(entry.get("description") or "") + (f"<br><small>{more}</small>" if more else "")

        rows = "".join(
            f"<tr><th scope=row>{text(criterion, html_to_text(criterion.get('long_description')))}</th><td><ul>" + "".join(
                f"<li><b>{format_points(rating.get('points') or 0)}</b> {text(rating, rating.get('long_description'))}</li>" for rating in criterion.get("ratings") or [])
            + f"</ul></td><td>{format_points(criterion.get('points') or 0)}</td></tr>" for criterion in rubric.data)
        return (f"<h2>{escape(rubric.title)}</h2><table class=rubric><tr><th>Criterion</th><th>Ratings</th><th>Points</th></tr>"
                f"{rows}</table>")

    def modules(self, source):
        """Return the html of the list of modules"""
        html = ""
        for module in self.course.get_modules():
            if not module.published:
                continue
            closed = "" if self.is_open(module) else f'<p>{self.note(f"available {self.date(module.unlock_at)}")}</p>'
            items = "".join(self.module_item(item, source, module, bool(closed)) for item in module.items)
            html += (f'<section class="module" id="module-{module.id}"><h2>{escape(module.name)}</h2>{closed}'
                     f'{f"<ul>{items}</ul>" if items else ""}</section>\n')
        return html or "<p>there are no modules yet</p>"

    def module_item(self, item, source, module, closed):
        if not item.published:
            return ""
        target = page_owner(item.target())
        note, available, link = "", "", None
        if item.type == "SubHeader":
            text = f"<h3>{escape(item.title)}</h3>"
        else:
            if item.type.startswith("External"):
                url = (getattr(item, "external_url", None) or "").strip()
                if not closed and parse_url(url) and parse_url(url).scheme in ("http", "https"):
                    url = self.resolve(url, _Source(item.title, source), f"/courses/{self.course.id}/modules")
                    new_tab = ' target="_blank" rel="noopener"' if item.new_tab else ""
                    link = url and f'<a href="{escape(url)}"{new_tab}>{escape(item.title)}</a>'
            elif not target or not self.is_listed(target):
                return ""  # as in canvas
            else:
                path = self.path(target)
                link = path and self.link(path, item.title, source)
                if type(target).__name__ == "Assignment":
                    note = " · ".join(html if name == "Points" else f"{name.lower()} {html}" for name, html in
                                      self.facts(target) if name in ("Points", "Due"))
                available = self.availability(target, module)
            text = link or f'<span class="unavailable" title="not available yet">{escape(item.title)}</span>'
        kind = {"SubHeader": "", "ExternalUrl": "link", "ExternalTool": "link"}.get(item.type, item.type.lower())
        return (f'<li class="indent-{min(item.indent, 5)}">{f"<small class=kind>{kind}</small>" if kind else ""}{text}'
                f'{f"<small>{note}</small>" if note else ""}{available}</li>')

    def assignments(self):
        html = ""
        listed = [a for a in self.course.get_assignments() if self.is_listed(a)]
        groups = list(self.course.get_assignment_groups())
        ids = {group.id for group in groups}
        # somebody who makes an assignment by hand can forget the group
        groups.append(AssignmentGroup(self.course, None, name="Other assignments" if groups else "Assignments"))
        for group in groups:
            rows = "".join(
                f"<tr><td>{self.link(a.path, a.name, 'assignments.html')}{self.availability(a)}</td><td>{dict(self.facts(a)).get('Due', '')}</td>"
                f"<td>{dict(self.facts(a)).get('Points', '')}</td></tr>"
                for a in sorted(listed, key=lambda a: (a.due_at or "9", a.id))
                if (a.assignment_group_id if a.assignment_group_id in ids else None) == group.id)
            weight = f" <small>{format_points(group.group_weight)}% of the grade</small>" if group.group_weight else ""
            if rows:
                html += (f"<h2>{escape(group.name)}{weight}</h2>"
                         f"<table><tr><th>Assignment</th><th>Due</th><th>Points</th></tr>{rows}</table>")
        return html or "<p>there are no assignments yet</p>"

    def topic_body(self, topic, path):
        """path is the one of the page that it is on"""
        return self.body(topic.message, _Source(topic.title, path), f"/courses/{self.course.id}/discussion_topics/{topic.id}")

    @staticmethod
    def thread_link(topic):
        if not topic.thread_url:
            return ""
        link = f'<a href="{escape(topic.thread_url)}">join it in Google Groups</a>'
        return f"<p>to post something, answer the mail that you got for this discussion. you can also {link}</p>"

    def discussion_list(self):
        rows = ""
        for topic in self.discussions:
            page = page_owner(topic)
            due = page.due_at if topic.assignment else None
            rows += (f"<li>{self.link(page.path, topic.title, 'discussions.html')}{self.availability(page)}"
                     f"{f' <small>due {self.date(due)}</small>' if due else ''}</li>")
        return f"<ul>{rows}</ul>"

    def announcements(self):
        """Add a page for each announcement, and return the list"""
        html = ""
        for topic in sorted(self.course.get_discussion_topics(only_announcements=True), reverse=True,
                            key=lambda topic: (topic.delayed_post_at or topic.posted_at or "", topic.id)):
            path = self.path(topic)
            if path:
                posted = topic.delayed_post_at or topic.posted_at
                date = f'<p class="posted">{self.date(posted)}</p>' if posted else ""
                self.add(path, topic.title, date + self.topic_body(topic, path), "announcements")
                html += f"<li>{self.link(path, topic.title, 'announcements.html')} {date}</li>"
        return f'<ul class="announcements">{html}</ul>' if html else "<p>there are no announcements yet</p>"

    def build(self):
        course = self.course
        for assignment in course.get_assignments():
            if self.is_listed(assignment):
                self.add_assignment(assignment)
        for topic in self.discussions:
            if not topic.assignment:
                self.add(topic.path, topic.title, self.topic_body(topic, topic.path) + self.thread_link(topic) if self.is_available(topic)
                         else f"<p>the discussion is {self.availability(topic)}</p>", "discussions")
        available = [page for page in course.get_pages() if self.is_available(page)]
        for page in available:
            self.add(page.path, page.title, self.page_body(page, page.path), "pages")
        lists = {
            "modules": lambda: self.modules("modules.html"), "assignments": self.assignments,
            "announcements": self.announcements, "discussions": self.discussion_list, "pages": lambda: "<ul>" + "".join(
                f"<li>{self.link(page.path, page.title, 'pages.html')}</li>" for page in
                sorted(available, key=lambda page: page.title.lower())) + "</ul>"}
        for tab, content in lists.items():
            if tab in self.tabs:
                self.add(f"{tab}.html", TABS[tab], content(), tab)
            elif tab == "announcements":
                content()  # it adds the pages. the files of modules that nobody sees must not be public

        front = next((page for page in available if page.front_page), None)
        self.add("index.html", front.title if front else course.name, self.banner() + (
            self.page_body(front, "index.html") if front else self.modules("index.html")), "home")
        # it is shown for any path, so its links have to be absolute
        self.pages["404.html"] = (f'<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>not found</title>'
                                  f'<p>this page is not there, or not yet. <a href="{escape(course.site)}/">{escape(course.name)}</a>')
        self.say_what_is_missing()

    def page_body(self, page, path):
        return self.body(page.body, _Source(page.title, path), f"/courses/{self.course.id}/pages/{page.url}")

    def banner(self):
        image = self.course.image
        if not image:
            return ""
        if isinstance(image, str):  # an address, or somebody wrote the path of a file in course.yml
            image = next((file.id for file in self.course.get_files() if f"files/{file.path}" == image.strip("/")), image)
        url = self.resolve(image if isinstance(image, str) else f"files/{image}", _Source("the image of the course", "index.html"), f"/courses/{self.course.id}/")
        return f'<img class="banner" src="{escape(url)}" alt="">' if url else ""

    def say_what_is_missing(self):
        course = self.course
        missing = {
            "not shown yet, or not published": [
                thing.title if hasattr(thing, "title") else thing.name for things in (
                    course.get_pages(), course.get_assignments(), [topic for topic in all_topics(course) if page_owner(topic) is topic])
                for thing in things if not self.is_available(thing)],
            "not shown, because quizzes without questions are not on the site yet": [
                quiz.title for quiz in course.get_quizzes() if not quiz.assignment],
            "open for everybody, because the site can't check prerequisites": [
                module.name for module in course.get_modules()
                if self.is_open(module) and (module.prerequisite_module_ids or module.require_sequential_progress)],
            "files that nothing on the site refers to, so they are not public": [
                file.path for file in course.get_files() if f"files/{file.path}" not in self.files]}
        self.messages += [f"{reason}: {', '.join(names)}" for reason, names in missing.items() if names]


class _Source:
    """A page that has links"""

    def __init__(self, title, path):
        self.title, self.path = title, path


def build_site(course, out, now):
    """Write the site of a course to the directory out, which can only exist if it is a site already.

    Returns what the instructor should know"""
    if os.path.lexists(out) and not os.path.exists(os.path.join(out, MARKER)) and (not os.path.isdir(out) or os.listdir(out)):
        raise CourseError(f"{out} is not a site. it would be overwritten")
    out = os.path.realpath(out)
    site = Site(course, now)
    site.build()
    parent = os.path.dirname(out)
    os.makedirs(parent, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        new = os.path.join(tmp, "site")
        os.mkdir(new, 0o755)
        for path, html in site.pages.items():
            os.makedirs(os.path.dirname(os.path.join(new, path)), exist_ok=True)
            with open(os.path.join(new, path), "w", encoding="utf-8") as fd:
                fd.write(html)
        for path, file in site.files.items():
            os.makedirs(os.path.dirname(os.path.join(new, path)), exist_ok=True)
            file.download(os.path.join(new, path))
        shutil.copyfile(STYLE, os.path.join(new, "style.css"))
        with open(os.path.join(new, MARKER), "w"):
            pass
        # the directory itself stays, because it can be the current one
        os.makedirs(out, exist_ok=True)
        for name in os.listdir(out):
            path = os.path.join(out, name)
            shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)
        for name in os.listdir(new):
            os.rename(os.path.join(new, name), os.path.join(out, name))
    return site.messages
