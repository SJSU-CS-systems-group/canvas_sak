"""What students hand in: each assignment that is handed in online has a Google form, and their answers are in it"""

import collections
import functools
import re
from types import SimpleNamespace

from canvas_sak.core import despace, info, safe_filename, unique_name, warn
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import LINK, QUESTIONS, CourseError, latest, online_types, parse_utc, until
from canvas_sak.uncanvas.student_sheets import overrides_for

DESCRIPTION = ("sign in with the email address that your instructor has for you, or nobody can see that it is from you. you can "
               "hand in more than once: the last one before the deadline counts.")
# a program can't make a question for files, but it can copy a form that has one. that form is the same for all courses
TEMPLATE, COPY = {"uncanvas_form": "template"}, {"uncanvas_form": "copy"}
contents = {}  # url of something that was handed in: a function that returns what is in it


def check_types(assignment, form, connected):
    """Warn if the submission types were changed after the form was made, and it doesn't have the questions for them"""
    new = set(online_types(assignment)).difference(form["types"])
    if not new:
        return
    asked = connected().read_questions(form["id"]).values()  # maybe somebody already added them
    if "online_upload" in new and any(question.is_file for question in asked):
        new.remove("online_upload")
    missing = {"type File upload" if type == "online_upload" and connected().allows("uploads") else f"title {QUESTIONS[type][0]}"
               for type in new}.difference(f"title {question.title}" for question in asked)
    if missing:
        warn(f"the form to hand in {assignment.name} needs a question with the {', and one with the '.join(sorted(missing))}. add it "
             f"in {google.edit_url(form['id'])}, and check there which ones are required")


def find_template(client, dryrun):
    """Return the id of the form that is copied for files, or None if somebody has to add the question to it first"""
    templates = [file["id"] for file in client.find_files(TEMPLATE)]
    for id in templates:
        if any(question.is_file for question in client.read_questions(id).values()):
            return id
    if dryrun and not templates:
        info("would make a template for the forms that take files")
        return None
    if templates:
        id = templates[0]
    else:
        id = client.create_form("uncanvas-sak template for files")
        try:
            client.set_form_state(id, False, False)  # a new form is open
            client.hide_form(id)
            client.set_properties(id, TEMPLATE)
        except BaseException:
            client.discard_form(id)
            raise
    warn("assignments where students hand in files have no form yet, because a program can't make a question for files. open "
         f"{google.edit_url(id)}, add a question of the type File upload, and choose how many files it takes. then run this again. you "
         "only have to do that once, for all of your courses")
    return None


def sync_forms(course, dryrun, remember):
    """Make the forms that are missing. remember saves a setting of the course, or else calls a function"""
    forms = course.settings.get("forms") or {}
    connected = functools.lru_cache(None)(lambda: google.connect(["files"]))
    wanted = [a for a in course.get_assignments() if a.published and online_types(a) and not a.quiz_id]
    for a in wanted:
        if a.id in forms:
            check_types(a, forms[a.id], connected)
    missing = [a for a in wanted if a.id not in forms]
    template = None
    # without that login nobody could download the files, so these forms ask for a link
    if any("online_upload" in a.submission_types for a in missing) and connected().allows("uploads"):
        template = find_template(connected(), dryrun)
        if not template:
            missing = [a for a in missing if "online_upload" not in a.submission_types]
    for a in missing:
        info(f"{'would make' if dryrun else 'making'} a form to hand in {a.name}")
    if dryrun or not missing:
        return
    client, made = connected(), {}

    def delete():
        for form in made.values():
            client.discard_form(form["id"])
    try:
        for a in missing:
            types = online_types(a)
            takes_files = template and "online_upload" in types
            questions = sorted({QUESTIONS[type] for type in types if not (takes_files and type == "online_upload")})
            id, url = client.create_submission_form(f"{course.name}: {a.name}", DESCRIPTION, questions,
                                                    template if takes_files else None, COPY)
            made[a.id] = {"id": id, "url": url, "types": types}
    except BaseException:
        delete()
        raise
    remember(course, "forms", {**forms, **made}, delete)


def deadline(assignment, person):
    """Return when a student could hand in something for the last time, or None for never: the latest one of their sections
    that have their own dates, or else the general one"""
    ends = []
    for dates in [o for o in overrides_for(assignment, person) if "due_at" in o or "lock_at" in o] or [{}]:
        ends.append(until(assignment, dates) or dates.get("due_at", assignment.due_at))
    return latest(ends)


def parse_time(time):
    """Return the time of a response in a form that can be compared. Google has more digits of a second than python reads"""
    seconds, _, part = time.rstrip("Z").partition(".")
    return parse_utc(f"{seconds}Z"), float(f"0.{part or 0}")


def handed_in(assignment):
    """Return {email: [attachment]} with the last answers of each student before their deadline"""
    form = assignment.form
    if not form:
        raise CourseError(f"there is no form to hand in {assignment.name}. uncanvas-sak sync makes one if it is published, and its "
                          f"submission type is one of {', '.join(QUESTIONS)}")
    try:
        client = google.connect(["files"])
        questions = client.read_questions(form["id"])
        responses = client.read_responses(form["id"])
        if any("fileUploadAnswers" in answer for response in responses for answer in response.get("answers", {}).values()):
            client = google.connect(["files", "uploads"])
    except google.GoogleError as e:
        if e.status == 404:
            raise CourseError(f"the form to hand in {assignment.name} is gone. if it is in the trash of your Google Drive, restore it")
        raise
    last = {}
    for email, given in counting_responses(assignment, responses).items():
        for response in given:  # one that is empty must not replace another
            last[email] = attachments(client, form, questions, response) or last.get(email, [])
    return last


def counting_responses(assignment, responses):
    """Return {email: [responses]} with what the students answered before their deadline, and the last one at the end"""
    students = assignment.course.gradebook.students()
    found, late, unknown = {}, set(), set()
    for response in sorted(responses, key=lambda response: parse_time(response["lastSubmittedTime"])):
        email = response.get("respondentEmail", "").lower()
        if email not in students:
            unknown.add(email or "somebody without an email")
            continue
        end = deadline(assignment, students[email])
        if end and parse_time(response["lastSubmittedTime"]) > (parse_utc(end), 0):
            late.add(email)
        else:
            found.setdefault(email, []).append(response)
    if late:
        warn(f"{assignment.name} was handed in after the deadline, which doesn't count: {', '.join(sorted(late))}")
    if unknown:
        warn(f"{assignment.name} was handed in by who is not in the Roster as students: {', '.join(sorted(unknown))}")
    return found


def attachments(client, form, questions, response):
    found, used = [], set()

    def add(name, url, read, is_typed=False):
        contents[url] = read
        found.append(SimpleNamespace(filename=name, url=url, is_typed=is_typed))
    answers = response.get("answers", {})
    for id in [*questions, *(id for id in answers if id not in questions)]:  # the others were deleted
        for answer in answers.get(id, {}).get("textAnswers", {}).get("answers", []):
            text = answer.get("value", "")
            if text.strip():
                is_link = id in questions and questions[id].title == LINK
                name = unique_name("link.txt" if is_link else "answer.txt", used)
                add(name, f"{form['url']}#{response['responseId']}/{name}", text.encode, not is_link)
        for answer in answers.get(id, {}).get("fileUploadAnswers", {}).get("answers", []):
            name = unique_name(original_name(answer), used)
            add(name, f"https://drive.google.com/file/d/{answer['fileId']}/view", functools.partial(download, client, name, answer))
    return found


def original_name(answer):
    """Google puts the name of the student at the end: main - Ann Ames.c"""
    name = re.sub(r"^(.+) - .*?(\.[^.\s]+)?$", lambda m: m[1] + (m[2] or ""), answer["fileName"])
    return safe_filename(name) + (".pdf" if answer["mimeType"].startswith("application/vnd.google-apps.") else "")


def download(client, name, answer):
    try:
        return client.download(answer["fileId"], answer["mimeType"])
    except google.GoogleError as e:
        if e.status not in (400, 403, 404):
            raise
        warn(f"could not download {name}: {e.message}")  # the other files are still good
        return None


def fetch_submissions(assignment):
    """Return what download-submissions needs"""
    names = {id: person.name for id, person in assignment.course.gradebook.students().items()}
    directories = collections.Counter(despace(name).lower() for name in names.values())
    return [{"name": f"{names[s.user_id]} {s.user_id}" if directories[despace(names[s.user_id]).lower()] > 1 else names[s.user_id],
             "attachments": [{"url": a.url, "displayName": a.filename} for a in s.attachments],
             "comments": [{"comment": comment["comment"], "attachments": []} for comment in s.submission_comments]}
            for s in assignment.get_submissions()]


def fetch_attachment(url):
    return contents[url]()
