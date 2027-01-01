"""What students hand in: each assignment that is handed in online has a Google form, and their answers are in it"""

from types import SimpleNamespace

from canvas_sak.core import info, warn
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import LINK, QUESTIONS, CourseError, parse_utc, questions
from canvas_sak.uncanvas.student_sheets import latest, overrides_for

DESCRIPTION = ("sign in with the email address that your instructor has for you, or nobody can see that it is from you. you can "
               "hand in more than once: the last one before the deadline counts.")
texts = {}  # url of an answer: its content


def edit_url(form):
    return f"https://docs.google.com/forms/d/{form}/edit"


def connect():
    return google.connect(["files"])


def sync_forms(course, dryrun, remember):
    """Make the forms that are missing. remember saves a setting of the course, or else calls a function"""
    forms = course.settings.get("forms") or {}
    client = None
    for a in course.get_assignments():
        if a.published and a.id in forms:
            new = {title for title, _ in questions(a)}.difference(forms[a.id]["asks"])
            if new:  # its submission type was changed, so maybe somebody already added the question
                client = client or connect()
                new = sorted(new.difference(client.read_questions(forms[a.id]["id"]).values()))
            if new:
                warn(f"the form to hand in {a.name} doesn't ask for: {', '.join(new)}. add a question with that title in "
                     f"{edit_url(forms[a.id]['id'])}")
    missing = [a for a in course.get_assignments() if a.published and questions(a) and a.id not in forms]
    for assignment in missing:
        info(f"{'would make' if dryrun else 'making'} a form to hand in {assignment.name}")
    if dryrun or not missing:
        return
    client, made = client or connect(), {}

    def delete():
        for form in made.values():
            try:
                client.delete_file(form["id"])
            except google.GoogleError as e:
                warn(f"there is a form that is not used, and could not be deleted: {edit_url(form['id'])} {e.format_message()}")
    try:
        for a in missing:
            id, url = client.create_submission_form(f"{course.name}: {a.name}", DESCRIPTION, questions(a))
            made[a.id] = {"id": id, "url": url, "asks": [title for title, _ in questions(a)]}
    except BaseException:
        delete()
        raise
    remember(course, "forms", {**forms, **made}, delete)


def deadline(assignment, person):
    """Return when a student could hand in something for the last time, or None: the latest one of their sections that have
    their own dates, or else the general one"""
    ends = []
    for dates in [o for o in overrides_for(assignment, person) if "due_at" in o or "lock_at" in o] or [{}]:
        due, until = (dates.get(name, getattr(assignment, name)) for name in ("due_at", "lock_at"))
        # the until of the others must not cut off a section that only has a later due date
        ends.append(max(due, until) if due and until and "due_at" in dates and "lock_at" not in dates else until or due)
    return latest(ends)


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
        client = connect()
        titles, responses = client.read_questions(form["id"]), client.read_responses(form["id"])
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
        elif response.get("answers"):  # one that is empty must not replace another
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
            is_typed = title != LINK
            before = sum(a.is_typed == is_typed for a in found)  # somebody can add questions, also some with several answers
            name = f"{'answer' if is_typed else 'link'}{before + 1 if before else ''}.txt"
            url = f"{form['url']}#{response['responseId']}/{name}"
            texts[url] = answer["value"].encode()
            found.append(SimpleNamespace(filename=name, url=url, is_typed=is_typed))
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
