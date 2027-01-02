"""Mail instead of the inbox of canvas. it is the Gmail of the user"""

import base64
import datetime
from email.message import EmailMessage
from email.policy import SMTP
from types import SimpleNamespace

from canvas_sak.core import format_course_name, info
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import CourseError, to_utc


def compose(address, subject, text, html=None, **headers):
    """Return a mail as Gmail takes it"""
    message = EmailMessage(policy=SMTP)
    for name, value in {"To": address, "Subject": subject, **headers}.items():
        message[name] = value
    message.set_content(text)
    if html:
        message.add_alternative(html, subtype="html")
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def send(addresses, subject, text):
    """Each of them gets their own mail"""
    client = google.connect(["gmail"])
    for address in addresses:
        message = compose(address, subject, text)
        try:
            client.send_mail(message)
        except google.GoogleError as e:
            raise CourseError(f"the message to {address} {'may not have been' if e.uncertain else 'was not'} sent, and nobody "
                              f"after them got one: {e}")
        info(f"sent to {address}")


def conversations(courses):
    """Return the threads in the inbox that have the name of a course in [ ] in the subject, as message-students writes it"""
    client = google.connect(["gmail"])
    found = {}
    for course in courses:
        name = format_course_name(course.name)
        # Gmail only looks for the words
        for id in client.find_threads('in:inbox subject:"{}"'.format(name.replace('"', " "))):
            if id in found:
                continue
            subject, date = client.read_thread(id)
            if f"[{name}]" in subject:
                found[id] = SimpleNamespace(id=id, context_name=course.name, last_message_at=to_utc(
                    datetime.datetime.fromtimestamp(date / 1000, datetime.timezone.utc)))
    return list(found.values())


def archive(ids):
    client = google.connect(["gmail"])
    for id in ids:
        client.archive_thread(id)
