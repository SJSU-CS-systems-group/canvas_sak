"""A canvas course in memory, to transfer content from one course to another"""

import itertools
import os
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from click.testing import CliRunner

from canvas_sak import core

HOST = "https://canvas.test"
ROOT = "course files"


class Item(SimpleNamespace):
    def edit(self, assignment):
        self.__dict__.update(assignment)

    def update(self, **params):
        self.__dict__.update(params)

    def __str__(self):  # canvasapi has this for files and folders, and the commands use it
        return self.display_name


class FakeCourse:
    def __init__(self, id, groups=("Labs",)):
        self.id = id
        self.name = f"Course {id}"
        self.groups = [Item(id=id * 1000 + i, name=name) for i, name in enumerate(groups)]
        self.ids = itertools.count(id * 100 + 1)
        self.assignments, self.topics, self.modules, self.files, self.pages = [], [], [], [], []

    def new(self, kind, **attributes):
        id = next(self.ids)
        return Item(id=id, html_url=f"{HOST}/courses/{self.id}/{kind}/{id}", **attributes)

    def create_assignment(self, params):
        assert params["name"]
        self.assignments.append(self.new("assignments", **{
            "description": None, "points_possible": None, "assignment_group_id": self.groups[0].id, "published": False,
            "grading_type": "points", "submission_types": ["none"], "unlock_at": None, "due_at": None, "lock_at": None, **params}))
        return self.assignments[-1]

    def create_discussion_topic(self, assignment=None, is_announcement=False, **params):
        topic = self.new("discussion_topics", **{
            "message": None, "delayed_post_at": None, "lock_at": None, "allow_rating": False,
            "only_graders_can_rate": False, "published": True, "assignment_id": None, **params})
        topic.is_announcement = is_announcement

        def update(assignment=None, **params):
            topic.__dict__.update(params)
            if assignment is not None and topic.assignment_id is None:
                topic.assignment_id = self.create_assignment(
                    {"name": topic.title, "submission_types": ["discussion_topic"], **assignment}).id
            elif assignment is not None:
                next(a for a in self.assignments if a.id == topic.assignment_id).edit(assignment)

        topic.update = update
        topic.update(assignment)
        self.topics.append(topic)
        return topic

    def create_module(self, params):
        module = Item(**{"id": next(self.ids), "items": [], "unlock_at": None, "published": True,
                         "require_sequential_progress": False, "prerequisite_module_ids": [], **params})
        module.get_module_items = lambda: module.items

        def create_module_item(item):
            module.items.append(Item(**{"published": True, **item, "indent": int(item["indent"])}))
            return module.items[-1]
        module.create_module_item = create_module_item
        self.modules.append(module)
        return module

    def upload(self, path, parent_folder_path, name):
        folders = [f for f in parent_folder_path.split("/") if f]
        if folders[:1] == [ROOT]:  # as canvas does
            folders.pop(0)
        with open(path, "rb") as fd:
            content = fd.read()
        id = next(self.ids)
        file = Item(id=id, display_name=name, folder="/".join([ROOT, *folders]), content=content, size=len(content),
                    url=f"{HOST}/files/{id}/download?verifier=x")
        file.download = lambda target: open(target, "wb").write(content)
        # canvas replaces a file that has the same name, and changes the module items
        replaced = [f for f in self.files if (f.folder, f.display_name) == (file.folder, name)]
        self.files = [f for f in self.files if f not in replaced] + [file]
        for item in (item for module in self.modules for item in module.items):
            if getattr(item, "content_id", None) in [f.id for f in replaced]:
                item.content_id = id
        return True, {"id": id, "url": file.url}

    def lose_file(self):
        """a file that is gone, although something still refers to it"""
        self.files.pop(0)

    def clear_modules(self):
        self.modules.clear()

    def get_folders(self):
        def folder(name):
            return Item(display_name=name, get_files=lambda: [f for f in self.files if f.folder == name])
        return [folder(name) for name in sorted({f.folder for f in self.files})]

    def get_discussion_topics(self, only_announcements=False):
        return [t for t in self.topics if t.is_announcement == only_announcements]

    def get_assignments(self, include=()):
        return list(self.assignments)

    def get_files(self):
        return list(self.files)

    def get_assignment_groups(self):
        return self.groups

    def get_modules(self):
        return self.modules

    def create_page(self, params):
        page = Item(page_id=next(self.ids), url=params["title"].lower().replace(" ", "-"), **{"body": None, **params})
        self.pages.append(page)
        return page

    def get_pages(self, include=()):
        return list(self.pages)

    def get_quizzes(self):
        return []

    get_rubrics = get_quizzes


@contextmanager
def new_process():
    """The commands remember what is in the course"""
    with patch.dict(core.rr4name, clear=True), patch.dict(core.rr4id, clear=True), \
            patch.dict(core.rr4url, clear=True), patch.dict(core.course_modules, clear=True):
        yield


def run(command, course, *args):
    """Run a command on a course, as a new process would"""
    path = command.callback.__module__
    with patch(f"{path}.get_canvas_object") as canvas, patch(f"{path}.get_course", return_value=course), \
            patch(f"{path}.get_courses", return_value=[course]), new_process():
        canvas.return_value.user_id = getattr(course, "user_id", 1)
        result = CliRunner().invoke(command, ["C", *args])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


def snapshot(items):
    return [dict(vars(item)) for item in items]


def write_files(directory, files):
    for name, text in files.items():
        path = os.path.join(directory, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fd:
            fd.write(text)
