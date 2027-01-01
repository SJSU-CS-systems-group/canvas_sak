"""The gradebook of a course: a sheet that only the user can see, which has the students and their grades.

It can also be changed by hand. The tool finds students by their email and assignments by their id, so rows and columns
can be moved, and it only writes the cells that it changes. The totals are formulas."""

import re
from collections import defaultdict
from functools import cached_property
from types import SimpleNamespace

from canvas_sak.commands.list_students import ENROLLMENT_TYPE_NAMES
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import CourseError, now, parse_utc, to_utc
from canvas_sak.xml_util import format_points

ROSTER, GRADES, COMMENTS, RUBRIC_SCORES, QUIZ_SCORES = 1, 2, 3, 4, 5
CURRENT, FINAL = "Current score", "Final score"
# number of each tab: its name, and its first columns
TABS = {ROSTER: ("Roster", ["Name", "Email", "Login", "Student ID", "Section", "Role"]),
        GRADES: ("Grades", ["Name", "Email", "Section", CURRENT, FINAL]),
        COMMENTS: ("Comments", ["Email", "Assignment ID", "Assignment", "Author", "Date", "Comment"]),
        RUBRIC_SCORES: ("Rubric scores", ["Email", "Assignment ID", "Assignment", "Criterion ID", "Criterion", "Points", "Comment"]),
        # Grade is what was put in Grades. if that is different now, somebody changed it
        QUIZ_SCORES: ("Quiz scores", ["Email", "Assignment ID", "Assignment", "Answers", "Last answer", "Score", "Fudge points", "Grade"])}
# the rows that Grades has before the students. COUNTS has the id of the group if the assignment is part of the totals
IDS, GROUPS, COUNTS, POINTS = 1, 2, 3, 4
LABELS = {IDS: "Assignment ID", GROUPS: "Group", COUNTS: "Counts in group", POINTS: "Points"}
FIRST_STUDENT = 5

EMAIL = re.compile(r"[^@\s,;:<>\"()]+@[^@\s,;:<>\"()]+")
ROLES = {name.lower(): type for type, name in ENROLLMENT_TYPE_NAMES.items()}


class Formula(str):
    pass


def text(value):
    return "" if value is None else str(value).strip()


def to_cell(value):
    """Return what Google has for None, a number, a text, or a Formula"""
    if value is None:
        return {}
    kind = "formulaValue" if isinstance(value, Formula) else "stringValue" if isinstance(value, str) else "numberValue"
    return {"userEnteredValue": {kind: str(value) if isinstance(value, str) else value}}


def column_name(column):
    """Return the name that a sheet has for a column: A is 0"""
    name = ""
    while column >= 0:
        column, letter = divmod(column, 26)
        name = chr(ord("A") + letter) + name
        column -= 1
    return name


class Table:
    """A tab. what is put in it is only in changes until it is sent"""
    is_new = False

    def __init__(self, sheet):
        self.number = sheet["properties"]["sheetId"]
        self.title = sheet["properties"]["title"]
        self.grid = sheet["properties"]["gridProperties"]
        self.entered, self.cells, self.changes = {}, {}, {}
        self.errors = {}  # the messages of the formulas that don't work
        for block in sheet.get("data", []):
            for row, line in enumerate(block.get("rowData", []), block.get("startRow", 0)):
                for column, cell in enumerate(line.get("values", []), block.get("startColumn", 0)):
                    error = cell.get("effectiveValue", {}).get("errorValue")
                    if error:
                        self.errors[row, column] = error.get("message") or error.get("type")
                    for values, kind in (self.entered, "userEnteredValue"), (self.cells, "effectiveValue"):
                        value = self.parse(cell.get(kind))
                        if value is not None:
                            values[row, column] = value
        used = {*self.entered, *self.cells, *self.errors}  # a formula can have an error, or show nothing
        self.height = max((row for row, _ in used), default=-1) + 1
        self.width = max((column for _, column in used), default=-1) + 1

    @classmethod
    def missing(cls, number):
        """Return a tab that the sheet doesn't have yet. it gets there with the first change"""
        title, names = TABS[number]
        header = [{"values": [{"effectiveValue": {"stringValue": name}} for name in names]}]
        table = cls({**google.add_tab(number, title, 1)["addSheet"], "data": [{"rowData": header}]})
        table.is_new = True
        return table

    def parse(self, value):
        if not value or "errorValue" in value:
            return None
        (kind, content), = value.items()
        if kind == "formulaValue":
            return Formula(content)
        if isinstance(content, float) and content.is_integer():
            return int(content)
        return None if content == "" else content

    def get(self, row, column):
        """Return what is in a cell that is needed. somebody can have a formula that doesn't work somewhere else"""
        if (row, column) in self.errors:
            raise CourseError(f"{self.title} in the gradebook has an error in {column_name(column)}{row + 1}: "
                              f"{self.errors[row, column]}")
        return self.cells.get((row, column))

    def column(self, name):
        for column in range(self.width):
            if self.number == GRADES and isinstance(self.cells.get((IDS, column)), int):
                continue  # an assignment can have any name
            if text(self.cells.get((0, column))).lower() == name.lower():
                return column
        raise CourseError(f"{self.title} in the gradebook has no column {name}")

    def rows(self, names):
        """Yield (row, [the texts in the columns with these names]) for what is below the names"""
        columns = [self.column(name) for name in names]
        for row in range(1, self.height):
            texts = [text(self.get(row, column)) for column in columns]
            if any(texts):
                yield row, texts

    def put(self, row, column, value):
        """value is None, a number, a text, or a Formula"""
        value = None if value == "" else value
        entered = self.entered.get((row, column))
        if entered != value or isinstance(entered, Formula) != isinstance(value, Formula):
            self.changes[row, column] = value

    def append(self, names, values):
        row = max([self.height, *(row + 1 for row, _ in self.changes)])
        for name, value in zip(names, values):
            self.put(row, self.column(name), value)

    def requests(self):
        """Return what Google needs to make the changes"""
        needed = []
        if self.is_new and self.changes:
            needed.append(google.add_tab(self.number, self.title, 1))
            self.changes.update({(0, column): name for (_, column), name in self.cells.items()})
        # it can't write outside of the grid. there is some space left for the next time
        for axis, dimension, count, space in (0, "ROWS", "rowCount", 200), (1, "COLUMNS", "columnCount", 20):
            missing = max((place[axis] + 1 for place in self.changes), default=0) - self.grid[count]
            if missing > 0:
                needed.append({"appendDimension": {"sheetId": self.number, "dimension": dimension, "length": missing + space}})
        last = None
        for (row, column), value in sorted(self.changes.items(), key=lambda change: change[0]):
            if last != (row, column - 1):
                values = []
                needed.append({"updateCells": {
                    "start": {"sheetId": self.number, "rowIndex": row, "columnIndex": column},
                    "rows": [{"values": values}], "fields": "userEnteredValue"}})
            values.append(to_cell(value))
            last = row, column
        return needed


def total(row, spans, weights, is_final):
    """Return the formula for the total of a student, as canvas calculates it. weights has all groups of the course:
    {id: weight}. spans are the columns with the assignments: [(first, last)]"""
    def add(parts):
        return parts[0] if len(parts) == 1 else f"({'+'.join(parts)})"

    def sums(test):
        """Return the formulas for the score, and for the points, of the assignments whose COUNTS pass the test"""
        earned, points = [], []
        for first, last in map(lambda span: map(column_name, span), spans):
            counts, possible = (f"${first}${header + 1}:${last}${header + 1}" for header in (COUNTS, POINTS))
            scores = f"${first}{row + 1}:${last}{row + 1}"
            # SUMPRODUCT takes a text, such as a letter grade, for 0
            earned.append(f"SUMPRODUCT({test.format(counts)}*1,{scores})")
            points.append(f"SUMPRODUCT({test.format(counts)}*{'1' if is_final else f'ISNUMBER({scores})'},{possible})")
        return add(earned), add(points)

    if any(weights.values()):
        parts = [(format_points(weight), *sums(f"({{}}={id})")) for id, weight in weights.items() if weight]
        score = "+".join(f"IF({points}>0,{weight}*{earned}/{points},0)" for weight, earned, points in parts)
        # a group without grades doesn't count, and then the others count more
        whole = "+".join(f"IF({points}>0,{weight},0)" for weight, _, points in parts)
        value = f"({score})*100/MIN(100,{whole})"
    else:
        earned, points = sums("ISNUMBER({})")
        value = f"100*{earned}/{points}"
    return Formula(f'=IFERROR(ROUND({value},2),"")')


def to_value(assignment, posted):
    """Return what the gradebook has for a grade that a command posts, as canvas reads it: a score, or a text"""
    if posted is None or isinstance(posted, (int, float)):
        return posted
    posted = str(posted).strip()
    points = assignment.points_possible or 0
    if re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)%?", posted):
        return float(posted[:-1]) * points / 100 if posted.endswith("%") else float(posted)
    passed = {"complete": True, "pass": True, "incomplete": False, "fail": False}.get(posted.lower())
    if passed is None or assignment.grading_type in ("letter_grade", "gpa_scale"):
        return posted or None
    if points:
        return points if passed else 0
    # without points there is no score that says it
    return 0 if assignment.grading_type != "pass_fail" else "complete" if passed else "incomplete"


def to_grade(assignment, value):
    """Return the score and the grade that canvas would show for what is in the gradebook"""
    if value is None or isinstance(value, str):
        return None, value
    if assignment.grading_type == "percent" and assignment.points_possible:
        return float(value), f"{format_points(value * 100 / assignment.points_possible)}%"
    if assignment.grading_type == "pass_fail":
        return float(value), "complete" if value else "incomplete"
    return float(value), format_points(value)


class Person(SimpleNamespace):
    """id is the email"""

    def __str__(self):
        return f"{self.name} ({self.id})"

    def get_profile(self, include=()):  # include is only for compatibility with canvas
        return {"name": self.name, "primary_email": self.email, "links": []}


def todo_items(course):
    """Return what is due, and isn't graded yet. it isn't known who handed something in, so it counts everybody"""
    for assignment in course.get_assignments():
        dates = [date for date in (assignment.due_at, *(o.get("due_at") for o in assignment.overrides)) if date]
        if (assignment.published and assignment.grading_type != "not_graded" and dates and parse_utc(min(dates)) <= now()
                and assignment.id not in course.settings.get("todo_ignored", [])):
            missing = [submission for submission in assignment.get_submissions() if submission.grade is None]
            if missing:
                yield SimpleNamespace(context_name=course.name, type="grading", needs_grading_count=len(missing),
                                      assignment={"name": assignment.name, "due_at": assignment.due_at}, course=course, id=assignment.id)


def ignore_todo_item(item):
    item.course.settings.setdefault("todo_ignored", []).append(item.id)
    item.course.save_settings()


class Submission:
    def __init__(self, gradebook, assignment, person, value):
        self.gradebook, self.assignment, self.person = gradebook, assignment, person
        self.user_id, self.assignment_id = person.id, assignment.id
        self.score, self.grade = to_grade(assignment, value)

    def __str__(self):
        return f"{self.assignment_id}-{self.user_id}"

    @cached_property
    def cached_due_date(self):
        """when the student has to hand it in, which depends on their sections"""
        from canvas_sak.uncanvas.student_sheets import due_date
        return due_date(self.assignment, self.person)

    @property
    def cached_due_date_date(self):
        return parse_utc(self.cached_due_date)

    @cached_property
    def submission_comments(self):
        return self.gradebook.comments(self.user_id, self.assignment_id)

    @property
    def attachments(self):
        """what the student handed in"""
        from canvas_sak.uncanvas.submissions import handed_in
        if self.assignment_id not in self.gradebook.handed_in:
            self.gradebook.handed_in[self.assignment_id] = handed_in(self.assignment)
        return self.gradebook.handed_in[self.assignment_id].get(self.user_id, [])

    @property
    def discussion_entries(self):
        """what the student posted. as in canvas, only the submissions of a discussion have this"""
        if not self.assignment.discussion:
            raise AttributeError("discussion_entries")
        return [entry for entry in self.assignment.discussion.entries if entry["user_id"] == self.user_id]

    @cached_property
    def rubric_assessment(self):
        return self.gradebook.rubric_scores(self.user_id, self.assignment_id)

    def edit(self, submission=None, comment=None, rubric_assessment=None):
        key = self.user_id, self.assignment_id
        if "posted_grade" in (submission or {}):
            value = to_value(self.assignment, submission["posted_grade"])
            self.gradebook.new_grades[key] = value
            self.score, self.grade = to_grade(self.assignment, value)
        if (comment or {}).get("text_comment"):
            self.gradebook.new_comments.append((key, comment["text_comment"]))
        for id, entry in (rubric_assessment or {}).items():
            self.gradebook.new_rubric_scores[(*key, id)] = entry
        return self


class Gradebook:
    """The commands change it with Submission.edit. nothing is written before save()"""

    def __init__(self, course):
        self.course = course
        self.new_grades = {}  # (email, assignment id): value
        self.new_comments = []  # ((email, assignment id), text)
        self.new_rubric_scores = {}  # (email, assignment id, criterion id): {"points", "comments"}
        self.new_quiz_scores = {}  # (email, assignment id): {name of the column: value}
        self.deleted_comments = []  # [email, assignment id, author, date, text]
        self._google = self._tables = None
        self._entries = {}  # the rows that entries() found in the tables
        self.handed_in = {}  # assignment id: {email: [attachments]}

    # Google

    @property
    def id(self):
        return self.course.settings.get("gradebook")

    @property
    def url(self):
        return f"https://docs.google.com/spreadsheets/d/{self.id}/edit"

    def call(self, method, *args):
        try:
            self._google = self._google or google.connect(["files"])
            return getattr(self._google, method)(*args)
        except google.GoogleError as e:
            if e.status == 404:
                raise CourseError("the gradebook of the course is gone. somebody else made it, or it is deleted")
            raise

    def load(self):
        """Return the tabs, as they are now"""
        if not self.id:
            raise CourseError(f"{self.course.name} has no gradebook yet. make it with: uncanvas-sak sync")
        tables = {sheet["properties"]["sheetId"]: Table(sheet) for sheet in self.call("read_sheet", self.id)}
        for number, (title, _) in TABS.items():
            if number == QUIZ_SCORES and number not in tables:  # an older version made the gradebook
                tables[number] = Table.missing(number)
            if number not in tables:
                raise CourseError(f"the gradebook has no {title} any more. get it back with File > Version history")
        return tables

    @property
    def tables(self):
        if not self._tables:
            self._tables, self._entries = self.load(), {}
        return self._tables

    def check_private(self):
        """the grades are only for the user, and who they share the gradebook with"""
        for permission in self.call("who_can_see", self.id):
            if permission["type"] in ("anyone", "domain"):
                who = "everybody with the link" if permission["type"] == "anyone" else f"everybody at {permission.get('domain')}"
                raise CourseError(f"{who} can see the gradebook. change that first, with Share in {self.url}")

    def send(self, tables):
        needed = [request for table in tables.values() for request in table.requests()]
        if needed:
            self.call("update_sheet", self.id, needed)
        self._tables = None

    def create(self):
        """Return the id of a new sheet, with the names of the columns"""
        return self.call("create_private_sheet", f"{self.course.name} gradebook", {
            number: (title, FIRST_STUDENT if number == GRADES else 1) for number, (title, _) in TABS.items()}, [
            {"updateCells": {"start": {"sheetId": number, "rowIndex": 0, "columnIndex": 0}, "fields": "userEnteredValue",
                             "rows": [{"values": [to_cell(name) for name in names]}]}} for number, (_, names) in TABS.items()] + [
            # the formulas are written for this one
            {"updateSpreadsheetProperties": {"properties": {"locale": "en_US"}, "fields": "locale"}},
            # as text, the ids of students keep a 0 at the start
            {"repeatCell": {"range": {"sheetId": ROSTER}, "fields": "userEnteredFormat.numberFormat",
                            "cell": {"userEnteredFormat": {"numberFormat": {"type": "TEXT"}}}}}])

    # people

    def people(self, tables=None):
        """Return {email: Person} of the roster. somebody who is in two sections is there twice"""
        people, numbers = {}, {}
        sections = {section.name: section.id for section in self.course.get_sections()}
        for row, (name, email, login, sis, section, role) in (tables or self.tables)[ROSTER].rows(TABS[ROSTER][1]):
            if not EMAIL.fullmatch(email):  # two in one cell would send the mail for one student to both
                raise CourseError(f"row {row + 1} of the Roster in the gradebook has no email that works: {email or 'it is empty'}")
            if role and role.lower() not in ROLES:
                raise CourseError(f"row {row + 1} of the Roster in the gradebook has the role {role}. "
                                  f"it has to be {', '.join(ENROLLMENT_TYPE_NAMES.values())}, or empty for a student")
            id = email.lower()
            person = people.setdefault(id, Person(id=id, name=name or email, email=email, login_id=login or email,
                                                  sis_user_id=None, enrollments=[]))
            if sis and person.sis_user_id not in (None, sis):
                raise CourseError(f"{email} is in the Roster in the gradebook twice, and with another Student ID in row {row + 1}")
            person.sis_user_id = person.sis_user_id or sis or None  # it can be in any of their rows
            other, other_row = numbers.setdefault(sis, (id, row)) if sis else (id, row)
            if other != id:  # one would get the grades of the other
                raise CourseError(f"rows {other_row + 1} and {row + 1} of the Roster in the gradebook have the same Student ID, "
                                  "but not the same email")
            person.enrollments.append({"type": ROLES[role.lower() or "student"], "section": section,
                                       "course_section_id": sections.get(section, section) or None})
        return people

    def students(self, tables=None):
        return {id: person for id, person in self.people(tables).items()
                if any(enrollment["type"] == "StudentEnrollment" for enrollment in person.enrollments)}

    def get_users(self, search_term=""):
        term = search_term.lower()
        return [person for person in self.people().values() if any(
            term in (value or "").lower() for value in (person.name, person.email, person.login_id, person.sis_user_id))]

    def get_enrollments(self, has_grades):
        """has_grades is whether the totals are needed"""
        scores = {}
        if has_grades:
            if self.lay_out(self.load()):
                raise CourseError("the gradebook doesn't have the last changes of the course or the roster, so the totals could "
                                  "be wrong. run this first: uncanvas-sak sync")
            scores = self.totals()
        return [SimpleNamespace(type=enrollment["type"], user_id=person.id, user={"id": person.id, "name": person.name},
                                sis_user_id=person.sis_user_id, course_section_id=enrollment["course_section_id"],
                                **({"grades": scores[person.id]} if enrollment["type"] == "StudentEnrollment" and has_grades else {}))
                for person in self.people().values() for enrollment in person.enrollments]

    # grades

    @staticmethod
    def rows(tables):
        """Return {email: row in Grades}"""
        rows = {}
        for row, (email,) in tables[GRADES].rows(["Email"]):
            if row >= FIRST_STUDENT and email:
                if email.lower() in rows:
                    raise CourseError(f"{email} is in Grades in the gradebook twice, in rows {rows[email.lower()] + 1} and {row + 1}. "
                                      "delete the row without grades")
                rows[email.lower()] = row
        return rows

    @staticmethod
    def addresses(tables):
        """Return the emails that have something in the gradebook"""
        return set(Gradebook.rows(tables)).union(
            email.lower() for number in (COMMENTS, RUBRIC_SCORES, QUIZ_SCORES) for _, (email,) in tables[number].rows(["Email"]) if email)

    @staticmethod
    def columns(tables):
        """Return {assignment id: column in Grades}"""
        table = tables[GRADES]
        ids = {column: table.cells.get((IDS, column)) for column in range(table.width)}
        return {id: column for column, id in ids.items() if isinstance(id, int)}

    def grades(self, assignment_id, tables=None):
        """Return {email: value}"""
        tables = tables or self.tables
        column = self.columns(tables).get(assignment_id)
        return {email: tables[GRADES].get(row, column) for email, row in self.student_rows(tables).items()}

    def formulas(self, assignment_id, tables=None):
        """Return {email: formula} of the grades that are formulas. the tool itself doesn't write one"""
        tables = tables or self.tables
        column = self.columns(tables).get(assignment_id)
        entered = {email: tables[GRADES].entered.get((row, column)) for email, row in self.student_rows(tables).items()}
        return {email: value for email, value in entered.items() if isinstance(value, Formula)}

    def student_rows(self, tables):
        """as rows, without who left the course"""
        students = self.students(tables)
        return {email: row for email, row in self.rows(tables).items() if email in students}

    def entries(self, number, names, email, assignment_id):
        """Return the rows that Comments or Rubric scores have for a submission, each as {name of the column: value}.
        Row is the number that Google shows"""
        table = self.tables[number]
        if number not in self._entries:
            self._entries[number] = defaultdict(list)
            for row, (whose, id) in table.rows(["Email", "Assignment ID"]):
                self._entries[number][whose.lower(), id].append(row)
        return [{"Row": row + 1, **{name: table.get(row, table.column(name)) for name in names}}
                for row in self._entries[number].get((email, str(assignment_id)), [])]

    @staticmethod
    def comment(entry):
        return "" if entry["Comment"] is None else str(entry["Comment"])

    def comments(self, email, assignment_id):
        return [{"id": entry["Row"], "author_id": text(entry["Author"]).lower(), "author_name": text(entry["Author"]),
                 "created_at": entry["Date"], "comment": self.comment(entry), "attachments": []}
                for entry in self.entries(COMMENTS, ["Author", "Date", "Comment"], email, assignment_id)]

    def rubric_scores(self, email, assignment_id):
        return {text(entry["Criterion ID"]): {"points": entry["Points"], "comments": self.comment(entry)}
                for entry in self.entries(RUBRIC_SCORES, ["Criterion ID", "Points", "Comment"], email, assignment_id)}

    def delete_comment(self, email, assignment_id, comment_id):
        comment = next(c for c in self.comments(email, assignment_id) if c["id"] == comment_id)
        self.deleted_comments.append([email, str(assignment_id), comment["author_id"], comment["created_at"], comment["comment"]])

    def totals(self):
        """Return {email: {"current_score", "final_score"}}"""
        table = self.tables[GRADES]
        return {id: {f"{kind}_score": table.get(row, table.column(name))
                     for kind, name in (("current", CURRENT), ("final", FINAL))} for id, row in self.student_rows(self.tables).items()}

    def submissions(self, assignment):
        grades = self.grades(assignment.id)
        return [Submission(self, assignment, person, grades.get(id)) for id, person in self.students().items()]

    def group_scores(self):
        """Return (name of the group, [(name of the student, current score in that group)])"""
        result = []
        for group in self.course.get_assignment_groups():
            assignments = [(a.points_possible, self.grades(a.id)) for a in self.course.get_assignments()
                           if self.counts(a) and a.assignment_group_id == group.id]
            scores = []
            for id, person in self.students().items():
                graded = [(points, grades[id]) for points, grades in assignments if isinstance(grades.get(id), (int, float))]
                possible = sum(points for points, _ in graded)
                scores.append((person.name, 100 * sum(score for _, score in graded) / possible if possible else None))
            result.append((group.name, scores))
        return result

    # changes

    @staticmethod
    def counts(assignment):
        """Whether it is part of the totals"""
        return (assignment.published and not assignment.omit_from_final_grade and assignment.points_possible is not None
                and assignment.grading_type not in ("not_graded", "letter_grade", "gpa_scale"))

    @staticmethod
    def spans(columns):
        """Return the [(first, last)] that have these columns and no others. a total can be between them, or a formula
        that uses it, and a total can't depend on itself"""
        spans = []
        for column in sorted(columns):
            if spans and spans[-1][1] == column - 1:
                spans[-1] = spans[-1][0], column
            else:
                spans.append((column, column))
        return spans

    def lay_out(self, tables, graded=()):
        """Put the assignments and the students that are missing in Grades, and the formulas. graded has the ids of the
        assignments that need a column even if they are not published. returns what is new: how many students and
        assignments, or None if nothing has to be changed"""
        table = tables[GRADES]
        columns, rows = self.columns(tables), self.rows(tables)
        before = len(rows), len(columns)
        for row, label in LABELS.items():
            table.put(row, table.column("Name"), label)  # somebody can have moved it
        assignments = {a.id: a for a in self.course.get_assignments()}
        place = max(table.width, len(TABS[GRADES][1]))
        for a in sorted(assignments.values(), key=lambda a: (a.due_at or "9", a.id)):
            if a.id not in columns and (a.published and a.grading_type != "not_graded" or a.id in graded):
                columns[a.id] = place
                place += 1
        groups = {group.id: group for group in self.course.get_assignment_groups()}
        for id, column in columns.items():
            assignment = assignments.get(id)
            counts = assignment and self.counts(assignment)
            if assignment:
                group = groups.get(assignment.assignment_group_id)
                for row, value in ((0, assignment.name), (IDS, id), (GROUPS, group and group.name),
                                   (POINTS, assignment.points_possible)):
                    table.put(row, column, value)
            table.put(COUNTS, column, (group.id if group else 0) if counts else None)
        place = max(table.height, FIRST_STUDENT)
        for id, person in self.students(tables).items():
            if id not in rows:
                rows[id] = place
                place += 1
            sections = ", ".join(dict.fromkeys(e["section"] for e in person.enrollments if e["section"]))
            for name, value in ("Name", person.name), ("Email", person.email), ("Section", sections):
                table.put(rows[id], table.column(name), value)
        weights = {id: group.group_weight or 0 for id, group in sorted(groups.items())}
        spans = self.spans(columns.values())
        for id, column in columns.items():
            if id in assignments and assignments[id].grading_type == "pass_fail":
                for row in rows.values():  # the totals need the score for a word that somebody typed
                    if type(table.entered.get((row, column))) is str:
                        table.put(row, column, to_value(assignments[id], table.entered[row, column]))
                    elif isinstance(table.cells.get((row, column)), str) and assignments[id].points_possible:
                        self.course.warn_once(f"{column_name(column)}{row + 1} in Grades is a formula that shows a word, so the "
                                              "totals count it as not graded, or 0. it has to give the points")
        for row in rows.values():
            for name in CURRENT, FINAL:
                table.put(row, table.column(name), total(row, spans, weights, name == FINAL) if spans else None)
        return (len(rows) - before[0], len(columns) - before[1]) if table.changes else None

    def is_changed(self):
        return bool(self.new_grades or self.new_comments or self.new_rubric_scores or self.new_quiz_scores or self.deleted_comments)

    def save(self):
        """Write what the commands changed, at once or not at all"""
        self.check_private()
        seen, tables = self.tables, self.load()  # somebody can have changed something since
        self.lay_out(tables, {id for _, id in self.new_grades})
        rows, columns = self.rows(tables), self.columns(tables)
        # the new ones are only in the changes yet
        email_column = tables[GRADES].column("Email")
        for (row, column), value in tables[GRADES].changes.items():
            if row == IDS and isinstance(value, int):
                columns[value] = column
            elif column == email_column and row >= FIRST_STUDENT and value:
                rows[value.lower()] = row
        names = {a.id: a.name for a in self.course.get_assignments()}
        ids = {id for _, id in self.new_grades}
        old, current = ({id: self.grades(id, which) for id in ids} for which in (seen, tables))
        old_formulas, formulas = ({id: self.formulas(id, which) for id in ids} for which in (seen, tables))
        for (email, id), value in self.new_grades.items():
            if (current[id].get(email) not in (old[id].get(email), value)
                    or formulas[id].get(email) not in (None, old_formulas[id].get(email))):
                raise CourseError(f"somebody changed the grade of {email} for {names[id]} at the same time, so nothing was saved. "
                                  "run it again")
            if email not in rows or id not in columns:
                raise CourseError(f"the gradebook has no place for the grade of {email} for {names[id]}, so nothing was saved")
            tables[GRADES].put(rows[email], columns[id], value)
        if self.deleted_comments:
            self.clear_comments(tables[COMMENTS])
        if self.new_comments:
            author, date = self.call("whoami"), to_utc(now())
            for (email, id), comment in self.new_comments:
                tables[COMMENTS].append(TABS[COMMENTS][1], [email, id, names[id], author, date, comment])
        if self.new_rubric_scores:
            self.put_rubric_scores(tables[RUBRIC_SCORES], names)
        if self.new_quiz_scores:
            self.put_quiz_scores(seen[QUIZ_SCORES], tables[QUIZ_SCORES], names)
        self.send(tables)
        self.new_grades, self.new_comments, self.new_rubric_scores, self.new_quiz_scores, self.deleted_comments = {}, [], {}, {}, []

    def clear_comments(self, table):
        """somebody can have sorted them since they were read, so the number of the row is not enough"""
        authors, dates, comments = map(table.column, ("Author", "Date", "Comment"))
        written_for = {(email, id) for email, id, *_ in self.deleted_comments}
        for row, (email, id) in table.rows(["Email", "Assignment ID"]):
            if (email.lower(), id) in written_for:
                comment = [email.lower(), id, text(table.get(row, authors)).lower(), table.get(row, dates),
                           self.comment({"Comment": table.get(row, comments)})]
                if comment in self.deleted_comments:
                    self.deleted_comments.remove(comment)
                    for name in TABS[COMMENTS][1]:
                        table.put(row, table.column(name), None)

    def put_quiz_scores(self, seen, table, names):
        """seen is the same tab as it was before"""
        old, places = ({(email.lower(), id): row for row, (email, id) in which.rows(["Email", "Assignment ID"])} for which in (seen, table))
        for (email, id), entry in self.new_quiz_scores.items():
            row = places.get((email, str(id)))
            before, fudge_points = (which.get(rows.get((email, str(id))), which.column("Fudge points")) for which, rows in ((seen, old), (table, places)))
            if before != fudge_points:
                raise CourseError(f"somebody changed the fudge points of {email} for {names[id]} at the same time, so nothing was saved. run it again")
            if row is None:
                table.append(TABS[QUIZ_SCORES][1], [email, id, names[id], *entry.values()])
            else:
                for name, value in entry.items():
                    table.put(row, table.column(name), value)

    def put_rubric_scores(self, table, names):
        graded = {(email, str(id)) for email, id, _ in self.new_rubric_scores}
        places = {(email.lower(), id, text(table.get(row, table.column("Criterion ID")))): row
                  for row, (email, id) in table.rows(["Email", "Assignment ID"]) if (email.lower(), id) in graded}
        for (email, id, criterion), entry in self.new_rubric_scores.items():
            row = places.get((email, str(id), str(criterion)))
            if row is None:
                description = next((c.get("description") for c in self.course.get_assignment(id).rubric or []
                                    if c.get("id") == criterion), None)
                table.append(TABS[RUBRIC_SCORES][1], [email, id, names[id], criterion, description, entry.get("points"),
                                                      entry.get("comments")])
            else:
                for name, key in ("Points", "points"), ("Comment", "comments"):
                    if key in entry:
                        table.put(row, table.column(name), entry[key])
