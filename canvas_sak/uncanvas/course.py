"""A course that is kept as files in a directory, with the methods and attributes of a course of canvasapi.

    course.yml                    the settings, assignment groups, sections, and navigation
    modules.yml, rubrics.yml      the modules and rubrics
    files.yml                     the ids of what is in files/
    pages/, assignments/, ...     an html file for each. it starts with its settings, between lines of ---

The html is what the commands make for canvas, with links like /courses/ID/files/ID. site.py turns them into
the links of the web site. Dates are stored in UTC, as canvas does, but any ISO date works. One without a time
zone is in the time zone of the course.

The commands call these methods as those of canvasapi, so they have the same parameters. include is what canvas has
to send along, such as the enrollments of the users. Here that is always there.
"""

import datetime
import glob
import itertools
import os
import posixpath
import re
import shutil
from functools import cached_property
from html import escape
from types import SimpleNamespace
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import click
import yaml

from canvas_sak.commands.rubrics import html_to_text
from canvas_sak.commands.upload_canvas_course import CANVAS_FILES_ROOT, page_name_to_url
from canvas_sak.core import safe_filename, unique_name, warn

# GitHub refuses larger ones
MAX_FILE_SIZE = 100 * 1024 * 1024


class CourseError(click.ClickException):
    """Something that ends the command. nothing that it did is kept"""


class _Loader(yaml.SafeLoader):
    pass


class _Dumper(yaml.SafeDumper):
    pass


# dates stay strings
for _class in _Loader, _Dumper:
    _class.yaml_implicit_resolvers = {
        key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for key, resolvers in _class.yaml_implicit_resolvers.items()}


def read_yaml(text, name):
    try:
        return yaml.load(text, _Loader)
    except yaml.YAMLError as e:
        raise CourseError(f"{name} is not usable: {e}")


def write_yaml(content):
    return yaml.dump(content, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000)


def read_file(path):
    with open(path, encoding="utf-8", newline="") as fd:
        return fd.read()


def write_file(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fd:
        fd.write(text)


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def to_utc(date):
    return date.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(date):
    """Return the datetime of a date of a course, which can be None"""
    return date and datetime.datetime.fromisoformat(date.replace("Z", "+00:00"))


def latest(dates):
    """None is never"""
    return max(dates) if all(dates) else None


def until(assignment, dates):
    """Return the until date for who has these dates instead of the ones of the assignment, or None"""
    due, until = (dates.get(name, getattr(assignment, name)) for name in ("due_at", "lock_at"))
    # the until of the others must not cut off a section that only has a later due date, or none
    return latest([due, until]) if until and "due_at" in dates and "lock_at" not in dates else until


def show_date(date, zone):
    local = parse_utc(date).astimezone(zone)
    return f"{local:%b} {local.day}, {local.year}, {local.hour % 12 or 12}:{local:%M %p}"


def to_bool(value):
    """the commands pass what is in the headers of a file"""
    return value.strip().lower() in ("true", "1", "yes", "on") if isinstance(value, str) else bool(value)


def to_number(value):
    return None if value in (None, "") else float(value)


def to_list(value):
    return [value] if isinstance(value, str) else list(value or [])


# editors on windows end the lines differently, and can put a mark in front
SETTINGS_START = re.compile(r"\ufeff?---[ \t]*\r?\n")
SETTINGS = re.compile(SETTINGS_START.pattern + r"(.*?)^---[ \t]*(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)

BOOLEANS = ("published", "front_page", "omit_from_final_grade", "peer_reviews", "use_rubric_for_grading",
            "allow_rating", "shuffle_answers", "show_correct_answers", "one_time_results", "only_graders_can_rate", "require_sequential_progress", "new_tab")
DATES = ("unlock_at", "due_at", "lock_at", "publish_at", "delayed_post_at", "posted_at")
LISTS = ("submission_types", "allowed_extensions", "overrides", "prerequisite_module_ids", "data")


LINK, TEXT = "Link to your work", "Your answer"
# what the form to hand in something asks for, and whether there is space for more than a line. for files it asks for a link,
# if it is not a copy of the template that has a question for them
QUESTIONS = {"online_upload": (LINK, False), "online_url": (LINK, False), "online_text_entry": (TEXT, True)}


def online_types(assignment):
    """Return what is handed in with a form"""
    return [type for type in assignment.submission_types if type in QUESTIONS]


def find_ids(value):
    """Yield every id in what was read from yaml"""
    if isinstance(value, dict):
        id = value.get("id")
        if type(id) is int:
            yield id
        elif isinstance(id, str) and re.fullmatch(r"c[0-9]+", id):  # of a criterion
            yield int(id[1:])
        value = value.values()
    if not isinstance(value, (str, bytes)) and hasattr(value, "__iter__"):
        for part in value:
            yield from find_ids(part)


# what text2qti changes in a title
TYPOGRAPHY = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2026": "..."})


def same_title(title, other):
    """Whether two titles are the same, except for how they are written"""
    def simple(text):
        return re.sub("-+", "-", " ".join(text.translate(TYPOGRAPHY).split())).casefold()
    return simple(title) == simple(other)


class Thing:
    """Something in a course. settings has the attributes that can be changed, with their defaults"""
    settings = {}

    # somebody can add a setting with any name, also one that is used here. that is what the / is for
    def __init__(self, course, id, /, **values):
        self.course = course
        self.id = id
        for name, default in self.settings.items():
            setattr(self, name, self.convert(name, values.pop(name, default)))
        self.unknown = values  # keep what somebody else added

    def convert(self, name, value):
        if name in BOOLEANS:
            return to_bool(value)
        if name == "overrides":
            return [self.convert_override(dict(override)) for override in to_list(value)]
        if name in LISTS:
            return to_list(value)
        if name in ("name", "title"):
            return "" if value is None else str(value)
        if name in ("points_possible", "group_weight"):
            return to_number(value)
        if name in DATES:
            return self.course.to_utc(value, name)
        return value

    def convert_override(self, override):
        sections = {section.id: section.name for section in self.course.get_sections()}
        override["id"] = self.course.use_id(override.get("id"))
        if override.get("title") is None:
            override["title"] = sections.get(override.get("course_section_id"), "some students")
        override["title"] = str(override["title"])
        return {name: self.course.to_utc(value, name) if name in DATES else value for name, value in override.items()}

    def change(self, params):
        for name, value in params.items():
            if name in self.settings:
                setattr(self, name, self.convert(name, value))
            else:
                warn(f"uncanvas-sak does not have {name} for {getattr(self, 'title', '') or getattr(self, 'name', '') or 'this'}")

    def values(self):
        """what has to be written to get the same thing"""
        values = {"id": self.id}
        for name, default in self.settings.items():
            value = getattr(self, name)
            if name in ("name", "title", "published") or value != self.convert(name, default):
                values[name] = value
        return {**values, **self.unknown}


class Document(Thing):
    """An html file"""
    directory = None
    title_name, body_name = "title", None

    def __init__(self, course, id, path, body, /, **values):
        super().__init__(course, id, **values)
        self.path = path
        setattr(self, self.body_name, body)

    @classmethod
    def parse(cls, course, path):
        """Return the settings in a file, and the rest of it"""
        text = course._read(path)
        settings, body = {}, text
        if SETTINGS_START.match(text):
            # without its settings something could be public that shouldn't be
            found = SETTINGS.match(text)
            settings = read_yaml(found[1], path) if found else None
            if not isinstance(settings, dict):
                raise CourseError(f"{path} is not usable: it has to start with its settings, between lines of ---")
            body = text[found.end():]
        return settings, body

    @classmethod
    def read(cls, course, path):
        settings, body = cls.parse(course, path)
        settings.setdefault(cls.title_name, os.path.splitext(os.path.basename(path))[0])
        next_id = course.settings["next_id"]
        document = cls(course, course.use_id(settings.pop("id", None)), path, body, **settings)
        if course.settings["next_id"] != next_id:  # somebody made it by hand
            course.unsaved.append(document.save)
        return document

    @classmethod
    def create(cls, course, params):
        """Make the file for the params that a command has for canvas"""
        params = dict(params)
        title = params.get(cls.title_name)
        if not title:
            raise ValueError(f"{cls.title_name} is missing")
        others = course.documents(cls)  # before the file is there
        id = course.new_id()
        body = params.pop(cls.body_name, None) or ""
        document = cls(course, id, f"{cls.directory}/{cls.file_name(course, id, title)}.html", body)
        document.change(params)
        document.save()
        others.append(document)
        return document

    @staticmethod
    def file_name(course, id, title):
        return f"{id}-{safe_filename(title)[:60].lower()}"

    @property
    def html_url(self):
        return f"{self.course.site}/{quote(self.path)}"

    def update(self, params):
        params = dict(params)
        if self.body_name in params:
            setattr(self, self.body_name, params.pop(self.body_name) or "")
        self.change(params)
        self.save()

    def save(self):
        self.course.write(self.path, f"---\n{write_yaml(self.values())}---\n{getattr(self, self.body_name)}")


class ShownByModules(Document):
    """A page or an assignment. one that doesn't say whether it is published is published as long as a module shows it that is. in
    canvas the two go together as well"""

    def __init__(self, course, id, path, body, /, **values):
        self.says_published = self.is_said(values)  # only then it is in the file
        super().__init__(course, id, path, body, **values)

    @staticmethod
    def is_said(params):
        return "published" in params or "publish_at" in params

    def change(self, params):
        self.says_published |= self.is_said(params)
        super().change(params)

    def values(self):
        values = super().values()
        if not self.says_published:
            del values["published"]
        return values

    def is_stub(self):
        """Whether upload-course-content can have made it for a module, in place of something that is missing"""
        return not getattr(self, self.body_name)

    def is_shown(self):
        return any(item.published and item.shows(self) for module in self.course.get_modules() if module.published for item in module.items)

    @property
    def published(self):
        return self._published if self.says_published else not self.is_stub() and self.is_shown()

    @published.setter
    def published(self, value):
        self._published = value


class Page(ShownByModules):
    directory, body_name = "pages", "body"
    settings = {"title": "", "published": False, "publish_at": None, "front_page": False}

    page_id = property(lambda self: self.id)
    url = property(lambda self: os.path.splitext(os.path.basename(self.path))[0])

    @staticmethod
    def file_name(course, id, title):
        # links to it are written with the name that canvas makes
        name = "".join(c for c in page_name_to_url(title) if c.isalnum() or c in "-_.").strip(".") or "page"
        return os.path.splitext(unique_name(name + ".html", {page.url.lower() + ".html" for page in course.get_pages()}))[0]

    def edit(self, wiki_page):
        if "published" in wiki_page and "publish_at" not in wiki_page:
            self.publish_at = None  # it is published, or not, from now on
        self.update(wiki_page)
        return self

    def is_shown(self):
        return self.front_page or super().is_shown()  # canvas has no front page that is not published

    def update(self, params):
        super().update(params)
        if self.front_page:
            for page in self.course.get_pages():
                if page is not self and page.front_page:
                    page.update({"front_page": False})


class Assignment(ShownByModules):
    directory, title_name, body_name = "assignments", "name", "description"
    settings = {"name": "", "published": False, "points_possible": None, "grading_type": "points",
                "submission_types": ["none"], "assignment_group_id": None, "unlock_at": None, "due_at": None,
                "lock_at": None, "overrides": [], "allowed_attempts": -1, "allowed_extensions": [],
                "omit_from_final_grade": False, "peer_reviews": False, "rubric_id": None, "use_rubric_for_grading": True,
                "quiz_id": None}

    @property
    def form(self):
        """what is known about its Google form, or None"""
        return (self.course.settings.get("forms") or {}).get(self.id)

    @property
    def rubric_settings(self):
        return {"id": self.rubric_id} if self.rubric_id else None

    @property
    def due_at_date(self):
        return parse_utc(self.due_at)

    @property
    def quiz(self):
        return self.quiz_id and next((quiz for quiz in self.course.get_quizzes() if quiz.id == self.quiz_id), None)

    @property
    def discussion(self):
        """the Discussion that is graded with it, or None"""
        return next((topic for topic in self.course.get_discussion_topics() if topic.assignment_id == self.id), None)

    def find_rubric(self):
        """Return its Rubric, or None"""
        return next((rubric for rubric in self.course.get_rubrics() if rubric.id == self.rubric_id), None)

    @property
    def rubric(self):
        """the criteria of its rubric, or None. canvas has the same under this name"""
        rubric = self.find_rubric()
        return rubric and rubric.data

    def get_submissions(self, include=()):  # include is only for compatibility with canvas
        return self.course.gradebook.submissions(self)

    def get_submission(self, user_id, include=()):  # include is only for compatibility with canvas
        for submission in self.get_submissions():
            if submission.user_id == user_id:
                return submission
        raise CourseError(f"{user_id} is not a student in {self.course.name}")

    def is_stub(self):
        # one without a text can still have points or a date
        return super().is_stub() and all(getattr(self, name) == self.convert(name, default) for name, default in self.settings.items()
                                         if name not in ("name", "published", "assignment_group_id"))

    def edit(self, assignment):
        self.update(assignment)
        return self

    def update(self, params):
        if to_bool(params.get("peer_reviews")):
            warn(f"{self.name}: there are no peer reviews without canvas")
        super().update(params)
        other = self.quiz or self.discussion
        if other and (other.title, other.published) != (self.name, self.published):
            other.update({"title": self.name, "published": self.published})
        if self.discussion and "description" in params:
            self.discussion.update({"message": self.description})

    def create_override(self, assignment_override):
        section = next(s for s in self.course.get_sections() if s.id == assignment_override["course_section_id"])
        self.overrides.append({"id": self.course.new_id(), "title": section.name, "course_section_id": section.id})
        return self.get_override(self.overrides[-1]["id"]).edit(
            {name: date for name, date in assignment_override.items() if name != "course_section_id"})

    def get_override(self, id):
        override = next(o for o in self.overrides if o["id"] == id)

        def edit(assignment_override):
            override.update({name: self.course.to_utc(date, name) for name, date in assignment_override.items()})
            self.save()
            return override
        return SimpleNamespace(**override, edit=edit)


class Discussion(Document):
    directory, body_name = "discussions", "message"
    settings = {"title": "", "published": True, "posted_at": None, "delayed_post_at": None, "lock_at": None,
                "discussion_type": "threaded", "allow_rating": False, "only_graders_can_rate": False,
                "assignment_id": None}
    is_announcement = False

    @property
    def assignment(self):
        """the one that has its dates and points, or None if it is not graded"""
        return self.assignment_id and next((a for a in self.course.get_assignments() if a.id == self.assignment_id), None)

    @property
    def thread_url(self):
        """where it is in the Google group of the course, or None if it was not posted yet"""
        group, thread = self.course.settings.get("group"), (self.course.settings.get("threads") or {}).get(self.id)
        if not group or not thread:
            return None
        name, _, domain = group["address"].partition("@")
        return f"https://groups.google.com/a/{domain}/d/msgid/{name}/{quote(thread['message'].strip('<>'), safe='')}"

    @cached_property
    def entries(self):
        from canvas_sak.uncanvas.discussions import read_entries
        return read_entries(self)

    def update(self, params=None, **attributes):
        params = {**(params or {}), **attributes}
        assignment = params.pop("assignment", None)
        date = params.get("delayed_post_at", self.delayed_post_at)
        if params.get("delayed_post_at"):
            params["posted_at"] = date
        elif to_bool(params.get("published", self.published)) and (
                not self.published or not date and self.posted_at and parse_utc(self.posted_at) > now()):
            params["posted_at"] = date or to_utc(now())
        super().update(params)
        # the assignment of a graded discussion has the same name, and is published with it
        if self.assignment_id:
            self.course.get_assignment(self.assignment_id).edit(
                {"name": self.title, "published": self.published, **(assignment or {})})
        elif assignment is not None:
            self.assignment_id = self.course.create_assignment(
                {"name": self.title, "submission_types": ["discussion_topic"], "published": self.published,
                 **assignment}).id
            self.save()
        return self

    def get_topic_entries(self):
        return [SimpleNamespace(**entry) for entry in self.entries]


class Announcement(Discussion):
    directory = "announcements"
    is_announcement = True

    @property
    def workflow_state(self):
        """as in the exports of canvas"""
        return "active" if self.published else "unpublished"

    def get_topic_entries(self):
        # nobody can answer one that was not mailed
        return super().get_topic_entries() if self.id in (self.course.settings.get("threads") or {}) else []


class Quiz(Document):
    directory, body_name = "quizzes", "description"
    settings = {"title": "", "published": False, "quiz_type": "assignment", "question_count": 0, "allowed_attempts": 1,
                "shuffle_answers": False, "show_correct_answers": True, "hide_results": None, "one_time_results": False,
                "scoring_policy": "keep_highest"}

    @property
    def assignment(self):
        """the one that has its dates, its points, and its form, or None if it has no form"""
        return next((a for a in self.course.get_assignments() if a.quiz_id == self.id), None)

    @property
    def points_possible(self):
        return self.assignment and self.assignment.points_possible

    @property
    def is_graded(self):
        """canvas has no grades for the other types"""
        return self.quiz_type in ("assignment", "graded_survey")

    def edit(self, quiz):
        """for update-quiz"""
        from canvas_sak.uncanvas.quizzes import explain
        self.update(quiz)
        explain(self, quiz)
        return self

    def get_questions(self):
        from canvas_sak.uncanvas.quiz_scores import read_questions
        return read_questions(self)

    def get_submissions(self):
        from canvas_sak.uncanvas.quiz_scores import read_submissions
        return read_submissions(self)


class AssignmentGroup(Thing):
    settings = {"name": "", "group_weight": 0}

    def edit(self, **params):
        self.change(params)
        self.course.save_settings()
        return self


class ModuleItem(Thing):
    settings = {"title": "", "type": "SubHeader", "indent": 0, "published": True}
    # an item only has the ones that its type needs
    targets = {"content_id": None, "page_url": None, "external_url": None, "new_tab": False}

    def __init__(self, course, id, /, **values):
        targets = {name: values.pop(name) for name in self.targets if name in values}
        super().__init__(course, id, **values)
        self.indent = int(self.indent)
        if self.type.startswith("External"):
            targets.setdefault("new_tab", False)
        for name, value in targets.items():
            setattr(self, name, self.convert(name, value))
        if self.type == "Page" and self.target():
            self.page_url = self.target().url  # somebody can write it in another case

    def values(self):
        return {**super().values(), **{name: getattr(self, name) for name in self.targets if hasattr(self, name)}}

    def target(self):
        """Return what it shows, or None if that is not in the course"""
        kinds = {"Assignment": self.course.get_assignments, "Quiz": self.course.get_quizzes, "File": self.course.get_files,
                 "Discussion": self.course.get_discussion_topics, "Page": self.course.get_pages}
        return next(filter(self.shows, kinds[self.type]()), None) if self.type in kinds else None

    def shows(self, thing):
        if self.type != type(thing).__name__:
            return False
        if self.type == "Page":
            return thing.url.lower() == str(getattr(self, "page_url", "")).lower()
        return thing.id == getattr(self, "content_id", None)


class Module(Thing):
    settings = {"name": "", "published": True, "unlock_at": None, "require_sequential_progress": False,
                "prerequisite_module_ids": []}

    def __init__(self, course, id, /, items=(), **values):
        super().__init__(course, id, **values)
        self.items = [ModuleItem(course, course.use_id(item.pop("id", None)), **item)
                      for item in map(dict, items or ())]

    def values(self):
        return {**super().values(), "items": [item.values() for item in self.items]}

    def edit(self, module):
        self.change(module)
        self.course.save_modules()
        return self

    def get_module_items(self):
        return self.items

    def create_module_item(self, module_item):
        item = ModuleItem(self.course, self.course.new_id(), **module_item)
        self.items.append(item)
        self.course.save_modules()
        return item


class Rubric(Thing):
    settings = {"title": "", "points_possible": 0, "data": []}

    # canvas has the description of a criterion as html, and the commands know that. in the file it is text, for whoever
    # reads or changes it there
    @staticmethod
    def with_descriptions(criteria, change):
        return [{**criterion, "long_description": change(criterion["long_description"])}
                if criterion.get("long_description") else criterion for criterion in criteria]

    @classmethod
    def with_texts(cls, entry):
        """Return a criterion or rating whose texts are text. yaml reads 5 as a number"""
        entry = {name: str(value) if name in ("description", "long_description") and value is not None else value
                 for name, value in entry.items()}
        return {**entry, "ratings": [cls.with_texts(rating) for rating in entry["ratings"]]} if entry.get("ratings") else entry

    def convert(self, name, value):
        value = super().convert(name, value)
        if name != "data":
            return value
        return self.with_descriptions(map(self.with_texts, value), lambda text: escape(text).replace("\n", "<br/>\n"))

    def values(self):
        values = super().values()
        return {**values, "data": self.with_descriptions(self.data, html_to_text)} if "data" in values else values

    def change(self, params):
        """params are what canvas wants: the criteria and ratings are in dictionaries"""
        def entries(values):
            values = values.values() if isinstance(values, dict) else values or []
            return [{name: value for name, value in entry.items() if value != ""} for entry in values]

        self.title = params.get("title", self.title)
        if "criteria" in params:
            ids = {}
            for criterion in self.data:
                ids.setdefault(criterion.get("description"), []).append(criterion.get("id"))
            self.data = self.convert("data", [{**criterion, "ratings": entries(criterion.get("ratings"))}
                                              for criterion in entries(params["criteria"])])
            for criterion in self.data:  # the scores of the students are found by the id
                known = ids.get(criterion.get("description"))
                # older ones are _1, _2, and so on in each rubric
                criterion["id"] = known and known.pop(0) or f"c{self.course.new_id()}"
        self.points_possible = sum(criterion["points"] for criterion in self.data)

    @property
    def associations(self):
        return [{"association_type": "Assignment", "association_id": a.id, "use_for_grading": a.use_rubric_for_grading,
                 "purpose": "grading"} for a in self.course.get_assignments() if a.rubric_id == self.id]


class File:
    def __init__(self, course, id, path):
        self.id = id
        self.path = path
        self.display_name = posixpath.basename(path)
        self.folder = posixpath.join(CANVAS_FILES_ROOT, posixpath.dirname(path)).rstrip("/")
        self.local = course._path(f"files/{path}")
        self.size = os.path.getsize(self.local)
        self.url = f"{course.site}/files/{quote(path)}"

    def __str__(self):
        return self.display_name

    def is_stub(self):
        """Whether upload-course-content made it in place of a file that is missing"""
        if self.size != 1:
            return False
        with open(self.local, "rb") as fd:
            return fd.read() == b" "

    def download(self, target):
        shutil.copyfile(self.local, target)


class Folder:
    def __init__(self, name, files):
        self.full_name = name
        self.files = files

    def __str__(self):
        return self.full_name

    def get_files(self):
        return self.files


class Tab:
    def __init__(self, course, id, label, position):
        self.course, self.id, self.label, self.position = course, id, label, position

    @property
    def hidden(self):
        return self.id in to_list(self.course.settings.get("hidden_tabs"))

    def update(self, hidden):
        others = [id for id in to_list(self.course.settings.get("hidden_tabs")) if id != self.id]
        self.course.settings["hidden_tabs"] = others + [self.id] * bool(hidden)
        self.course.save_settings()
        return self


# what the web site can show, in the order of its navigation
TABS = {"home": "Home", "announcements": "Announcements", "modules": "Modules", "assignments": "Assignments",
        "discussions": "Discussions", "pages": "Pages"}


class Course:
    """directory is None if only the settings are known. then opened() has to return it, and is called when it is
    needed: a course that is only listed doesn't have to be downloaded"""

    def __init__(self, directory=None, settings=None, opened=None):
        self._opened = opened
        self._documents = {}
        self._warned = set()
        self._is_loaded = False
        self.mails = {}  # id of a thread in Gmail: its messages
        # saves what somebody made by hand, without an id. that comes with the first change, not when only looking
        self.unsaved = []
        if directory is not None:
            self.directory = os.fspath(directory)
            settings = read_yaml(self._read("course.yml"), "course.yml")
        self._use(settings)

    def _use(self, settings):
        missing = {"id", "name", "next_id"}.difference(settings if isinstance(settings, dict) else {})
        if missing:
            raise CourseError(f"course.yml is not usable: {', '.join(sorted(missing))} is missing")
        self._settings = settings
        self._saved_id = settings["next_id"]
        self.id = settings["id"]
        self.name = settings["name"]
        self.site = (settings.get("site") or f"https://uncanvas.invalid/{self.id}").rstrip("/")
        self.time_zone = settings.get("time_zone") or "UTC"
        try:
            self.zone = ZoneInfo(self.time_zone)
        except (ValueError, OSError, ZoneInfoNotFoundError):
            raise CourseError(f"course.yml is not usable: {self.time_zone} is not a time zone")
        for attribute in "start_at", "end_at":
            date = self.to_utc(settings.get(attribute), attribute)
            if date:
                setattr(self, attribute, date)
                setattr(self, attribute + "_date", parse_utc(date))

    def __getattr__(self, name):
        # only called for what isn't there yet
        if name == "directory" and self.__dict__.get("_opened"):
            self.directory = self._opened()
            self._use(read_yaml(self._read("course.yml"), "course.yml"))
            return self.directory
        raise AttributeError(f"a course of uncanvas-sak does not have {name}")

    @property
    def settings(self):
        """What is in course.yml now, which can be newer than what the list of courses had"""
        self.directory
        return self._settings

    def __str__(self):
        return f"{self.name} ({self.id})"

    def warn_once(self, message):
        if message not in self._warned:
            self._warned.add(message)
            warn(message)

    # files

    def load(self):
        """Read everything, always in the same order, so that what has no id gets the same one whatever is needed
        first, and before something new gets one"""
        if not self._is_loaded:
            self._is_loaded = True
            kinds = Page, Assignment, Discussion, Announcement, Quiz
            # what has no id must not get one that somebody wrote by hand, wherever that is
            written = [self.settings.get("sections"), self.settings.get("assignment_groups"), self._list("modules.yml"),
                       self._list("rubrics.yml"), [{"id": id} for id in self._list("files.yml")],
                       [kind.parse(self, path)[0] for kind in kinds for path in self._paths(kind)]]
            self.settings["next_id"] = max([self.settings["next_id"], *(id + 1 for id in find_ids(written))])
            self.get_sections(), self.get_assignment_groups()
            for kind in kinds:
                self.documents(kind)
            for quiz in self.get_quizzes():  # somebody can change only one of the two files. the one of the assignment counts
                quiz.title = quiz.assignment.name if quiz.assignment else quiz.title
                quiz.published = bool(quiz.assignment and quiz.assignment.published)
            for topic in self.get_discussion_topics():
                if topic.assignment:
                    topic.title, topic.published = topic.assignment.name, topic.assignment.published
            self.get_modules(), self.get_rubrics(), self.get_files()

    def _path(self, path):
        """Return where something is. GitHub follows links when it builds the web site, so one to something that is
        private would make it public"""
        full = os.path.join(self.directory, *path.split("/"))
        real = os.path.join(os.path.realpath(self.directory), *path.split("/"))
        if os.path.normcase(os.path.realpath(full)) != os.path.normcase(real):
            raise CourseError(f"{path} is a link. a course can only have files")
        return full

    def _read(self, path, default=None):
        try:
            return read_file(self._path(path))
        except FileNotFoundError:
            if default is None:
                raise CourseError(f"{self.directory} is not a course: there is no {path}")
            return default

    def _list(self, path):
        """Return what is in modules.yml, rubrics.yml or files.yml. a course doesn't need them"""
        return read_yaml(self._read(path, ""), path) or []

    def write(self, path, text):
        """Every change ends up here"""
        unsaved, self.unsaved = self.unsaved, []  # saving them ends up here too
        for save in unsaved:
            save()
        write_file(self._path(path), text)
        if path == "course.yml":
            self._saved_id = self.settings["next_id"]
        elif self._saved_id != self.settings["next_id"]:
            self.save_settings()

    def new_id(self):
        self.load()
        id = self.settings["next_id"]
        self.settings["next_id"] = id + 1
        return id

    def use_id(self, id):
        """Return the id of something that was read. it gets one if it has none"""
        if id is None:
            return self.new_id()
        if type(id) is not int:  # yaml reads no as False, which is an int too
            raise CourseError(f"id: {id} is not usable. it has to be a number")
        return id

    def to_utc(self, date, name):
        if not date:
            return None
        try:
            parsed = parse_utc(str(date).strip())
        except ValueError:
            raise CourseError(f"{name} is not a date: {date}")
        return to_utc(parsed if parsed.tzinfo else parsed.replace(tzinfo=self.zone))

    # course.yml

    def save_settings(self):
        self.settings["assignment_groups"] = [group.values() for group in self.get_assignment_groups()]
        self.write("course.yml", write_yaml(self.settings))

    def update(self, course):
        """Set the image: image_id is a file of the course"""
        if course.get("remove_image"):
            self.settings.pop("image", None)
        elif "image_id" in course or "image_url" in course:
            self.settings["image"] = course.get("image_id") or course["image_url"]
        else:
            raise CourseError(f"uncanvas-sak can't change {', '.join(course)} of a course")
        self.save_settings()
        return self

    @property
    def image(self):
        return self.settings.get("image")

    def get_sections(self):
        self.load()
        for section in self.settings.get("sections") or []:
            section["id"] = self.use_id(section.get("id"))
            section["name"] = str(section["id"] if section.get("name") is None else section["name"])
        return [SimpleNamespace(**section) for section in self.settings.get("sections") or []]

    def get_tabs(self):
        return [Tab(self, id, label, position) for position, (id, label) in enumerate(TABS.items(), 1)]

    def get_assignment_groups(self):
        self.load()
        if "_groups" not in self.__dict__:
            self._groups = [AssignmentGroup(self, self.use_id(group.pop("id", None)), **group)
                            for group in map(dict, self.settings.get("assignment_groups") or [])]
        return self._groups

    def create_assignment_group(self, **params):
        group = AssignmentGroup(self, self.new_id(), **params)
        self.get_assignment_groups().append(group)
        self.save_settings()
        return group

    # people and grades. they are not in the repo

    @property
    def gradebook(self):
        # building the web site doesn't need it, nor what it imports
        from canvas_sak.uncanvas.gradebook import Gradebook
        if "_gradebook" not in self.__dict__:
            self._gradebook = Gradebook(self)
        return self._gradebook

    def get_users(self, search_term="", include=()):  # include is only for compatibility with canvas
        return self.gradebook.get_users(search_term)

    def get_enrollments(self, include=()):
        return self.gradebook.get_enrollments("grades" in include)

    # documents

    def documents(self, kind):
        self.load()
        if kind not in self._documents:
            self._documents[kind] = [kind.read(self, path) for path in self._paths(kind)]
            self._documents[kind].sort(key=lambda document: document.id)
            for one, other in itertools.pairwise(self._documents[kind]):
                if one.id == other.id:
                    raise CourseError(f"{one.path} and {other.path} have the same id, {one.id}. "
                                      "remove that line from the one that is a copy")
        return self._documents[kind]

    def _paths(self, kind):
        return [f"{kind.directory}/{os.path.basename(path)}" for path in
                sorted(glob.glob(os.path.join(glob.escape(self.directory), kind.directory, "*.html")))]

    def _get(self, kind, id):
        for document in self.documents(kind):
            if document.id == id:
                return document
        raise CourseError(f"there is no {kind.__name__.lower()} {id} in {self.name}")

    def _create(self, kind, params):
        return kind.create(self, params)

    def get_pages(self, include=()):  # include is only for compatibility with canvas
        return self.documents(Page)

    def get_page(self, url):
        for page in self.get_pages():
            if page.url == url:
                return page
        raise CourseError(f"there is no page {url} in {self.name}")

    def create_page(self, wiki_page):
        page = self._create(Page, wiki_page)
        return page.edit(wiki_page) if page.front_page else page

    def get_assignments(self, include=()):  # include is only for compatibility with canvas
        return self.documents(Assignment)

    def get_assignment(self, id):
        return self._get(Assignment, id)

    def get_course_level_assignment_data(self):
        return [{"assignment_id": a.id, "title": a.name} for a in self.get_assignments()]

    def create_assignment(self, assignment):
        groups = self.get_assignment_groups()
        if not groups:  # canvas makes this one too
            self.create_assignment_group(name="Assignments")
        return self._create(Assignment, {"assignment_group_id": groups[0].id, **assignment})

    def get_discussion_topics(self, only_announcements=False):
        return self.documents(Announcement if only_announcements else Discussion)

    def get_discussion_topic(self, id):
        for kind in Discussion, Announcement:
            for topic in self.documents(kind):
                if topic.id == id:
                    return topic
        raise CourseError(f"there is no discussion {id} in {self.name}")

    def create_discussion_topic(self, is_announcement=False, assignment=None, **params):
        kind = Announcement if is_announcement else Discussion
        if not is_announcement:
            self.warn_once("the students can answer a discussion after the next uncanvas-sak sync")
        elif "since" not in (self.settings.get("group") or {}):  # a group from an older version has none until the next sync
            self.warn_once("the course has no Google group for announcements yet, so students are not notified of what is posted before "
                           "uncanvas-sak sync makes one")
        topic = self._create(kind, {"posted_at": params.get("delayed_post_at") or to_utc(now()), **params})
        return topic if assignment is None else topic.update(assignment=assignment)

    def get_quizzes(self):
        return self.documents(Quiz)

    def create_quiz(self, quiz):
        if "question_count" not in quiz:
            # a module wants it. with a second one, the one that is there could open before the module does
            there = next((q for q in self.get_quizzes() if q.assignment and same_title(q.title, quiz["title"])), None)
            if there:
                there.assignment.edit({"name": quiz["title"]})  # somebody typed it, and it is the same in the other files of the course
                return there
            self.warn_once("a quiz is only on the web site if it has questions. upload-qti-quiz makes one that has them")
        return self._create(Quiz, quiz)

    # modules

    def get_modules(self):
        self.load()
        if "_modules" not in self.__dict__:
            next_id = self.settings["next_id"]
            self._modules = [Module(self, self.use_id(module.pop("id", None)), **module) for module in
                             self._list("modules.yml")]
            if self.settings["next_id"] != next_id:
                self.unsaved.append(self.save_modules)
        return self._modules

    def save_modules(self):
        self.write("modules.yml", write_yaml([module.values() for module in self.get_modules()]))

    def create_module(self, module):
        module = Module(self, self.new_id(), **module)
        self.get_modules().append(module)
        self.save_modules()
        return module

    # rubrics

    def get_rubrics(self):
        self.load()
        if "_rubrics" not in self.__dict__:
            next_id = self.settings["next_id"]
            self._rubrics = [Rubric(self, self.use_id(rubric.pop("id", None)), **rubric) for rubric in
                             self._list("rubrics.yml")]
            if self.settings["next_id"] != next_id:
                self.unsaved.append(self.save_rubrics)
        return self._rubrics

    def get_rubric(self, id, include=()):  # include is only for compatibility with canvas
        for rubric in self.get_rubrics():
            if rubric.id == id:
                return rubric
        raise CourseError(f"there is no rubric {id} in {self.name}")

    def save_rubrics(self):
        self.write("rubrics.yml", write_yaml([rubric.values() for rubric in self.get_rubrics()]))

    def save_rubric(self, rubric, params):
        rubric.change(params)
        self.save_rubrics()

    def create_rubric(self, rubric):
        new = Rubric(self, self.new_id())
        self.get_rubrics().append(new)
        self.save_rubric(new, rubric)
        return {"rubric": new}

    def create_rubric_association(self, rubric_association):
        self.get_assignment(rubric_association["association_id"]).update({
            "rubric_id": self.get_rubric(rubric_association["rubric_id"]).id,
            "use_rubric_for_grading": rubric_association.get("use_for_grading", True)})

    # files

    def get_files(self):
        self.load()
        if "_files" not in self.__dict__:
            root = self._path("files")
            there = {os.path.relpath(os.path.join(parent, name), root).replace(os.sep, "/")
                     for parent, _, names in os.walk(root) for name in names}
            known = {self.use_id(id): path for id, path in dict(self._list("files.yml")).items()}
            self._files = [File(self, id, path) for id, path in known.items() if path in there]
            new = there.difference(known.values())
            self._files += [File(self, self.new_id(), path) for path in sorted(new)]
            if new:
                self.unsaved.append(self.save_files)
        return self._files

    def save_files(self):
        self.write("files.yml", write_yaml({file.id: file.path for file in self.get_files()}))

    def get_file(self, id):
        for file in self.get_files():
            if file.id == id:
                return file
        raise CourseError(f"there is no file {id} in {self.name}")

    def get_folders(self):
        folders = {CANVAS_FILES_ROOT: []}
        for file in self.get_files():
            parts = file.folder.split("/")
            for i in range(1, len(parts) + 1):
                folders.setdefault("/".join(parts[:i]), [])
            folders[file.folder].append(file)
        return [Folder(name, files) for name, files in sorted(folders.items())]

    def _name_on_disk(self, path):
        """For some computers Docs/a.txt and docs/A.txt are the same file. then what is there keeps its name, because
        that is the one that GitHub gets"""
        directory = os.path.join(self.directory, "files")
        names = []
        for name in path.split("/"):
            full = os.path.join(directory, name)
            there = os.listdir(directory) if os.path.exists(full) else [name]
            if name not in there:
                name = next(other for other in there if os.path.samefile(os.path.join(directory, other), full))
            names.append(name)
            directory = os.path.join(directory, name)
        return "/".join(names)

    def upload(self, file, parent_folder_path="", name=None):
        """Add a file, or replace the one with that name. it keeps its id, so everything still refers to it"""
        folders = [folder for folder in parent_folder_path.split("/") if folder]
        if folders[:1] == [CANVAS_FILES_ROOT]:
            folders.pop(0)
        path = "/".join([*folders, name or os.path.basename(file)])
        # a course can also be used on windows, where \\ is the same as /
        if any(part in ("", ".", "..") or part.lower() == ".git" for part in re.split(r"[/\\]", path)):
            raise CourseError(f"{path} can't be the name of a file")
        if os.path.getsize(file) > MAX_FILE_SIZE:
            raise CourseError(f"{path} is larger than 100 MB, which GitHub does not take")
        files = self.get_files()
        path = self._name_on_disk(path)
        target = self._path(f"files/{path}")
        existing = next((f for f in files if f.path == path), None)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(file, target)
        new = File(self, existing.id if existing else self.new_id(), path)
        files[:] = [new if f is existing else f for f in files] if existing else [*files, new]
        self.save_files()
        return True, {"id": new.id, "url": new.url}


def new_course(directory, id, name, site, time_zone, start_at=None, end_at=None, sections=(), groups=("Assignments",)):
    """Make the files of a course that has nothing in it"""
    ids = iter(range(1, 1000000))
    course = {"id": id, "name": name, "site": site, "time_zone": time_zone, "start_at": start_at, "end_at": end_at,
              "sections": [{"id": next(ids), "name": section} for section in sections],
              "assignment_groups": [{"id": next(ids), "name": group} for group in groups]}
    course = {key: value for key, value in course.items() if value not in (None, [])}
    write_file(os.path.join(directory, "course.yml"), write_yaml({**course, "next_id": next(ids)}))
