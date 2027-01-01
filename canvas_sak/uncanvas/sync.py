from canvas_sak.core import *
from canvas_sak.uncanvas.course import CourseError


def check_private(course):
    """the grades are only for the user, and who they share the gradebook with"""
    for permission in course.gradebook.call("who_can_see", course.gradebook.id):
        if permission["type"] in ("anyone", "domain"):
            who = "everybody with the link" if permission["type"] == "anyone" else f"everybody at {permission.get('domain')}"
            raise CourseError(f"{who} can see the gradebook. change that first, with Share in {course.gradebook.url}")


@click.command("sync")
@click.argument("course")
@click.option("--dryrun/--no-dryrun", default=True, show_default=True, help="only show what would happen")
def sync(course, dryrun):
    """update the gradebook from the course and the roster, or make it if there is none yet.

    the gradebook is a Google sheet that only you can see. the students are in its Roster tab: add them there, and run
    this again. it is safe to run it as often as you want."""
    course = get_course(get_canvas_object(), course, is_active=False)
    gradebook = course.gradebook
    if not gradebook.id:
        if dryrun:
            info(f"would make a gradebook for {course.name}")
            return dryrun_warn()
        try:
            gradebook.create()
            course.save_settings()
            course.checkout.save(course, "uncanvas-sak sync")
        except BaseException:
            if gradebook.id:  # nobody would find it again
                gradebook.call("delete_file", gradebook.id)
            raise
        info(f"made the gradebook: {gradebook.url}")
    check_private(course)
    tables = gradebook.load()
    new = gradebook.lay_out(tables)
    if new:
        info(f"{'would update' if dryrun else 'updating'} the gradebook: {new[0]} new students, {new[1]} new assignments")
    else:
        info("the gradebook is up to date")
    if not gradebook.students(tables):
        warn(f"there are no students yet. add them to the Roster in {gradebook.url}, and run this again")
    if dryrun:
        return dryrun_warn()
    gradebook.send(tables)
