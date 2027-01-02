import html
import posixpath
from collections import Counter
from string import Template

from canvasapi.page import Page

from canvas_sak.core import *
from canvas_sak.core import filter_ignored_paths
from canvas_sak.commands.rubrics import (ASSIGNMENT_RUBRICS_FILE, RUBRICS_DIR, attach_rubrics,
                                         parse_rubric_definitions, parse_rubrics_file,
                                         rubric_ids_by_title, save_rubric)
from canvas_sak.commands.set_due_dates import parse_date
from canvas_sak.md2fhtml import md2htmlstr, md2inlinehtmlstr


def boolean_option(key, params):
    return params[key].lower() == "true" if key in params else False


def create_assignment(course, name, description="", **params):
    rc = course.create_assignment({"name": name, "description": description, **params})
    process_resource_record(ResourceRecord(rc.id, base_url(rc.html_url), "Assignment", name, not description))
    return rc


def create_discussion(course, title, message="", **params):
    rc = course.create_discussion_topic(title=title, message=message, **params)
    process_resource_record(ResourceRecord(rc.id, base_url(rc.html_url), "Discussion", title, not message))
    return rc


class FileStub:
    """Simple wrapper to provide .id attribute for uploaded files."""
    def __init__(self, file_id, url):
        self.id = file_id
        self.url = url


def create_file(course, name, content=b' '):
    parent, _, file = name.rpartition("/")
    # course.upload expects a file path, not bytes - use a temp file
    with tempfile.NamedTemporaryFile(delete=False, suffix=file) as tmp:
        tmp.write(content)
        tmp_path = tmp.name
    try:
        success, response = course.upload(tmp_path, parent_folder_path=parent, name=file)
    finally:
        os.unlink(tmp_path)
    return record_upload(response, name, not content)


def record_upload(response, name, stub=False):
    """Remember a file that course.upload() made. name includes the folders. returns its FileStub"""
    # response can be a dict or a File object depending on canvasapi version
    if isinstance(response, dict):
        file = FileStub(response["id"], response["url"])
    else:
        file = FileStub(response.id, response.url)
    process_resource_record(ResourceRecord(file.id, base_url(file.url), "File", name, stub))
    return file


def create_quiz(course, name, description=''):
    rc = course.create_quiz({"title": name, "description": description})
    process_resource_record(ResourceRecord(rc.id, base_url(rc.html_url), "Quiz", name, not description))
    return rc


def create_stub(course, item_type, item_name):
    if item_type == "Assignment":
        return create_assignment(course, item_name)
    if item_type == "Discussion":
        return create_discussion(course, item_name)
    if item_type == "File":
        return create_file(course, item_name)
    if item_type == "Quiz":
        return create_quiz(course, item_name)


def create_page(course, title, body=None):
    rrname = "Page" + title
    if rrname in rr4name:
        return rr4name[rrname]
    page_dict = {"title": title}
    if body:
        page_dict["body"] = body
    rc = course.create_page(page_dict)
    process_resource_record(ResourceRecord(rc.page_id, rc.url, "Page", title, not body))
    return rc


def is_published(options):
    return "published" not in options or boolean_option("published", options)


def hide(thing, kind):
    """Unpublish something new. the documentation of canvas only has that for something that is there already"""
    if getattr(thing, "published", True):
        thing.edit(**{kind: {"published": False}})


def split_names(parts, known):
    """Return the names in known that the parts of a list with commas are, or None. names can have commas too"""
    if not parts:
        return []
    for end in range(len(parts), 0, -1):
        name = ",".join(parts[:end]).strip()
        others = split_names(parts[end:], known) if name in known else None
        if others is not None:
            return [name, *others]


def split_module(line):
    """Return the title and the options of a line of the modules file"""
    title, _, options = line[2:].partition(";")
    return title.strip(), extract_options(options)


def module_params(line, known):
    """Return what canvas needs to create the module of a line of the modules file, with the names of the prerequisites
    in place of their ids. they have to be in known"""
    title, options = split_module(line)
    params = {"name": title, "published": is_published(options)}
    if options.get("sequential") == "" or boolean_option("sequential", options):
        params["require_sequential_progress"] = True
    if options.get("prereqs"):
        params["prerequisite_module_ids"] = split_names(options["prereqs"].split(","), known)
        if params["prerequisite_module_ids"] is None:
            error(f"module {title}: there is no module {options['prereqs']} before it, for prereqs")
            sys.exit(1)
    date = options.get("unlock")
    if date:
        try:
            if "T" in date:  # download-course-content writes it as canvas has it
                parsed = datetime.datetime.fromisoformat(date.replace("Z", "+00:00"))
                params["unlock_at"] = (parsed if parsed.tzinfo else parsed.astimezone()).isoformat()
            else:
                params["unlock_at"] = parse_date(date)
        except ValueError:
            error(f"module {title}: {date} is not a date. it has to be like 2026-01-31-23:59")
            sys.exit(1)
    return params


def create_modules(course, source, dryrun):
    """Create the modules that the course doesn't have, without their items. what is uploaded before the items can
    have links to them"""
    modules = []
    with open(source, "r") as fd:
        for line in fd:
            if line.startswith("# "):
                modules.append(module_params(line, {*course_modules, *(params["name"] for params in modules)}))
    for params in modules:
        title = params["name"]
        if title in course_modules:
            stays = not params["published"] and getattr(course_modules[title], "published", False)
            info(f"{title} module already present{'. it stays published, although the file says something else' if stays else ''}")
        elif dryrun:
            info(f"would create {title} module")
            course_modules[title] = None
        else:
            info(f"creating {title} module")
            if "prerequisite_module_ids" in params:
                params["prerequisite_module_ids"] = [course_modules[name].id for name in params["prerequisite_module_ids"]]
            course_modules[title] = course.create_module(params)
            if not params["published"]:
                hide(course_modules[title], "module")


def upload_modules(course, source, dryrun, failed=frozenset()):
    """Create the items of the modules, which are there already.

    failed has the (type, title) of what could not be uploaded. it doesn't get a stub, which
    would look like the real thing, also to the next upload. if the title is None it can be anything
    of that type"""
    last_module_seen = None
    last_module_item_names = set()
    with open(source, "r") as fd:
        for line in fd.readlines():
            m = re.match(r"^((  )+) ?\*\s+([^;]+)(;(.*)$)?", line)
            if line.startswith("# "):
                title, module_options = split_module(line)
                last_module_seen = course_modules[title]
                # a module that is there is not changed, so its new items would be seen although the file says no
                hides_items = not is_published(module_options) and getattr(last_module_seen, "published", False)
                note = f", but not published, because {source} says that for the module" if hides_items else ""
                # a dryrun didn't create it
                items = last_module_seen.get_module_items() if last_module_seen else []
                last_module_item_names = {f"{mi.type}; {mi.title}" for mi in items}
            elif m:
                indent_level = len(m.group(1)) / 2
                item_title = m.group(3)
                item_parts = m.group(5).split(';', 1)
                item_options = extract_options(item_parts[1]) if len(item_parts) > 1 else {}
                item_type = item_parts[0].strip()
                item_key = f"{item_type}; {item_title}"
                item_name = item_options["target"] if "target" in item_options else item_title
                if item_type == "File":
                    # with or without the root folder it is the same file. one that isn't found is replaced
                    item_name = f"{CANVAS_FILES_ROOT}/{course_file_path('files/' + item_name)}"
                if item_key in last_module_item_names:
                    info(f"item {item_key} present in {title}")
                elif failed & {(item_type, item_name), (item_type, None)} and item_type + item_name not in rr4name:
                    warn(f"skipping item {item_title} in {title}: {item_name} was not uploaded")
                elif dryrun:
                    info(f"would create item {item_title} in {title}{note}")
                else:
                    info(f"creating {item_title} in {title}{note}")
                    item_dict = {"title": item_title, "indent": indent_level - 1, "type": item_type}
                    item_is_published = is_published(item_options) and not hides_items
                    if not item_is_published:
                        item_dict["published"] = False
                    if "newtab" in item_options:
                        item_dict["new_tab"] = boolean_option("newtab", item_options)
                    if item_type in ["Assignment", "Discussion", "File", "Quiz"]:
                        record = find_file(item_name) if item_type == "File" else rr4name.get(item_type + item_name)
                        item_dict["content_id"] = (record or create_stub(course, item_type, item_name)).id
                    elif item_type == "Page":
                        item_page = create_page(course, item_name)
                        url = item_page.url
                        item_dict["page_url"] = url
                    elif item_type.startswith("External"):
                        item_dict["external_url"] = item_options["url"]
                    if item_type == "ExternalTool":
                        error("ExternalTool creation not currently supported")
                    else:
                        item = last_module_seen.create_module_item(item_dict)
                        if not item_is_published:
                            hide(item, "module_item")
                        last_module_item_names.add(item_key)


def page_name_to_url(item_name):
    return item_name.lower().replace(" ", "-").replace(":", "").replace("--", '-')


def extract_options(options):
    # with : too, as in the headers of a page. otherwise "published: false" would be ignored
    return {s[0].strip().lower(): s[1].strip() if len(s) > 1 else "" for s in
            [re.split("[=:]", o, maxsplit=1) for o in options.split(';')]}


# the headers of an assignment's dates, and what canvas calls them
ASSIGNMENT_DATES = {"available": "unlock_at", "due": "due_at", "until": "lock_at"}
GRADED_KEYWORDS = {"points", "assignment_group", *ASSIGNMENT_DATES}

ASSIGNMENT_KEYWORDS = {"title", "published", "submission_types"} | GRADED_KEYWORDS

# when a discussion or announcement opens and closes. it doesn't need to be graded for that
TOPIC_DATES = {"publish_at": "delayed_post_at", "lock_at": "lock_at"}
TOPIC_FLAGS = ("allow_rating", "only_graders_can_rate")
ANNOUNCEMENT_KEYWORDS = {"title", "published", *TOPIC_DATES, *TOPIC_FLAGS}
DISCUSSION_KEYWORDS = ANNOUNCEMENT_KEYWORDS | GRADED_KEYWORDS


def take_dates(headers, names):
    """Remove the dates from headers and return them as canvas params. names is ASSIGNMENT_DATES or TOPIC_DATES.

    Dates use the due-dates file format (YYYY-MM-DD-hh:mm, local time)."""
    return {name: parse_date(headers.pop(header)) for header, name in names.items() if header in headers}


def take_graded_params(headers):
    """Remove the GRADED_KEYWORDS from headers and return them as canvas assignment params.

    Returns (params, assignment_group_name). see assignment_group_finder for the name.
    """
    params = {}
    if "points" in headers:
        params["points_possible"] = float(headers.pop("points"))
        params["grading_type"] = "points"
    params.update(take_dates(headers, ASSIGNMENT_DATES))
    return params, headers.pop("assignment_group", None)


def assignment_group_finder(course):
    """Return a function that adds the id of a named assignment group to the params of an
    assignment. it raises an exception if the course doesn't have the group."""
    ids = {}

    def add_group(params, group_name):
        if group_name is None:
            return
        if not ids:
            ids.update({g.name: g.id for g in course.get_assignment_groups()})
        if group_name not in ids:
            raise ValueError(f"assignment group not found: {group_name}")
        params["assignment_group_id"] = ids[group_name]

    return add_group


def build_discussion_params(headers):
    """Convert parsed discussion headers into canvas discussion topic params.

    The graded headers (points, assignment_group, available, due, until) collect
    into an assignment sub-dict, which makes the discussion a graded discussion.
    The TOPIC_DATES are the discussion's own, and don't.

    Returns (params, assignment_group_name); assignment_group is returned as a
    name for the caller to resolve to an id in params['assignment'].
    """
    params = dict(headers)
    for key in TOPIC_FLAGS:
        if key in params:
            params[key] = params[key].lower()
    params.update(take_dates(params, TOPIC_DATES))
    assignment, group_name = take_graded_params(params)
    if assignment or group_name is not None:
        params["assignment"] = assignment
    return params, group_name


def parse_headers(content, keywords):
    """Parse header lines from content until an unknown keyword is encountered.

    Returns a tuple of (headers_dict, remaining_body).
    Continues processing all recognized keywords until a line doesn't match,
    then treats that line and everything after as normal content.
    """
    headers = {}
    page = content
    while True:
        (line, _, page) = page.partition('\n')
        (key, _, value) = line.partition(':')
        if key in keywords:
            headers[key] = value.strip()
        else:
            # Unknown keyword - treat line as normal content
            page = line + '\n' + page
            break
    return headers, page


def markdown_files(source):
    """Yield the path relative to source, and the content, of each .md file.
    the other files are images and such, which are handled by the .md files that use them"""
    for file in sorted(filter_ignored_paths(walk_relative_files(source))):
        if file.endswith(".md"):
            with open(os.path.join(source, file), "r") as fd:
                yield file, fd.read()


def titled_files(source, keywords):
    """Yield (file, title, other headers, body) of each .md file. the title is None if there isn't one"""
    for file, content in markdown_files(source):
        headers, body = parse_headers(content, keywords)
        yield file, headers.pop("title", None) or None, headers, body


def match_titles(kind, files, existing, force, failed):
    """Decide which of the titled_files to upload, and what they update.

    titles don't have to be unique, neither in the files nor in the course, so a file only
    updates an item of the course if it can't be meant for another one. what can't be matched
    is reported and added to failed. existing are the (title, item) in the course.

    Yields (file, title, headers, body, item to update or None)
    """
    items = defaultdict(list)
    for title, item in existing:
        items[title].append(item)
    by_title = defaultdict(list)
    for file, title, headers, body in files:
        if title:
            by_title[title].append((file, headers, body))
        else:
            error(f"{file} does not have a title header. skipping")
            failed.update([(kind.capitalize(), file), (kind.capitalize(), None)])
    for title, found in by_title.items():
        in_course = items[title]
        names = ", ".join(file for file, _, _ in found)
        if len(in_course) >= len(found) and not force:
            info(f"{kind} {title} already exists")
            continue
        if in_course and (len(in_course) > 1 or len(found) > 1):
            error(f"skipping {title}: can't match {names} to the {kind}s that have that title in the course "
                  f"(id {', '.join(str(item.id) for item in in_course)})")
            failed.add((kind.capitalize(), title))
            continue
        if len(found) > 1 and kind != "announcement":
            warn(f"{names} have the same title, {title}. modules and rubrics can only refer to one of them")
        for file, headers, body in found:
            yield file, title, headers, body, in_course[0] if in_course else None


def upload_titled(course, kind, files, source, existing, dryrun, force, make_params, body_name, create, update):
    """Upload the titled_files of source, which is the directory of a kind of content.

    make_params returns the canvas params of (title, headers), and the html of the body is added as
    body_name. they are passed to create, or with the item of the course to update.

    Returns the (type, title) of the ones that failed, and (type, None) if a title isn't known."""
    failed = set()
    for file, title, headers, body, item in match_titles(kind, files, existing, force, failed):
        try:
            params = make_params(title, headers)
            start_upload(kind, title, file, item, dryrun, force)
            params[body_name] = resolve_local_links(course, md2htmlstr(body), source, file, dryrun, f"{kind}s")
            if dryrun:
                if not item:  # the modules have to know that it would be there
                    process_resource_record(ResourceRecord(None, None, kind.capitalize(), title, False))
                continue
            if item:
                # the headers don't say if it was something other than points
                for graded in params, params.get("assignment", {}):
                    graded.pop("grading_type", None)
                update(item, params)
            else:
                create(params)
        except click.ClickException:
            raise  # it ends the command
        except Exception as e:
            error(f"failed to upload {title} from {file}: {e}")
            failed.add((kind.capitalize(), title))
    return failed


def start_upload(kind, title, file, exists, dryrun, force):
    """Say what happens to title, and return whether it is to be uploaded"""
    if exists:
        info(f"{kind} {title} already exists")
        if not force:
            return False
    if dryrun:
        info(f"would {'update' if exists else 'create'} {title} from {file}")
    else:
        info(f"{'updating' if exists else 'creating'} {title} from {file}")
    return True


def upload_discussions(course, source, dryrun, force):
    add_group = assignment_group_finder(course)

    def make_params(title, headers):
        params, group_name = build_discussion_params({"title": title, **headers})
        add_group(params.get("assignment"), group_name)
        return {**params, "discussion_type": "threaded"}

    existing = [(topic.title, topic) for topic in course.get_discussion_topics()]
    return upload_titled(course, "discussion", titled_files(source, DISCUSSION_KEYWORDS), source, existing, dryrun, force,
                         make_params, "message", lambda params: create_discussion(course, **params),
                         lambda topic, params: topic.update(**params))


def is_plain_assignment(assignment):
    """canvas has an assignment for each quiz and graded discussion too"""
    return not {"online_quiz", "discussion_topic"}.intersection(assignment.submission_types)


def upload_assignments(course, source, dryrun, force):
    add_group = assignment_group_finder(course)

    def make_params(title, headers):
        params, group_name = take_graded_params(headers)
        add_group(params, group_name)
        if "submission_types" in headers:
            params["submission_types"] = [t.strip() for t in headers["submission_types"].split(",") if t.strip()]
        if "published" in headers:
            params["published"] = boolean_option("published", headers)
        return {"name": title, **params}

    existing = [(a.name, a) for a in course.get_assignments() if is_plain_assignment(a)]
    return upload_titled(course, "assignment", titled_files(source, ASSIGNMENT_KEYWORDS), source, existing, dryrun, force,
                         make_params, "description", lambda params: create_assignment(course, **params),
                         lambda assignment, params: assignment.edit(assignment=params))


PAGE_KEYWORDS = set(["title", "published", "publish_at", "front_page"])


def template_identifiers(template_text):
    """Return the set of $name / ${name} placeholders used in a template."""
    return {m.group("named") or m.group("braced")
            for m in Template.pattern.finditer(template_text)
            if m.group("named") or m.group("braced")}


def prepare_page(content, source):
    """Parse a page file into the dict of canvas page attributes.

    A template: header names an html file (relative to source, the parent of
    the pages directory) whose $body placeholder receives the rendered
    markdown. The template's other $variables become additional recognized
    header keys for the page (they must appear after the template: line);
    variables the page doesn't set substitute as empty strings. Without a
    template the rendered markdown is the body, as before.
    """
    headers, body = parse_headers(content, PAGE_KEYWORDS | {"template"})
    if "template" not in headers:
        page = {k: v for k, v in headers.items() if k in PAGE_KEYWORDS}
        page["body"] = md2htmlstr(body)
        return page
    with open(os.path.join(source, headers["template"]), "r") as fd:
        template_text = fd.read()
    idents = template_identifiers(template_text)
    headers, body = parse_headers(content,
                                  PAGE_KEYWORDS | {"template"} | (idents - {"body"}))
    # variable values are rendered as inline markdown, so links, emphasis,
    # and the like don't have to be written as raw html in the headers
    variables = {i: md2inlinehtmlstr(headers.get(i, "")) for i in idents}
    variables["body"] = md2htmlstr(body)
    page = {k: v for k, v in headers.items() if k in PAGE_KEYWORDS}
    page["body"] = Template(template_text).safe_substitute(variables)
    return page


# the name canvas gives the root folder of a course's files; the resource
# records built by map_course_resource_records key files under this prefix
CANVAS_FILES_ROOT = "course files"

FILE_REFERENCE_RE = re.compile(r'(<(?:img\b[^>]*?\ssrc|a\b[^>]*?\shref)=")([^"]+)(")')


def course_file_path(path):
    """Return where a file, given relative to the content directory, belongs in the course files"""
    # download_files and export-to-md make a directory for the root folder. the images of pages don't have a
    # folder of their own
    for prefix in (f"files/{CANVAS_FILES_ROOT}/", f"files/{despace(CANVAS_FILES_ROOT)}/", "files/", "pages/"):
        if path.startswith(prefix):
            return path[len(prefix):]
    return path


def find_file(name):
    """Return the ResourceRecord of a file of the course, or None. name includes the folders.

    download-course-content replaces the spaces in names, so spec_1.pdf can be spec 1.pdf in the course,
    or in the modules of the course that it comes from"""
    if "File" + name in rr4name:
        return rr4name["File" + name]
    return next((rr for rr in rr4name.values() if rr.type == "File" and despace(rr.name) == despace(name)), None)


def find_uploaded_file(local, path):
    """Return the ResourceRecord of what a local file is in the course, or None. path is from course_file_path"""
    name = f"{CANVAS_FILES_ROOT}/{path}"
    record = find_file(name)
    if record and record.name != name:
        # it is something else if there is another local file with that name
        if os.path.exists(local[:-len(path)] + record.name[len(CANVAS_FILES_ROOT) + 1:]):
            return None
    return record


def upload_file(course, local, path, existing):
    """Upload a local file. existing is what it replaces, from find_uploaded_file. returns a FileStub"""
    name = existing.name if existing else f"{CANVAS_FILES_ROOT}/{path}"
    folder, _, file = name[len(CANVAS_FILES_ROOT) + 1:].rpartition("/")
    success, response = course.upload(local, parent_folder_path=folder, name=file)
    return record_upload(response, name)


def resolve_local_files(course, body, source, page_file, dryrun, directory):
    """Rewrite references to local files into canvas file links: the images,
    and the links to something in the files directory.

    directory is the name of source in the content directory. References are
    relative to the page's file. A file that is not already in the course
    files is uploaded to the folder matching its relative path. References that
    are external, absolute, or don't point at a local file are left alone.
    """
    def resolve(match):
        src = html.unescape(match.group(2))
        if "://" in src or src.startswith(("/", "data:")):
            return match.group(0)
        is_image = match.group(1).startswith("<img")
        rel = os.path.normpath(os.path.join(os.path.dirname(page_file), src)).replace("\\", "/")
        content_path = posixpath.normpath(posixpath.join(directory, rel))
        if not is_image and not content_path.startswith("files/"):
            return match.group(0)  # a link to a page, for example
        kind = "image" if is_image else "file"
        local = os.path.join(source, rel)
        if not os.path.isfile(local):
            warn(f"{page_file}: {kind} {src} not found at {local}. leaving the link alone.")
            return match.group(0)
        path = course_file_path(content_path)
        file = find_uploaded_file(local, path)
        if file and not file.stub:
            pass
        elif dryrun:
            info(f"would upload {kind} {rel} for {page_file}")
            return match.group(0)
        else:
            info(f"uploading {kind} {rel} for {page_file}")
            file = upload_file(course, local, path, file)
        return f'{match.group(1)}/courses/{course.id}/files/{file.id}{"/preview" if is_image else "?wrap=1"}{match.group(3)}'

    return FILE_REFERENCE_RE.sub(resolve, body)


MODULE_MACRO_RE = re.compile(r'MODULE\[([^]]+)]')


def resolve_module_links(course, body, page_file):
    """Rewrite MODULE[Name] macros into links to the course module by that
    name (e.g. href="MODULE[Course Welcome]"), so pages can link modules
    without hardcoding course or module ids and stay portable across courses.
    """
    if not MODULE_MACRO_RE.search(body):
        return body
    modules = {m.name: m.id for m in course.get_modules()}

    def resolve(match):
        name = html.unescape(match.group(1))
        if name in modules:
            return f'/courses/{course.id}/modules/{modules[name]}'
        if name not in course_modules:  # a dryrun has what it would create there
            warn(f"{page_file}: module {name} not found in course. leaving the macro alone.")
        return match.group(0)

    return MODULE_MACRO_RE.sub(resolve, body)


def resolve_local_links(course, body, source, file, dryrun, directory):
    body = resolve_local_files(course, body, source, file, dryrun, directory)
    return resolve_module_links(course, body, file)


def upload_pages(course, source, dryrun, force):
    for file, page in markdown_files(source):
        dict = prepare_page(page, os.path.dirname(source))
        rrkey = "Page" + dict['title']
        exists = rrkey in rr4name
        if not start_upload("page", dict['title'], file, exists, dryrun, force):
            continue
        dict["body"] = resolve_local_links(course, dict["body"], source, file, dryrun, "pages")
        if dryrun:
            continue
        if exists:
            p: Page = course.get_page(rr4name[rrkey].url)
            # the canvas pages API silently ignores attributes that
            # are not wrapped in wiki_page
            rc = p.edit(wiki_page=dict)
        else:
            rc = course.create_page(dict)
            process_resource_record(ResourceRecord(rc.page_id, rc.url, "Page", rc.title, False))


def upload_files(course, source, dryrun, force):
    uploads = []
    # got to watch out for windows \\ when using join!
    for file in sorted(set(filter_ignored_paths(walk_relative_files(source)))):
        local = os.path.join(source, file)
        path = course_file_path("files/" + file)
        existing = find_uploaded_file(local, path)
        if existing and not existing.stub and not force:
            warn(f"{file} already exists. use --force to replace it")
        elif dryrun:
            info(f"would upload {os.path.basename(path)} to {os.path.dirname(path)}")
        elif os.stat(local).st_size > 0:
            uploads.append((local, path, existing))

    if uploads:
        with click.progressbar(uploads, label="uploading", item_show_func=lambda up: up[1] if up else "") as ups:
            for up in ups:
                upload_file(course, *up)


def upload_rubrics(course, source, dryrun, force):
    """source is the parent directory of the rubrics subdirectory and of
    ASSIGNMENT_RUBRICS.md. rubrics are identified by their title.

    Returns the (type, title) of the ones that failed."""
    rubric_ids = rubric_ids_by_title(course.get_rubrics())
    directory = os.path.join(source, RUBRICS_DIR)
    definitions = defaultdict(list)
    failed = set()
    for file in sorted(filter_ignored_paths(walk_relative_files(directory))):
        if not file.endswith(".md"):
            continue
        with open(os.path.join(directory, file), "r") as fd:
            specs = [s for s in parse_rubric_definitions(fd.readlines()) if s['criteria']]
        if not specs:
            warn(f"no rubric found in {file}")
            failed.add(("Rubric", file))
        for spec in specs:
            definitions[spec['title']].append((file, spec))

    # the titles that would attach the wrong criteria
    not_attached = set()
    for title, found in definitions.items():
        spec = found[0][1]
        if any(other['criteria'] != spec['criteria'] for _, other in found):
            warn(f"skipping rubric {title}: it is defined differently in {', '.join(file for file, _ in found)}")
            not_attached.add(title)
            failed.add(("Rubric", title))
            continue
        existing = rubric_ids[title]
        if existing and not force:
            info(f"rubric {title} already exists")
            continue
        if len(existing) > 1:
            warn(f"not updating rubric {title}: the course has {len(existing)} rubrics with that title")
            failed.add(("Rubric", title))
            continue
        saved = save_rubric(course, spec, existing[0] if existing else None, dryrun)
        if not saved and not dryrun:
            not_attached.add(title)
            failed.add(("Rubric", title))
        elif not existing:
            # a dryrun has no id, but still has to tell the rubrics apart
            existing.append(saved or title)

    associations = os.path.join(source, ASSIGNMENT_RUBRICS_FILE)
    if os.path.exists(associations):
        with open(associations, "r") as fd:
            parsed = [(title, names) for title, names in parse_rubrics_file(fd) if title not in not_attached]
        failed.update(("Rubric", what) for what in attach_rubrics(course, parsed, rubric_ids, dryrun, force, partial=False))
    return failed


def is_draft(announcement):
    """canvas doesn't have drafts of announcements. it says that one is not published if it is scheduled, but a course of
    uncanvas-sak can have a draft with a date, and tells the difference"""
    return not announcement.published and (
        not announcement.delayed_post_at or getattr(announcement, "workflow_state", None) == "unpublished")


def upload_announcements(course, source, dryrun, force):
    skipped = Counter()

    def published(file, title, headers, body):
        if "published" in headers and not boolean_option("published", headers):
            # canvas doesn't have unpublished announcements
            info(f"skipping {file}: {title} is not published")
            skipped[title] += 1
            return False
        return True

    def make_params(title, headers):
        params, _ = build_discussion_params({"title": title, **headers})
        params.pop("published", None)
        return params

    files = [file for file in titled_files(source, ANNOUNCEMENT_KEYWORDS) if published(*file)]
    topics = list(course.get_discussion_topics(only_announcements=True))
    drafts = Counter(topic.title for topic in topics if is_draft(topic))
    # the draft of a file that is skipped is not what another file with the same title is for
    existing = [(topic.title, topic) for topic in topics if not is_draft(topic) or drafts[topic.title] > skipped[topic.title]]
    return upload_titled(course, "announcement", files, source, existing, dryrun, force, make_params, "message",
                         lambda params: course.create_discussion_topic(is_announcement=True, **params),
                         lambda topic, params: topic.update(**params, **({"published": True} if is_draft(topic) else {})))


# what a directory with the content of a course can have. the others are directories
CONTENT_FILES = ("modules", ASSIGNMENT_RUBRICS_FILE)
CONTENT = (*CONTENT_FILES, "discussions", "assignments", "pages", "files", "announcements", RUBRICS_DIR)


def check_content(source, names):
    """Exit if one of the names is there, but can't be what it should be. Otherwise it would look like there is
    nothing to upload, or be noticed when a part of the course is already uploaded"""
    for name in names:
        path = os.path.join(source, name)
        is_right, kind = (os.path.isfile, "file") if name in CONTENT_FILES else (os.path.isdir, "directory")
        # lexists because a broken link is a mistake too
        if os.path.lexists(path) and not is_right(path):
            error(f"{name} in {source} is not a {kind}")
            sys.exit(1)


@canvas_sak.command()
@click.argument('course_name', metavar='course')
@click.option('--dryrun/--no-dryrun', default=True, show_default=True, help="show what would happen, but don't do it.")
@click.option('--modules/--no-modules', default=False, show_default=True,
              help=f"upload modules from the {click.style('modules', underline=True, italic=True)} file.")
@click.option('--discussions/--no-discussions', default=False, show_default=True,
              help=f"upload discussions to the {click.style('discussions', underline=True, italic=True)} subdirectory.")
@click.option('--assignments', default=False, show_default=True,
              help=f"upload assignments to the {click.style('assignments', underline=True, italic=True)} subdirectory.")
@click.option('--pages/--no-pages', default=False, show_default=True,
              help=f"upload pages to the {click.style('pages', underline=True, italic=True)} subdirectory.")
@click.option('--files/--no-files', default=False, show_default=True,
              help=f"upload files to the {click.style('files', underline=True, italic=True)} subdirectory.")
@click.option('--announcements', default=False, show_default=True,
              help=f"post the announcements in the {click.style('announcements', underline=True, italic=True)} subdirectory. "
                   "students are notified, so --all does not include them.")
@click.option('--rubrics/--no-rubrics', default=False, show_default=True,
              help=f"upload rubrics from the {click.style('rubrics', underline=True, italic=True)} subdirectory, and "
                   f"attach them as in {click.style('ASSIGNMENT_RUBRICS.md', underline=True, italic=True)}.")
@click.option('--all/--no-all', default=False, show_default=True,
              help="upload all content, except for announcements, from the corresponding directories")
@click.option("--source", default='.', show_default=True, type=click.Path(exists=True, file_okay=False),
              help="upload content parent directory.")
@click.option("--force/--no-force", default=False, show_default=True, help="overwrite existing content")
def upload_course_content(course_name, dryrun, modules, discussions, assignments, pages, files, announcements, rubrics, all,
                          source, force):
    """upload course content from local files"""
    canvas = get_canvas_object()
    course = get_course(canvas, course_name, is_active=False)
    output(f"found {course.name}")
    map_course_resource_records(course)

    modules_file = os.path.join(source, 'modules')
    if all:
        check_content(source, CONTENT)
        if not any(os.path.exists(os.path.join(source, name)) for name in CONTENT):
            error(f"there is no course content in {source}")
            sys.exit(1)
        discussions = assignments = pages = files = rubrics = True
        # there is nothing to upload from a directory that is missing
        modules = modules or os.path.exists(modules_file)
        if not modules:
            info(f"there is no modules file in {source}, so no modules are uploaded")
        if not announcements and os.path.isdir(os.path.join(source, 'announcements')):
            warn("not posting the announcements because students would be notified. "
                 "use --announcements true to post them")

    if not (modules or discussions or assignments or pages or files or announcements or rubrics):
        error("nothing selected to upload")
        exit(1)

    selected = {"modules": modules, "discussions": discussions, "assignments": assignments, "pages": pages,
                "files": files, "announcements": announcements, RUBRICS_DIR: rubrics, ASSIGNMENT_RUBRICS_FILE: rubrics}
    check_content(source, [name for name in CONTENT if selected[name]])
    if modules and not os.path.exists(modules_file):
        error(f"there is no modules file in {source}")
        sys.exit(1)

    failed = set()
    if modules:
        create_modules(course, modules_file, dryrun)
    if files:
        # before everything that refers to them
        upload_files(course, os.path.join(source, 'files'), dryrun, force)
    if discussions:
        failed.update(upload_discussions(course, os.path.join(source, 'discussions'), dryrun, force))
    if assignments:
        failed.update(upload_assignments(course, os.path.join(source, 'assignments'), dryrun, force))
    if pages:
        upload_pages(course, os.path.join(source, 'pages'), dryrun, force)
    if announcements:
        failed.update(upload_announcements(course, os.path.join(source, 'announcements'), dryrun, force))
    if modules:
        upload_modules(course, modules_file, dryrun, failed)
    if rubrics:
        # after everything that can create an assignment
        failed.update(upload_rubrics(course, source, dryrun, force))
    if failed:
        error("not uploaded: " + ", ".join(sorted(f"{type} {title}" for type, title in failed if title)))
        sys.exit(1)
