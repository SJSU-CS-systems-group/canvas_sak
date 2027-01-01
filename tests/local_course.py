"""A course of uncanvas-sak in a directory, with what the tests want to know about it, like FakeCourse"""

import os

from canvas_sak.uncanvas.course import Course, new_course


class LocalCourse(Course):
    def __init__(self, id, directory, groups=("Labs",), **settings):
        os.makedirs(directory, exist_ok=True)
        new_course(directory, id=id, name=f"Course {id}", site=f"https://pages.test/course{id}",
                   time_zone="America/Los_Angeles", groups=groups, **settings)
        super().__init__(directory)
        # so that the ids of two courses are not the same
        self.settings["next_id"] = id * 100 + 1

    def reopen(self):
        """what another process sees"""
        return Course(self.directory)

    assignments = property(lambda self: self.get_assignments())
    topics = property(lambda self: self.get_discussion_topics() + self.get_discussion_topics(only_announcements=True))
    modules = property(lambda self: self.get_modules())
    pages = property(lambda self: self.get_pages())

    @property
    def files(self):
        files = self.get_files()
        for file in files:
            with open(file.local, "rb") as fd:
                file.content = fd.read()
        return files

    def lose_file(self):
        os.remove(self.get_files()[0].local)
        self.__dict__.pop("_files", None)

    def clear_modules(self):
        self.get_modules().clear()
