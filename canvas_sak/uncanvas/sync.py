from canvas_sak.core import *
from canvas_sak.uncanvas.due_calendar import create_calendar, update_calendar
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.student_sheets import StudentSheets
from canvas_sak.uncanvas.submissions import sync_forms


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
@click.option("--dryrun/--no-dryrun", default=True, show_default=True, help="only show what would happen")
def sync(course, share, dryrun):
    """update what is at Google from the course and the roster, and make what isn't there yet.

    the gradebook is a sheet that only you can see. the students are in its Roster tab: add them there, and run this again.
    the calendar has what is due, and everybody can see it. it is safe to run this as often as you want."""
    course = get_course(get_canvas_object(), course, is_active=False)
    gradebook = course.gradebook
    if not gradebook.id and dryrun:
        info(f"would make a gradebook for {course.name}")
    elif not gradebook.id:
        id = gradebook.create()
        remember(course, "gradebook", id, lambda: gradebook.call("delete_file", id))
        info(f"made the gradebook: {gradebook.url}")
    if gradebook.id:
        is_outdated = sync_gradebook(gradebook, dryrun)
        StudentSheets(gradebook).sync(share, dryrun, is_outdated)
    sync_forms(course, dryrun, remember)
    # comes last, because grades don't need it
    if not course.settings.get("calendar") and dryrun:
        info(f"would make a calendar for {course.name} that everybody can see")
    elif not course.settings.get("calendar"):
        calendar = create_calendar(course)
        remember(course, "calendar", calendar, lambda: google.connect(["calendar"]).delete_calendar(calendar))
        info("made the calendar. the web site has a link to it in a few minutes")
    update_calendar(course, dryrun)
    if dryrun:
        dryrun_warn()
