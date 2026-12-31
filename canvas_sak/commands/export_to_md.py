import posixpath
import xml.etree.ElementTree as ET
from string import Template

from bs4 import BeautifulSoup

from canvas_sak.commands.download_canvas_course import discussion_filename, ensure_dirs
from canvas_sak.commands.rubrics import rubric_files
from canvas_sak.commands.upload_canvas_course import (CANVAS_FILES_ROOT, page_name_to_url,
                                                      template_identifiers)
from canvas_sak.core import *
from canvas_sak.html_to_md import NotMarkdown, Style, html_to_md, inline_md, normalize_html
from canvas_sak.md2fhtml import md2inlinehtmlstr
from canvas_sak.quiz_to_text2qti import bank_questions, quiz_questions, render_quiz
from canvas_sak.xml_util import child_text, format_points, parse_xml, utc_to_local

# --- templates --------------------------------------------------------------


class PageTemplate:
    """A page template (see upload-course-content) used in reverse: recovers
    the variables and body of a page that was rendered with it."""

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.used = False
        with open(path, "r", encoding="utf-8") as fd:
            self.text = fd.read()
        self.idents = template_identifiers(self.text)
        if "body" not in self.idents:
            raise click.BadParameter(f"{path} does not have a $body placeholder")
        # parse and serialize so that it is written the same way as the page
        text = str(BeautifulSoup(self.text, "html.parser")).strip()
        pattern, last, seen = "", 0, set()
        for m in Template.pattern.finditer(text):
            pattern += re.escape(text[last:m.start()])
            last = m.end()
            ident = m.group("named") or m.group("braced")
            if not ident:
                pattern += re.escape("$" if m.group("escaped") else m.group(0))
            elif ident in seen:
                pattern += f"(?P={ident})"
            else:
                seen.add(ident)
                pattern += f"(?P<{ident}>.*?)"
        self.regex = re.compile(pattern + re.escape(text[last:]), re.S)

    def match(self, html):
        """Return ({variable: markdown}, body markdown) or None."""
        m = self.regex.fullmatch(html.strip())
        if not m:
            return None
        variables = {}
        for ident, value in m.groupdict().items():
            if ident == "body" or not value:
                continue
            for style in (Style(False), Style(True)):
                try:
                    md = inline_md(BeautifulSoup(value, "html.parser").children, style, br="<br>").strip()
                except NotMarkdown:
                    return None
                if normalize_html(md2inlinehtmlstr(md)) == normalize_html(value):
                    break
            else:
                return None
            variables[ident] = md
        return variables, html_to_md(m.group("body"))


# --- the export -------------------------------------------------------------


MODULE_ITEM_TYPES = {
    "Assignment": "Assignment",
    "Attachment": "File",
    "DiscussionTopic": "Discussion",
    "Quizzes::Quiz": "Quiz",
    "WikiPage": "Page",
    "ContextModuleSubHeader": "SubHeader",
    "ExternalUrl": "ExternalUrl",
    "ContextExternalTool": "ExternalTool",
}

FILES_PREFIX = "web_resources/"
REFERENCE_RE = re.compile(r"^(?:\$|%24)(CANVAS_OBJECT_REFERENCE|WIKI_REFERENCE|CANVAS_COURSE_REFERENCE|IMS-CC-FILEBASE)"
                          r"(?:\$|%24)/?(.*)$", re.S)


class Resource(NamedTuple):
    type: str
    title: str
    path: str  # where it goes in the target directory
    data: object


class CourseExport:
    """The content of a canvas export, indexed by export identifier."""

    def __init__(self, archive):
        self.archive = archive
        self.names = {n for n in archive.namelist() if not n.endswith("/")}
        self.resources = {}
        self.paths = set()
        self.urls = {}  # identifier -> url in the original course
        self.unresolved = set()
        self.original_links = 0
        self.groups = {}
        self.banks = {}  # question banks
        self.modules = []
        self.read()

    def read_xml(self, name):
        return parse_xml(self.archive.read(name)) if name in self.names else None

    def add(self, identifier, type, title, path, data=None):
        base, ext = posixpath.splitext(path)
        count = 1
        # not every filesystem is case sensitive
        while path.lower() in self.paths:
            count += 1
            path = f"{base}-{count}{ext}"
        self.paths.add(path.lower())
        self.resources[identifier] = Resource(type, title, path, data)

    def read(self):
        root = self.read_xml("course_settings/assignment_groups.xml")
        for group in root.iter("assignmentGroup") if root is not None else []:
            self.groups[group.get("identifier")] = child_text(group, "title")

        root = self.read_xml("course_settings/module_meta.xml")
        self.modules = list(root.iter("module")) if root is not None else []
        for module in self.modules:
            self.resources[module.get("identifier")] = Resource("Module", child_text(module, "title"), "", None)

        for resource in self.read_xml("imsmanifest.xml").iter("resource"):
            href = resource.get("href") or ""
            if href.startswith(FILES_PREFIX):
                path = f"{CANVAS_FILES_ROOT}/{href[len(FILES_PREFIX):]}"
                self.resources[resource.get("identifier")] = Resource("File", path, f"files/{path}", None)

        topics, metas = {}, []
        for name in sorted(self.names):
            directory, _, base = name.rpartition("/")
            if name == "course_settings/syllabus.html":
                self.read_syllabus(name)
                continue
            if directory == "wiki_content" and base.endswith(".html"):
                self.read_page(name)
            elif base == "assignment_settings.xml":
                self.read_assignment(name, directory)
            elif base == "assessment_meta.xml":
                root = self.read_xml(name)
                title = child_text(root, "title")
                self.add(root.get("identifier"), "Quiz", title,
                         f"quizzes/{page_name_to_url(title).replace('/', '-')}.md", root)
            elif directory == "non_cc_assessments":
                root = self.read_xml(name)
                for bank in root.iter("objectbank"):
                    self.banks[bank.get("ident")] = root
            elif not directory and base.endswith(".xml") and base != "imsmanifest.xml":
                root = self.read_xml(name)
                if root.tag == "topicMeta":
                    metas.append(root)
                elif root.tag == "topic":
                    topics[base[:-len(".xml")]] = root
        for meta in metas:
            identifier = child_text(meta, "topic_id")
            if identifier not in topics:
                warn(f"no content found for discussion {child_text(meta, 'title')}")
                continue
            self.add_topic(identifier, meta, topics.pop(identifier))
        for identifier, topic in topics.items():
            self.add_topic(identifier, ET.Element("topicMeta"), topic)

        # canvas leaves the original url on some of the links. it can be used
        # for the other links to the same thing
        for resource in list(self.resources.values()):
            if isinstance(resource.data, tuple):
                for a in resource.data[1].find_all(["a", "img", "iframe"], attrs={"data-api-endpoint": True}):
                    m = REFERENCE_RE.match(a.get("href") or a.get("src") or "")
                    if m and m.group(1) == "CANVAS_OBJECT_REFERENCE":
                        identifier = re.split("[?#]", m.group(2))[0].rpartition("/")[2]
                        self.urls[identifier] = a["data-api-endpoint"].replace("/api/v1/", "/", 1)

    def read_page(self, name):
        soup = BeautifulSoup(self.archive.read(name).decode("utf-8"), "html.parser")
        meta = {m.get("name"): m.get("content") for m in soup.find_all("meta") if m.get("name")}
        title = soup.title.get_text().strip()
        self.add(meta.get("identifier", name), "Page", title,
                 f"pages/{page_name_to_url(title).replace('/', '-')}.md",
                 (meta, soup.body or soup, name[len("wiki_content/"):-len(".html")]))

    def read_syllabus(self, name):
        soup = BeautifulSoup(self.archive.read(name).decode("utf-8"), "html.parser")
        body = soup.body or soup
        if body.get_text(strip=True) or body.find(["img", "iframe"]):
            self.add(name, "Syllabus", "Syllabus", "syllabus.md", ({}, body))

    def read_assignment(self, name, directory):
        root = self.read_xml(name)
        title = child_text(root, "title")
        html = sorted(n for n in self.names if n.startswith(directory + "/") and n.endswith(".html"))
        soup = BeautifulSoup(self.archive.read(html[0]).decode("utf-8") if html else "", "html.parser")
        slug = posixpath.basename(html[0])[:-len(".html")] if html else page_name_to_url(title).replace("/", "-")
        self.add(root.get("identifier"), "Assignment", title, f"assignments/{slug}.md", (root, soup.body or soup))

    def add_topic(self, identifier, meta, topic):
        title = child_text(topic, "title") or child_text(meta, "title")
        kind = "Announcement" if child_text(meta, "type") == "announcement" else "Discussion"
        self.add(identifier, kind, title, f"{kind.lower()}s/{discussion_filename(title)}",
                 (meta, BeautifulSoup(topic.findtext("text") or "", "html.parser")))

    def of_type(self, type):
        return [r for r in self.resources.values() if r.type == type]

    # -- links

    def resolve(self, url, resource, images, is_image=False):
        """Turn an export reference into something that is useful in resource."""
        m = REFERENCE_RE.match(url)
        if not m:
            return url
        kind, rest = m.groups()
        rest, suffix = re.match(r"([^?#]*)(.*)", rest, re.S).groups()
        on_page = resource.type == "Page"
        # local links are relative to the file they are in
        parent = "../" if "/" in resource.path else ""

        if kind == "IMS-CC-FILEBASE":
            path = urllib.parse.unquote(rest)
            if resource.type == "Quiz" and is_image:
                # text2qti puts the image into the quiz
                return f"{parent}files/{CANVAS_FILES_ROOT}/{path}"
            if images is not None and FILES_PREFIX + path in self.names:
                # upload-course-content uploads images found relative to the page
                images.add(path)
                return path
            local = f"{parent}files/{CANVAS_FILES_ROOT}/{path}"
            self.unresolved.add((resource.path, local))
            return local
        if kind == "CANVAS_COURSE_REFERENCE":
            # everything is displayed at /courses/ID/KIND/ITEM
            return f"../{rest}{suffix}"

        identifier = rest.rpartition("/")[2]
        found = self.resources.get(identifier)
        if kind == "WIKI_REFERENCE" or rest.startswith("pages/"):
            slug = page_name_to_url(found.title) if found else identifier
            return f"{'' if on_page else '../pages/'}{slug}{suffix}"
        if found and found.type == "Module" and on_page and "]" not in found.title:
            return f"MODULE[{found.title}]"
        if identifier in self.urls:
            self.original_links += 1
            return self.urls[identifier] + suffix
        local = f"{parent}{found.path if found and found.path else rest}"
        self.unresolved.add((resource.path, local))
        return local

    def resolve_links(self, resource, soup=None):
        """Rewrite the references in resource and return the images it needs."""
        images = set()
        for tag in (soup or resource.data[1]).find_all(True):
            for attr in ("href", "src", "data"):
                if tag.get(attr):
                    is_page_image = tag.name == "img" and resource.type == "Page"
                    tag[attr] = self.resolve(tag[attr], resource, images if is_page_image else None,
                                             tag.name == "img")
        return images

    # -- rendering

    def assignment_headers(self, assignment):
        headers = {}
        if child_text(assignment, "points_possible"):
            headers["points"] = format_points(child_text(assignment, "points_possible"))
        group = self.groups.get(child_text(assignment, "assignment_group_identifierref"))
        if group:
            headers["assignment_group"] = group
        if assignment.tag == "assignment" and child_text(assignment, "submission_types") != "discussion_topic":
            headers["submission_types"] = child_text(assignment, "submission_types")
        for header, name in (("available", "unlock_at"), ("due", "due_at"), ("until", "lock_at")):
            if child_text(assignment, name):
                headers[header] = utc_to_local(child_text(assignment, name))
        return {k: v for k, v in headers.items() if v}

    def render_page(self, resource, templates):
        meta, soup = resource.data[:2]
        headers = {"title": resource.title}
        published = {"published": str(meta.get("workflow_state") != "unpublished").lower()}
        if meta.get("publish_at"):
            published["publish_at"] = meta["publish_at"]
        if meta.get("front_page") == "true":
            published["front_page"] = "true"
        html = soup.decode_contents()
        for template in templates:
            match = template.match(html)
            if match:
                template.used = True
                variables, body = match
                return render({**headers, "template": f"templates/{template.name}", **published, **variables}, body)
        return render({**headers, **published}, html_to_md(html))

    def render_topic(self, resource):
        meta, soup = resource.data
        headers = {"title": resource.title}
        assignment = meta.find("assignment")
        if assignment is not None:
            headers.update(self.assignment_headers(assignment))
        for name in ("allow_rating", "only_graders_can_rate"):
            if child_text(meta, name) == "true":
                headers[name] = "true"
        headers["published"] = str(child_text(meta, "workflow_state") != "unpublished").lower()
        return render(headers, html_to_md(soup.decode_contents()))

    def render_assignment(self, resource):
        root, soup = resource.data
        return render({"title": resource.title, **self.assignment_headers(root),
                       "published": str(child_text(root, "workflow_state") != "unpublished").lower()},
                      html_to_md(soup.decode_contents()))

    def quiz_qti(self, identifier):
        # the non_cc one has the questions that common cartridge can't express
        for name in (f"non_cc_assessments/{identifier}.xml.qti", f"{identifier}/assessment_qti.xml"):
            if name in self.names:
                return self.read_xml(name)
        return None

    def render_quiz(self, identifier, resource):
        qti = self.quiz_qti(identifier)
        if qti is None:
            warn(f"{resource.path}: the export does not have the questions")
            return None

        def resolve(html):
            soup = BeautifulSoup(html, "html.parser")
            self.resolve_links(resource, soup)
            return str(soup)

        root = resource.data
        assignment = root.find("assignment")
        headers = self.assignment_headers(assignment if assignment is not None else root)
        settings = {"assignment group": headers.get("assignment_group"),
                    **{k: headers.get(k) for k in ("available", "due", "until")}}
        result = render_quiz(root, qti, settings, self.banks, resolve)
        for message in result.warnings:
            warn(f"{resource.path}: {message}")
        return result.text

    def unused_bank_questions(self):
        """Count the questions in question banks that no quiz has a copy of"""
        used = set()
        for identifier, resource in self.resources.items():
            qti = self.quiz_qti(identifier) if resource.type == "Quiz" else None
            if qti is not None:
                used |= quiz_questions(qti)
        return len(set().union(*(bank_questions(b) for b in self.banks.values())) - used)

    def rubric_files(self):
        root = self.read_xml("course_settings/rubrics.xml")
        if root is None:
            return {}
        assignments = defaultdict(list)
        for resource in self.resources.values():
            data = resource.data[0] if isinstance(resource.data, tuple) else resource.data
            for assignment in data.iter("assignment") if isinstance(data, ET.Element) else []:
                assignments[child_text(assignment, "rubric_identifierref")].append(resource.title)

        def entry(element):
            return {"description": child_text(element, "description"),
                    "long_description": child_text(element, "long_description"),
                    "points": float(child_text(element, "points") or 0)}

        files, warnings = rubric_files([
            {"title": child_text(rubric, "title"), "points": float(child_text(rubric, "points_possible") or 0),
             "criteria": [{**entry(c), "ratings": [entry(r) for r in c.iter("rating")]}
                          for c in rubric.iter("criterion")],
             "assignments": assignments[rubric.get("identifier")]} for rubric in root.iter("rubric")])
        for message in warnings:
            warn(message)
        return files

    def render_modules(self):
        lines = []
        for module in self.modules:
            line = f"# {sanitize(child_text(module, 'title'))}"
            options = []
            if child_text(module, "unlock_at"):
                options.append(f"unlock={utc_to_local(child_text(module, 'unlock_at'))}")
            if child_text(module, "require_sequential_progress") == "true":
                options.append("sequential")
            prereqs = [sanitize(child_text(p, "title")) for p in module.iter("prerequisite")]
            if prereqs:
                options.append(f"prereqs={','.join(prereqs)}")
            published = child_text(module, "workflow_state") != "unpublished"
            if options or not published:
                # upload-course-content only looks for published in the first
                # option, and takes a module with other options as unpublished
                options.insert(0, f"published={published}")
            lines.append("; ".join([line] + options))
            for item in module.iter("item"):
                rendered = self.render_module_item(item)
                if rendered:
                    lines.append(rendered)
        return "".join(line + "\n" for line in lines)

    def render_module_item(self, item):
        title = child_text(item, "title")
        item_type = MODULE_ITEM_TYPES.get(child_text(item, "content_type"))
        if not item_type:
            warn(f"cannot render module item {title} of type {child_text(item, 'content_type')}")
            return None
        line = f"{'  ' * (int(child_text(item, 'indent') or 0) + 1)}* {sanitize(title)}; {item_type}"
        if child_text(item, "workflow_state") == "unpublished":
            line += "; published=False"
        if item_type.startswith("External"):
            url = child_text(item, "url").replace(";", "%3B")  # ; separates the options
            return f"{line}; newtab={child_text(item, 'new_tab') == 'true'}; url={url}"
        target = self.resources.get(child_text(item, "identifierref"))
        if target and target.title != sanitize(title):
            if ";" in target.title:
                warn(f"module item {title}: upload-course-content cannot find names with a ;")
            line += f"; target={target.title}"
        return line


def render(headers, body):
    lines = [f"{key}: {' '.join(value.split())}\n" for key, value in headers.items()]
    # the blank line keeps the body from being taken for a header
    return "".join(lines) + "\n" + (body + "\n" if body else "")


class Writer:
    """Writes files under target, or says what it would write."""

    def __init__(self, target, dryrun, force):
        self.target = target
        self.dryrun = dryrun
        self.force = force
        self.counts = defaultdict(int)

    def write(self, path, content):
        """content is a string, or a function that returns bytes"""
        if posixpath.isabs(path) or ".." in re.split(r"[/\\]", path):
            warn(f"skipping {path}: it is outside of the target directory")
            return
        full = os.path.join(self.target, *path.split("/"))
        if os.path.exists(full) and not self.force:
            warn(f"{full} already exists. skipping")
            return
        self.counts[path.split("/")[0]] += 1
        if self.dryrun:
            info(f"would write {full}")
            return
        info(f"writing {full}")
        data = content.encode("utf-8") if isinstance(content, str) else content()
        with open(ensure_dirs(full), "wb") as fd:
            fd.write(data)


@canvas_sak.command()
@click.argument("export", type=click.Path(exists=True, dir_okay=False))
@click.option("--dryrun/--no-dryrun", default=True, show_default=True, help="show what would happen, but don't do it.")
@click.option("--target", default=".", show_default=True, help="parent directory to write the content to.")
@click.option("--template", "template_files", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="page template the course's pages were made with. pages that match it are written with a template: "
                   "header, the values of its variables, and only their own content. can be repeated.")
@click.option("--force/--no-force", default=False, show_default=True, help="overwrite existing files")
def export_to_md(export, dryrun, target, template_files, force):
    """convert a canvas export to a directory of markdown files

    EXPORT is the .imscc file from Settings -> Export Course Content in canvas.

    the files are laid out the way upload-course-content and
    download-course-content expect. canvas is not accessed. content that markdown
    cannot express, such as styled blocks, is kept as html inside of the
    markdown file. quizzes are
    written in text2qti format: run text2qti on them, and upload the result with
    upload-qti-quiz.
    """
    templates = [PageTemplate(t) for t in template_files]
    try:
        archive = zipfile.ZipFile(export)
    except zipfile.BadZipFile:
        error(f"{export} is not a canvas export: it is not a zip file")
        sys.exit(2)
    with archive:
        if "imsmanifest.xml" not in archive.namelist():
            error(f"{export} is not a canvas export: it does not have an imsmanifest.xml")
            sys.exit(2)
        course = CourseExport(archive)
        writer = Writer(target, dryrun, force)

        # written even if it is empty: upload-course-content --all needs the file
        writer.write("modules", course.render_modules())
        images = set()
        for resource in course.of_type("Page"):
            images |= course.resolve_links(resource)
            writer.write(resource.path, course.render_page(resource, templates))
        for template in templates:
            if not template.used:
                warn(f"no page matches the template {template.path}")
            else:
                writer.write(f"templates/{template.name}", template.text)
        for resource in course.of_type("Discussion") + course.of_type("Announcement"):
            course.resolve_links(resource)
            writer.write(resource.path, course.render_topic(resource))
        for resource in course.of_type("Assignment"):
            course.resolve_links(resource)
            writer.write(resource.path, course.render_assignment(resource))
        for path, content in course.rubric_files().items():
            writer.write(path, content)
        for identifier, resource in list(course.resources.items()):
            if resource.type == "Quiz":
                content = course.render_quiz(identifier, resource)
                if content:
                    writer.write(resource.path, content)
        for resource in course.of_type("Syllabus"):
            course.resolve_links(resource)
            writer.write(resource.path, render({"title": resource.title},
                                               html_to_md(resource.data[1].decode_contents())))
            warn(f"{resource.path}: upload-course-content doesn't upload the syllabus")
        for image in sorted(images):
            writer.write(f"pages/{image}", lambda name=FILES_PREFIX + image: archive.read(name))
        for name in sorted(course.names):
            if name.startswith(FILES_PREFIX) and not name.endswith("/"):
                writer.write(f"files/{CANVAS_FILES_ROOT}/{name[len(FILES_PREFIX):]}",
                             lambda name=name: archive.read(name))

        for path, link in sorted(course.unresolved):
            warn(f"{path}: the link to {link} only works locally. it needs a canvas url before uploading")
        if course.original_links:
            links = "link points" if course.original_links == 1 else "links point"
            warn(f"{course.original_links} {links} to the original course")
        unused = course.unused_bank_questions()
        if unused:
            warn(f"{unused} {'question is' if unused == 1 else 'questions are'} in a question bank but not in a quiz, "
                 f"and {'was' if unused == 1 else 'were'} not converted")
        output(f"{'would write' if dryrun else 'wrote'} "
               f"{', '.join(f'{count} {kind}' for kind, count in writer.counts.items()) or 'nothing'}")
        if dryrun:
            warn("This was a dryrun. Nothing has been written.")
