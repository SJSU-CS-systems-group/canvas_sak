import re

from canvas_sak.core import *
from canvas_sak.uncanvas.create_course import this_version
from canvas_sak.uncanvas.discussions import sync_discussions
from canvas_sak.uncanvas.due_calendar import create_calendar, update_calendar
from canvas_sak.uncanvas import google, repo
from canvas_sak.uncanvas.quiz_scores import sync_scores
from canvas_sak.uncanvas.quizzes import sync_quizzes
from canvas_sak.uncanvas.student_sheets import StudentSheets
from canvas_sak.uncanvas.submissions import sync_forms

PROJECT = "SJSU-CS-systems-group/canvas_sak"


def commit_of(version):
    """Return the repo on GitHub and the commit of what this_version returns. a release has none. None if it is another thing"""
    if version == "canvas-sak[site]":
        return PROJECT, None
    found = re.fullmatch(r"canvas-sak\[site\] @ git\+https://github\.com/([^/@]+/[^/@]+?)(?:\.git)?/?@([0-9a-f]{40})", version or "")
    return found and found.groups()


def commit_date(name, commit):
    """Return the date, or an empty text if the commit is gone, so that GitHub can't install it"""
    try:
        return repo.call("GET", f"/repos/{name}/commits/{commit}")["commit"]["committer"]["date"]
    except repo.GitHubError as e:
        if e.status in (404, 422):
            return ""
        raise


def is_older(name, commit, other):
    """Return whether a commit is older than another one in the same repo"""
    try:
        status = repo.call("GET", f"/repos/{name}/compare/{other}...{commit}")["status"]
    except repo.GitHubError as e:
        if e.status != 404:
            raise
        status = "gone"
    if status in ("diverged", "gone"):  # one is of a branch, which can have been merged as another commit, or is gone
        return commit_date(name, commit) < commit_date(name, other)
    return status == "behind"


def update_site(course, dryrun):
    """Let GitHub build the web site with the version of uncanvas-sak that the user has. what somebody else chose stays: a
    branch, or another repo"""
    installed, mine = course.checkout.site_version(), this_version()
    if installed == mine:
        return
    (there_name, there), (name, commit) = commit_of(installed) or (None, None), commit_of(mine) or (None, None)
    if not there_name or not name or there_name.lower() != name.lower():
        return
    if there and there == commit:  # the address can be written in more than one way
        return
    # a release has no commit
    if commit and not commit_date(name, commit):
        warn("GitHub doesn't have your version of uncanvas-sak any more, so it can't build the web site with it. update yours")
        return
    if there and commit and is_older(name, commit, there):
        warn("the web site is built with a newer version of uncanvas-sak than yours, so update yours")
        return
    if not dryrun:
        try:
            course.checkout.push_site_version(course, mine, "uncanvas-sak sync")
        except repo.PushError as e:  # not everybody who can change a course can change what GitHub runs
            warn(f"the web site is still built with another version of uncanvas-sak than yours: {e.message}")
            return
    info("would build the web site with your version of uncanvas-sak" if dryrun else
         "the web site is built with your version of uncanvas-sak from now on. that takes a few minutes")


def remember(course, name, value, delete):
    """Keep what is new at Google in the repo: value has its id"""
    before = course.settings.get(name)
    try:
        course.settings[name] = value
        course.save_settings()
        course.checkout.save(course, "uncanvas-sak sync")
    except BaseException:  # nobody would find it again
        course.settings[name] = before
        delete()
        raise


def sync_gradebook(gradebook, dryrun):
    """Return whether it would have to change, in a dryrun"""
    gradebook.check_private()
    tables = gradebook.load()
    new = gradebook.lay_out(tables)
    if new:
        info(f"{'would update' if dryrun else 'updating'} the gradebook: {new[0]} new students, {new[1]} new assignments")
    else:
        info("the gradebook is up to date")
    students = gradebook.students(tables)
    if not students:
        warn(f"there are no students yet. add them to the Roster in {gradebook.url}, and run this again")
    others = gradebook.addresses(tables).difference(students)
    if others:
        warn(f"these have grades or comments, but are not students in the Roster: {', '.join(sorted(others))}. if somebody has "
             "a new address, change it in all of the tabs")
    if dryrun:
        return bool(new)
    gradebook.send(tables)
    return False


@click.command("sync")
@click.argument("course")
@click.option("--share", is_flag=True, help="give each student who has none a sheet with their own grades. "
                                            "Google mails them the link")
@click.option("--group", metavar="ADDRESS", help="the address of the Google group for the discussions and announcements, if the "
                                             "course has none yet")
@click.option("--dryrun/--no-dryrun", default=True, show_default=True, help="only show what would happen")
def sync(course, share, group, dryrun):
    """update what is at Google from the course and the roster, and make what isn't there yet.

    the gradebook is a sheet that only you can see. the students are in its Roster tab: add them there, and run this again.
    the calendar has what is due, and everybody can see it. quizzes open and close when you run this, and their scores get into
    the gradebook. discussions are posted in a Google group when they are available, and it mails the announcements. the web site is
    built with your version of uncanvas-sak.
    it is safe to run this as often as you want."""
    course = get_course(get_canvas_object(), course, is_active=False)
    update_site(course, dryrun)  # comes first, because it works without Google
    sync_quizzes(course, dryrun)  # a mistake in the gradebook must not keep a quiz open
    gradebook = course.gradebook
    if not gradebook.id and dryrun:
        info(f"would make a gradebook for {course.name}")
    elif not gradebook.id:
        id = gradebook.create()
        remember(course, "gradebook", id, lambda: gradebook.call("delete_file", id))
        info(f"made the gradebook: {gradebook.url}")
    if gradebook.id:
        is_outdated = sync_gradebook(gradebook, dryrun)
        is_outdated = sync_scores(course, dryrun) or is_outdated
        StudentSheets(gradebook).sync(share, dryrun, is_outdated)
    sync_forms(course, dryrun, remember)
    # these come last, because grades don't need them
    if not course.settings.get("calendar") and dryrun:
        info(f"would make a calendar for {course.name} that everybody can see")
    elif not course.settings.get("calendar"):
        calendar = create_calendar(course)
        remember(course, "calendar", calendar, lambda: google.connect(["calendar"]).delete_calendar(calendar))
        info("made the calendar. the web site has a link to it in a few minutes")
    update_calendar(course, dryrun)
    sync_discussions(course, group, dryrun, remember)
    if dryrun:
        dryrun_warn()
