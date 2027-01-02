"""Quizzes: each one is a Google form, and an assignment of the course. the questions are only in the form, because not
everybody who can see the repo of a course may see the answers"""

import posixpath
import random
import re
import xml.etree.ElementTree as ET
import zipfile

from bs4 import BeautifulSoup, Comment, NavigableString

from canvas_sak.core import info, warn
from canvas_sak.quiz_to_text2qti import (Unsupported, correct_choices, metadata, numerical_answer, read_group,
                                         short_answers, show_number)
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import CourseError, Quiz, now, parse_utc, same_title
from canvas_sak.uncanvas.quiz_scores import has_points, warn_points
from canvas_sak.uncanvas.site import Site
from canvas_sak.xml_util import child_text, format_points, parse_xml

DESCRIPTION = "sign in with the email address that your instructor has for you, or nobody can see that it is from you."
BLOCKS = {"p", "div", "ul", "ol", "li", "table", "tr", "pre", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"}
# the settings that update-quiz shows
SETTINGS = ("quiz_type", "allowed_attempts", "shuffle_answers", "show_correct_answers", "hide_results", "one_time_results",
            "scoring_policy")
MAX_SCALE = 100
MEDIA = ("iframe", "video", "audio", "object", "embed", "svg")


# what the questions of a form can have: text with lines, and nothing else

def is_outside(url):
    """Whether it is the address of something that is not in canvas"""
    return bool(re.match(r"\s*(https?|mailto):", url or "", re.IGNORECASE))


def _text(node, is_pre=False):
    if isinstance(node, NavigableString):
        if type(node) is not NavigableString:  # a comment
            return ""
        text = str(node) if is_pre else re.sub(r"\s+", " ", node)
        return text.lstrip() if getattr(node.previous_sibling, "name", None) == "br" and not is_pre else text
    if node.name == "br":
        return "\n"
    if node.name == "img":
        return node.get("data-equation-content") or (f"[image: {node['alt']}]" if node.get("alt") else "[image]")
    is_pre = is_pre or node.name == "pre"
    text = "".join(_text(child, is_pre) for child in node.children)
    if node.name in ("sup", "sub") and text.strip():  # 2 to the 16th must not become 216
        return ("^" if node.name == "sup" else "_") + (text if text.isalnum() else f"({text})")
    if node.name == "a" and is_outside(node.get("href")) and node["href"] != text:
        return f"{text} ({node['href']})"
    if node.name in ("td", "th"):
        return f"{text.strip()} | " if node.find_next_sibling(["td", "th"]) else text.strip()
    if node.name == "li":
        text = f"- {text.strip()}"
    if node.name in BLOCKS:
        return "\n" + (text if is_pre else text.strip(" ")) + "\n"
    return text


def plain_text(html):
    text = re.sub("\r\n?", "\n", _text(BeautifulSoup(html, "html.parser")))
    return re.sub(r"\s*\n(\s*\n)*", "\n", text).strip("\n").rstrip()


def text_of(element):
    """Return the first text in an element of a quiz file"""
    mattext = element.find(".//mattext") if element is not None else None
    text = (mattext.text or "") if mattext is not None else ""
    return " ".join(text.split()) if mattext is not None and mattext.get("texttype") == "text/plain" else plain_text(text)


def lost_parts(soup):
    """Return [(tag, what it is)] for what plain_text can't show. formulas are LaTeX there"""
    return [(tag, "an image" if tag.name == "img" else "embedded media") for tag in soup.find_all(["img", *MEDIA])
            if not tag.get("data-equation-content")] + [
        (tag, "a link to something in canvas") for tag in soup.find_all("a", href=True) if not is_outside(tag["href"])]


def in_all_cases(answer):
    """Return the usual ways to write an answer in upper and lower case"""
    lower = answer.lower()
    return [answer, lower, answer.upper(), lower[:1].upper() + lower[1:], " ".join(word[:1].upper() + word[1:] for word in lower.split())]


class FormQuiz:
    """What is in the form of a quiz. meta is the assessment_meta.xml, qti the questions, and banks {id: question bank}"""

    def __init__(self, meta, qti, banks):
        self.title = " ".join((child_text(meta, "title") or qti.find("assessment").get("title") or "").split()) or "Quiz"
        self.html, self.lost = self.read_description(child_text(meta, "description"))
        self.settings = {name: child_text(meta, name) for name in SETTINGS if child_text(meta, name)}
        if "allowed_attempts" in self.settings:
            self.settings["allowed_attempts"] = int(self.settings["allowed_attempts"])
        self.shuffle = child_text(meta, "shuffle_answers") == "true"
        self.dates = {name: self.date(meta, name) for name in ("unlock_at", "due_at", "lock_at")}
        self.problems = {}  # what is wrong: the numbers of the questions
        self.missing = []  # the (number, points) of questions of banks that are not in the file
        questions = list(self.questions(qti, banks))
        self.count = sum(not self.is_text(item) for item, _ in questions)
        self.points = sum(points for _, points in questions) + sum(pick * points for pick, points in self.missing)
        if self.settings.get("quiz_type") in ("survey", "graded_survey"):  # a file can have points for the questions, but nobody gets them
            self.points = float(child_text(meta, "points_possible") or self.points) if self.settings["quiz_type"] == "graded_survey" else None
            questions, self.missing = [(item, 0) for item, _ in questions], [(pick, 0) for pick, _ in self.missing]
        # Google only has whole points
        self.scale = next((scale for scale in range(1, MAX_SCALE) if all(
            abs(points * scale - round(points * scale)) < 1e-6 for points in [*(p for _, p in questions), *(p for _, p in self.missing)])), MAX_SCALE)
        self.items, self.number = [], 0
        for item, points in questions:
            self.add(item, points)
        self.description = "\n\n".join(text for text in (plain_text(self.html), DESCRIPTION, self.scale > 1 and (
            f"Google only has whole points, so the points here are {self.scale} times what they are in the course.")) if text)

    @staticmethod
    def read_description(html):
        """Return what the web site can show, and {what the form can't show: whether the site can}"""
        soup, lost = BeautifulSoup(html, "html.parser"), {}
        for tag, what in lost_parts(soup):
            sources = [part.get("src") or part.get("data") for part in [tag, *tag.find_all("source")] if part.get("src") or part.get("data")]
            is_online = tag.name == "svg" or bool(sources) and all(map(is_outside, sources))  # an svg is the image itself
            lost[what] = lost.get(what, True) and is_online
            if tag.name == "a":
                tag.unwrap()  # what is in it can be online
            elif not is_online:
                tag.replace_with(_text(tag))
        for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
            comment.extract()  # as in canvas. there can be something in it that is not for everybody who can see the repo
        for formula in soup.find_all("img", {"data-equation-content": True}):
            formula.replace_with(_text(formula))
        return str(soup), lost

    @staticmethod
    def date(meta, name):
        """a file has the dates in UTC, usually without saying so"""
        date = child_text(meta, f"assignment/{name}") or child_text(meta, name)
        return date and (date if re.search(r"(Z|[+-]\d\d:?\d\d)$", date) else f"{date}Z") or None

    @staticmethod
    def is_text(item):
        return metadata(item, "question_type") == "text_only_question"

    def questions(self, qti, banks):
        """Yield (item, points)"""
        root = qti.find("assessment/section")
        for element in root if root is not None else []:
            if element.tag == "item":
                yield element, 0 if self.is_text(element) else float(metadata(element, "points_possible") or 1)
            elif element.tag == "section":
                group = read_group(element, banks)
                if group.items is None:
                    self.missing.append((group.pick, group.points))
                    continue
                if group.pick > len(group.items):
                    self.missing.append((group.pick - len(group.items), group.points))
                picked = range(len(group.items))
                if group.pick < len(group.items):
                    warn(f"a group picks {group.pick} of {len(group.items)} questions for each student. a form can't do that, so "
                         f"{group.pick} were picked at random, and everybody gets the same questions")
                    picked = sorted(random.sample(picked, group.pick))
                for item in (group.items[i] for i in picked):
                    yield item, 0 if self.is_text(item) else group.points

    def problem(self, text, number=None):
        self.problems.setdefault(text, []).append(number or self.number)

    def add(self, item, points):
        """Add a question to the form, or say why it is not there"""
        kind = metadata(item, "question_type")
        title, _, more = text_of(item.find("presentation")).partition("\n")
        new = {"title": title, **({"description": more} if more else {})}
        if self.is_text(item):
            self.items.append({**new, "textItem": {}})
            self.add_lost(item, "the text before it has", self.number + 1)
            return
        self.number += 1
        shown_points = round(points * self.scale) / self.scale
        if abs(shown_points - points) > 1e-6:
            self.problem(f"{format_points(points)} points are {format_points(shown_points)} in the form")
        points = round(points * self.scale)
        shown = f"{title[:60]}, {format_points(points)} points"
        if kind == "file_upload_question":
            self.problem(f"a program can't make a question for files. add it to the form by hand: {shown}")
            return
        try:
            question = self.question(item, kind, points)
        except Unsupported as e:
            self.problem(f"a form can't have {e}, so it is missing. add something for it by hand: {shown}")
            return
        self.add_lost(item, "has", self.number)
        self.items.append({**new, "questionItem": {"question": question}})

    def add_lost(self, item, text, number):
        parts = [what for mattext in item.iter("mattext") if mattext.get("texttype") != "text/plain"
                 for _, what in lost_parts(BeautifulSoup(mattext.text or "", "html.parser"))]
        for what in dict.fromkeys(parts):
            self.problem(f"{text} {what}, which is not in the form. add it by hand", number)

    def question(self, item, kind, points):
        feedback = {f.get("ident"): text_of(f) for f in item.iter("itemfeedback")}
        general, used, grading = feedback.get("general_fb"), {"general_fb"}, {"pointValue": points}
        if kind in ("multiple_choice_question", "true_false_question", "multiple_answers_question"):
            is_several = kind == "multiple_answers_question"
            choices = self.choices(item)
            if not choices:
                raise Unsupported("a question with nothing to choose from")
            correct = self.key(correct_choices, item, is_several) or ()
            question = {"choiceQuestion": {"type": "CHECKBOX" if is_several else "RADIO", "options": [{"value": text} for text in choices.values()],
                                           "shuffle": self.shuffle and kind != "true_false_question"}}
            answers = [text for id, text in choices.items() if id in correct]
            for name, source in ("whenRight", "correct_fb"), ("whenWrong", "general_incorrect_fb"):
                used.add(source)
                text = "\n".join(filter(None, (feedback.get(source), general)))
                if text:
                    grading[name] = {"text": text}
        elif kind in ("short_answer_question", "numerical_question"):
            question, answers = {"textQuestion": {}}, []
            if kind == "short_answer_question":
                right = self.key(short_answers, item) or []
                answers = list(dict.fromkeys(text for answer in right for text in in_all_cases(answer)))
                if len(answers) > len(right):
                    self.problem("Google compares upper and lower case. the usual ways to write the answer are right, add others in the form")
            else:
                _, low, high = self.key(numerical_answer, item) or (None, None, None)
                if low is None:
                    pass
                elif low == high:
                    answers = [str(int(low)), f"{low:.1f}"] if low.is_integer() and abs(low) < 2 ** 53 else [f"{low:.15g}"]
                    self.problem(f"Google compares numbers as text, so only this is right: {' or '.join(answers)}. add others in the form")
                else:
                    self.to_grade(f"Google can't grade a range of numbers: {show_number(low)} to {show_number(high)}")
        elif kind == "essay_question":
            question, answers = {"textQuestion": {"paragraph": True}}, []
            self.to_grade()
        else:
            raise Unsupported(f"a {kind}")
        if answers:
            grading["correctAnswers"] = {"answers": [{"value": answer} for answer in answers]}
        if "textQuestion" in question and general:
            if answers:
                used.remove("general_fb")
            else:
                grading["generalFeedback"] = {"text": general}
        if any(text and name not in used for name, text in feedback.items()):
            self.problem("the feedback for an answer, or a part of it, is not in the form, because Google has no place for it")
        return {**question, "grading": grading}

    def key(self, read, *args):
        """Return what the function read says about the right answer, or None if there is none that Google can use"""
        try:
            return read(*args)
        except Unsupported as e:
            self.to_grade(f"it is {e}")
            return None

    def to_grade(self, reason=""):
        if self.settings.get("quiz_type") not in ("survey", "graded_survey"):
            self.problem(f"you have to grade it in the form{reason and ', because '}{reason}")

    def choices(self, item):
        """Return {identifier: text}. Google doesn't accept the same text twice"""
        choices, seen = {}, set()
        for label in item.findall("./presentation//response_label"):
            lines = text_of(label) or "(empty)"
            text = " ".join(lines.split("\n"))
            if text != lines:
                self.problem("an answer has more than one line, which a form can't have. they are in one now")
            if text in seen:
                self.problem("has the same answer more than once, or the difference was how it looks")
            while text in seen:
                text += "\u00a0"  # it doesn't show
            seen.add(text)
            choices[label.get("ident")] = text
        return choices

    def warn(self, meta, url):
        """Say what the user has to do in the form, or can't have"""
        for pick, points in self.missing:
            warn(f"{pick} questions of {format_points(round(points * self.scale))} points are missing, because they are not in the file, as the ones of "
                 "a question bank. add them to the form by hand")
        for what, is_online in self.lost.items():
            warn(f"the description has {what}, which is not in the form{'' if is_online else ', and not on the web site'}. add it by hand")
        for text, numbers in self.problems.items():
            warn(f"question{'s' if len(numbers) > 1 else ''} {', '.join(map(str, numbers))}: {text}")
        limits = [name for name, is_set in ((f"a time limit: it was {child_text(meta, 'time_limit')} minutes", child_text(meta, "time_limit")),
                                            ("one question at a time", child_text(meta, "one_question_at_a_time") == "true"),
                                            ("an access code", child_text(meta, "access_code"))) if is_set]
        if limits:
            warn(f"a form can't have {', or '.join(limits)}")
        warn_attempts(self.settings.get("allowed_attempts", 1), url)  # as in canvas
        if self.settings.get("quiz_type") == "graded_survey":
            info("the questions of a survey have no points. everybody who answers gets all of the points of the quiz")
        if (child_text(meta, "show_correct_answers") == "false"
                or any(child_text(meta, name) == "true" for name in ("show_correct_answers_last_attempt", "one_time_results"))
                or any(child_text(meta, name) for name in ("hide_results", "show_correct_answers_at", "hide_correct_answers_at"))):
            warn_answers(url)
        if self.scale > 1:
            warn(f"Google only has whole points, so the points in the form are {self.scale} times what they are in the course")


# what a program can't tell Google

def warn_attempts(attempts, url):
    if attempts > 0:
        warn(f"the quiz allows {attempts} attempt{'' if attempts == 1 else 's'}, but students can answer a form as often as they want. only the first "
             + (f"one counts. to change that, turn on Limit to 1 response in the settings of {url}" if attempts == 1 else f"{attempts} count"))


def warn_answers(url):
    warn("students must not see the right answers, or not always, but a program can't tell Google that. before the quiz opens, go to Settings "
         f"in {url}, and set Release grades to later, or turn off what they can see")


def warn_gone_form(name):
    warn(f"the form of the quiz {name} is gone. if it is in the trash of your Google Drive, restore it")


def explain(quiz, changes):
    """Do what else belongs to changes of a quiz, and say what the user has to do in the form"""
    assignment = quiz.assignment
    if not assignment or not assignment.form:
        return
    url = google.edit_url(assignment.form["id"])
    if "quiz_type" in changes:
        if quiz.is_graded != (assignment.grading_type != "not_graded"):
            assignment.edit({"grading_type": "points" if quiz.is_graded else "not_graded"})
        has_no_points = False
        if quiz.quiz_type == "assignment":
            try:
                has_no_points = not has_points(google.connect(["files"]).read_questions(assignment.form["id"]))
            except google.GoogleError as e:
                if e.status != 404:
                    raise
                warn_gone_form(quiz.title)
        if has_no_points:
            warn_points(quiz)
        elif quiz.is_graded and not assignment.points_possible:
            warn(f"{quiz.title} has no points yet. give it some with update-assignment --points")
    if "allowed_attempts" in changes:
        warn_attempts(quiz.allowed_attempts, url)
    if {"hide_results", "one_time_results", "show_correct_answers"}.intersection(changes) and (
            quiz.hide_results or quiz.one_time_results or not quiz.show_correct_answers):
        warn_answers(url)


# files of canvas and text2qti

def read_package(path):
    """Return [(meta, qti)] and {id: question bank}"""
    quizzes, banks = [], {}
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            roots = {name: parse_xml(z.read(name)) for name in sorted(names) if name.endswith((".xml", ".xml.qti"))
                     and not {"__MACOSX", "web_resources"}.intersection(name.split("/"))}  # what a mac adds, and the files of the course
    except (zipfile.BadZipFile, ET.ParseError, RuntimeError, NotImplementedError) as e:  # the last two: it has a password, or is packed in another way
        raise CourseError(f"{path} is not a QTI file that can be read: {e}")
    for name, root in roots.items():
        if root.tag == "questestinterop":
            banks.update({bank.get("ident"): bank for bank in root.findall("objectbank")})
    for name, root in roots.items():
        if root.tag == "questestinterop" and root.find("assessment") is not None:
            directory, file = posixpath.split(name)
            above, directory_name = posixpath.split(directory)
            places = posixpath.join(directory, "assessment_meta.xml"), posixpath.join(above, re.sub(r"\.xml(\.qti)?$", "", file), "assessment_meta.xml")
            meta = next((roots[place] for place in places if place in roots), None)
            # an export of a course has each quiz twice. this one doesn't have all of the questions
            if file == "assessment_qti.xml" and posixpath.join(above, "non_cc_assessments", f"{directory_name}.xml.qti") in roots:
                continue
            quizzes.append((ET.Element("quiz") if meta is None else meta, root))
    if not quizzes:
        raise CourseError(f"there is no quiz in {path}. it has to be a QTI file, as canvas and text2qti make them")
    return quizzes, banks


def import_quizzes(course, path, remember):
    """Make a form and an assignment of each quiz in a file. remember saves a setting of the course, or else calls a function"""
    quizzes, banks = read_package(path)
    quizzes = [(FormQuiz(meta, qti, banks), meta) for meta, qti in quizzes]
    client, made = google.connect(["files"]), []

    def delete():
        for id, _ in made:
            client.discard_form(id)
    try:
        for quiz, _ in quizzes:
            made.append(client.create_quiz_form(f"{course.name}: {quiz.title}", quiz.description, quiz.items))
        forms = dict(course.settings.get("forms") or {})
        for (quiz, meta), (id, url) in zip(quizzes, made):
            # upload-course-content makes an empty one for a module. without that module, the quiz could open before it
            empty = next((q for q in course.get_quizzes() if same_title(q.title, quiz.title) and not q.assignment), None)
            if empty:
                quiz.title = empty.title  # somebody typed it, and it is the same in the other files of the course
            # an empty one can be there from a quiz that was replaced, with other settings
            params = {**Quiz.settings, "title": quiz.title, "question_count": quiz.count, **quiz.settings}
            document = empty or course.create_quiz(params)
            if empty:
                empty.update(params)
            assignment = course.create_assignment({
                "name": quiz.title, "description": quiz.html, "submission_types": ["online_quiz"], "points_possible": quiz.points,
                "grading_type": "points" if document.is_graded else "not_graded",
                # publishing it opens the form, so a module must not do that, as it does for other assignments
                "quiz_id": document.id, "published": False, **quiz.dates})
            forms[assignment.id] = {"id": id, "url": url, "scale": quiz.scale}
    except BaseException:
        delete()
        raise
    remember(course, "forms", forms, delete)
    for (quiz, meta), (id, _) in zip(quizzes, made):
        info(f"made the quiz {quiz.title}: {google.edit_url(id)}")
        quiz.warn(meta, google.edit_url(id))
        info("nobody can answer it yet. publish it with update-assignment, and uncanvas-sak sync opens it when it is available")
    empty = [quiz.title for quiz in course.get_quizzes() if not quiz.assignment]
    if empty:
        warn(f"what a module calls {', or '.join(empty)} has no questions yet. if that is one of these quizzes, its title is different, so it "
             "doesn't wait for the module")


def sync_quizzes(course, dryrun):
    """Open the forms of the quizzes that are available now, and close the others"""
    quizzes = [a for a in course.get_assignments() if a.quiz_id and a.form]
    for quiz in course.get_assignments():
        if quiz.quiz_id and not quiz.form and quiz.published:
            # the file in quizzes stays, because a module can have it
            warn(f"the quiz {quiz.name} has no form. remove {quiz.path} from the repo of the course, and upload the quiz again")
    ids = {a.id for a in course.get_assignments()}
    # only the forms of quizzes have a scale
    removed = [form["id"] for id, form in (course.settings.get("forms") or {}).items() if "scale" in form and id not in ids]
    if not quizzes and not removed:
        return
    client, site = google.connect(["files"]), Site(course, now())

    def form_state(id):
        try:
            return client.form_state(id)
        except google.GoogleError as e:
            if e.status != 404:
                raise
            return None
    for id in removed:
        if any(form_state(id) or ()):
            if not dryrun:
                client.set_form_state(id, False, False)
            info(f"{'would close' if dryrun else 'closed'} the form of a quiz that is not in the course any more: {google.edit_url(id)}")
    for quiz in quizzes:
        id = quiz.form["id"]
        state = form_state(id)
        if not state:
            warn_gone_form(quiz.name)
            continue
        is_published, is_open = state
        end = parse_utc(site.closes(quiz))
        is_available = site.is_available(quiz)
        if is_available and not (end and end <= site.now):
            if not is_open or not client.can_answer(id):
                if not dryrun:
                    client.open_form(id)
                info(f"{'would open' if dryrun else 'opened'} the quiz {quiz.name}")
        elif is_open or is_published and not is_available:
            if not dryrun:
                client.set_form_state(id, is_available, False)  # after the end students can still see that there was one
            info(f"{'would close' if dryrun else 'closed'} the quiz {quiz.name}")
