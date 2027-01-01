"""Converts the quizzes of a canvas export to the format of text2qti
(https://github.com/gpoore/text2qti)"""

import math
from typing import NamedTuple

from bs4 import BeautifulSoup

from canvas_sak.html_to_md import escape_text, html_to_md, quiz_html, Style
from canvas_sak.xml_util import child_text, format_points


class QuizText(NamedTuple):
    text: str
    warnings: list


class Unsupported(Exception):
    """text2qti cannot express the question"""


def metadata(item, label):
    for field in item.iter("qtimetadatafield"):
        if child_text(field, "fieldlabel") == label:
            return child_text(field, "fieldentry")
    return ""


def bank_questions(qti):
    return {item.get("ident") for item in qti.iter("item")}


def quiz_questions(qti):
    """The identifiers that the questions of a quiz have in the question banks"""
    return {metadata(item, "assessment_question_identifierref") for item in qti.iter("item")}


def valid_points(points):
    return points > 0 and (points * 2).is_integer()


def prefixed(marker, text):
    """Start text with marker, and indent the other lines the way text2qti
    wants: by the width of the marker, or by 4 for a keyword."""
    if not text.strip():
        raise Unsupported("an empty question or answer")
    indent = " " * (4 if marker.endswith(": ") else len(marker))
    lines = text.expandtabs(4).split("\n")
    return "\n".join([marker + lines[0]] + [indent + line if line.strip() else "" for line in lines[1:]])


def distinct(text, seen):
    """text2qti doesn't accept duplicates. a trailing &nbsp; doesn't show"""
    while text in seen:
        text += "&nbsp;"
    seen.add(text)
    return text


# what a question has, for every format that it is converted to

def full_scores(item):
    """Return each conditionvar for a full score. canvas can have one for each answer"""
    found = [condition.find("conditionvar") for condition in item.iter("respcondition")
             if float(child_text(condition, "setvar") or 0) == 100]
    if not found:
        raise Unsupported("a question without a correct answer")
    return found


def correct_choices(item, multiple):
    """Return the identifiers of the choices that are correct"""
    choices = {label.get("ident") for label in item.findall("./presentation//response_label")}
    condition, *others = full_scores(item)
    if others:
        raise Unsupported("a question with more than one answer for all of the points")
    negated = {id(v) for no in condition.iter("not") for v in no.iter("varequal")}
    correct = {v.text for v in condition.iter("varequal") if id(v) not in negated} & choices
    if len(choices) < 2 or not correct or (len(correct) > 1 and not multiple):
        raise Unsupported(f"a question with {len(choices)} choices of which {len(correct)} are correct")
    return correct


def short_answers(item):
    answers = [" ".join(v.text.split()) for condition in full_scores(item) for v in condition.iter("varequal") if (v.text or "").strip()]
    if not answers:
        raise Unsupported("a question without a correct answer")
    return list(dict.fromkeys(answers))


def show_number(number):
    return f"{number:.10g}"


def read_number(text):
    number = float(text or "")
    if not math.isfinite(number):
        raise ValueError(f"{text} is not a number that somebody can answer")
    return number


def numerical_answer(item):
    """Return the exact answer, which can be None, and the lowest and the highest one that is correct"""
    condition, *others = full_scores(item)
    try:
        exact, low, high = ([read_number(v.text) for tag in tags for v in condition.iter(tag)]
                            for tags in (["varequal"], ["vargte", "vargt"], ["varlte", "varlt"]))
    except ValueError:
        raise Unsupported("a numerical question with an answer that is not a number")
    if others or len(exact) > 1 or len(low) > 1 or len(high) > 1 or len(low) != len(high) or not exact + low:
        raise Unsupported("a numerical question with more than one answer")
    return exact[0] if exact else None, (low or exact)[0], (high or exact)[0]


class Group(NamedTuple):
    pick: int
    points: float
    items: list  # None if they are in a question bank that is not there
    bank: str


def read_group(section, banks):
    selection = section.find("selection_ordering/selection")
    pick = int(float(child_text(selection, "selection_number") or 1)) if selection is not None else 1
    points = float((section.findtext(".//points_per_item") or "1").strip())
    items = section.findall("item")
    bank = (section.findtext(".//sourcebank_ref") or "").strip()
    if not items and bank:
        items = list(banks[bank].iter("item")) if bank in banks else None
    return Group(pick, points, items, bank)


class QuizConverter:
    def __init__(self, resolve):
        self.resolve = resolve  # rewrites the links in html
        self.warnings = []
        self.number = 0
        self.seen = set()

    def material(self, element):
        """The markdown of the first text in element"""
        mattext = element.find(".//mattext") if element is not None else None
        text = (mattext.text or "") if mattext is not None else ""
        if mattext is not None and mattext.get("texttype") == "text/plain":
            md = escape_text(text, Style(quiz=True)).strip()
            if BeautifulSoup(quiz_html(md), "html.parser").get_text().strip() != " ".join(text.split()):
                md = html_to_md(f"<p>{text.replace('&', '&amp;').replace('<', '&lt;')}</p>", quiz=True)
            return md
        return html_to_md(self.resolve(text), quiz=True)

    # -- answers

    def choices(self, item):
        return [(label.get("ident"), self.material(label)) for label in item.findall("./presentation//response_label")]

    def choice_answers(self, item, feedback, multiple):
        choices = self.choices(item)
        correct = correct_choices(item, multiple)
        lines, seen = [], set()
        for i, (ident, text) in enumerate(choices):
            if multiple:
                marker = "[*] " if ident in correct else "[ ] "
            else:
                marker = f"{'*' if ident in correct else ''}{chr(ord('a') + i % 26)}) "
            lines.append(prefixed(marker, distinct(text, seen)))
            if feedback.get(f"{ident}_fb"):
                lines.append(prefixed("... ", feedback[f"{ident}_fb"]))
        return lines

    def numerical_answer(self, item):
        exact, low, high = numerical_answer(item)
        if min(abs(low), abs(high)) < 1e-4:
            raise Unsupported("a numerical answer of 0")
        if exact is None:
            return [f"= [{show_number(low)}, {show_number(high)}]"]
        if low == high == exact and exact.is_integer():
            return [f"= {int(exact)}"]
        margin = high - exact
        if abs((exact - low) - margin) > 1e-9:
            return [f"= [{show_number(low)}, {show_number(high)}]"]
        return [f"= {show_number(exact)} +- {show_number(margin)}"]

    # -- questions

    def question(self, item, group_points=None):
        kind = metadata(item, "question_type")
        points = float(metadata(item, "points_possible") or 1)
        title = " ".join((item.get("title") or "").split())
        text = self.material(item.find("presentation"))
        if kind == "text_only_question":
            if group_points is not None:
                raise Unsupported("text in a group")
            lines = [f"Text title: {title}"] if title and title != "Question" else []
            return "\n".join(lines + [prefixed("Text: ", text)])

        feedback = {f.get("ident"): self.material(f) for f in item.iter("itemfeedback")}
        number = self.number + 1
        lines = []
        if title and title != "Question":
            lines.append(f"Title: {title}")
        warning = None
        if group_points is None and points != 1:
            if valid_points(points):
                lines.append(f"Points: {format_points(points)}")
            else:
                warning = (f"question {number} is worth {format_points(points)} points, which text2qti cannot express. "
                           "it is going to be worth 1")
        seen = set(self.seen)
        lines.append(prefixed(f"{number}. ", distinct(text, seen)))
        if feedback.get("general_fb"):
            lines.append(prefixed("... ", feedback["general_fb"]))
        if kind not in ("essay_question", "file_upload_question"):
            for marker, ident in (("+ ", "correct_fb"), ("- ", "general_incorrect_fb")):
                if feedback.get(ident):
                    lines.append(prefixed(marker, feedback[ident]))

        if kind in ("multiple_choice_question", "true_false_question"):
            lines += self.choice_answers(item, feedback, multiple=False)
        elif kind == "multiple_answers_question":
            lines += self.choice_answers(item, feedback, multiple=True)
        elif kind == "short_answer_question":
            lines += [f"* {answer}" for answer in short_answers(item)]
        elif kind == "numerical_question":
            lines += self.numerical_answer(item)
        elif kind == "essay_question":
            lines.append("____")
        elif kind == "file_upload_question":
            lines.append("^^^^")
        else:
            raise Unsupported(kind)
        # only now is it certain that the question is used
        self.number = number
        self.seen = seen
        if warning:
            self.warnings.append(warning)
        return "\n".join(lines)

    def comment(self, item, reason):
        """What there is of a question that text2qti cannot express"""
        points = format_points(metadata(item, "points_possible") or 1)
        lines = ["COMMENT", f"text2qti does not support {reason} ({points} points)", "",
                 self.material(item.find("presentation"))]
        for response in item.findall("./presentation/response_lid"):
            answers = [" ".join((m.text or "").split()) for m in response.findall(".//response_label//mattext")]
            name = " ".join((response.findtext("./material/mattext") or "").split())
            if answers:
                lines.append(f"    {name or 'answers'}: {' | '.join(answers)}")
        return "\n".join(lines + ["END_COMMENT"])

    def questions(self, items, group_points=None):
        """Return (blocks of text, number of questions in them)"""
        blocks, before = [], self.number
        for item in items:
            try:
                blocks.append(self.question(item, group_points))
            except Unsupported as e:
                self.warnings.append(f"the question after question {self.number} is a comment: "
                                     f"text2qti does not support {e}")
                blocks.append(self.comment(item, str(e)))
        return blocks, self.number - before

    def group(self, section, banks):
        pick, points, items, bank = read_group(section, banks)
        if items is None:
            self.warnings.append(f"a group picks {pick} questions from question bank {bank}, "
                                 "which the export does not have")
            return [f"% pick {pick} from question bank {bank}, worth {format_points(points)} points each"]
        blocks, count = self.questions(items, points)
        if not count:
            return blocks
        if pick > count:
            self.warnings.append(f"a group picks {pick} questions, but only {count} could be converted")
            pick = count
        header = f"GROUP\npick: {pick}"
        if points > 0 and points.is_integer():
            header += f"\npoints per question: {int(points)}"
        else:
            self.warnings.append(f"the questions of a group are worth {format_points(points)} points, "
                                 "which text2qti cannot express. they are going to be worth 1")
        return [header] + blocks + ["END_GROUP"]


OPTIONS = (("shuffle answers", "shuffle_answers", "true"),
           ("show correct answers", "show_correct_answers", "false"),
           ("one question at a time", "one_question_at_a_time", "true"))
# settings that text2qti does not have, and the values that aren't worth noting
OTHER_SETTINGS = (("quiz type", "quiz_type", "assignment"),
                  ("allowed attempts", "allowed_attempts", "1"),
                  ("time limit", "time_limit", ""))


def render_quiz(meta, qti, settings, banks, resolve=lambda html: html):
    """Convert a quiz to text2qti format.

    meta is the assessment_meta.xml, qti the questions, settings a dict of
    settings to add as comments, banks a dict of question banks, and resolve a
    function that rewrites the links in html.
    """
    converter = QuizConverter(resolve)
    header = [f"Quiz Title: {' '.join(child_text(meta, 'title').split())}"]
    description = html_to_md(resolve(child_text(meta, "description")), quiz=True)
    if description:
        header.append(prefixed("Quiz description: ", description))

    comments = [f"% {name}: {child_text(meta, tag)}" for name, tag, default in OTHER_SETTINGS
                if child_text(meta, tag) not in ("", default)]
    comments += [f"% {name}: {value}" for name, value in settings.items() if value]

    options = [f"{name}: {value}" for name, tag, value in OPTIONS if child_text(meta, tag) == value]
    if child_text(meta, "one_question_at_a_time") == "true" and child_text(meta, "cant_go_back") == "true":
        options.append("can't go back: true")

    blocks = ["\n".join(header), "\n".join(options), "\n".join(comments)]
    root = qti.find("assessment/section")
    loose = []
    for element in list(root) if root is not None else []:
        if element.tag == "item":
            loose = converter.questions([element])[0]
        elif element.tag == "section":
            loose = converter.group(element, banks)
        else:
            continue
        blocks += loose
    return QuizText("\n\n".join(block for block in blocks if block) + "\n", converter.warnings)
