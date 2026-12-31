import re
from bs4 import BeautifulSoup
from canvasapi.util import combine_kwargs
from canvas_sak.core import *


def filter_assignment_associations(associations):
    """Return rubric associations that link to an assignment.

    Canvas returns a rubric's associations with use_for_grading sometimes
    False even when the rubric is attached to the assignment for grading,
    so we list every Assignment-typed association rather than filter on
    use_for_grading.
    """
    return [assoc for assoc in associations
            if assoc.get('association_type') == 'Assignment']


def find_by_name(items, name, get_name, partial=True):
    """Find items by name: exact match first, then case-insensitive partial.

    spaces around names are ignored, because they are lost in files"""
    name = name.strip()
    exact = [i for i in items if get_name(i).strip() == name]
    if exact or not partial:
        return exact
    return [i for i in items if name.lower() in get_name(i).lower()]


def find_rubrics_by_name(rubrics_list, name):
    return find_by_name(rubrics_list, name, lambda r: getattr(r, 'title', ''))


def _fmt_pts(points):
    """Render 10.0 as 10 but leave non-integral points alone."""
    if isinstance(points, float) and points.is_integer():
        return int(points)
    return points


def _html_to_text(html):
    """Undo what canvas does to the long description of a criterion when it is
    saved: it escapes the text, and adds tags for newlines, links and quotes"""
    # the <br/>\r\n of the last line of a quote is split by the end of the quote
    html = re.sub(r"<br\s*/?>\r?((?:</div>)*)\n?", r"\1\n", html or "")
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.select("a.show_quoted_text_link"):
        link.decompose()
    return soup.get_text()


def _format_entry(marker, name, points, long_description=None):
    """Format a title, criterion or rating as a list of lines. as in markdown, the
    text of a list item continues on lines that are indented"""
    name = " ".join((name or "").split("\n")).strip()
    header = f"{marker}{name} (N/A)" if points in (None, 'N/A') else f"{marker}{name} ({_fmt_pts(points)} pts)"
    first, *rest = (long_description or "").strip().splitlines() or [""]
    lines = [f"{header}: {first.rstrip()}" if first else header]
    for line in rest:
        text = line.strip()
        if CRITERION_RE.match(text) or RATING_RE.match(text) or ESCAPED_RE.match(text):
            line = line.replace(text, "\\" + text)
        lines.append((" " * len(marker) + line).rstrip())
    return lines


def format_rubric_definition(title, points, criteria):
    """Format a rubric's criteria and ratings in the format
    parse_rubric_definitions accepts:

        Title (20 pts)
        * Criterion (10 pts): optional long description
          that can have more lines
          - Rating (10 pts): optional long description
            that can have more lines
    """
    lines = _format_entry("", title, points)
    for criterion in criteria:
        # the only text of a rubric that canvas keeps as html
        lines += _format_entry("* ", criterion.get('description'), criterion.get('points') or 0,
                               _html_to_text(criterion.get('long_description')))
        for rating in criterion.get('ratings') or []:
            lines += _format_entry("  - ", rating.get('description'), rating.get('points') or 0,
                                   rating.get('long_description'))
    return lines


def format_rubric_associations(title, points, assignments):
    """Format the assignments of a rubric in the format parse_rubrics_file accepts:

        Title (20 pts)
          - Assignment
    """
    return _format_entry("", title, points) + ([f"  - {name}" for name in assignments] or ["  (no assignments)"])


# criterion/rating lines: name, then "(N pts)", then an optional long description
CRITERION_RE = re.compile(r'^\*\s*(.+?)\s*\(([\d.]+)\s*pts?\)\s*(?::\s*(.*))?$')
RATING_RE = re.compile(r'^-\s*(.+?)\s*\(([\d.]+)\s*pts?\)\s*(?::\s*(.*))?$')
# a line of text that would otherwise be taken for a criterion or rating
ESCAPED_RE = re.compile(r'^\\(?=[\\*-])')


def is_rubric_definition_file(lines):
    """A file with criterion lines ("* name (N pts)") holds rubric definitions,
    as opposed to rubric-to-assignment associations."""
    return any(CRITERION_RE.match(line.strip()) for line in lines)


def parse_rubric_definitions(lines):
    """Parse rubric definition lines into
    [{title, criteria: [{description, points, long_description?, ratings: [...]}]}]"""
    rubrics = []
    current_rubric = None
    current_criterion = None
    # the criterion or rating that indented lines of text belong to
    entry = None
    title_indent = entry_indent = blank_lines = 0

    for line in lines:
        stripped = line.strip()
        if not stripped:
            blank_lines += 1
            continue
        indent = len(line) - len(line.lstrip())

        criterion = CRITERION_RE.match(stripped) if current_rubric is not None else None
        rating = RATING_RE.match(stripped) if current_criterion is not None else None
        match = criterion or rating
        if match:
            entry = {'description': match.group(1), 'points': float(match.group(2))}
            if match.group(3):
                entry['long_description'] = match.group(3)
            if criterion:
                entry['ratings'] = []
                current_criterion = entry
                current_rubric['criteria'].append(entry)
            else:
                current_criterion['ratings'].append(entry)
            entry_indent, blank_lines = indent, 0
            continue

        match = re.match(r'^(.+?)\s*\(\s*(?:[\d.]+\s*pts?|N/A)\s*\)\s*$', stripped, re.IGNORECASE)
        if match and not stripped.startswith(('-', '*')) and (entry is None or indent <= title_indent):
            current_rubric = {'title': match.group(1), 'criteria': []}
            current_criterion = entry = None
            title_indent, blank_lines = indent, 0
            rubrics.append(current_rubric)
        elif entry is not None and indent > entry_indent:
            # the text of a list item starts after its marker
            text = " " * (indent - entry_indent - 2) + ESCAPED_RE.sub("", stripped)
            if 'long_description' in entry:
                text = entry['long_description'] + "\n" * (blank_lines + 1) + text
            entry['long_description'] = text
            blank_lines = 0
        elif entry is not None:
            warn(f"ignoring a line that is not indented like the text above it: {stripped}")

    return rubrics


def select_rubric_definitions(definitions, name):
    """Pick the parsed definition(s) matching name: a lone definition matches
    unconditionally, otherwise exact title match first, then case-insensitive
    partial."""
    if len(definitions) == 1:
        return definitions
    return find_by_name(definitions, name, lambda d: d['title'])


def build_criteria_param(criteria):
    """Convert parsed criteria into the indexed-hash form the Canvas API expects."""
    return {
        str(i): {
            'description': criterion['description'],
            'long_description': criterion.get('long_description', ''),
            'points': criterion['points'],
            'ratings': {
                str(j): {
                    'description': rating['description'],
                    'long_description': rating.get('long_description', ''),
                    'points': rating['points'],
                }
                for j, rating in enumerate(criterion.get('ratings', []))
            },
        }
        for i, criterion in enumerate(criteria)
    }


# where {upload,download}-course-content keep the rubrics
RUBRICS_DIR = "rubrics"
ASSIGNMENT_RUBRICS_FILE = "ASSIGNMENT_RUBRICS.md"


def rubric_files(rubrics):
    """Lay out the rubrics of a course as files.

    rubrics is a list of {title, points, criteria, assignments (names)}. each
    rubric goes to a file named after the first assignment that uses it, and
    ASSIGNMENT_RUBRICS.md has the assignments of each rubric.

    Returns ({path: content}, warnings).
    """
    merged = {}
    for rubric in rubrics:
        title = rubric['title'].strip()
        definition = "\n".join(format_rubric_definition(title, rubric['points'], rubric['criteria'])) + "\n"
        # canvas makes a copy of a rubric when it is used for another assignment
        assignments = merged.setdefault((title, definition), (rubric['points'], []))[1]
        assignments.extend(name.strip() for name in rubric['assignments'])

    files, used, warnings, associations = {}, set(), [], []
    titles = [title for title, _ in merged]
    for title in dict.fromkeys(titles):
        if titles.count(title) > 1:
            warnings.append(f"there are {titles.count(title)} different rubrics called {title}. "
                            "rename them, otherwise they cannot be told apart when uploading")
    for (title, definition), (points, assignments) in merged.items():
        name = unique_name(safe_filename(assignments[0] if assignments else title) + ".md", used)
        files[f"{RUBRICS_DIR}/{name}"] = definition
        associations += format_rubric_associations(title, points, assignments)
    if files:
        files[ASSIGNMENT_RUBRICS_FILE] = "\n".join(associations) + "\n"
    return files, warnings


def fetch_rubrics(course):
    """Generate the {title, points, criteria, assignments (names)} of each rubric of a course"""
    names = {a.id: a.name for a in course.get_assignments()}
    for rubric in course.get_rubrics():
        title = getattr(rubric, 'title', 'Untitled')
        try:
            detailed = course.get_rubric(rubric.id, include=['assignment_associations'])
        except Exception as e:
            warn(f"could not fetch rubric {title}: {e}")
            continue
        ids = [a.get('association_id')
               for a in filter_assignment_associations(getattr(detailed, 'associations', None) or [])]
        yield {'title': title, 'points': getattr(rubric, 'points_possible', None),
               'criteria': getattr(detailed, 'data', None) or [],
               'assignments': [names.get(id, f"Assignment ID {id}") for id in ids]}


@host_call
def update_rubric(course, rubric_id, body):
    course._requester.request('PUT', f'courses/{course.id}/rubrics/{rubric_id}', _kwargs=combine_kwargs(rubric=body))


def save_rubric(course, spec, rubric_id, dryrun):
    """Update a rubric with a parsed definition, or create it if rubric_id is None.

    Returns the id of the rubric, or None if it was not saved."""
    action = 'create' if rubric_id is None else 'update'
    description = (f"rubric {spec['title']} ({len(spec['criteria'])} criteria, "
                   f"{_fmt_pts(sum(c['points'] for c in spec['criteria']))} pts)")
    if dryrun:
        info(f"would {action} {description}")
        return None
    body = {'title': spec['title'], 'criteria': build_criteria_param(spec['criteria'])}
    try:
        if rubric_id is None:
            rubric_id = course.create_rubric(rubric=body)['rubric'].id
        else:
            update_rubric(course, rubric_id, body)
    except Exception as e:
        warn(f"failed to {action} {description}: {e}")
        return None
    info(f"{action}d {description}")
    return rubric_id


def attach_rubrics(course, associations, rubric_ids, dryrun, force, partial):
    """Attach rubrics to assignments.

    associations comes from parse_rubrics_file, and rubric_ids has the list of
    ids for each title (see rubric_ids_by_title). force replaces the rubric of
    an assignment that already has a different one. partial also accepts part of
    an assignment's name.

    Returns what could not be attached: titles, or "title for assignment".
    """
    failed = []
    assignments = list(course.get_assignments())
    # {assignment id: (rubric id, used for grading)}, kept up to date because the
    # assignment can be listed again under another rubric
    attached = {a.id: ((getattr(a, 'rubric_settings', None) or {}).get('id'),
                       getattr(a, 'use_rubric_for_grading', True)) for a in assignments}
    for title, names in associations:
        ids = rubric_ids.get(title, [])
        if not ids:
            warn(f"rubric {title} not found")
            failed.append(title)
            continue
        if names and len(ids) > 1:
            warn(f"not attaching rubric {title}: the course has {len(ids)} rubrics with that title")
            failed.append(title)
            continue
        for name in names:
            matches = find_by_name(assignments, name, lambda a: a.name, partial)
            if len(matches) != 1:
                warn(f"cannot attach rubric {title}: " +
                     (f"{name} matches {[a.name for a in matches[:5]]}" if matches else f"assignment {name} not found"))
                if matches or not dryrun:  # a dry run doesn't make the assignments that come before the rubrics
                    failed.append(f"{title} for {name}")
                continue
            assignment = matches[0]
            current, graded = attached[assignment.id]
            if current is not None and current == ids[0] and (graded or not force):
                info(f"rubric {title} already attached to {assignment.name}")
            elif current is not None and not force:
                warn(f"{assignment.name} has a different rubric. use --force to replace it with {title}")
            else:
                if dryrun:
                    info(f"would attach {title} to {assignment.name}")
                else:
                    try:
                        course.create_rubric_association(rubric_association={
                            'rubric_id': ids[0],
                            'association_id': assignment.id,
                            'association_type': 'Assignment',
                            'use_for_grading': True,
                            'purpose': 'grading'
                        })
                        info(f"attached {title} to {assignment.name}")
                    except Exception as e:
                        warn(f"failed to attach {title} to {assignment.name}: {e}")
                        failed.append(f"{title} for {assignment.name}")
                        continue
                attached[assignment.id] = (ids[0], True)
    return failed


def rubric_ids_by_title(rubrics_list):
    """Map each title, without the spaces around it that are lost in files, to the ids of its rubrics"""
    ids = defaultdict(list)
    for rubric in rubrics_list:
        ids[getattr(rubric, 'title', '').strip()].append(rubric.id)
    return ids


def parse_rubrics_file(file):
    """Parse a rubrics file and return a list of (rubric_name, [assignment_name, ...])"""
    rubrics = []
    current_rubric = None
    current_assignments = []

    # Patterns to skip (info/status messages)
    skip_patterns = [
        r'^accessing canvas',
        r'^Rubrics for .+:$',
        r'^\(no assignments\)$',
        r'^No rubrics found',
    ]

    for line in file:
        line = line.rstrip('\n\r')

        # Skip empty lines
        if not line.strip():
            continue

        stripped = line.strip()

        # Skip known info/status lines
        if any(re.match(pat, stripped, re.IGNORECASE) for pat in skip_patterns):
            continue

        # Match assignment line: starts with "-" with optional whitespace around it
        assignment_match = re.match(r'^\s*-\s*(.+)$', line)
        if assignment_match and current_rubric:
            assignment_name = assignment_match.group(1).strip()
            if assignment_name:
                current_assignments.append(assignment_name)
            continue

        # Skip lines ending with colon (headers)
        if stripped.endswith(':'):
            continue

        # Match rubric line: must have "(XX pts)" or "(N/A)" or similar at end
        rubric_match = re.match(r'^(.+?)\s*\([\d.]+\s*(?:pts?)?\s*\)\s*$', stripped)
        if not rubric_match:
            rubric_match = re.match(r'^(.+?)\s*\(N/A\)\s*$', stripped, re.IGNORECASE)

        if rubric_match and not stripped.startswith('-'):
            # Save previous rubric if exists
            if current_rubric:
                rubrics.append((current_rubric, current_assignments))

            current_rubric = rubric_match.group(1).strip()
            current_assignments = []

    # Save last rubric
    if current_rubric:
        rubrics.append((current_rubric, current_assignments))

    return rubrics


@canvas_sak.command()
@click.argument("course")
@click.argument("rubric", required=False)
@click.option("--active/--inactive", default=True, help="match only active courses")
@click.option("--update-with", "update_file", type=click.File('r'), default=None,
              help="File with rubric assignments to apply (same format as output)")
@click.option("--dryrun/--no-dryrun", default=True, help="Only show what would be changed")
def rubrics(course, rubric, active, update_file, dryrun):
    '''List rubrics and their associated assignments for a course.

    COURSE is a partial course name to match.

    RUBRIC is an optional rubric name (partial match); if given, that rubric's
    criteria and ratings are displayed in a format that can be saved to a
    file, edited, and applied with --update-with to update the rubric (or
    create it in another course).

    Without RUBRIC, --update-with applies rubric-to-assignment associations
    (the no-argument listing format). With RUBRIC, --update-with instead
    applies a rubric definition (the single-rubric format) to update or
    create that rubric.

    Examples:

        canvas-sak rubrics "CS101"

        canvas-sak rubrics "CS101" "Project Rubric" > rubric.txt

        canvas-sak rubrics "CS101" "Project Rubric" --update-with rubric.txt --no-dryrun
    '''

    canvas = get_canvas_object()
    course = get_course(canvas, course, is_active=active)

    rubrics_list = list(course.get_rubrics())

    if update_file:
        update_lines = update_file.read().splitlines()

        if rubric:
            # Definition mode: update or create the named rubric from the file
            definitions = [d for d in parse_rubric_definitions(update_lines)
                           if d['criteria']]
            if not definitions:
                error("No rubric definition (criteria lines starting with '*') found in file")
                sys.exit(2)

            selected = select_rubric_definitions(definitions, rubric)
            if not selected:
                error(f'No rubric definition matching "{rubric}" in file: '
                      f'{[d["title"] for d in definitions]}')
                sys.exit(2)
            if len(selected) > 1:
                error(f'Multiple rubric definitions match "{rubric}": '
                      f'{[d["title"] for d in selected]}')
                sys.exit(2)
            targets = find_rubrics_by_name(rubrics_list, rubric)
            if len(targets) > 1:
                error(f'Multiple rubrics match "{rubric}" in course: '
                      f'{[getattr(r, "title", "") for r in targets]}')
                sys.exit(2)
            save_rubric(course, selected[0], targets[0].id if targets else None, dryrun)
            if dryrun:
                dryrun_warn()
            return

        # Association mode: apply rubric-to-assignment associations from file
        if is_rubric_definition_file(update_lines):
            error("File contains a rubric definition; "
                  "specify the rubric name to update a rubric's criteria")
            sys.exit(2)

        parsed = parse_rubrics_file(update_lines)

        if not parsed:
            error("No rubrics found in file")
            sys.exit(2)

        attach_rubrics(course, parsed, rubric_ids_by_title(rubrics_list), dryrun, force=True, partial=True)
        if dryrun:
            dryrun_warn()
        return

    if rubric:
        # Single-rubric mode: display the rubric's definition in --update-with format
        matches = find_rubrics_by_name(rubrics_list, rubric)
        if not matches:
            error(f'Rubric "{rubric}" not found in course')
            sys.exit(2)
        if len(matches) > 1:
            error(f'Multiple rubrics match "{rubric}": '
                  f'{[getattr(r, "title", "") for r in matches]}')
            sys.exit(2)

        matched = matches[0]
        title = getattr(matched, 'title', 'Untitled')
        points = getattr(matched, 'points_possible', 'N/A')

        criteria = getattr(matched, 'data', None)
        if criteria is None:
            detailed_rubric = course.get_rubric(matched.id)
            criteria = getattr(detailed_rubric, 'data', []) or []

        for line in format_rubric_definition(title, points, criteria):
            output(line)
        return

    # List mode: show rubrics and associations
    info(f"Rubrics for {course.name}:")

    if not rubrics_list:
        output("  No rubrics found")
        return

    for rubric in fetch_rubrics(course):
        for line in format_rubric_associations(rubric['title'], rubric['points'], rubric['assignments']):
            output(line)
