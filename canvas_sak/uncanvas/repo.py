"""Courses that are repos on GitHub.

A command works on a checkout of the repo, and it pushes a single new commit when it finishes. If it is
interrupted nothing is pushed, and the next command starts from what is on GitHub.
"""

import datetime
import json
import os
import re
import shutil
import subprocess

import click

from canvas_sak.core import get_courses, info, warn
from canvas_sak.uncanvas import google, mail
from canvas_sak.uncanvas.course import Course, CourseError, parse_utc, read_file, read_yaml, write_file
from canvas_sak.uncanvas.discussions import mail_announcements
from canvas_sak.uncanvas.due_calendar import update_calendar
from canvas_sak.uncanvas.gradebook import todo_items
from canvas_sak.uncanvas.site import dates_that_show_something
from canvas_sak.uncanvas.student_sheets import StudentSheets

try:
    import fcntl
except ImportError:  # windows
    fcntl = None
    import msvcrt

MADE_BY = "# made by uncanvas-sak, which also changes it"
TOPIC = "uncanvas-course"
COURSES = os.path.join(click.get_app_dir("uncanvas-sak"), "courses")
WORKFLOW = ".github/workflows/site.yml"

MISSING = "the libraries for GitHub are missing. install them with: pip install uncanvas-sak"


class GitHubError(CourseError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class PushError(CourseError):
    """GitHub didn't take a change, but what was read from the course is right"""


# GitHub

def token():
    try:
        from gh_class_sak.core import get_token
    except ImportError:
        raise CourseError(MISSING)
    return get_token()


def token_scopes():
    """Return what the token can be used for, or None if GitHub doesn't say it. only known after a call()"""
    from gh_class_sak.core import get_github
    return get_github().oauth_scopes


def missing_scopes():
    """Return what to do if the token can't be used for a course, or None. only known after a call()"""
    scopes = token_scopes()
    missing = [scope for scope in ("repo", "workflow") if scopes is not None and scope not in scopes]
    return scope_advice(",".join(missing)) if missing else None


def scope_advice(scopes):
    return f"GitHub needs your permission to change repos and workflows. give it with: gh auth refresh -h github.com -s {scopes}"


def call(method, path, body=None):
    """Return the content of the answer of GitHub"""
    token()  # it says what to do if there is none
    from gh_class_sak.core import get_github
    from github import GithubException
    try:
        return get_github().requester.requestJsonAndCheck(method, path, input=body)[1]
    except GithubException as e:
        raise GitHubError(f"GitHub: {e.message or e}", e.status)
    except OSError as e:  # the network
        raise GitHubError(f"could not reach GitHub: {e}")


FIELDS = """{ databaseId nameWithOwner isPrivate url viewerPermission defaultBranchRef { name }
              object(expression: "HEAD:course.yml") { ... on Blob { text } } }"""
SEARCH = """query($q: String!, $after: String) { search(type: REPOSITORY, query: $q, first: 100, after: $after) {
            pageInfo { hasNextPage endCursor } nodes { ... on Repository %s } } }""" % FIELDS


def query(body):
    answer = call("POST", "/graphql", body)
    if not answer.get("data"):
        raise GitHubError(f"GitHub: {'; '.join(e.get('message', '') for e in answer.get('errors', [])) or 'no answer'}")
    return answer["data"]


def find_repos():
    """Return the repos of the courses that the user can change"""
    found, after = [], None
    while True:
        search = query({"query": SEARCH, "variables": {"q": f"topic:{TOPIC} fork:true", "after": after}})["search"]
        found += search["nodes"]
        after = search["pageInfo"]["endCursor"]
        if not search["pageInfo"]["hasNextPage"]:
            break
    # it takes a while until the search knows a new repo
    known = {str(repo["databaseId"]) for repo in found}
    names = [name for id, name in checkouts().items() if id not in known]
    if names:
        parts = " ".join(f"r{i}: repository(owner: {json.dumps(name.split('/')[0])}, name: {json.dumps(name.split('/')[1])}) {FIELDS}"
                         for i, name in enumerate(names))
        found += [repo for repo in query({"query": "query { %s }" % parts}).values() if repo]
    return [repo for repo in found if repo.get("object") and repo["viewerPermission"] in ("ADMIN", "MAINTAIN", "WRITE")]


def checkouts():
    """Return {id: name} of the repos that were used on this computer"""
    names = {}
    for id in os.listdir(COURSES) if os.path.isdir(COURSES) else []:
        if not os.path.isdir(os.path.join(COURSES, id)):
            continue
        try:
            url = git(os.path.join(COURSES, id), "remote", "get-url", "origin").strip()
        except CourseError:
            continue
        m = re.search(r"([^/]+/[^/]+?)(\.git)?$", url)
        if m:
            names[id] = m[1]
    return names


def check_original(course, id, name):
    """A copy of a repo has the id of the first course, which is in its links, and the address of its web site"""
    if course.id != id:
        raise CourseError(f"{name} is a copy of another course, which doesn't work. make a new one with create-course, and "
                          "copy the content with download-course-content and upload-course-content")


def find_courses():
    courses = []
    for repo in find_repos():
        if not repo["isPrivate"]:
            warn(f"{repo['nameWithOwner']} is public, so everybody can see what is not published. make it private to use it")
            continue
        checkout = Checkout(repo["databaseId"], repo["nameWithOwner"], repo["url"] + ".git", repo["defaultBranchRef"]["name"])
        try:
            course = Course(settings=read_yaml(repo["object"].get("text") or "", "course.yml"), opened=checkout.open)
            check_original(course, repo["databaseId"], checkout.name)
            course.checkout = checkout
            courses.append(course)
        except CourseError as e:
            warn(f"skipping {repo['nameWithOwner']}: {e.message}")
    return courses


# git

def git(directory, *args):
    """Return the output"""
    try:
        from gh_class_sak.git_ops import auth_env
    except ImportError:
        raise CourseError(MISSING)
    remote = args[0] in ("clone", "fetch", "push")
    try:
        result = subprocess.run(["git", *args], cwd=directory, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", stdin=subprocess.DEVNULL,
                                env={**os.environ, "LC_ALL": "C", **(auth_env(token()) if remote else {})})
    except FileNotFoundError as e:
        raise CourseError("git is not installed" if e.filename == "git" else f"{directory} is not there")
    if result.returncode:
        raise CourseError(f"git {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout


_locks = []


def lock(directory):
    """Keep other uncanvas-saks away from a checkout until this one ends"""
    _locks.append(open(directory + ".lock", "a"))  # with w windows would try to change what is locked
    try:
        if fcntl:
            fcntl.flock(_locks[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            msvcrt.locking(_locks[-1].fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise CourseError("another uncanvas-sak is working on this course. wait until it is done")


def release_locks():
    while _locks:
        _locks.pop().close()


class Checkout:
    """The copy of the repo of a course on this computer. there is nothing in it that has to be kept"""

    def __init__(self, id, name, url, branch):
        self.name = name
        self.url = url
        self.branch = branch
        self.directory = os.path.join(COURSES, str(id))
        self.is_open = False

    def open(self):
        """Make it the same as on GitHub, and return the directory"""
        if not self.is_open:
            os.makedirs(COURSES, exist_ok=True)
            lock(self.directory)
            if not self.update():
                shutil.rmtree(self.directory, ignore_errors=True)
                # a link could go to a file outside of the repo, so git doesn't make them. autocrlf would change the text
                git(COURSES, "clone", "-c", "core.symlinks=false", "-c", "core.autocrlf=false", "--depth", "1", "--",
                    self.url, self.directory)
            links = [entry.partition("\t")[2] for entry in git(self.directory, "ls-files", "-s", "-z").split("\0")
                     if entry.startswith("120000 ")]
            if links:  # GitHub doesn't build the web site with them either
                raise CourseError(f"{links[0]} is a link. a course can only have files")
            self.is_open = True
        return self.directory

    def update(self):
        """Return whether there was a checkout that could be updated"""
        try:
            if os.path.realpath(git(self.directory, "rev-parse", "--show-toplevel").strip()) != os.path.realpath(self.directory):
                return False  # it is broken, and git found another repo around it
            git(self.directory, "rev-parse", "HEAD")
        except CourseError:
            return False
        try:
            git(self.directory, "fetch", "--depth", "1", "--", self.url, self.branch)
        except CourseError as e:
            if "couldn't find remote ref" in e.message:  # there was a first commit, but it was not pushed
                return False
            raise
        git(self.directory, "reset", "--hard", "FETCH_HEAD")
        git(self.directory, "clean", "-ffdx")
        return True

    def is_changed(self):
        # the user can have settings that ignore files, or don't show new ones
        return self.is_open and bool(git(self.directory, "status", "--porcelain", "--ignored", "--untracked-files=normal"))

    def site_version(self):
        """Return what the workflow installs to build the web site, or None if there is none that uncanvas-sak made. it is not
        a setting of the course, because not everybody who can change those can change what GitHub runs"""
        workflow = os.path.join(self.open(), WORKFLOW)
        text = read_file(workflow) if os.path.exists(workflow) else ""
        installs = text.startswith(MADE_BY) and re.search(r'^ +PACKAGE: (".*")\s*$', text, re.MULTILINE)
        try:
            return json.loads(installs[1]) if installs else None
        except ValueError:  # somebody changed it by hand
            return None

    def set_site_version(self, course, install):
        write_file(os.path.join(self.directory, WORKFLOW), site_workflow(course, self.branch, install))

    def push_site_version(self, course, install, message):
        """Push only this change. if GitHub doesn't take it, the next push must not have it"""
        before = git(self.directory, "rev-parse", "HEAD").strip()
        self.set_site_version(course, install)
        try:
            self.save(course, message)
        except PushError:
            git(self.directory, "reset", "--hard", before)
            raise

    def save(self, course, message):
        """Push what was changed. returns whether there was something"""
        if not self.is_changed():
            return False
        if os.path.exists(os.path.join(self.directory, WORKFLOW)):
            installed = self.site_version()
            if installed:
                self.set_site_version(course, installed)  # it also has the dates of the course
            else:
                warn(f"{WORKFLOW} is not the one that uncanvas-sak made, so it is left as it is. what has a date can "
                     "appear late")
        self.push(message)
        return True

    def push(self, message):
        git(self.directory, "add", "-A", "--force")
        try:
            git(self.directory, "config", "user.email")
            identity = []
        except CourseError:  # git doesn't commit without one
            identity = ["-c", "user.name=uncanvas-sak", "-c", "user.email=uncanvas-sak@localhost"]
        subcommand = ["commit", "-q", "-m", message]
        git(self.directory, *identity, *subcommand)
        try:
            git(self.directory, "push", "--", self.url, f"HEAD:refs/heads/{self.branch}")
        except CourseError as e:
            if "fetch first" in e.message or "non-fast-forward" in e.message:
                raise CourseError(f"somebody else changed {self.name} at the same time, so nothing was saved. run it again")
            if "`workflow` scope" in e.message:
                raise PushError(f"nothing was saved. {scope_advice('workflow')}")
            raise PushError(f"nothing was saved. {e.message}")


# the workflow that makes the site

# GitHub can start late, or not at all, mostly at the start of an hour. so it is tried more than once
DELAYS = [datetime.timedelta(minutes=minutes) for minutes in (1, 21, 121)]
MAX_SCHEDULES = 40
# for dates that somebody adds on GitHub: the schedule only changes when uncanvas-sak saves something
DAILY = "37 4 * * *"


def schedules(course):
    """Return the times to build the site, for cron: after each date that shows something"""
    runs = {}
    dates = [parse_utc(date) for date in dates_that_show_something(course) if date]
    for date in dates:
        for delay in DELAYS:
            local = (date + delay).astimezone(course.zone)
            runs.setdefault((local.month, local.hour, local.minute), set()).add(local.day)
    if len(runs) > MAX_SCHEDULES:  # then every half hour of those days
        days = {}
        for (month, _, _), numbers in runs.items():
            days.setdefault(month, set()).update(numbers)
        runs = {(month, "*", minute): numbers for month, numbers in days.items() for minute in (13, 43)}
    return [DAILY] + [f"{minute} {hour} {','.join(map(str, sorted(days)))} {month} *"
                      for (month, hour, minute), days in sorted(runs.items(), key=str)]


def site_workflow(course, branch, install):
    """install is what pip installs to build the site"""
    crons = "".join(f"    - cron: {json.dumps(cron)}\n      timezone: {json.dumps(course.time_zone)}\n" for cron in schedules(course))
    return f"""{MADE_BY}
name: site
on:
  push:
    branches: [{json.dumps(branch)}]
  workflow_dispatch:
  # every day, and when something appears on the site
  schedule:
{crons}
permissions:
  contents: read
  pages: write
  id-token: write

concurrency:
  group: pages
  cancel-in-progress: false

jobs:
  site:
    runs-on: ubuntu-latest
    environment:
      name: github-pages
      url: ${{{{ steps.deploy.outputs.page_url }}}}
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: actions/setup-python@v7
        with:
          python-version: "3.13"
      - run: pip install "$PACKAGE"
        env:
          PACKAGE: {json.dumps(install)}
      - run: python -P -m canvas_sak.uncanvas_sak build-site . _site
      - uses: actions/upload-pages-artifact@v5
        with:
          path: _site
      - id: deploy
        uses: actions/deploy-pages@v5
"""


class Client:
    """What the commands get instead of canvas"""

    def __init__(self):
        self._courses = None

    @property
    def user_id(self):
        """comments have it as their author"""
        return google.connect(["files"]).whoami().lower()

    def get_courses(self, **kwargs):  # kwargs is only for compatibility with canvas
        if self._courses is None:
            self._courses = find_courses()
        return self._courses

    def get_announcements(self, context_codes, start_date, end_date):
        start, end = datetime.datetime.fromisoformat(start_date), datetime.datetime.fromisoformat(end_date)
        return [topic for course in self.get_courses() if f"course_{course.id}" in context_codes
                for topic in reversed(course.get_discussion_topics(only_announcements=True))
                # one that was made by hand has no date
                if not topic.posted_at or start <= parse_utc(topic.posted_at) <= end]

    # group_conversation is only for compatibility with canvas
    def create_conversation(self, recipients, body, subject="", group_conversation=False):
        mail.send(recipients, subject, body)

    def get_conversations(self):
        return mail.conversations(self.get_courses())

    def conversations_batch_update(self, conversation_ids, event):  # event is only for compatibility with canvas
        mail.archive(conversation_ids)

    def get_todo_items(self):
        for course in get_courses(self, "", is_active=True):
            if course.settings.get("gradebook"):
                yield from todo_items(course)
            else:
                warn(f"{course.name} has no gradebook yet, so it is not included. make it with: uncanvas-sak sync")

    def changed(self):
        return [course for course in self._courses or [] if course.checkout.is_changed() or course.gradebook.is_changed()]

    def save(self, message):
        from canvas_sak.uncanvas.sync import remember  # which needs this file
        for course in self.changed():
            if course.checkout.is_changed():
                course.checkout.save(course, message)
                info(f"saved. {course.site} shows it in a few minutes" if course.settings.get("site") else
                     "saved, but there is no web site yet. run create-course again to finish it")
                if course.settings.get("calendar"):
                    self.follow("the calendar", update_calendar, course)
                if course.settings.get("group"):
                    self.follow("the group, which mails the announcements,", mail_announcements, course, remember)
            if course.gradebook.is_changed():
                course.gradebook.save()
                info("saved the gradebook")
                self.follow("some sheets of the students", StudentSheets(course.gradebook).refresh)

    @staticmethod
    def follow(what, update, *args):
        """Update what comes from something that is already saved"""
        try:
            update(*args)
        except click.ClickException as e:
            warn(f"{what} could not be updated: {e.format_message()}. do it later with: uncanvas-sak sync")
