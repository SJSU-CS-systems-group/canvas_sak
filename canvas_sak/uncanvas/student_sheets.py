"""The sheet that each student has with their own grades. they can look at it, but not change it, and can't see the one of
somebody else. what is in it comes from the gradebook"""

import hashlib
import json

from canvas_sak.core import info, warn
from canvas_sak.uncanvas.course import show_date
from canvas_sak.uncanvas.google import GoogleError
from canvas_sak.uncanvas.gradebook import to_cell
from canvas_sak.xml_util import format_points

# only uncanvas-sak sees these properties of the files
COURSE, STUDENT, CONTENT = "uncanvas_course", "uncanvas_student", "uncanvas_content"
TAB = 1
COLUMNS = {"Assignment": 250, "Group": 130, "Due": 160, "Points": 60, "Grade": 80, "Rubric": 300, "Comments": 400}  # pixels
HEADER = 3  # the row with the names of the columns


def readers(file):
    """Return the permissions of those who aren't the owner. Google can have another address for somebody than the roster"""
    return [permission for permission in file.get("permissions", []) if permission["role"] != "owner"]


def can_see(person, file):
    """the teacher can be in the roster as a student, to see what they see"""
    return bool(readers(file)) or person.id in [p.get("emailAddress", "").lower() for p in file.get("permissions", [])]


def digest(rows):
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def overrides_for(assignment, person):
    """Return the overrides for the sections of a student"""
    sections = {enrollment["course_section_id"] for enrollment in person.enrollments
                if enrollment["type"] == "StudentEnrollment"}
    return [override for override in assignment.overrides
            if override.get("course_section_id") and override["course_section_id"] in sections]


def latest(dates):
    """None is never"""
    return max(dates) if all(dates) else None


def due_date(assignment, person):
    """Return the date for a student, as canvas chooses it: the latest one of their sections that have their own, which can
    be None for never. the general one is only for those without"""
    return latest([override["due_at"] for override in overrides_for(assignment, person) if "due_at" in override]
                  or [assignment.due_at])


def rubric_text(assignment, submission):
    lines = []
    for criterion in assignment.rubric or []:
        entry = submission.rubric_assessment.get(str(criterion.get("id")))
        if entry:
            points = entry["points"]
            points = "" if points is None else (
                f" {points if isinstance(points, str) else format_points(points)}/{format_points(criterion['points'])}")
            lines.append(f"{criterion['description']}:{points}" + (f" {entry['comments']}" if entry["comments"] else ""))
    return "\n".join(lines)


class StudentSheets:
    def __init__(self, gradebook):
        self.gradebook = gradebook
        self.course = gradebook.course
        self.call = gradebook.call

    def find(self):
        """Return {email: file}"""
        files = {}
        for file in self.call("find_files", {COURSE: str(self.course.id)}):
            if CONTENT not in file["appProperties"]:
                continue  # something went wrong before there was anything in it, and nobody else can see it
            email = file["appProperties"].get(STUDENT)
            if email not in files or readers(file) and not readers(files[email]):
                files[email] = file
        return files

    def contents(self):
        """Return {email: what has to be in the sheet}"""
        students, totals = self.gradebook.students(), self.gradebook.totals()
        groups = {group.id: group.name for group in self.course.get_assignment_groups()}
        contents = {}
        for id in students:
            score = totals.get(id, {}).get("current_score")
            contents[id] = [[self.course.name], ["Score so far", None if score is None else f"{format_points(score)}%"], [],
                            list(COLUMNS)]
        assignments = [a for a in self.course.get_assignments() if a.published and a.grading_type != "not_graded"]
        for assignment in sorted(assignments, key=lambda a: (a.due_at or "9", a.id)):
            group = groups.get(assignment.assignment_group_id, "")
            if not self.gradebook.counts(assignment):
                group = f"{group} (not in the score)".strip()
            for submission in assignment.get_submissions():
                due = due_date(assignment, students[submission.user_id])
                is_number = submission.score is not None and assignment.grading_type not in ("percent", "pass_fail")
                contents[submission.user_id].append([
                    assignment.name, group, due and show_date(due, self.course.zone), assignment.points_possible,
                    submission.score if is_number else submission.grade, rubric_text(assignment, submission),
                    "\n".join(comment["comment"] for comment in submission.submission_comments)])
        return contents

    @staticmethod
    def requests(rows):
        """Return what Google needs to replace what is in a sheet"""
        columns = [{"updateDimensionProperties": {
            "range": {"sheetId": TAB, "dimension": "COLUMNS", "startIndex": column, "endIndex": column + 1},
            "properties": {"pixelSize": width}, "fields": "pixelSize"}} for column, width in enumerate(COLUMNS.values())]
        return [
            {"updateCells": {"range": {"sheetId": TAB}, "fields": "userEnteredValue"}},
            {"updateCells": {"start": {"sheetId": TAB, "rowIndex": 0, "columnIndex": 0}, "fields": "userEnteredValue", "rows": [
                {"values": [to_cell(None if value == "" else value) for value in row]} for row in rows]}},
            {"repeatCell": {"range": {"sheetId": TAB}, "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)", "cell": {
                "userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}}}},
            *({"repeatCell": {"range": {"sheetId": TAB, "startRowIndex": row, "endRowIndex": row + 1},
                              "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                              "fields": "userEnteredFormat.textFormat.bold"}} for row in (0, 1, HEADER)),
            *columns]

    def refresh(self, files=None, dryrun=False):
        """Change the sheets that don't have the last grades"""
        files = self.find() if files is None else files
        contents = self.contents() if files else {}
        changed = [id for id in contents if id in files and files[id]["appProperties"].get(CONTENT) != digest(contents[id])]
        for id in [] if dryrun else changed:
            self.call("update_sheet", files[id]["id"], self.requests(contents[id]))
            self.call("set_properties", files[id]["id"], {CONTENT: digest(contents[id])})
        if changed:
            info(f"{'would update' if dryrun else 'updated'} the sheets of {len(changed)} students")

    def sync(self, share, dryrun, is_outdated=False):
        """share is whether students who have no sheet yet get one. is_outdated is whether the gradebook itself would
        change first, and it can have totals that don't work until then"""
        files, students = self.find(), self.gradebook.students()
        if not is_outdated:
            self.refresh(files, dryrun)
        elif files:
            info("would then update the sheets of the students whose grades are different")
        # without them in the roster, nobody would see that their sheet is still shared
        for id in [id for id, file in files.items() if id not in students and readers(file)]:
            info(f"{'would stop' if dryrun else 'stopped'} sharing the sheet of {id}, who is not in the roster any more")
            for permission in [] if dryrun else readers(files[id]):
                self.call("unshare", files[id]["id"], permission["id"])
        new = [person for id, person in students.items() if id not in files or not can_see(person, files[id])]
        if not new:
            return
        if not share:
            return info(f"{len(new)} students can't see their grades yet. --share gives each of them a sheet with their own")
        info(f"{'would share' if dryrun else 'sharing'} a sheet with their own grades with {len(new)} students. "
             f"Google mails each of them the link: {', '.join(person.name for person in new)}")
        if dryrun:
            return
        contents = self.contents()
        for person in new:
            self.share(person, files.get(person.id), contents[person.id])

    def share(self, person, file, rows):
        """file is None if there is no sheet yet"""
        if file:
            id = file["id"]
        else:
            id = self.call("create_private_sheet", f"{self.course.name} grades of {person.name}", {TAB: ("Grades", HEADER + 1)},
                           self.requests(rows), {COURSE: str(self.course.id), STUDENT: person.id})
            self.call("set_properties", id, {CONTENT: digest(rows)})
        if person.id == self.call("whoami").lower():
            return
        try:
            self.call("share", id, person.email, f"your grades in {self.course.name}")
        except GoogleError as e:
            if e.status != 400:
                raise
            warn(f"Google can't share it with {person}: {e}")  # the others can still get theirs
