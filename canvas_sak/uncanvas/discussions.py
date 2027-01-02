"""Discussions: a Google group for each course, with a thread for each discussion. everybody in the roster is in the group, so it
also mails them the announcements.

Google has no way for a program to read a group, or to change its settings. what the students wrote is read from the Gmail
of the user, who gets everything that is posted, and the user has to change the settings"""

import base64
import datetime
import itertools
import re
from email.message import Message
from email.utils import getaddresses, parseaddr
from html import escape
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString

from canvas_sak.core import info, warn
from canvas_sak.md2fhtml import html2mdstr
from canvas_sak.uncanvas import google, mail
from canvas_sak.uncanvas.course import CourseError, now, parse_utc, show_date, to_utc
from canvas_sak.uncanvas.gradebook import EMAIL
from canvas_sak.uncanvas.site import Site, page_owner

# says which discussion a message starts, or which announcement it is
HEADER = "X-Uncanvas-Discussion"
# in the description of a group: the course that it is for
MARK = "uncanvas-sak course "
OUTSIDE = "outside the organization"
MANAGERS = {"OWNER", "MANAGER"}
SETTINGS = """a program can't change the settings of a group. so open {url}
and change these now, before you run this again, which posts the discussions and lets the students in the group:
  - Who can view conversations: only the members of the group
  - Conversation history: on, or nobody can look up what was posted before
  - Post replies to: All group members, or an answer to another student only goes to that student
  - Allow external members: on, if students have an address that is not from your school"""


# the group


def group_url(address):
    name, _, domain = address.partition("@")
    return f"https://groups.google.com/a/{domain}/g/{name}"


def default_address(course, client):
    name = re.sub(r"[^a-z0-9.-]+", "-", course.checkout.name.rpartition("/")[2].lower()).strip(".-")
    return f"{name}-discussions@{client.email.partition('@')[2]}"


def description_of(course):
    """Return the description of the group, which says whose it is"""
    return f"discussions of {course.name}. {MARK}{course.id}"


def taken(address):
    return CourseError(f"there is a group {address} already, and it is for something else. only who is in the Roster would stay in it. choose another "
                       "address with --group")


def find_unused_group(course, client, address):
    """Return the group with this address, if it is for this course: somebody made it by hand, or the answer of Google got lost.
    None if there is none"""
    id = client.find_group_or_none(address)
    if not id:
        return None
    me = client.email.lower()
    try:
        there = dict(client.members(id).values())
    except google.GoogleError as e:
        if e.status != 403:
            raise
        raise taken(address)
    if me not in there or any(roles == {"MEMBER"} for email, roles in there.items() if email != me):
        raise taken(address)
    if not there[me].intersection(MANAGERS):
        raise CourseError(f"you have to be an owner or manager of the group {address}")
    other = re.search(re.escape(MARK) + r"(\d+)", client.describe_group(id))
    if other and int(other[1]) != course.id:
        raise CourseError(f"the group {address} is the one of another course. choose another address with --group")
    return id


def make_group(course, client, address, dryrun, remember):
    address = (address or default_address(course, client)).lower()
    if not EMAIL.fullmatch(address):
        raise CourseError(f"{address} is not an address for a group. it looks like {default_address(course, client)}")
    id = find_unused_group(course, client, address)
    what = f"the group {address} for the discussions and announcements"
    if dryrun:
        info(f"would use {what}" if id else f"would make {what}")
        if not id:
            info("everybody at your school can see that it is there. use --group to choose another address")
        return
    if id:
        client.change_group(id, description_of(course))
        remember(course, "group", {"address": address, "id": id, "since": to_utc(now())}, lambda: None)
        info(f"use {what}")
    else:
        try:
            id = client.create_group(address, f"{course.name} discussions", client.customer(), description_of(course))
        except google.GoogleError as e:
            if e.status == 409:  # before that, Google didn't say that there is one
                raise taken(address)
            raise
        id = id or client.find_group(address)
        remember(course, "group", {"address": address, "id": id, "since": to_utc(now())}, lambda: client.delete_group(address, id))
        info(f"made {what}")
    warn(SETTINGS.format(url=group_url(address) + "/settings"))


def update_members(course, client, group, dryrun):
    """Let everybody in the roster be in the group, and nobody else but who manages it. returns whether somebody gets what is posted"""
    people = course.gradebook.people() if course.settings.get("gradebook") else {}
    if not people:  # then there is a warning already
        return False
    me, there = client.email.lower(), client.members(group["id"])
    names = {email: name for name, (email, _) in there.items()}
    missing, refused, stay = [], [], set()
    for id, person in people.items():
        # Google can have another address for somebody
        name = names.get(id) or client.find_member(group["id"], person.email)
        if name:
            stay.add(name)
        else:
            missing.append(person.email)
    extra = {name: email for name, (email, roles) in there.items() if name not in stay and roles == {"MEMBER"} and email != me}
    added = []
    for email in missing:
        try:
            if not dryrun:
                client.add_member(group["id"], email)
            added.append(email)
        except google.GoogleError as e:
            if e.uncertain or e.status not in (None, 400, 403, 404, 409):
                raise
            if OUTSIDE in e.message:
                refused.append(email)
            else:
                warn(f"{email} can't be in the group {group['address']}: {e.message}")
    for name, email in extra.items() if not dryrun else ():
        client.remove_member(group["id"], name, email)
    if added:
        info(f"{'would add' if dryrun else 'added'} to the group: {', '.join(added)}")
    if extra:
        info(f"{'would remove' if dryrun else 'removed'} from the group: {', '.join(extra.values())}")
    if refused:
        warn(f"the group doesn't take {', '.join(refused)}, because they are not from your school. turn on Allow external members in "
             f"{group_url(group['address'])}/settings, or use their address at your school in the Roster, and run this again")
    return bool(added or stay.difference([names.get(me)]))


def has_students(client, group):
    """Return whether somebody gets what is posted, if update_members doesn't say so"""
    me = client.email.lower()
    return any(roles == {"MEMBER"} and email != me for email, roles in client.members(group["id"]).values())


# what is posted


def title_of(topic):
    return " ".join(topic.title.split())


def key_of(topic):
    return f"{topic.course.id}-{topic.id}"


def is_open(site, topic):
    """Whether somebody can answer now"""
    end = site.closes(topic.assignment) if topic.assignment else topic.lock_at
    return site.is_available(topic) and not (end and site.is_past(end))


def compose(site, topic, address):
    """Return the mail that starts a discussion, or is an announcement"""
    page = page_owner(topic)
    soup = BeautifulSoup(site.topic_body(topic, page.path), "html.parser")
    for tag in soup.find_all(True):
        for name in "href", "src":
            if tag.get(name):
                tag[name] = urljoin(page.html_url, tag[name])
    due = topic.assignment and not any("due_at" in dates for dates in topic.assignment.overrides) and topic.assignment.due_at
    due = f", and it is due {show_date(due, site.course.zone)}" if due else ""
    everybody, link = f"everybody in {escape(site.course.name)}", f'<a href="{escape(page.html_url)}">{escape(page.html_url)}</a>'
    end = (f"this announcement is also at {link}. if you answer this mail, {everybody} gets your answer" if topic.is_announcement else
           f"answer this mail to post something. {everybody} gets it. the discussion is also at {link}{due}")
    html = f"{soup}\n<hr><p>{end}</p>"
    # without Reply-To an answer would only go to who sends this
    return mail.compose(address, title_of(topic), html2mdstr(html).strip() + "\n", html, **{"Reply-To": address, HEADER: key_of(topic)})


def find_posted(client, address, topic):
    """Return what the settings have about the message that starts a discussion, if it was sent already and nobody knows: if the
    answer of Google got lost"""
    title = title_of(topic).replace('"', " ")
    for thread in client.find_threads(f'from:me to:{address} subject:"{title}"'):
        for message in client.read_messages(thread):
            headers = headers_of(message)
            if headers.get(HEADER.lower()) == key_of(topic):
                return {"message": headers["message-id"], "posted": date_of(message), "subject": headers["subject"]}
    return None


def not_posted(course, topics):
    """Return the ones that are not in the group yet, but should be now"""
    site, threads = Site(course, now()), course.settings.get("threads") or {}
    return [topic for topic in topics if topic.id not in threads and is_open(site, topic)]


def new_announcements(course):
    """Return the ones that the students should get now. the ones from before the course had a group stay on the web site only, or a
    course would mail everything that it has"""
    since = course.settings["group"].get("since")
    dates = [(topic, topic.delayed_post_at or topic.posted_at) for topic in course.get_discussion_topics(only_announcements=True)]
    return not_posted(course, [topic for topic, date in dates if since and date and parse_utc(since) < parse_utc(date) <= now()])


def post_topics(course, client, group, has_readers, new, dryrun, remember):
    site = Site(course, now())
    if new and not has_readers:  # who gets in later doesn't get the mail
        info(f"{', '.join(topic.title for topic in new)}: this is posted when somebody is in the group")
        return
    for topic in new:
        threads = course.settings.get("threads") or {}
        if not dryrun:
            thread = find_posted(client, group["address"], topic)
            if not thread:
                thread = {"posted": to_utc(now()), "subject": title_of(topic)}
                thread["message"] = client.message_id(client.send_mail(compose(site, topic, group["address"])))
            remember(course, "threads", {**threads, topic.id: thread}, lambda: None)
        if topic.is_announcement:
            info(f"{'would mail' if dryrun else 'mailed'} the announcement {topic.title}")
        else:
            info(f"{'would post' if dryrun else 'posted'} the discussion {topic.title}")


def mail_announcements(course, remember):
    """Let the students know right away. sync does it for the ones that are only available later. remember is as in sync_discussions"""
    new, group = new_announcements(course), course.settings["group"]
    if new:
        client = google.connect(["groups", "gmail"])
        post_topics(course, client, group, has_students(client, group), new, False, remember)


def sync_discussions(course, address, dryrun, remember):
    """Make the group if there are discussions or announcements, and post the ones that are available now. remember saves a setting of the
    course, or else calls a function. address is the one for a new group, if the user wants another one"""
    group = course.settings.get("group")
    if group and address and address.lower() != group["address"]:
        raise CourseError(f"{course.name} has the group {group['address']} already")
    if not group:
        has_discussions, has_announcements = (
            any(topic.published for topic in course.get_discussion_topics(only_announcements)) for only_announcements in (False, True))
        try:
            if has_discussions or has_announcements:
                make_group(course, google.connect(["groups", "gmail"]), address, dryrun, remember)
        except google.GoogleError as e:
            if has_discussions:
                raise
            warn(f"the students don't get announcements as a mail, because the course has no group: {e}")
        return
    if "since" not in group:  # it is from a version that didn't mail announcements
        group = {**group, "since": to_utc(now())}
        if not dryrun:
            remember(course, "group", group, lambda: None)
        info(f"the group {'would get' if dryrun else 'gets'} the announcements from now on")
    client = google.connect(["groups", "gmail"])
    try:
        has_readers = update_members(course, client, group, dryrun)
    except google.GoogleError as e:
        if e.status in (403, 404) and not client.find_group_or_none(group["address"]):
            raise CourseError(f"the group {group['address']} is gone. remove group and threads from course.yml to get a new one")
        raise
    new = not_posted(course, course.get_discussion_topics()) + new_announcements(course)
    post_topics(course, client, group, has_readers, new, dryrun, remember)


# what the students wrote


def headers_of(message):
    return {header["name"].lower(): header["value"] for header in message["payload"].get("headers", [])}


def date_of(message):
    """Return when Gmail got it. the date in the message is from the computer of who wrote it"""
    return to_utc(datetime.datetime.fromtimestamp(int(message["internalDate"]) / 1000, datetime.timezone.utc))


def decode(part):
    """Return the text of a part of a message. it can be UTF-8 even if the headers say something else, as they are the ones of the sender"""
    data = part.get("body", {}).get("data", "")
    data = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    header = Message()
    header["Content-Type"] = headers_of({"payload": part}).get("content-type", "text/plain")
    charsets = [(header.get_content_charset("utf-8"), "replace"), ("utf-8", "replace")]
    if b"\0" not in data and b"\x1b" not in data:  # with these it can look like UTF-8, but no text has them
        charsets.insert(0, ("utf-8", "strict"))
    for charset, errors in charsets:
        try:
            return data.decode(charset, errors)
        except (LookupError, UnicodeDecodeError):
            pass


def texts(payload, kind):
    """Yield what is in the parts of a message that are of this kind, without what is attached"""
    if (payload.get("filename") or payload.get("mimeType", "").startswith("message/")
            or headers_of({"payload": payload}).get("content-disposition", "").lower().startswith("attachment")):
        return
    if payload.get("mimeType") == kind:
        yield decode(payload)
    for part in payload.get("parts", []):
        yield from texts(part, kind)


# what programs put around signatures, and around the text that somebody answers. inside of a gmail_quote there can be answers
NOT_THEIRS = (".gmail_attr, .moz-cite-prefix, .yahoo_quoted, .protonmail_quote, #appendonsend ~ *, [id*=divRplyFwdMsg], [id*=divRplyFwdMsg] ~ *, "
              ".gmail_signature, .gmail_signature_prefix, .moz-signature, #Signature, [id*=ms-outlook-mobile-signature], style, script, title")
BLOCKS = ["blockquote", "div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "table", "tr", "ul"]
# what Google puts at the end, in any language: a line with the address to leave the group, and the ones after it. the ones above it are
# only from Google too if there is a -- before them, or if it goes on in the middle of a sentence
FOOTER = re.compile(r"^(?:-- ?\n(?:(?!-- ?$|>|[^\S\n]*$)[^\n]+\n){0,5}|(?:(?!>)[^\n]{60,}\n(?=[a-z])){1,2})?"
                    r"(?!>)[^\n]*\+unsubscribe@[^\n]*(?:\n(?![^\S\n]*$)[^\n]+)*", re.MULTILINE)
# everything after one of these is not theirs: a signature, and what Outlook answers
REST = re.compile(r"^(?:-- |-{2,} ?Original Message ?-{2,} *|_{10,} *|From: [^\n]+\n(?:Sent|Date): [^\n]+)$.*", re.DOTALL | re.MULTILINE)

# programs only break lines that would be longer than this, or than a bit more
WIDTH = 65


def to_lines(html):
    """Return the html of a mail as plain text, where quotes have a > as in a plain text mail"""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select(NOT_THEIRS):
        tag.extract()
    for text in soup.find_all(string=lambda text: type(text) is NavigableString):  # and no comment
        text.replace_with(re.sub(r"\s+", " ", text))
    for tag in soup.select("blockquote[type=cite], blockquote.gmail_quote"):
        tag.replace_with("\n>\n")
    for tag in soup.find_all("br"):
        tag.replace_with("\n")
    for tag in soup.find_all(BLOCKS):
        tag.insert_before("\n")
        tag.insert_after("\n")
    return "\n".join(line.lstrip() for line in soup.get_text().split("\n"))


def without_quotes(text):
    """Return a plain text without the lines that start with >, and without what a program puts before them: who wrote it, and when"""
    own = []
    for is_quote, lines in itertools.groupby(text.split("\n"), key=lambda line: line.startswith(">")):
        if not is_quote:
            own += lines
            continue
        while own and not own[-1].strip():
            own.pop()
        if own and re.search(r"(?:@\S*|\b(?:wrote|writes)) ?:$", own[-1].rstrip()):
            # a program breaks it into up to 3 lines if it is long, and there doesn't have to be an empty one before it. it starts in
            # the line with the time or year
            count = 1
            while count < min(3, len(own)) and own[-count - 1].strip() and len(own[-count - 1]) + len(own[-count].split()[0]) >= WIDTH:
                count += 1
            starts = [start for start in range(1, count + 1) if re.search(r"\b(?:\d\d?[:.]\d\d|20\d\d)\b", " ".join(own[-start:]))]
            del own[-min(starts, default=1):]
    return "\n".join(own)


def own_text(payload):
    """Return the html of what somebody wrote in a message, without what it answers"""
    html = "\n".join(texts(payload, "text/html"))
    text = to_lines(html) if html else "\n".join(texts(payload, "text/plain")).replace("\r\n", "\n")
    return escape(without_quotes(REST.sub("", FOOTER.sub("", text))))


def values_of(message, name):
    """Return every value of a header. who sends a message can write any of them, but Gmail puts its own above these"""
    return [header["value"] for header in message["payload"].get("headers", []) if header["name"].lower() == name]


def checks_in(values):
    """Return what Google found out about who sent a message, as [(check, result, address)]. values are the ones of a header that has this,
    of which there must be only one"""
    if not values:
        return []
    # in quotes an address could have what looks like another result
    text = re.sub(r'"((?:[^"\\]|\\.)*)"', lambda quoted: re.sub(r'[\s;()"]', "_", quoted[1]), values[0])
    server, *checks = re.sub(r"\([^()]*\)", "", text).lower().split(";")
    # groups, and mails inside of Google, can have a server of their own
    if len(values) > 1 or '"' in text or server.strip() not in ("mx.google.com", "gmr-mx.google.com", "mr.google.com"):
        return [("dmarc", "fail", "")]
    found = []
    for words in filter(None, map(str.split, checks)):
        check, _, result = words[0].partition("=")
        properties = dict(word.partition("=")[::2] for word in words[1:])
        found.append((check, result, properties.get({"dmarc": "header.from", "dkim": "header.i", "spf": "smtp.mailfrom"}.get(check), "")))
    return found


def came_through(message, group):
    """Whether Gmail got a message from this group. List-ID and the others that a group writes don't prove it"""
    name, _, domain = group.partition("@")
    return any((check, result) == ("spf", "pass") and address.startswith(f"{name}+bnc") and address.endswith(f"@{domain}")
               for check, result, address in checks_in(values_of(message, "authentication-results")[:1]))


def sender_of(message, group):
    """Return the address of who wrote a message, and whether that is proven: True, False, or None if Google doesn't say anything about it"""
    email = parseaddr(headers_of(message).get("from", ""))[1].lower()
    if came_through(message, group):
        values = values_of(message, "x-original-authentication-results")
        if email == group:  # it does that for who doesn't allow others to send in their name
            senders = values_of(message, "x-original-sender")
            email = parseaddr(senders[0])[1].lower() if senders else ""
            if len(senders) != 1:
                return email, False
        if not values:  # as for a post on the web site of the group
            return email, None
    else:
        values = values_of(message, "authentication-results")[:1]
    checks = checks_in(values)
    if any((check, result) == ("dmarc", "fail") for check, result, _ in checks):
        return email, False  # the others can be about another address than the one that the students see
    domain = email.partition("@")[2]
    # Google signs as school-edu.20230601.gappssmtp.com for a school that hasn't set up a key of its own
    of_google = re.compile(re.escape(domain.replace(".", "-")) + r"\.\d+\.gappssmtp\.com")

    def is_own(address):
        there = address.rpartition("@")[2]
        return google.are_related(there, domain) or bool(of_google.fullmatch(there))

    if any(result == "pass" and address and is_own(address) for _, result, address in checks):
        return email, True
    # nobody has seen yet what Google writes about the mails inside of a school, so there it can have no results
    is_unknown = google.are_related(domain, group.partition("@")[2]) and all(
        result == "none" and (not address or is_own(address)) for check, result, address in checks if check in ("dmarc", "dkim", "spf"))
    return email, None if is_unknown else False


def titles_in(subject):
    """Yield what can be the title of the discussion: without more and more of what programs, and groups, put in front of it"""
    subject, longer = " ".join(subject.split()).lower(), None
    while subject != longer:
        yield subject
        longer, subject = subject, re.sub(r"^(?:(?:re|aw|sv|antw|fwd?|wg)(?:\[\d+\])? ?:|\[[^\]]*\]) ?", "", subject)


def ids_in(headers, *names):
    """Return the ids of messages in the headers with these names"""
    return re.findall(r"<[^<>\s]+>", " ".join(headers.get(name, "") for name in names))


def find_topics(messages, threads, group, announcements):
    """Yield each message with its headers, who sent it, whether that is proven, and the ids of the discussions that it can be part of:
    the one of what it answers, or else what has the same subject. announcements has the ids of the ones that are no discussions"""
    known = {thread["message"]: {id} for id, thread in threads.items()}
    titles = {}
    for id, thread in threads.items():
        titles.setdefault(next(titles_in(thread["subject"])), set()).add(id)
    # an announcement can have the title of a discussion, which has the points
    titles = {title: ids - announcements or ids for title, ids in titles.items()}
    first, copies = {}, {}
    for message in sorted(messages, key=date_of):
        headers = headers_of(message)
        id = next(iter(ids_in(headers, "message-id")), message["id"])
        first.setdefault(id, headers)  # somebody else can use the same id after that, by accident or not
        email, is_proven = sender_of(message, group)
        # somebody can send the same one again, to the group
        worth = is_proven is not False, came_through(message, group)
        if (id, email) not in copies or worth > copies[id, email][0]:
            copies[id, email] = worth, (message, headers, email, is_proven)

    def topics_in(headers):
        # some only say which message they answer, and not where that one belongs
        return set().union(*map(topics_of, ids_in(headers, "references", "in-reply-to"))) or next(
            (titles[title] for title in titles_in(headers.get("subject", "")) if title in titles), set())

    def topics_of(id):
        if id not in known and id in first:
            known[id] = set()  # if it answers itself
            known[id] = topics_in(first[id])
        return known.get(id, set())

    for _, (message, headers, email, is_proven) in copies.values():
        yield message, headers, email, is_proven, topics_in(headers)


def read_entries(topic):
    """Return what was posted in a discussion, as canvas has it"""
    course = topic.course
    group, threads = course.settings.get("group"), course.settings.get("threads") or {}
    address = group and group["address"].lower()
    client = group and google.connect(["gmail"])
    if group and topic.id not in threads:  # sync looks for it too, but not after it is closed
        threads = {**threads, topic.id: find_posted(client, address, topic)}
    if not threads.get(topic.id):
        raise CourseError(f"the discussion {topic.title} was not posted, so nobody could answer it. uncanvas-sak sync posts it when it is available")
    people = course.gradebook.people()
    entries, unknown, direct, unclear, unproven, unchecked = [], set(), set(), set(), set(), set()
    start = int(parse_utc(threads[topic.id]["posted"]).timestamp()) - 60
    messages = []
    for id in client.find_threads(f"{{list:{address} to:{address} cc:{address}}} after:{start}", everywhere=True):
        if id not in course.mails:
            course.mails[id] = client.read_messages(id)
        messages += course.mails[id]
    announcements = {announcement.id for announcement in course.get_discussion_topics(only_announcements=True)}
    for message, headers, email, is_proven, topics in find_topics(messages, threads, address, announcements):
        if "SENT" in message.get("labelIds", []) or topic.id not in topics:
            continue
        # Gmail only keeps one of two copies, which can be the one that didn't come through the group
        if not came_through(message, address) and address not in [
                to.lower() for _, to in getaddresses([headers.get("to", ""), headers.get("cc", "")])]:
            direct.add(email)
            continue
        if email not in people:
            unknown.add(email)
            continue
        if is_proven is False:
            unproven.add(email)
            continue
        if len(topics) > 1:
            unclear.add(email)
            continue
        if is_proven is None:
            unchecked.add(email)
        entries.append({"id": message["id"], "user_id": email, "user_name": people[email].name, "created_at": date_of(message),
                        "message": own_text(message["payload"])})
    if direct:
        warn(f"these answered {topic.title} only to you, which doesn't count, because the others can't see it: {', '.join(sorted(direct))}")
    if unknown:
        warn(f"{topic.title} has posts of who is not in the Roster: {', '.join(sorted(unknown))}")
    if unproven:
        warn(f"{topic.title} has posts that may not be from who they say, so they don't count. look at the ones of {', '.join(sorted(unproven))}")
    if unchecked:
        warn(f"Google doesn't say whether these posts in {topic.title} are really from who they say. they count, but look at the ones of "
             f"{', '.join(sorted(unchecked))}")
    if unclear:
        warn(f"more than one discussion is called {topic.title}, and these have posts that don't say which one they are for, so they don't count: "
             f"{', '.join(sorted(unclear))}")
    return sorted(entries, key=lambda entry: entry["created_at"])
