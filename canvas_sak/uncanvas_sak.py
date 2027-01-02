"""uncanvas-sak: the commands of canvas-sak for courses on GitHub and Google"""

import sys
from importlib.metadata import version

import click

import canvas_sak.core
from canvas_sak.commands import *
from canvas_sak.host import use_host
from canvas_sak.uncanvas.setup import check_setup


class Uncanvas:
    """Has a method for every one of host.host_calls"""
    check_setup = staticmethod(check_setup)

    def __init__(self):
        self.client = None

    def get_canvas_object(self):
        from canvas_sak.uncanvas.repo import Client
        self.client = self.client or Client()
        return self.client

    def is_changed(self):
        return bool(self.client and self.client.changed())

    def save(self, command):
        if self.client:
            self.client.save(f"uncanvas-sak {command}")

    @staticmethod
    def update_rubric(course, rubric_id, body):
        course.save_rubric(course.get_rubric(rubric_id), body)

    @staticmethod
    def fetch_group_scores(canvas, course):  # canvas-sak needs the parameter canvas, this does not
        return course.gradebook.group_scores()

    @staticmethod
    def fetch_submissions(canvas, assignment):  # canvas-sak needs the parameter canvas, this does not
        from canvas_sak.uncanvas.submissions import fetch_submissions
        return fetch_submissions(assignment)

    @staticmethod
    def fetch_attachment(url):
        from canvas_sak.uncanvas.submissions import fetch_attachment
        return fetch_attachment(url)

    @staticmethod
    def upload_comment_file(submission, path):
        # not sys.exit, because then what the command did before is saved
        from canvas_sak.uncanvas.course import CourseError
        raise CourseError("uncanvas-sak can't attach files to a comment. put a link to it in --message")

    @staticmethod
    def delete_comment(submission, comment_id):
        submission.gradebook.delete_comment(submission.user_id, submission.assignment_id, comment_id)

    @staticmethod
    def import_qti(course, qti_file, wait, poll_interval):  # wait and poll_interval are only for compatibility with canvas
        from canvas_sak.uncanvas.quizzes import import_quizzes
        from canvas_sak.uncanvas.sync import remember
        import_quizzes(course, qti_file, remember)

    @staticmethod
    def ignore_todo_item(item):
        from canvas_sak.uncanvas.gradebook import ignore_todo_item
        ignore_todo_item(item)

    @staticmethod
    def web_site():
        """the links in the content that look like canvas only work for the course itself"""
        from canvas_sak.uncanvas.site import BASE
        return BASE, {}


class Program(click.Group):
    """The command line. host is an Uncanvas"""
    host = None

    def invoke(self, context):
        try:
            result = super().invoke(context)
        except (SystemExit, click.exceptions.Exit):
            # a command that exits by itself keeps what it did, as in canvas
            self.host.save(context.invoked_subcommand)
            raise
        except BaseException:
            if self.host.is_changed():
                canvas_sak.core.error("it did not finish, so nothing was saved")
            raise
        self.host.save(context.invoked_subcommand)
        return result


def make_program(host):
    """Return the command line: the one of canvas-sak, and what canvas does by itself"""
    from canvas_sak.uncanvas.build_site import build_site
    from canvas_sak.uncanvas.create_course import create_course
    from canvas_sak.uncanvas.sync import sync
    original = canvas_sak.core.canvas_sak
    commands = {**{command.name: command for command in (build_site, create_course, sync)}, **original.commands}
    program = Program("uncanvas-sak", commands, callback=original.callback, help=original.help,
                      params=[param for param in original.params if param.name != "version"])
    program.host = host
    return click.version_option(version=version("canvas-sak"), prog_name="uncanvas-sak")(program)


def main():
    host = Uncanvas()
    use_host(host)
    try:
        program = make_program(host)
    except ImportError as e:
        canvas_sak.core.error(f"{e.name} is missing. install it with: pip install 'canvas-sak[uncanvas]'")
        sys.exit(2)
    program(prog_name="uncanvas-sak")


if __name__ == "__main__":
    main()
