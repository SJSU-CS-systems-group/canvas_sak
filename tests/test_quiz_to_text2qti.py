"""Tests for converting the quizzes of a canvas export to text2qti format"""

import os
import zipfile

import pytest
from click.testing import CliRunner

from canvas_sak.commands.export_to_md import export_to_md
from canvas_sak.html_to_md import html_to_md, normalize_html
from canvas_sak.quiz_to_text2qti import quiz_html, render_quiz
from canvas_sak.xml_util import parse_xml

MANIFEST = '<manifest><resources><resource identifier="gq" type="x"/></resources></manifest>'
OPTIONS = {"shuffle_answers": "true", "show_correct_answers": "true", "one_question_at_a_time": "false",
           "cant_go_back": "false", "allowed_attempts": "1", "quiz_type": "assignment"}


def esc(html):
    return html.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def question(kind, text, choices=(), condition="", points="1.0", title="Question", feedback=None):
    labels = "".join(f'<response_label ident="{i}"><material><mattext texttype="{"text/html" if "<" in c else "text/plain"}">'
                     f'{esc(c)}</mattext></material></response_label>' for i, c in enumerate(choices))
    fb = "".join(f'<itemfeedback ident="{k}"><flow_mat><material><mattext texttype="text/html">{esc(v)}</mattext>'
                 f'</material></flow_mat></itemfeedback>' for k, v in (feedback or {}).items())
    return f"""<item ident="q" title="{title}"><itemmetadata><qtimetadata>
      <qtimetadatafield><fieldlabel>question_type</fieldlabel><fieldentry>{kind}</fieldentry></qtimetadatafield>
      <qtimetadatafield><fieldlabel>points_possible</fieldlabel><fieldentry>{points}</fieldentry></qtimetadatafield>
      </qtimetadata></itemmetadata>
      <presentation><material><mattext texttype="text/html">{esc(text)}</mattext></material>
      <response_lid ident="response1"><render_choice>{labels}</render_choice></response_lid></presentation>
      <resprocessing><respcondition continue="Yes"><conditionvar><other/></conditionvar>
        <displayfeedback feedbacktype="Response" linkrefid="general_fb"/></respcondition>
      <respcondition continue="No"><conditionvar>{condition}</conditionvar>
        <setvar action="Set" varname="SCORE">100</setvar></respcondition></resprocessing>{fb}</item>"""


def equal(*idents):
    return "".join(f'<varequal respident="response1">{i}</varequal>' for i in idents)


def number(exact=None, low=None, high=None):
    limits = f'<vargte respident="response1">{low}</vargte><varlte respident="response1">{high}</varlte>'
    return limits if exact is None else f"<or>{equal(exact)}<and>{limits}</and></or>"


def convert(*items, **options):
    qti = parse_xml(f'<questestinterop><assessment title="Q"><section ident="root_section">{"".join(items)}'
                    '</section></assessment></questestinterop>')
    fields = "".join(f"<{k}>{v}</{k}>" for k, v in {**OPTIONS, **options}.items())
    meta = parse_xml(f"<quiz><title>My Quiz: 1</title><description>{esc('<p>be good</p>')}</description>{fields}</quiz>")
    result = render_quiz(meta, qti, {}, {})
    check_with_text2qti(result.text)
    return result


def check_with_text2qti(text):
    """the real parser has the last word on what is valid, when it is there"""
    config = pytest.importorskip("text2qti.config")
    from text2qti.quiz import Quiz
    return Quiz(text, config=config.Config())


MC = question("multiple_choice_question", "<div>pick “one”</div>", ["a", "b"], equal(1))


def body(result):
    """the text after the header"""
    return result.text.split("\n\n", 2)[2]


def test_header():
    text = convert(MC, one_question_at_a_time="true", cant_go_back="true", show_correct_answers="false").text
    assert text.startswith("""\
Quiz Title: My Quiz: 1
Quiz description: be good

shuffle answers: true
show correct answers: false
one question at a time: true
can't go back: true

""")


def test_settings_text2qti_does_not_have_are_kept_as_comments():
    text = convert(MC, allowed_attempts="3", time_limit="30", quiz_type="practice_quiz").text
    assert "% allowed attempts: 3\n" in text
    assert "% time limit: 30\n" in text
    assert "% quiz type: practice_quiz\n" in text


def test_multiple_choice_with_straight_quotes():
    assert 'pick: ' not in body(convert(MC))
    assert body(convert(MC)).endswith('1. pick "one"\na) a\n*b) b\n')


def test_multiple_answers():
    condition = "<and>" + equal(0) + "<not>" + equal(1) + "</not>" + equal(2) + "</and>"
    result = convert(question("multiple_answers_question", "<p>x</p>", ["a", "b", "c"], condition, "2.5", "Topic"))
    assert body(result).endswith("Title: Topic\nPoints: 2.5\n1. x\n[*] a\n[ ] b\n[*] c\n")


@pytest.mark.parametrize("kind, condition, answer", [
    ("short_answer_question", equal("5,1", "x"), "* 5,1\n* x"),
    ("numerical_question", number("5.0", "5.0", "5.0"), "= 5"),
    ("numerical_question", number("2.5", "2.5", "2.5"), "= 2.5 +- 0"),
    ("numerical_question", number("10.0", "9.5", "10.5"), "= 10 +- 0.5"),
    ("numerical_question", number(None, "1.0", "3.5"), "= [1, 3.5]"),
    ("essay_question", "<other/>", "____"),
    ("file_upload_question", "<other/>", "^^^^"),
])
def test_other_answers(kind, condition, answer):
    result = convert(question(kind, "<p>x</p>", condition=condition))
    assert body(result).endswith(f"1. x\n{answer}\n")
    assert not result.warnings


def test_true_false():
    result = convert(question("true_false_question", "<p>x</p>", ["True", "False"], equal(1)))
    assert body(result).endswith("1. x\na) True\n*b) False\n")


def test_text_region():
    result = convert(question("text_only_question", "<p>read</p><p>this</p>", points="0", title="intro"), MC)
    assert "Text title: intro\nText: read\n\n    this\n\n1. pick" in result.text


def test_feedback():
    feedback = {"general_fb": "<p>g</p>", "correct_fb": "<p>yes</p>", "general_incorrect_fb": "<p>no</p>",
                "0_fb": "<p>not a</p>"}
    result = convert(question("multiple_choice_question", "<p>x</p>", ["a", "b"], equal(1), feedback=feedback))
    assert body(result).endswith("1. x\n... g\n+ yes\n- no\na) a\n... not a\n*b) b\n")


def test_multiple_paragraphs_and_code_are_indented():
    html = "<p>run</p><pre><code>1. x = 1\n\nGROUP\n</code></pre>"
    result = convert(question("multiple_choice_question", html, ["<p>a</p><p>b</p>", "c"], equal(1)))
    assert body(result).endswith("""\
1. run

   ```
   1. x = 1

   GROUP
   ```
a) a

   b
*b) c
""")


def test_dollar_and_line_breaks():
    result = convert(question("essay_question", "<p>costs $5 or $6<br>ok \\num{3}</p>"))
    assert "1. costs \\$5 or \\$6<br>ok \\\\num{3}" in result.text


def group(pick, points, *items, ref=""):
    return (f'<section ident="g" title="Group"><selection_ordering><selection><selection_number>{pick}</selection_number>'
            f'{ref}<selection_extension><points_per_item>{points}</points_per_item></selection_extension></selection>'
            f'</selection_ordering>{"".join(items)}</section>')


ESSAY = question("essay_question", "<p>why</p>")
BLANKS = question("fill_in_multiple_blanks_question", "<p>[a] and [b]</p>", ["1", "2"], points="3.0")


def test_group_has_the_points():
    result = convert(group(1, "10.0", MC.replace(">1.0<", ">3.0<"), ESSAY), ESSAY.replace("why", "how"))
    assert "GROUP\npick: 1\npoints per question: 10\n\n1. pick" in result.text
    assert "2. why\n____\n\nEND_GROUP\n\n3. how\n" in result.text
    assert "Points:" not in result.text


def test_unsupported_question_is_a_comment():
    result = convert(MC, BLANKS)
    assert "COMMENT\ntext2qti does not support fill_in_multiple_blanks_question (3 points)\n" in result.text
    assert "\\[a\\] and \\[b\\]" in result.text or "[a] and [b]" in result.text
    assert result.text.endswith("END_COMMENT\n")
    assert len(result.warnings) == 1


def test_group_without_enough_supported_questions():
    result = convert(MC, group(2, "1.0", ESSAY, BLANKS))
    assert "pick: 1\n" in result.text
    assert len(result.warnings) == 2


def test_quiz_with_only_unsupported_questions():
    # text2qti insists on having a question, so only check that nothing is lost
    qti = parse_xml(f'<questestinterop><assessment><section ident="root_section">{group(1, "1.0", BLANKS)}</section></assessment></questestinterop>')
    result = render_quiz(parse_xml("<quiz><title>Q</title></quiz>"), qti, {}, {})
    assert "END_COMMENT" in result.text
    assert "GROUP\n" not in result.text.replace("END_GROUP", "GROUP")


def test_points_text2qti_cannot_have():
    result = convert(ESSAY.replace(">1.0<", ">0.25<"))
    assert "Points:" not in result.text
    assert "0.25" in result.warnings[0]


def test_duplicate_questions_and_choices_stay():
    # text2qti refuses duplicates
    result = convert(ESSAY, ESSAY, ESSAY, question("multiple_choice_question", "<p>x</p>", ["a", "a"], equal(1)))
    assert result.text.count("why") == 3


def test_group_from_a_question_bank():
    ref = "<sourcebank_ref>gbank</sourcebank_ref>"
    qti = parse_xml(f'<questestinterop><assessment><section ident="root_section">{group(1, "2.0", ref=ref)}'
                    f'{group(1, "2.0", ref=ref.replace("gbank", "gone"))}{MC}</section></assessment></questestinterop>')
    bank = parse_xml(f'<questestinterop><objectbank ident="gbank">{ESSAY}</objectbank></questestinterop>')
    result = render_quiz(parse_xml("<quiz><title>Q</title></quiz>"), qti, {}, {"gbank": bank})
    check_with_text2qti(result.text)
    assert "points per question: 2\n\n1. why" in result.text
    assert "gone" in result.warnings[0]


@pytest.mark.parametrize("html", [
    "<p>it’s a “test”… $x$ and 3 -- 4 `q` *</p>",
    "<p>a<br>b</p><ul><li>x</li><li>y<ul><li>z</li></ul></li></ul>",
    "<table><thead><tr><th>a</th></tr></thead><tbody><tr><td>$1</td></tr></tbody></table>",
    '<table border="1"><tr><td>$1</td></tr></table>',
    "<p><code>$x$ `</code> a{b} [^1] \\si{m}</p>",
    "<p>: a</p>",
])
def test_quiz_markup_round_trips_through_text2qti(html):
    md = html_to_md(html, quiz=True)
    assert normalize_html(quiz_html(md), quiz=True) == normalize_html(html, quiz=True)
    markdown = pytest.importorskip("text2qti.markdown")
    from text2qti.config import Config
    assert normalize_html(markdown.Markdown(Config()).md_to_html(md), quiz=True) == normalize_html(html, quiz=True)


def test_export_writes_quizzes(tmp_path):
    path = tmp_path / "c.imscc"
    qti = f'<questestinterop><assessment ident="gq"><section ident="root_section">{{}}</section></assessment></questestinterop>'
    image = question("essay_question", '<p><img src="$IMS-CC-FILEBASE$/a%20b.png" alt="p" width="30"></p>')
    unused = '<questestinterop><objectbank ident="gb"><item ident="q1"/><item ident="q2"/></objectbank></questestinterop>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("imsmanifest.xml", MANIFEST)
        z.writestr("web_resources/a b.png", "PNG")
        z.writestr("gq/assessment_meta.xml", "<quiz identifier='gq'><title>Week 1: Quiz</title>"
                                             "<due_at>2026-09-09T20:00:00</due_at></quiz>")
        z.writestr("non_cc_assessments/gq.xml.qti", qti.format(image))
        z.writestr("non_cc_assessments/gb.xml.qti", unused)
        z.writestr("non_cc_assessments/", "")  # real exports have directory entries
    result = CliRunner().invoke(export_to_md, [str(path), "--target", str(tmp_path / "out"), "--no-dryrun"])
    assert result.exit_code == 0, result.output
    text = (tmp_path / "out" / "quizzes" / "week-1-quiz.md").read_text()
    assert "% due: 2026-09-09-" in text
    # text2qti reads images relative to the quiz file
    assert "![p](<../files/course files/a b.png>){width=30px}" in text
    assert "2 questions" in result.output and "bank" in result.output
    pytest.importorskip("text2qti")
    cwd = os.getcwd()
    try:
        os.chdir(tmp_path / "out" / "quizzes")
        assert len(check_with_text2qti(text).images) == 1
    finally:
        os.chdir(cwd)
