from canvas_sak.core import *
from canvas_sak.uncanvas.course import CourseError
from canvas_sak.uncanvas.due_calendar import create_calendar, update_calendar
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.student_sheets import StudentSheets


def check_private(gradebook):
    """the grades are only for the user, and who they share the gradebook with"""
    for permission in gradebook.call("who_can_see", gradebook.id):
        if permission["type"] in ("anyone", "domain"):
            who = "everybody with the link" if permission["type"] == "anyone" else f"everybody at {permission.get('domain')}"
            raise CourseError(f"{who} can see the gradebook. change that first, with Share in {gradebook.url}")


def remember(course, name, id, delete):
    """Keep the id of something new at Google in the repo"""
    try:
        course.settings[name] = id
        course.save_settings()
        course.checkout.save(course, "uncanvas-sak sync")
    except BaseException:  # nobody would find it again
        delete(id)
        raise


def sync_gradebook(gradebook, dryrun):
    check_private(gradebook)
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
    if not dryrun:
        gradebook.send(tables)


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
        remember(course, "gradebook", gradebook.create(), lambda id: gradebook.call("delete_file", id))
        info(f"made the gradebook: {gradebook.url}")
    if gradebook.id:
        sync_gradebook(gradebook, dryrun)
        StudentSheets(gradebook).sync(share, dryrun)
    # comes last, because grades don't need it
    if not course.settings.get("calendar") and dryrun:
        info(f"would make a calendar for {course.name} that everybody can see")
    elif not course.settings.get("calendar"):
        remember(course, "calendar", create_calendar(course), lambda id: google.connect(["calendar"]).delete_calendar(id))
        info("made the calendar. the web site has a link to it in a few minutes")
    update_calendar(course, dryrun)
    if dryrun:
        dryrun_warn()
