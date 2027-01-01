"""What students hand in: the repos that gh-class-sak makes for them.

gh-class-sak keeps its records in the repo classroom-meta of an org: a directory for each course, and in it a file for
each assignment, with the students and their repos. uncanvas-sak adds the students of the gradebook, and gh-class-sak
makes the repos."""

import os
import re
from types import SimpleNamespace

import requests

try:
    from github import GithubException
except ImportError:  # without canvas-sak[uncanvas]. Records says so
    GithubException = None

from canvas_sak.core import error, info, warn
from canvas_sak.uncanvas import repo
from canvas_sak.uncanvas.course import CourseError, now, parse_utc, write_file
from canvas_sak.uncanvas.student_sheets import date_for

HANDED_IN = {"online_upload", "online_url", "online_text_entry"}


def simple(name):
    """Lab 1, lab-1, and lab1 are the same assignment"""
    from gh_class_sak.github_api import github_safe_name
    return re.sub(r"[\W_]", "", github_safe_name(name).lower())


def is_handed_in(assignment):
    return bool(HANDED_IN.intersection(assignment.submission_types))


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
            there = repo.call("GET", f"/repos/{self.org}/{self.store.META_REPO_NAME}")
        except repo.GitHubError as e:
            if e.status == 404:
                return False
            raise
        if not there["private"]:
            raise CourseError(f"{self.org}/{self.store.META_REPO_NAME} is public, so everybody could see who is in the course. "
                              "make it private first")
        try:
            self.directory = self.store.checkout_meta(there["clone_url"], self.org, repo.token())
            self.data = self.store.load_classroom(self.directory, self.name)
        except (RuntimeError, ValueError, self.store.ConfigParserError) as e:
            raise CourseError(f"the records of gh-class-sak for {self.name} in {self.org} can't be read: {e}")
        return self.data is not None

    @property
    def advice(self):
        """what to do if there are none"""
        return ("gh-class-sak doesn't know the course yet. tell it with: "
                f'gh-class-sak course init "{self.course.name}" --org {self.org} --apply')

    def find(self, assignment):
        """Return the name that an assignment has there, or None"""
        for other in self.course.get_assignments():
            if other.id != assignment.id and is_handed_in(other) and simple(other.name) == simple(assignment.name):
                raise CourseError(f"{' and '.join(sorted((assignment.name, other.name)))} would have the same repos, because their names "
                                  "are too similar for GitHub. change one of them")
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
        # gh-class-sak uses the same copy, and somebody can be working on something else in it. only what is staged would
        # be pushed too
        staged = repo.git(self.directory, "diff", "--cached", "--name-only").split("\n")
        if any(staged):
            raise CourseError(f"somebody is about to commit {', '.join(filter(None, staged))} in {self.directory}. do that first, "
                              "or take it back with: git reset")
        paths = [f"{self.name}/{name}.tsv" for name in changed]
        for path, rows in zip(paths, changed.values()):
            write_file(os.path.join(self.directory, path), self.store.serialize_students_tsv(rows))
        self.store.commit_paths_and_push(self.directory, paths, "uncanvas-sak sync", repo.token())


def sync_records(course, dryrun):
    """Add the students to the assignments that are handed in"""
    from gh_class_sak.github_api import github_safe_name
    assignments = [a for a in course.get_assignments() if a.published and is_handed_in(a)]
    if not assignments:
        return
    records = Records(course)
    if not records.open():
        info(f"students can hand in {len(assignments)} assignments with GitHub, but {records.advice}")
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


def find_repo(id):
    """Return the repo with an id, whatever its name is now, or None"""
    from gh_class_sak.core import get_github
    try:
        return get_github().get_repo(id)
    except GithubException as e:
        if e.status == 404:
            return None
        raise CourseError(f"GitHub: {e}")


def commit_at(student_repo, when):
    """Return the commit that a repo had at a time, or None"""
    from gh_class_sak.github_api import pushed_before
    try:
        pushed = pushed_before(student_repo, when)
        if pushed:
            return pushed[0] or None
        commit = next(iter(student_repo.get_commits(until=when)), None)
    except RuntimeError as e:
        raise CourseError(f"{student_repo.full_name}: {e}")
    except GithubException as e:
        if e.status == 409:  # it is empty
            return None
        raise CourseError(f"{student_repo.full_name}: {e}")
    if commit:
        warn(f"GitHub doesn't know when somebody pushed to {student_repo.full_name}, so it is the last commit with a date before "
             "the deadline. students can change that date")
    return commit and commit.sha


def deadline(assignment, people):
    """Return when people could hand in something for the last time, or None. in a team the one with the most time counts"""
    dates = [date_for(assignment, person, "lock_at") or date_for(assignment, person, "due_at") for person in people]
    return max(dates) if all(dates) else None


def handed_in(assignment):
    """Return {email: [attachment]} of who handed in something: their repo as it was at the deadline"""
    records = Records(assignment.course)
    if not records.open():
        raise CourseError(records.advice)
    name = records.find(assignment)
    if not name:
        raise CourseError(f"gh-class-sak has no repos for {assignment.name}. it has: "
                          f"{', '.join(records.data['assignments']) or 'nothing'}")
    teams = {}
    for person in assignment.course.gradebook.students().values():
        there = records.place(records.data["assignments"][name], person)
        if there and there[0]["repo_id"]:
            teams.setdefault(there[0]["repo_id"], (there[0]["name"], []))[1].append(person)
    found = {}
    for id, (row, people) in teams.items():
        student_repo = find_repo(id)
        if not student_repo:
            warn(f"the repo of {row} is gone")
            continue
        date = deadline(assignment, people)
        sha = commit_at(student_repo, parse_utc(date) if date else now())
        if sha:
            for person in people:
                found[person.id] = [SimpleNamespace(filename=f"{student_repo.name}.zip", url=f"{student_repo.url}/zipball/{sha}")]
    return found


def fetch_submissions(assignment):
    """Return what download-submissions needs"""
    names = {id: person.name for id, person in assignment.course.gradebook.students().items()}
    several = {name for name in names.values() if list(names.values()).count(name) > 1}
    return [{"name": f"{names[s.user_id]} {s.user_id}" if names[s.user_id] in several else names[s.user_id],
             "attachments": [{"url": a.url, "displayName": a.filename} for a in s.attachments],
             "comments": [{"comment": comment["comment"], "attachments": []} for comment in s.submission_comments]}
            for s in assignment.get_submissions()]


def fetch_attachment(url):
    """Return the content, or None if it can't be fetched"""
    response = requests.get(url, headers={"Authorization": f"Bearer {repo.token()}"}, timeout=300)
    if response.status_code != 200:
        error(f"error {response.status_code} fetching {url}")
        return None
    return response.content


def login():
    """Return the name of the user on GitHub"""
    from gh_class_sak.core import get_github
    return get_github().get_user().login


def post_feedback(course, comments, deleted):
    """Put comments that are saved in the gradebook into an issue in the repo of the student too, so that GitHub tells them.
    comments are [((email, assignment id), text)], and deleted are the deleted_comments of the gradebook"""
    changes = {}
    for email, id, _, _, comment in deleted:
        changes.setdefault((email, int(id)), ([], []))[0].append(comment)
    for key, comment in comments:
        changes.setdefault(key, ([], []))[1].append(comment)
    assignments = {a.id: a for a in course.get_assignments() if is_handed_in(a)}
    changes = {key: change for key, change in changes.items() if key[1] in assignments}
    records = Records(course) if changes else None
    if not records or not records.open():
        return
    students = course.gradebook.students()
    for (email, id), (old, new) in changes.items():
        name = records.find(assignments[id])
        there = name and email in students and records.place(records.data["assignments"][name], students[email])
        # a team would read what is for one of them
        if not there or not there[0]["repo_id"] or len(there[0]["students"]) > 1:
            continue
        try:
            student_repo = find_repo(there[0]["repo_id"])
            if student_repo and student_repo.private:
                write_feedback(student_repo, assignments[id].name, old, new)
            else:
                warn(f"the repo of {there[0]['name']} is {'public' if student_repo else 'gone'}, so the comment is only in the gradebook")
        except GithubException as e:
            raise CourseError(f"{student_repo.full_name}: {e}")


def write_feedback(student_repo, name, old, new):
    me, title = login(), f"Feedback for {name}"
    issue = next((issue for issue in student_repo.get_issues(state="all", creator=me) if issue.title == title), None)
    for comment in issue.get_comments() if issue and old else []:
        if comment.user.login == me and comment.body in old:
            old.remove(comment.body)
            comment.delete()
    if new:
        issue = issue or student_repo.create_issue(title=title, body=f"the comments on {name}. your grade is in your own sheet.")
        for comment in new:
            issue.create_comment(comment)
