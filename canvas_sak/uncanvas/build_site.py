import os

import click

from canvas_sak.core import get_canvas_object, get_course, info, output
from canvas_sak.uncanvas.course import Course, now
from canvas_sak.uncanvas.site import build_site as build


@click.command("build-site")
@click.argument("course_name", metavar="COURSE")
@click.argument("directory", type=click.Path(file_okay=False))
@click.option("--active/--inactive", default=True, help="show only active courses")
def build_site(course_name, directory, active):
    """write the web site of a course to a directory, to look at it.

    it has what the students would see now. COURSE can also be a directory with the files of a course. GitHub runs this
    command to update the web site, so you only need it to look at something before you publish it."""
    if os.path.exists(os.path.join(course_name, "course.yml")):
        course = Course(course_name)
    else:
        course = get_course(get_canvas_object(), course_name, active)
    for message in build(course, directory, now()):
        output(message)
    info(f"open {os.path.join(os.path.abspath(directory), 'index.html')}")
