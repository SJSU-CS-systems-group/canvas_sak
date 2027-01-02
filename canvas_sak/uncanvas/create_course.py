import base64
import datetime
import json
import os
from importlib.metadata import distribution
from zoneinfo import available_timezones

import click

from canvas_sak.core import info, warn
from canvas_sak.uncanvas import repo
from canvas_sak.uncanvas.course import Course, CourseError, new_course, read_yaml, write_file
from canvas_sak.uncanvas.repo import GitHubError

README = """# {name}

this is the course that `uncanvas-sak` works on. the web site is {site}

- **the web site is public.** what is not published yet, or not available yet, is only here
- there is a file for each page and assignment. it starts with its settings, and then has its html. you can change
  them here, and the web site follows a few minutes later
- `modules.yml` has the modules, `rubrics.yml` the rubrics, and `course.yml` the settings of the course
- don't put grades, names of students, or answers to quizzes here
- keep this repo private
"""


def this_version():
    """Return what pip has to install to get this version, or None if it is only on this computer"""
    source = distribution("canvas-sak").read_text("direct_url.json")
    if source is None:  # it is from PyPI
        return "canvas-sak[site]"
    source = json.loads(source)
    version = source.get("vcs_info")
    return f"canvas-sak[site] @ {version['vcs']}+{source['url']}@{version['commit_id']}" if version else None


def local_time_zone():
    name = os.environ.get("TZ") or os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    return name if name in available_timezones() else None


def get_or_none(path):
    try:
        return repo.call("GET", path)
    except GitHubError as e:
        if e.status in (404, 409):  # 409 is an empty repo
            return None
        raise


def check(org, full_name):
    """Return the repo, or None if there is none yet. stops if it can't be used for a course"""
    try:
        plan = (repo.call("GET", f"/orgs/{org}").get("plan") or {}).get("name")
    except GitHubError as e:
        if e.status == 404:
            raise CourseError(f"there is no organization {org} on GitHub, or you are not in it")
        raise
    if plan == "free":
        raise CourseError(f"{org} has the free plan, which can't have a web site for a private repo. "
                          "teachers get the team plan for free from https://github.com/education")
    if repo.missing_scopes():
        raise CourseError(repo.missing_scopes())
    there = get_or_none(f"/repos/{full_name}")
    if there and not there["private"]:
        raise CourseError(f"{full_name} is public, so everybody could see what is not published yet")
    if there and get_or_none(f"/repos/{full_name}/commits?per_page=1"):
        file = get_or_none(f"/repos/{full_name}/contents/course.yml")
        if not file:
            raise CourseError(f"{full_name} is there already, and is something else. use another --repo")
        text = base64.b64decode(file["content"]).decode("utf-8", "replace")
        repo.check_original(Course(settings=read_yaml(text, "course.yml")), there["id"], full_name)
    return there


@click.command("create-course")
@click.argument("name")
@click.option("--org", required=True, help="the organization on GitHub that has the repo of the course")
@click.option("--repo", "repo_name", help="name of the repo. it is also in the address of the web site  [default: from NAME]")
@click.option("--start", type=click.DateTime(["%Y-%m-%d"]), help="first day of the course")
@click.option("--end", type=click.DateTime(["%Y-%m-%d"]), help="last day of the course")
@click.option("--time-zone", help="for example America/Los_Angeles  [default: the one of this computer]")
@click.option("--section", "sections", multiple=True, help="name of a section. can be used more than once")
@click.option("--install", help="what pip installs to build the web site, such as canvas-sak[site]==1.11.0  "
              "[default: canvas-sak[site], or the commit that you have]")
@click.option("--dryrun/--no-dryrun", default=True, show_default=True, help="only show what would happen")
def create_course(name, org, repo_name, start, end, time_zone, sections, install, dryrun):
    """make a course: a private repo on GitHub, and its public web site.

    if something goes wrong run it again. it continues where it stopped."""
    from gh_class_sak.github_api import github_safe_name
    time_zone = time_zone or local_time_zone()
    if not time_zone:
        raise click.UsageError("the time zone of this computer is not known. use --time-zone")
    if time_zone not in available_timezones():
        raise click.UsageError(f"{time_zone} is not a time zone. they look like America/Los_Angeles")
    install = install or this_version()
    if not install:
        raise click.UsageError("this version of canvas-sak is only on this computer, so GitHub can't install it to build "
                               "the web site. say where to get it with --install")
    if start and end and end < start:
        raise click.UsageError("the course ends before it starts")
    if end:
        end += datetime.timedelta(days=1, seconds=-1)
    full_name = f"{org}/{github_safe_name(repo_name or name).lower()}"

    there = check(org, full_name)
    public = "the web site is public: everybody can see what is published"
    if dryrun:
        info(f"would {'continue with' if there else 'create'} the private repo {full_name}, and make a web site for {name}. {public}")
        return

    if not there:
        there = repo.call("POST", f"/orgs/{org}/repos", {
            "name": full_name.partition("/")[2], "description": name, "private": True, "has_wiki": False, "has_projects": False})
        info(f"created the repo {full_name}")
    if repo.TOPIC not in there["topics"]:
        repo.call("PUT", f"/repos/{full_name}/topics", {"names": [*there["topics"], repo.TOPIC]})

    checkout = repo.Checkout(there["id"], full_name, there["clone_url"], there["default_branch"])
    directory = checkout.open()
    if not os.path.exists(os.path.join(directory, "course.yml")):
        dates = {key: date and date.isoformat() for key, date in (("start_at", start), ("end_at", end))}
        new_course(directory, there["id"], name, None, time_zone, sections=sections, **dates)
        course = Course(directory)
        for key in dates:  # as the other dates
            if hasattr(course, key):
                course.settings[key] = getattr(course, key)
        course.save_settings()
        write_file(os.path.join(directory, ".gitattributes"), "* -text\n")  # git must not change the line ends
        checkout.push("uncanvas-sak create-course")

    course = Course(directory)
    # the first run of the workflow needs the web site, so the workflow comes last
    pages = get_or_none(f"/repos/{full_name}/pages") or repo.call("POST", f"/repos/{full_name}/pages", {"build_type": "workflow"})
    if not os.path.exists(os.path.join(directory, repo.WORKFLOW)):
        course.settings["site"] = pages["html_url"]
        course.save_settings()
        write_file(os.path.join(directory, "README.md"), README.format(name=course.name, site=pages["html_url"]))
        checkout.set_site_version(course, install)
        checkout.push("uncanvas-sak create-course")
    info(f"{course.name} is ready. {pages['html_url']} is there in a few minutes")
    if not course.settings.get("gradebook"):
        info("the gradebook and the calendar are made with: uncanvas-sak sync")
    warn(public)
