"""The scores of quizzes: Google has them in the form of the quiz, and sync puts them in the gradebook"""

import html
from types import SimpleNamespace

from canvas_sak.core import info, warn
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.course import CourseError
from canvas_sak.uncanvas.gradebook import QUIZ_SCORES, TABS
from canvas_sak.uncanvas.submissions import counting_responses

COLUMNS = TABS[QUIZ_SCORES][1][3:]  # the ones after what says whose score it is
POLICIES = {"keep_highest": max, "keep_latest": lambda scores: scores[-1], "keep_average": lambda scores: sum(scores) / len(scores)}


class QuizSubmission:
    """What a student got for a quiz. responses are the ones that count, with the last one at the end. in_gradebook is the grade
    that is there now"""

    def __init__(self, quiz, user_id, responses, questions, in_gradebook, is_formula):
        self.quiz, self.assignment, self.user_id = quiz, quiz.assignment, user_id
        self.in_gradebook, self.is_formula = in_gradebook, is_formula
        self.responses, self.attempt = responses, len(responses)
        self.gradebook = quiz.course.gradebook
        entries = self.gradebook.entries(QUIZ_SCORES, COLUMNS, user_id, self.assignment.id)
        self.entry = {name: entries[0][name] for name in COLUMNS} if entries else dict.fromkeys(COLUMNS)
        self.fudge_points = self.entry["Fudge points"] or 0
        if type(self.fudge_points) not in (int, float):  # a bool is an int too
            raise CourseError(f"row {entries[0]['Row']} of Quiz scores in the gradebook has Fudge points that are not a number: {self.fudge_points}")
        # Google keeps the answers to questions that were deleted
        self.answers = [{id: answer for id, answer in response.get("answers", {}).items() if id in questions} for response in responses]
        self.questions = questions
        self.score = self.read_score(questions)

    def read_score(self, questions):
        """Return the score, or None if somebody has to grade it first"""
        self.is_waiting = False  # whether somebody has to grade one of the attempts that count
        if self.quiz.quiz_type == "graded_survey":  # everybody who answers gets all of the points
            return self.assignment.points_possible or 0
        if not has_points(questions):
            return self.entry["Score"]
        policy = self.quiz.scoring_policy if self.quiz.scoring_policy in POLICIES else "keep_highest"
        # Google leaves out a score of 0
        scores = [None if any(needs_grading(questions[id], answer) for id, answer in answers.items())
                  else response.get("totalScore", 0) / self.assignment.form.get("scale", 1) for answers, response in zip(self.answers, self.responses)]
        if policy == "keep_latest":
            scores = scores[-1:]
        self.is_waiting = None in scores
        if policy == "keep_highest":  # it can only get higher
            scores = [score for score in scores if score is not None]
        return None if None in scores or not scores else round(POLICIES[policy](scores), 2)

    @property
    def grade(self):
        return None if self.score is None else round(self.score + self.fudge_points, 2)

    @property
    def is_by_hand(self):
        """Whether somebody typed the grade in the gradebook, so that it must not be replaced"""
        return self.is_formula or self.in_gradebook not in (None, self.entry["Grade"])

    @property
    def is_new(self):
        """Whether the gradebook needs the grade. if it is None, the one that is there doesn't count any more"""
        return self.grade != self.in_gradebook and not self.is_by_hand and counts(self.assignment)

    @property
    def new_entry(self):
        """Return what the tab Quiz scores should have"""
        written = self.grade if counts(self.assignment) and not self.is_by_hand else self.entry["Grade"]
        return dict(zip(COLUMNS, (self.attempt, self.responses[-1]["lastSubmittedTime"], self.score, self.fudge_points, written)))

    def put(self):
        """Put it in what the gradebook saves"""
        key = self.user_id, self.assignment.id
        if self.is_new:
            self.gradebook.new_grades[key] = self.grade
        if self.new_entry != self.entry:
            self.gradebook.new_quiz_scores[key] = self.new_entry

    def update_score_and_comments(self, quiz_submissions):
        """for set-fudge-points. there is only one element, because the points are for the quiz, and not for one attempt"""
        self.fudge_points = quiz_submissions[0]["fudge_points"]
        self.put()
        warn_by_hand([self])
        if not counts(self.assignment):
            self.quiz.course.warn_once(f"{self.quiz.title} is not published, or not graded, so the fudge points are only in the tab Quiz scores of the "
                                       "gradebook")

    def get_submission_events(self):
        """for the command quiz. Google only has what was handed in, and not when each question was answered"""
        # the answers of canvas are html
        return [SimpleNamespace(event_type="question_answered", event_data=[
            {"quiz_question_id": int(id, 16), "answer": html.escape(text_of(answer))} for id, answer in self.answers[-1].items()])]


def counts(assignment):
    """Whether its scores get into the gradebook"""
    return assignment.published and assignment.grading_type != "not_graded"


def text_of(answer):
    return ", ".join([text.get("value", "") for text in answer.get("textAnswers", {}).get("answers", [])]
                     + [file["fileName"] for file in answer.get("fileUploadAnswers", {}).get("answers", [])])


def needs_grading(question, answer):
    """Whether nobody gave points for an answer that Google can't grade. it says the same about 0 points, but not if there is feedback"""
    return bool(question.points and not question.has_key and not {"score", "feedback"}.intersection(answer.get("grade", {})))


def has_points(questions):
    return any(question.points for question in questions.values())


def warn_points(quiz):
    warn(f"{quiz.title} gives no scores, because its questions have no points, as in a survey. give them some in {google.edit_url(form_id(quiz))}, and "
         "then the quiz with update-assignment --points")


def form_id(quiz):
    if not quiz.assignment or not quiz.assignment.form:
        raise CourseError(f"the quiz {quiz.title} has no form. make it with upload-qti-quiz")
    return quiz.assignment.form["id"]


def read_questions(quiz):
    """Return what the command quiz needs"""
    questions = google.connect(["files"]).read_questions(form_id(quiz))
    return [SimpleNamespace(id=int(id, 16), position=position, quiz_group_id=None, question_text=question.title)
            for position, (id, question) in enumerate(questions.items(), 1)]


def read_submissions(quiz):
    """Return a QuizSubmission for everybody who answered in time"""
    client, id = google.connect(["files"]), form_id(quiz)
    responses = client.read_responses(id)
    if not responses:
        return []
    questions, found, too_many = client.read_questions(id), [], []
    gradebook = quiz.course.gradebook
    grades, formulas = gradebook.grades(quiz.assignment.id), gradebook.formulas(quiz.assignment.id)
    for email, answers in counting_responses(quiz.assignment, responses).items():
        if 0 < quiz.allowed_attempts < len(answers):
            too_many.append(email)
            answers = answers[:quiz.allowed_attempts]
        found.append(QuizSubmission(quiz, email, answers, questions, grades.get(email), email in formulas))
    if too_many:
        warn(f"{', '.join(sorted(too_many))} answered {quiz.title} more often than the {quiz.allowed_attempts} times that are allowed. only the "
             "first ones count")
    return found


def warn_by_hand(submissions):
    changed = [submission.user_id for submission in submissions if submission.is_by_hand and submission.grade not in (None, submission.in_gradebook)]
    if changed:
        warn(f"these grades of {submissions[0].quiz.title} were changed by hand in the gradebook, so they stay. to get the ones of the form, delete "
             f"them there: {', '.join(sorted(changed))}")


def warn_gone(quiz, submissions):
    """if somebody empties a form, or changes a date, the grades must not get lost"""
    gradebook, answered = quiz.course.gradebook, {submission.user_id for submission in submissions}
    grades, formulas = gradebook.grades(quiz.assignment.id), gradebook.formulas(quiz.assignment.id)
    gone = [email for email, grade in grades.items() if grade is not None and email not in answered and email not in formulas and any(
        entry["Grade"] == grade for entry in gradebook.entries(QUIZ_SCORES, ["Grade"], email, quiz.assignment.id))]
    if gone:
        warn(f"these have a score for {quiz.title}, but no answer that counts any more: {', '.join(sorted(gone))}. it stays in the gradebook until you "
             "delete it there")


def sync_scores(course, dryrun):
    """Put the scores that are new in the gradebook. returns whether it would have to change, in a dryrun"""
    is_outdated = False
    for quiz in course.get_quizzes():
        assignment = quiz.assignment
        if not (assignment and assignment.form and counts(assignment)):
            continue
        try:
            submissions = read_submissions(quiz)
        except google.GoogleError as e:
            if e.status != 404:
                raise
            continue  # sync_quizzes said it already
        new = [submission.grade for submission in submissions if submission.is_new]
        gone = new.count(None)
        if len(new) > gone:
            info(f"{'would put' if dryrun else 'put'} {len(new) - gone} scores of {quiz.title} in the gradebook")
        if gone:
            info(f"{'would take back' if dryrun else 'took back'} {gone} scores of {quiz.title}, because there is an answer that nobody graded yet")
        others = sum(submission.new_entry != submission.entry and not submission.is_new for submission in submissions)
        if others:
            info(f"{'would note' if dryrun else 'noted'} new answers of {others} students to {quiz.title} in the tab Quiz scores. their grades stay the same")
        waiting = [submission.user_id for submission in submissions if submission.is_waiting]
        if waiting:
            warn(f"somebody has to grade the answers to {quiz.title} of {', '.join(sorted(waiting))} in {google.edit_url(assignment.form['id'])}#responses, "
                 "so the gradebook doesn't have all of their points yet. for 0 points, also write feedback, because Google doesn't tell them from no points")
        if submissions and quiz.quiz_type != "graded_survey" and not has_points(submissions[0].questions):
            warn_points(quiz)
        warn_by_hand(submissions)
        warn_gone(quiz, submissions)
        is_outdated = is_outdated or bool(new)
        for submission in submissions if not dryrun else []:
            submission.put()
    if course.gradebook.is_changed():
        course.gradebook.save()
    return is_outdated and dryrun
