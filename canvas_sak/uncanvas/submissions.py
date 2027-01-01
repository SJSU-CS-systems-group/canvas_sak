"""What students hand in: each assignment that is handed in online has a Google form, and their answers are in it"""

from types import SimpleNamespace

from canvas_sak.core import info, warn
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import CourseError, parse_utc
from canvas_sak.uncanvas.student_sheets import date_for

LINK, TEXT = "Link to your work", "Your answer"
# what a form asks for, and whether there is space for more than a line. a program can't make a question for a file
QUESTIONS = {"online_upload": (LINK, False), "online_url": (LINK, False), "online_text_entry": (TEXT, True)}
DESCRIPTION = ("sign in with the email address that your instructor has for you, or nobody can see that it is from you. you can "
               "hand in more than once: the last one before the deadline counts.")
texts = {}  # url of an answer: its content


def questions(assignment):
    return sorted({QUESTIONS[type] for type in assignment.submission_types if type in QUESTIONS})


def connect():
    return google.connect(["files"])


def sync_forms(course, dryrun, remember):
    """Make the forms that are missing. remember saves a setting of the course, or else calls a function"""
    forms = course.settings.get("forms") or {}
    missing = [a for a in course.get_assignments() if a.published and questions(a) and a.id not in forms]
    for assignment in missing:
        info(f"{'would make' if dryrun else 'making'} a form to hand in {assignment.name}")
    if dryrun or not missing:
        return
    client, made = connect(), {}

    def delete():
        for form in made.values():
            client.delete_file(form["id"])
    try:
        for a in missing:
            id, url = client.create_submission_form(f"{course.name}: {a.name}", DESCRIPTION, questions(a))
            made[a.id] = {"id": id, "url": url}
    except BaseException:
        delete()
        raise
    remember(course, "forms", {**forms, **made}, delete)


def deadline(assignment, person):
    """Return when a student could hand in something for the last time, or None. a section can have a later due date than
    the until of the others"""
    due, until = (date_for(assignment, person, name) for name in ("due_at", "lock_at"))
    return max(due, until) if due and until else until or due


def parse_time(time):
    """Return the time of a response in a form that can be compared. Google has more digits of a second than python reads"""
    seconds, _, part = time.rstrip("Z").partition(".")
    return parse_utc(f"{seconds}Z"), float(f"0.{part or 0}")


def handed_in(assignment):
    """Return {email: [attachment]} with the last answers of each student before their deadline"""
    form = (assignment.course.settings.get("forms") or {}).get(assignment.id)
    if not form:
        raise CourseError(f"there is no form to hand in {assignment.name}. uncanvas-sak sync makes one if it is published, and its "
                          f"submission type is one of {', '.join(QUESTIONS)}")
    try:
        titles, responses = connect().read_form(form["id"])
    except google.GoogleError as e:
        if e.status == 404:
            raise CourseError(f"the form to hand in {assignment.name} is gone. if it is in the trash of your Google Drive, restore it")
        raise
    students = assignment.course.gradebook.students()
    last, late, unknown = {}, set(), set()
    for response in sorted(responses, key=lambda response: parse_time(response["lastSubmittedTime"])):
        email = response.get("respondentEmail", "").lower()
        if email not in students:
            unknown.add(email or "somebody without an email")
            continue
        end = deadline(assignment, students[email])
        if end and parse_time(response["lastSubmittedTime"]) > (parse_utc(end), 0):
            late.add(email)
        else:
            last[email] = response
    if late:
        warn(f"{assignment.name} was handed in after the deadline, which doesn't count: {', '.join(sorted(late))}")
    if unknown:
        warn(f"{assignment.name} was handed in by who is not in the Roster as students: {', '.join(sorted(unknown))}")
    return {email: attachments(form, titles, response) for email, response in last.items()}


def attachments(form, titles, response):
    """titles are the questions of the form: {id: title}"""
    found = []
    answers = response.get("answers", {})
    for id, title in titles.items():
        for answer in answers.get(id, {}).get("textAnswers", {}).get("answers", []):
            url = f"{form['url']}#{response['responseId']}/{id}"
            texts[url] = answer["value"].encode()
            found.append(SimpleNamespace(filename=f"{'link' if title == LINK else 'answer'}.txt", url=url, is_typed=title != LINK))
        for answer in answers.get(id, {}).get("fileUploadAnswers", {}).get("answers", []):
            warn(f"uncanvas-sak can't download files yet: {answer.get('fileName')} of {response.get('respondentEmail')}")
    return found


def fetch_submissions(assignment):
    """Return what download-submissions needs"""
    names = {id: person.name for id, person in assignment.course.gradebook.students().items()}
    several = {name for name in names.values() if list(names.values()).count(name) > 1}
    return [{"name": f"{names[s.user_id]} {s.user_id}" if names[s.user_id] in several else names[s.user_id],
             "attachments": [{"url": a.url, "displayName": a.filename} for a in s.attachments],
             "comments": [{"comment": comment["comment"], "attachments": []} for comment in s.submission_comments]}
            for s in assignment.get_submissions()]


def fetch_attachment(url):
    return texts[url]
