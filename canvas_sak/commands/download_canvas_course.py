from bs4 import BeautifulSoup

from canvas_sak.commands.rubrics import fetch_rubrics, rubric_files
from canvas_sak.commands.upload_canvas_course import (ASSIGNMENT_DATES, CANVAS_FILES_ROOT, TOPIC_DATES, TOPIC_FLAGS,
                                                      course_file_path, is_plain_assignment, page_name_to_url)
from canvas_sak.core import *
from canvas_sak.html_to_md import html_to_md
from canvas_sak.md2fhtml import *
from canvas_sak.xml_util import format_points, utc_to_local


def download_modules(course, target, dryrun):
    def base_inner_module_to_str(module_item):
        return f'{"  " * (module_item.indent + 1)}* {sanitize(module_item.title)}; {module_item.type}{"" if module_item.published else "; published=False"}'

    def named_inner_module_to_str(module_item):
        module_item_target_name = None
        if hasattr(module_item, 'content_id'):
            record = rr4id.get(module_item.type + str(module_item.content_id))
        else:
            record = rr4url.get(getattr(module_item, "page_url", None))
        if not record:
            # upload-course-content would make something new for it
            warn(f"leaving out {module_item.title}: it refers to a {module_item.type} that is not in the course")
            return None
        module_item_target_name = record.name
        if record.type == "File" and local_names[record.id] != despace(record.name):
            # the name that upload-course-content gives it
            module_item_target_name = f"{CANVAS_FILES_ROOT}/{course_file_path('files/' + local_names[record.id])}"

        if module_item_target_name == module_item.title:
            module_item_target_name = None

        return f'{base_inner_module_to_str(module_item)}{f"; target={module_item_target_name}" if module_item_target_name else ""}'

    def external_tool(mi):
        return f'{base_inner_module_to_str(mi)}; newtab={"True" if mi.new_tab else "False"}; url={mi.external_url}'

    module_renderers = {
        "Assignment": named_inner_module_to_str,
        "File": named_inner_module_to_str,
        "Page": named_inner_module_to_str,
        "Quiz": named_inner_module_to_str,
        "Discussion": named_inner_module_to_str,
        "SubHeader": base_inner_module_to_str,
        "ExternalUrl": external_tool,
        "ExternalTool": external_tool,
    }

    top_modules = []
    local_names = local_file_names()
    id2name = {}
    rendered = ''
    for module in course.get_modules():
        id2name[module.id] = module.name
        ms = f"# {module.name}"
        if module.unlock_at:
            ms += f"; unlock={module.unlock_at}"
        if module.require_sequential_progress:
            ms += f"; sequential"
        if module.prerequisite_module_ids:
            ms += f"; prereqs={','.join([id2name[id] for id in module.prerequisite_module_ids])}"
        if hasattr(module, "completed_at") and module.completed_at:
            ms += f"; completed={module.completed_at}"
        if not module.published:
            ms += f"; published=False"
        rendered += ms + '\n'
        for item in module.get_module_items():
            if item.type in module_renderers:
                line = module_renderers[item.type](item)
                rendered += line + '\n' if line else ''
            else:
                warn(f"cannot render {item.__dict__}")

    if dryrun:
        info(f"would have written:\n{rendered}to {target}")
    else:
        with open(ensure_dirs(target), "w") as fd:
            fd.write(rendered)


def ensure_dirs(target):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    return target


def discussion_filename(title):
    # windows can't have : in the filename :'(
    return despace(title.strip().replace("\\", "-").replace("/", "-").replace(":", ";")) + ".md"


def render_content(headers, body):
    """Return the content of a file for upload-course-content. body is markdown"""
    # a header is one line
    lines = [f"{key}: " + re.sub(r"\s*[\r\n]\s*", " ", value.strip()) + "\n" for key, value in headers.items()]
    # the blank line keeps the body from being taken for a header
    return "".join(lines) + "\n" + (body + "\n" if body else "")


def assignment_headers(get, group):
    """get returns the value of an attribute of a canvas assignment as a string, or something false"""
    headers = {"points": get("points_possible") and format_points(get("points_possible")),
               "assignment_group": group}
    if get("submission_types") != "discussion_topic":  # a graded discussion is a discussion, not an assignment
        headers["submission_types"] = get("submission_types")
    for header, name in ASSIGNMENT_DATES.items():
        headers[header] = get(name) and utc_to_local(get(name))
    return {k: v for k, v in headers.items() if v}


def attributes(item):
    """Return the get function of assignment_headers and topic_headers for something from the canvas api"""
    def get(name):
        value = getattr(item, name, None)
        return ",".join(value) if isinstance(value, list) else "" if value is None else str(value)

    return get


def topic_headers(get, graded=None):
    """The dates and options of a discussion or announcement. get is as in assignment_headers,
    and graded are the headers of its assignment"""
    graded = graded or {}
    headers = {header: utc_to_local(get(name)) for header, name in TOPIC_DATES.items() if get(name)}
    for header, assignment_header in (("publish_at", "available"), ("lock_at", "until")):
        if assignment_header in graded:
            headers.pop(header, None)  # canvas uses the one of the assignment
    return {**graded, **headers, **{name: "true" for name in TOPIC_FLAGS if get(name).lower() == "true"}}


def local_file_names():
    """Return {id: path relative to the files directory} of what download_files makes of the files of the course.

    whitespace is replaced. if that makes two names the same, the ones that didn't change much come first"""
    files = [rr for rr in rr4id.values() if rr.type == "File"]
    used = set()
    return {rr.id: unique_name(despace(rr.name), used)
            for rr in sorted(files, key=lambda rr: (len(re.findall(r"\s", rr.name)), rr.id))}


def downloaded_file(course, url):
    """Return the path, relative to the content directory, that download_files uses for the file of the
    course at url. it is None if the url is something else, and "" if the course doesn't have the file"""
    m = re.match(rf"(?:(?:https?://[^/]+)?/courses/{course.id})?/files(?:/(\d+)|/?\?(?:.*&)?preview=(\d+))", url)
    if not m:
        return None
    name = local_file_names().get(int(m.group(1) or m.group(2)))
    return f"files/{name}" if name else ""


def description_to_md(course, title, html, target, dryrun):
    """Convert the html that canvas has for an assignment, discussion, or announcement. target is the directory it is for"""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup.find_all(["link", "script"]):
        tag.decompose()  # the style of the institution, which canvas adds
    for tag in soup.find_all("a", href=True):
        # everything is displayed at /courses/ID/KIND/ITEM, so this works in any course
        tag["href"] = re.sub(rf"^(https?://[^/]+)?/courses/{course.id}/pages/", "../pages/", tag["href"])
    for tag, name in [(tag, name) for tag in soup.find_all(["img", "a"]) for name in ("src", "href") if tag.get(name)]:
        path = downloaded_file(course, tag[name])
        if path:
            # upload-course-content uploads it from there, because the students of another course can't see the original
            tag[name] = f"../{path}"
            if not dryrun and not os.path.exists(os.path.join(os.path.dirname(target), path)):
                warn(f"{title} needs {path}, which is not there. use --files true to download it")
        elif path == "":
            warn(f"{title}: {tag[name]} is not in the files of the course. the link still goes to the original")
    for tag in soup.find_all(True):
        for name in [name for name in tag.attrs if name.startswith("data-api-")]:
            del tag[name]  # what canvas knows about the link
    return html_to_md(soup.decode_contents())


def save_descriptions(course, items, target, dryrun):
    """items are the (headers, html) of assignments, discussions, or announcements"""
    names = set()
    for headers, html in items:
        title = headers["title"]
        target_file = os.path.join(target, unique_name(discussion_filename(title), names))
        if os.path.exists(target_file):
            info(f"{target_file} already exists for {title}")
            continue
        info(f"{'would download' if dryrun else 'downloading'} {target_file} for {title}")
        content = render_content(headers, description_to_md(course, title, html, target, dryrun))
        if not dryrun:
            with open(ensure_dirs(target_file), "w") as fd:
                fd.write(content)


def by_id(items):
    # items that have the same title get the same filenames the next time
    return sorted(items, key=lambda item: item.id)


def download_assignments(course, target, dryrun):
    groups = {g.id: g.name for g in course.get_assignment_groups()}

    def to_download():
        for assignment in by_id(course.get_assignments()):
            if not is_plain_assignment(assignment):
                continue
            yield ({"title": assignment.name,
                    **assignment_headers(attributes(assignment), groups.get(assignment.assignment_group_id)),
                    "published": str(assignment.published).lower()}, assignment.description)

    save_descriptions(course, to_download(), target, dryrun)


def download_discussions(course, target, dryrun):
    groups = {g.id: g.name for g in course.get_assignment_groups()}
    assignments = {a.id: a for a in course.get_assignments()}

    def to_download():
        for topic in by_id(course.get_discussion_topics()):
            assignment = assignments.get(topic.assignment_id)
            graded = assignment and assignment_headers(attributes(assignment), groups.get(assignment.assignment_group_id))
            yield ({"title": topic.title, **topic_headers(attributes(topic), graded),
                    "published": str(topic.published).lower()}, topic.message)

    save_descriptions(course, to_download(), target, dryrun)


def fix_links(text):
    # that funky ( [^\)]*) shouldn't be needed, but i do see trailing names after the URL
    return re.sub(r"\(https://\w+.instructure.com/courses/\w+/pages/([^ )]+)( [^\)]*)\)", r"(\1)", text)


def download_pages(course, target, dryrun):
    os.makedirs(target, exist_ok=True)
    for page in course.get_pages(include=["body"]):
        url = page_name_to_url(page.title)
        if page.url != url:
            warn(f"calculated page url for {page.title} ({url}) does not equal {page.url}")
        if dryrun:
            info(f"would download {page.title} to {url}")
        else:
            with open(ensure_dirs(os.path.join(target, url) + ".md"), "w+") as fd:
                fd.write(f"published: {page.published}\n")
                if page.publish_at:
                    fd.write(f"publish_at: {page.publish_at}\n")
                if page.front_page:
                    fd.write(f"front_page: {page.front_page}\n")
                fd.write(f"title: {page.title}\n")
                fd.write(fix_links(html2mdstr(page.body)))


def download_files(course, target, dryrun):
    class ToDownload(NamedTuple):
        file: canvasapi.file.File
        target: str

    error_seen = False
    to_download = []
    local_names = local_file_names()
    for folder in course.get_folders():
        target_dir = os.path.join(target, despace(str(folder)))
        if os.path.exists(target_dir):
            if not os.path.isdir(target_dir):
                error(f"{target_dir} is not a directory. skipping")
                error_seen = True
                continue
        else:
            if dryrun:
                info(f"would create {target_dir}")
            else:
                os.makedirs(target_dir)

        for file in folder.get_files():
            full_name = os.path.join(str(folder), str(file))
            target_file = os.path.join(target, local_names[file.id])
            if dryrun:
                info(f"would download {full_name} to {target_file}")
            else:
                if os.path.exists(target_file):
                    warn(f"{target_file} already exists. skipping")
                else:
                    to_download.append(ToDownload(file, target_file))

    if to_download:
        with click.progressbar(to_download, label="downloading",
                               item_show_func=lambda i: str(i.file) if i else "") as tds:
            for td in tds:
                td.file.download(td.target)
    if error_seen:
        exit(2)


def download_rubrics(course, target, dryrun):
    """target is the parent directory: the rubrics go to the rubrics
    subdirectory, and their assignments to ASSIGNMENT_RUBRICS.md"""
    files, warnings = rubric_files(fetch_rubrics(course))
    for message in warnings:
        warn(message)
    for path, content in files.items():
        target_file = os.path.join(target, path)
        if dryrun:
            info(f"would download {target_file}")
        else:
            info(f"downloading {target_file}")
            with open(ensure_dirs(target_file), "w") as fd:
                fd.write(content)


def is_draft(announcement):
    """canvas doesn't have drafts of announcements. it says that one is not published if it is scheduled, but a course of
    uncanvas-sak can have a draft with a date, and tells the difference"""
    return not announcement.published and (
        not announcement.delayed_post_at or getattr(announcement, "workflow_state", None) == "unpublished")


def download_announcements(course, target, dryrun):
    def to_download():
        for topic in by_id(course.get_discussion_topics(only_announcements=True)):
            yield ({"title": topic.title, **topic_headers(attributes(topic)),
                    **({"published": "false"} if is_draft(topic) else {})}, topic.message)

    save_descriptions(course, to_download(), target, dryrun)


@canvas_sak.command()
@click.argument('course_name', metavar='course')
@click.option('--dryrun/--no-dryrun', default=True, show_default=True, help="show what would happen, but don't do it.")
@click.option('--modules/--no-modules', default=False, show_default=True,
              help=f"download modules to the {click.style('modules', underline=True, italic=True)} file.")
@click.option('--discussions/--no-discussions', default=False, show_default=True,
              help=f"download discussions to the {click.style('discussions', underline=True, italic=True)} subdirectory.")
@click.option('--assignments', default=False, show_default=True,
              help=f"download assignments to the {click.style('assignments', underline=True, italic=True)} subdirectory.")
@click.option('--pages/--no-pages', default=False, show_default=True,
              help=f"download pages to the {click.style('pages', underline=True, italic=True)} subdirectory.")
@click.option('--files', default=False, show_default=True,
              help=f"download files to the {click.style('files', underline=True, italic=True)} subdirectory.")
@click.option('--announcements', default=False, show_default=True,
              help=f"download announcements to the {click.style('announcements', underline=True, italic=True)} subdirectory.")
@click.option('--rubrics/--no-rubrics', default=False, show_default=True,
              help=f"download rubrics to the {click.style('rubrics', underline=True, italic=True)} subdirectory, and "
                   f"their assignments to {click.style('ASSIGNMENT_RUBRICS.md', underline=True, italic=True)}.")
@click.option('--all/--no-all', default=False, show_default=True,
              help="download all content to corresponding directories")
@click.option("--target", default='.', show_default=True, help="download content parent directory.")
def download_course_content(course_name, dryrun, modules, discussions, assignments, pages, files, announcements, rubrics, all,
                            target):
    """download course content from local files"""
    canvas = get_canvas_object()
    course = get_course(canvas, course_name, is_active=False)
    output(f"found {course.name}")
    map_course_resource_records(course)

    if all:
        modules = discussions = assignments = pages = files = announcements = rubrics = True

    if not (modules or discussions or assignments or pages or files or announcements or rubrics):
        error("nothing selected to download")
        exit(1)

    if modules:
        download_modules(course, os.path.join(target, 'modules'), dryrun)
    if files:
        # before everything that refers to them
        download_files(course, os.path.join(target, 'files'), dryrun)
    if discussions:
        download_discussions(course, os.path.join(target, 'discussions'), dryrun)
    if assignments:
        download_assignments(course, os.path.join(target, 'assignments'), dryrun)
    if pages:
        download_pages(course, os.path.join(target, 'pages'), dryrun)
    if announcements:
        download_announcements(course, os.path.join(target, 'announcements'), dryrun)
    if rubrics:
        download_rubrics(course, target, dryrun)
