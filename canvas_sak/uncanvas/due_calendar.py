"""The calendar of a course, with what is due. everybody can see it, as the web site, and it has what is there too"""

import datetime

from canvas_sak.commands.upload_canvas_course import is_plain_assignment
from canvas_sak.core import info, warn
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import CourseError, parse_utc, to_utc

KEY = "uncanvas"  # the private property of an event that says what it is for


def wanted(course):
    """Return {key: event}. a section with its own date has an event too"""
    events = {}
    for assignment in course.get_assignments():
        if not assignment.published:
            continue
        dates = {str(assignment.id): (assignment.name, assignment.due_at)}
        for override in assignment.overrides:
            dates[f"{assignment.id}-{override['id']}"] = f"{assignment.name} [{override['title']}]", override.get("due_at")
        for key, (name, date) in dates.items():
            if date:
                # Google doesn't say whether an event can have no length
                start = parse_utc(date).replace(second=0)
                # quizzes and discussions are not on the web site yet
                events[key] = {"summary": name, "description": assignment.html_url if is_plain_assignment(assignment) else "",
                               "transparency": "transparent",
                               "start": {"dateTime": to_utc(start)},
                               "end": {"dateTime": to_utc(start + datetime.timedelta(minutes=1))},
                               "extendedProperties": {"private": {KEY: key}}}
    return events


def is_same(event, there):
    return all(there.get(name, "") == event[name] for name in ("summary", "description")) and all(
        there[name].get("dateTime") and to_utc(parse_utc(there[name]["dateTime"])) == event[name]["dateTime"]
        for name in ("start", "end"))


def create_calendar(course):
    """Return the id of a new calendar that everybody can see, if the school and the login allow that"""
    client = google.connect(["calendar"])
    id = client.create_calendar(course.name)
    try:
        google.connect(["calendar sharing"]).publish_calendar(id)
    except google.GoogleError as e:
        warn(f"the students can't see the calendar until you share it with them, in its settings at "
             f"https://calendar.google.com: {e}")
    except BaseException:
        client.delete_calendar(id)
        raise
    return id


def update_calendar(course, dryrun=False):
    """Put the dates of the course in its calendar. events that somebody added by hand stay"""
    events = wanted(course)
    client, id = None, course.settings.get("calendar")
    there, extra = {}, []
    if id:
        client = google.connect(["calendar"])
        try:
            found = client.events(id)
        except google.GoogleError as e:
            if e.status == 404:
                raise CourseError("the calendar of the course is gone. remove calendar from course.yml to get a new one")
            raise
        for event in found:
            key = event.get("extendedProperties", {}).get("private", {}).get(KEY)
            if key in events and key not in there:
                there[key] = event
            elif key:
                extra.append(event)
    changed = {key: event for key, event in events.items() if key not in there or not is_same(event, there[key])}
    if changed or extra:
        info(f"{'would update' if dryrun else 'updating'} the calendar: {len(changed)} new or changed dates, {len(extra)} removed")
    if dryrun:
        return
    for key, event in changed.items():
        client.save_event(id, event, there[key]["id"] if key in there else None)
    for event in extra:
        client.delete_event(id, event["id"])
