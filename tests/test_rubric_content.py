"""Tests for the rubrics of {download,upload}-course-content and export-to-md"""

import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from canvas_sak.commands.download_canvas_course import download_course_content, download_rubrics
from canvas_sak.commands.export_to_md import export_to_md
from canvas_sak.commands.rubrics import parse_rubric_definitions, parse_rubrics_file, rubric_files
from canvas_sak.commands.upload_canvas_course import upload_course_content, upload_rubrics
from canvas_sak.core import safe_filename

DEFINITION = """\
Lab Rubric (10 pts)
* Works (10 pts): it's
  "right"
  - Full (10 pts)
  - None (0 pts)
"""


def criteria(name="Works", long_description="it&#39;s<br/>\r\n&quot;right&quot;"):
    return [{"description": name, "points": 10.0, "long_description": long_description,
             "ratings": [{"description": "Full", "points": 10.0}, {"description": "None", "points": 0.0}]}]


def rubric(title="Lab Rubric", assignments=("Lab: 1",), **kwargs):
    return {"title": title, "points": 10.0, "criteria": criteria(**kwargs), "assignments": list(assignments)}


@pytest.mark.parametrize("name, safe", [
    ("Simple Pub/Sub", "Simple_Pub_Sub"),
    ("Formal: cs30.app (v2)", "Formal_cs30.app_v2"),
    ("back-of-the-envelope", "back-of-the-envelope"),
    ("a\\b*c?\"<>|;'$&", "a_b_c"),
    ("../..", "unnamed"),
    ("Año 1", "Año_1"),
])
def test_safe_filename(name, safe):
    assert safe_filename(name) == safe


class TestRubricFiles:
    def test_named_after_the_assignment(self):
        files, warnings = rubric_files([rubric()])
        assert files == {"rubrics/Lab_1.md": DEFINITION,
                         "ASSIGNMENT_RUBRICS.md": "Lab Rubric (10 pts)\n  - Lab: 1\n"}
        assert not warnings

    def test_shared_and_unattached(self):
        files, _ = rubric_files([rubric(assignments=["B", "A"]), rubric("Old/Rubric", [])])
        assert set(files) == {"rubrics/B.md", "rubrics/Old_Rubric.md", "ASSIGNMENT_RUBRICS.md"}
        assert parse_rubrics_file(files["ASSIGNMENT_RUBRICS.md"].splitlines()) == [
            ("Lab Rubric", ["B", "A"]), ("Old/Rubric", [])]
        assert "(no assignments)" in files["ASSIGNMENT_RUBRICS.md"]

    def test_names_that_collide(self):
        files, _ = rubric_files([rubric("R1", ["a b"]), rubric("R2", ["A/b"])])
        assert {"rubrics/a_b.md", "rubrics/A_b-2.md"} < set(files)

    def test_identical_copies_are_merged(self):
        files, warnings = rubric_files([rubric(assignments=["A"]), rubric(assignments=["B"])])
        assert parse_rubrics_file(files["ASSIGNMENT_RUBRICS.md"].splitlines()) == [("Lab Rubric", ["A", "B"])]
        assert len(files) == 2 and not warnings

    def test_same_title_with_different_criteria(self):
        files, warnings = rubric_files([rubric(assignments=["A"]), rubric(assignments=["B"], name="Other")])
        assert len(files) == 3
        assert "Lab Rubric" in warnings[0]

    def test_no_rubrics(self):
        assert rubric_files([]) == ({}, [])


def test_assignment_name_that_ends_with_a_colon():
    assert parse_rubrics_file(["Rubrics for X:", "R (1 pts)", "  - Lab:"]) == [("R", ["Lab:"])]


def make_course(rubrics=(), assignments=()):
    course = MagicMock(id=1)
    course.name = "C"
    course.get_rubrics.return_value = list(rubrics)
    course.get_assignments.return_value = list(assignments)
    course.create_rubric.return_value = {"rubric": SimpleNamespace(id=99)}
    return course


def assignment(name="Lab: 1", id=5, **kwargs):
    return SimpleNamespace(name=name, id=id, **kwargs)


class TestDownload:
    def course(self):
        course = make_course([SimpleNamespace(id=7, title="Lab Rubric", points_possible=10.0)], [assignment()])
        course.get_rubric.return_value = SimpleNamespace(data=criteria(), associations=[
            {"association_type": "Assignment", "association_id": 5},
            {"association_type": "Course", "association_id": 1}])
        return course

    def test_download(self, tmp_path):
        download_rubrics(self.course(), str(tmp_path), dryrun=True)
        assert not list(tmp_path.iterdir())
        download_rubrics(self.course(), str(tmp_path), dryrun=False)
        assert (tmp_path / "rubrics" / "Lab_1.md").read_text() == DEFINITION
        assert (tmp_path / "ASSIGNMENT_RUBRICS.md").read_text() == "Lab Rubric (10 pts)\n  - Lab: 1\n"


@pytest.fixture
def source(tmp_path):
    (tmp_path / "rubrics").mkdir()
    (tmp_path / "rubrics" / "Lab_1.md").write_text(DEFINITION)
    (tmp_path / "ASSIGNMENT_RUBRICS.md").write_text("Lab Rubric (10 pts)\n  - Lab: 1\n")
    return tmp_path


class TestUpload:
    existing = SimpleNamespace(id=7, title="Lab Rubric")

    def associated(self, course):
        return [(c.kwargs["rubric_association"]["rubric_id"], c.kwargs["rubric_association"]["association_id"])
                for c in course.create_rubric_association.call_args_list]

    def test_creates_and_attaches(self, source):
        course = make_course(assignments=[assignment()])
        upload_rubrics(course, str(source), dryrun=False, force=False)
        body = course.create_rubric.call_args.kwargs["rubric"]
        assert body["title"] == "Lab Rubric"
        assert body["criteria"]["0"]["long_description"] == "it's\n\"right\""
        assert self.associated(course) == [(99, 5)]

    def test_dryrun(self, source, capsys):
        course = make_course(assignments=[assignment()])
        upload_rubrics(course, str(source), dryrun=True, force=True)
        course.create_rubric.assert_not_called()
        course.create_rubric_association.assert_not_called()
        err = capsys.readouterr().err
        assert "would create rubric Lab Rubric" in err
        assert "would attach Lab Rubric to Lab: 1" in err

    def test_existing_is_only_updated_with_force(self, source):
        course = make_course([self.existing], [assignment(rubric_settings={"id": 7})])
        upload_rubrics(course, str(source), dryrun=False, force=False)
        course._requester.request.assert_not_called()
        upload_rubrics(course, str(source), dryrun=False, force=True)
        assert course._requester.request.call_args.args == ("PUT", "courses/1/rubrics/7")
        course.create_rubric.assert_not_called()
        # it is already attached
        assert self.associated(course) == []

    def test_other_rubric_is_only_replaced_with_force(self, source, capsys):
        course = make_course([self.existing], [assignment(rubric_settings={"id": 8})])
        upload_rubrics(course, str(source), dryrun=False, force=False)
        assert self.associated(course) == []
        assert "--force" in capsys.readouterr().err
        upload_rubrics(course, str(source), dryrun=False, force=True)
        assert self.associated(course) == [(7, 5)]

    def test_unknown_names_are_reported(self, source, capsys):
        (source / "ASSIGNMENT_RUBRICS.md").write_text("Lab Rubric (10 pts)\n  - Lab\nGone (1 pts)\n  - Lab: 1\n")
        course = make_course(assignments=[assignment()])
        upload_rubrics(course, str(source), dryrun=False, force=False)
        # not a partial match, unlike what is typed on a command line
        assert self.associated(course) == []
        err = capsys.readouterr().err
        assert "assignment Lab not found" in err
        assert "rubric Gone not found" in err

    def test_ambiguous_title_in_the_course(self, source, capsys):
        course = make_course([self.existing, SimpleNamespace(id=8, title="Lab Rubric")], [assignment()])
        upload_rubrics(course, str(source), dryrun=False, force=True)
        course._requester.request.assert_not_called()
        assert self.associated(course) == []
        assert "2 rubrics" in capsys.readouterr().err

    @pytest.mark.parametrize("dryrun", [True, False])
    def test_assignment_listed_under_two_rubrics(self, source, capsys, dryrun):
        (source / "rubrics" / "b.md").write_text(DEFINITION.replace("Lab", "B"))
        (source / "ASSIGNMENT_RUBRICS.md").write_text("Lab Rubric (10 pts)\n  - Lab: 1\nB Rubric (10 pts)\n  - Lab: 1\n")
        course = make_course(assignments=[assignment()])
        course.create_rubric.side_effect = [{"rubric": SimpleNamespace(id=1)}, {"rubric": SimpleNamespace(id=2)}]
        upload_rubrics(course, str(source), dryrun=dryrun, force=False)
        assert self.associated(course) == ([] if dryrun else [(1, 5)])
        err = capsys.readouterr().err
        assert "Lab: 1 has a different rubric" in err
        assert "attach B Rubric" not in err

    @pytest.mark.parametrize("existing", [[], [existing]])
    def test_different_rubrics_with_the_same_title(self, source, capsys, existing):
        (source / "rubrics" / "b.md").write_text(DEFINITION.replace("Works", "Other"))
        (source / "rubrics" / "c.md").write_text(DEFINITION.replace("Lab", "C"))
        (source / "ASSIGNMENT_RUBRICS.md").write_text(
            "Lab Rubric (10 pts)\n  - Lab: 1\nLab Rubric (10 pts)\n  - B\nC Rubric (10 pts)\n  - C\n")
        course = make_course(existing, [assignment(), assignment("B", 6), assignment("C", 7)])
        upload_rubrics(course, str(source), dryrun=False, force=True)
        assert [c.kwargs["rubric"]["title"] for c in course.create_rubric.call_args_list] == ["C Rubric"]
        course._requester.request.assert_not_called()
        assert self.associated(course) == [(99, 7)]
        err = capsys.readouterr().err
        assert "Lab_1.md" in err and "b.md" in err

    def test_identical_rubrics_with_the_same_title(self, source):
        (source / "rubrics" / "b.md").write_text(DEFINITION)
        course = make_course(assignments=[assignment()])
        upload_rubrics(course, str(source), dryrun=False, force=False)
        assert course.create_rubric.call_count == 1
        assert self.associated(course) == [(99, 5)]

    def test_names_with_spaces_and_markup(self, tmp_path):
        course = make_course([SimpleNamespace(id=7, title="Lab  Rubric &amp; more ", points_possible=10.0)],
                             [assignment("Lab 1", 6), assignment(" Lab  1 <br> ")])
        course.get_rubric.return_value = SimpleNamespace(data=criteria(), associations=[
            {"association_type": "Assignment", "association_id": 5}])
        download_rubrics(course, str(tmp_path), dryrun=False)
        upload_rubrics(course, str(tmp_path), dryrun=False, force=True)
        course.create_rubric.assert_not_called()
        assert course._requester.request.call_args.args == ("PUT", "courses/1/rubrics/7")
        assert self.associated(course) == [(7, 5)]

    def test_assignment_names_that_only_differ_in_spaces(self, source):
        (source / "ASSIGNMENT_RUBRICS.md").write_text("Lab Rubric (10 pts)\n  - Lab  1\n")
        course = make_course(assignments=[assignment("Lab 1"), assignment("Lab  1", 6)])
        upload_rubrics(course, str(source), dryrun=False, force=True)
        assert self.associated(course) == [(99, 6)]

    def test_rubric_that_could_not_be_updated_is_not_attached(self, source, capsys):
        course = make_course([self.existing], [assignment(rubric_settings={"id": 8})])
        course._requester.request.side_effect = Exception("boom")
        upload_rubrics(course, str(source), dryrun=False, force=True)
        # it would replace the assignment's rubric with one that has the old criteria
        assert self.associated(course) == []
        assert "boom" in capsys.readouterr().err

    def test_failure_does_not_stop_the_others(self, source, capsys):
        (source / "rubrics" / "b.md").write_text(DEFINITION.replace("Lab", "B"))
        course = make_course(assignments=[assignment()])
        course.create_rubric.side_effect = [Exception("boom"), {"rubric": SimpleNamespace(id=1)}]
        upload_rubrics(course, str(source), dryrun=False, force=False)
        assert course.create_rubric.call_count == 2
        assert "boom" in capsys.readouterr().err

    def test_nothing_to_upload(self, tmp_path):
        # directories from before there were rubrics
        upload_rubrics(make_course(), str(tmp_path), dryrun=False, force=False)

    def test_file_without_a_rubric(self, source, capsys):
        (source / "rubrics" / "x.md").write_text("hello\n")
        upload_rubrics(make_course(), str(source), dryrun=True, force=False)
        assert "x.md" in capsys.readouterr().err


@pytest.mark.parametrize("command, module, option", [
    (upload_course_content, "upload_canvas_course", "--source"),
    (download_course_content, "download_canvas_course", "--target")])
def test_commands(command, module, option, tmp_path):
    path = f"canvas_sak.commands.{module}"
    function = module.split("_")[0] + "_rubrics"
    with patch(f"{path}.get_canvas_object"), patch(f"{path}.get_course", return_value=make_course()), \
            patch(f"{path}.map_course_resource_records"), patch(f"{path}.{function}") as rubrics:
        result = CliRunner().invoke(command, ["C", "--rubrics", option, str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert rubrics.call_args.args[1] == str(tmp_path)


def test_rubrics_are_uploaded_after_the_modules(tmp_path):
    """the modules create the assignments that the rubrics are attached to"""
    (tmp_path / "modules").touch()
    path = "canvas_sak.commands.upload_canvas_course"
    calls = MagicMock()
    calls.rubrics.return_value = set()
    names = ["discussions", "assignments", "pages", "files", "announcements", "modules", "rubrics"]
    with patch(f"{path}.get_canvas_object"), patch(f"{path}.get_course", return_value=make_course()), \
            patch.multiple(path, map_course_resource_records=MagicMock(),
                           **{f"upload_{n}": getattr(calls, n) for n in names}):
        assert CliRunner().invoke(upload_course_content, ["C", "--all", "--source", str(tmp_path)]).exit_code == 0
    assert [c[0] for c in calls.mock_calls][-2:] == ["modules", "rubrics"]


def test_export(tmp_path):
    path = tmp_path / "c.imscc"
    xml = """<rubrics><rubric identifier="gr"><title>Lab Rubric</title><points_possible>10.0</points_possible><criteria>
      <criterion><points>10.0</points><description>Works</description>
      <long_description>it&amp;#39;s&lt;br/&gt;
&amp;quot;right&amp;quot;</long_description><ratings>
      <rating><description>Full</description><points>10.0</points></rating>
      <rating><description>None</description><points>0.0</points></rating></ratings></criterion></criteria></rubric></rubrics>"""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("imsmanifest.xml", "<manifest/>")
        z.writestr("course_settings/rubrics.xml", xml)
        z.writestr("ga/assignment_settings.xml", '<assignment identifier="ga"><title>Lab: 1</title>'
                                                 '<rubric_identifierref>gr</rubric_identifierref></assignment>')
        z.writestr("gt.xml", "<topic><title>Talk</title><text/></topic>")
        z.writestr("gm.xml", '<topicMeta><topic_id>gt</topic_id><title>Talk</title><assignment><title>Talk</title>'
                             '<rubric_identifierref>gr</rubric_identifierref></assignment></topicMeta>')
    result = CliRunner().invoke(export_to_md, [str(path), "--target", str(tmp_path / "out"), "--no-dryrun"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "out/rubrics/Lab_1.md").read_text() == DEFINITION
    assert (tmp_path / "out/ASSIGNMENT_RUBRICS.md").read_text() == "Lab Rubric (10 pts)\n  - Lab: 1\n  - Talk\n"
    assert len(parse_rubric_definitions(DEFINITION.splitlines())) == 1
