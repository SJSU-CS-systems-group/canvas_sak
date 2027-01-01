"""What students hand in: the repos that gh-class-sak makes for them.

gh-class-sak keeps its records in the repo classroom-meta of an org: a directory for each course, and in it a file for
each assignment, with the students and their repos. uncanvas-sak adds the students of the gradebook, and gh-class-sak
makes the repos."""

import os
import re

from canvas_sak.core import info, warn
from canvas_sak.uncanvas import repo
from canvas_sak.uncanvas.course import CourseError, write_file

HANDED_IN = {"online_upload", "online_url", "online_text_entry"}


def simple(name):
    """Lab 1, lab-1, and lab1 are the same assignment"""
    return re.sub(r"[\W_]", "", name.lower())


class Records:
    """What gh-class-sak knows about a course. It is in the org of the course under the same name, or else course.yml
    has the place: classroom: ORG/NAME"""

    def __init__(self, course):
        try:
            from gh_class_sak import meta_store
            from gh_class_sak.core import normalize_course_name
        except ImportError:
            raise CourseError(repo.MISSING)
        self.course, self.store = course, meta_store
        org, _, name = (course.settings.get("classroom") or "").rpartition("/")
        self.org = org or course.checkout.name.split("/")[0]
        self.name = normalize_course_name(name or course.name)

    def open(self):
        """Read them, and return whether there are any"""
        try:
            url = repo.call("GET", f"/repos/{self.org}/{self.store.META_REPO_NAME}")["clone_url"]
        except repo.GitHubError as e:
            if e.status == 404:
                return False
            raise
        try:
            self.directory = self.store.checkout_meta(url, self.org, repo.token())
            self.data = self.store.load_classroom(self.directory, self.name)
        except (RuntimeError, ValueError, self.store.ConfigParserError) as e:
            raise CourseError(f"the records of gh-class-sak for {self.name} in {self.org} can't be read: {e}")
        return self.data is not None

    def find(self, assignment):
        """Return the name that an assignment has there, or None"""
        names = [name for name in self.data["assignments"] if simple(name) == simple(assignment.name)]
        if len(names) > 1:
            raise CourseError(f"gh-class-sak has more than one assignment for {assignment.name}: {', '.join(names)}")
        return names[0] if names else None

    def place(self, rows, person):
        """Return the row that a person is in, and the number of the entry, or None"""
        for row in rows:
            for number, entry in enumerate(row["students"]):
                email, github = self.store.parse_identity(entry)
                if email and email.lower() == person.id or github and person.github and github.lower() == person.github.lower():
                    return row, number

    def add(self, name, students):
        """Return the rows of an assignment with the students that are missing, and who they are. teams stay as they are"""
        from gh_class_sak.github_api import github_safe_name
        rows = [{**row, "students": list(row["students"])} for row in self.data["assignments"].get(name, [])]
        is_team = name in self.data["group_sets"] or any(len(row["students"]) > 1 for row in rows)
        missing = []
        for person in students:
            there = self.place(rows, person)
            if there:
                row, number = there
                github = person.github or self.store.parse_identity(row["students"][number])[1]
                row["students"][number] = self.store.format_identity(person.email, github)
                continue
            missing.append(person)
            if not is_team:
                taken, base, count = {row["name"].lower() for row in rows}, github_safe_name(person.name), 1
                unique = base
                while unique.lower() in taken:
                    count += 1
                    unique = f"{base}-{count}"
                rows.append({"name": unique, "students": [self.store.format_identity(person.email, person.github)],
                             "repo": None, "repo_id": None})
        return rows, missing, is_team

    def save(self, changed):
        """changed is {name of the assignment: rows}"""
        paths = [f"{self.name}/{name}.tsv" for name in changed]
        for path, rows in zip(paths, changed.values()):
            write_file(os.path.join(self.directory, path), self.store.serialize_students_tsv(rows))
        # only these. gh-class-sak uses the same copy, and somebody can be working on something else in it
        self.store.commit_paths_and_push(self.directory, paths, "uncanvas-sak sync", repo.token())


def sync_records(course, dryrun):
    """Add the students to the assignments that are handed in"""
    from gh_class_sak.github_api import github_safe_name
    assignments = [a for a in course.get_assignments() if a.published and HANDED_IN.intersection(a.submission_types)]
    if not assignments:
        return
    records = Records(course)
    if not records.open():
        info(f"students can hand in {len(assignments)} assignments with GitHub, but gh-class-sak doesn't know the course yet. "
             f'tell it with: gh-class-sak course init "{course.name}" --org {records.org}')
        return
    students = list(course.gradebook.students().values())
    changed = {}
    for assignment in assignments:
        name = records.find(assignment) or github_safe_name(assignment.name).lower()
        rows, missing, is_team = records.add(name, students)
        if missing and is_team:
            warn(f"not in a team for {name}: {', '.join(person.id for person in missing)}")
        elif missing:
            info(f"{'would add' if dryrun else 'adding'} {len(missing)} students to {name} in the records of gh-class-sak")
        if rows != records.data["assignments"].get(name, []):
            changed[name] = rows
    unknown = [person.id for person in students if not person.github]
    if unknown:
        warn(f"these students can't get a repo before their GitHub account is in the Roster: {', '.join(unknown)}")
    if changed and not dryrun:
        records.save(changed)
        info(f"make the repos with: gh-class-sak sync {records.name} --org {records.org} --apply")
