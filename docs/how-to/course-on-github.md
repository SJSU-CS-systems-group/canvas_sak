# run a course without canvas

`uncanvas-sak` has the same commands as `canvas-sak`, and works with the same files, for a course that isn't in canvas. github has
the content, and google has the rest:

| what canvas has | where it is without canvas | more about it |
|---|---|---|
| pages, assignments, modules, announcements, files | a private repo on github, and a public web site | [put something in it](#put-something-in-it) |
| students and grades | a google sheet that only you can see, and one for each student with their own grades | [students and grades](#students-and-grades) |
| what students hand in | google forms | [what the students hand in](#what-the-students-hand-in) |
| quizzes | google forms | [quizzes](#quizzes) |
| discussions | a google group | [discussions](#discussions) |
| the mail about an announcement | the same google group | [announcements](#announcements) |
| the calendar | a google calendar | [calendar](#calendar) |
| the inbox | your gmail | [mail](#mail) |

all of the commands work, but not everything is [as in canvas](#what-is-different-from-canvas). `create-course`, `sync`, and
`build-site` are only in `uncanvas-sak`: see [their options](../reference/commands.md#only-in-uncanvas-sak).

**this is new.** it was tested with a small course that has one made-up student, and not in a real class yet. so make a test course
first, and go through everything that you want to use. take another google account of yours as the student, because what you write
with the one that runs `uncanvas-sak` doesn't count as an answer.

## before you start

- install it with `pipx install uncanvas-sak`, or `pip install uncanvas-sak`. it is a package of its own, and can be there together
  with `canvas-sak`. to upgrade it later, use `pipx upgrade uncanvas-sak` or `pip install --upgrade uncanvas-sak`. with pip,
  don't upgrade only `canvas-sak`, because the two need the same version
- log in to github with `gh auth login`
- you need an organization on github that has the team plan, because the free plan can't have a web
  site for a private repo. teachers get the team plan for free from
  [github education](https://github.com/education)
- for the grades, the calendar, discussions, and mail, run `uncanvas-sak help-me-setup`. it logs in to google, and tells
  you what your school allows. the web site works without it. if students will hand in files, include `uploads`, and read
  [what it allows](#what-the-students-hand-in) first
- the students need a google account of your school, or their own if your school allows that. everybody can read the web site, but
  they have to sign in to hand in something, to take a quiz, and to see their grades

## a semester, step by step

before it starts:

1. [make the course](#make-the-course), and [put the content in it](#put-something-in-it)
2. upload the [quizzes](#quizzes), and check the settings of their forms: google shows the right answers after a student
   answered, if you don't change that. then set the dates, and publish them
3. if there are no discussions, upload a [first announcement](#announcements), such as a welcome on the first day. without one of them
   the course gets no group, and then your announcements are not mailed
4. run `sync`. it makes the gradebook, the calendar, the group, and the forms to hand in something
5. do what only you can do: change the [settings of the group](#discussions), and if students hand in files, add the question for
   them to the [template](#what-the-students-hand-in)
6. add the students to the `Roster` tab of the [gradebook](#students-and-grades)
7. run `sync --share`. the students get into the group, and a mail with the link to [their grades](#what-the-students-see). it also
   makes the forms that take files
8. let your computer [run `sync` by itself](#quizzes), if something has to open, close, or be mailed while you are not there

during the semester:

- somebody joins or leaves: change the `Roster`, and run `sync --share`
- after a quiz: give points to the essays in the form, and run `sync`, which gets the scores
- after a discussion: look for posts that google [held back](#discussions), and run `grade-discussion`
- after an assignment: `download-submissions`, and then `grade-submission` or `upload-assignment-grades`
- `todo` lists what is due and not graded

at the end: `set-letter-grade` and `export-letter-grade` work as with canvas. close the forms that should not take answers any more,
and archive the repo.

`sync`, like most commands, only shows what would happen until you add `--no-dryrun`. `announcement post`, `message-students`,
and [some others](../explanation/dry-run.md) do it right away.

## make the course

```bash
uncanvas-sak create-course "CS 146 Spring 2027" --org my-org \
    --start 2027-01-21 --end 2027-05-20 --section "Section 1" --section "Section 2"
```

this only shows what would happen. add `--no-dryrun` to do it. if something goes wrong, run it again:
it continues where it stopped.

**for `--end`, take a day when all of your grades are done**, and not the last day of class. after it, most commands for grades don't
find the course any more, and they have no `--inactive`. to change it later, edit `end_at` in `course.yml`. before `--start` it is the
same: commands that have `--inactive` need it, and most of the others, such as `announcement post`, have to wait. `sync` and
`upload-course-content` always work. neither of the two dates hides the web site.

## put something in it

the files are the ones that `canvas-sak` uses, so a course can move from canvas
(see [reuse a course](reuse-a-course.md)):

```bash
canvas-sak download-course-content "CS 146 Fall 2026" --all --no-dryrun
uncanvas-sak upload-course-content "CS 146 Spring 2027" --all             # preview
uncanvas-sak upload-course-content "CS 146 Spring 2027" --all --no-dryrun
uncanvas-sak set-due-dates "CS 146 Spring 2027" dates.txt --inactive --no-dryrun   # it has not started yet
```

the download also has the old announcements. `--all` doesn't upload them, but `--announcements true` does, so delete the ones in
`announcements` that you don't want to post again. it doesn't have the quizzes. upload
[those](#quizzes) before you set the dates, or `set-due-dates` doesn't find them.

every command that changes the course makes one commit, so `git revert` undoes it. what `uncanvas-sak` makes at google, and each
announcement that it mails, is one more commit, which only says that it is there: don't undo that one. if a command is
interrupted, the repo stays as it was, but a mail that was sent and what was made at google stay too.

whether students see a page or an assignment depends on its file, and then on the modules:

- with `published: false` in its file it is hidden, and with `published: true` it is shown. but if a page is only in modules that are
  hidden or locked, it is hidden too, and an assignment is then only listed with its points and dates
- a page with `publish_at` is shown from that date on
- if the file says none of these, it is shown as long as a module has it. in the `modules` file, `;published=False` after the name of
  a module hides everything in it, and after an item only that one. the front page is shown without a module
- otherwise it is hidden, and so is what has no text yet, except for an assignment with points
- a [quiz](#quizzes) doesn't follow its module. you publish it yourself

`upload-course-content` doesn't change a module that the course has already. to show or hide one later, change `published` in
`modules.yml` in the repo, and then run `sync`, which makes the forms to hand in something and updates the gradebook and the calendar.
what has `published: false` in its own file in the repo stays hidden until you upload it again with `published: true` and `--force`.

the web site follows a few minutes later. **what is published and has no later date is on it right away**, also before the first day
of the course. to see what would be on it now without waiting for github, build it on your computer:

```bash
uncanvas-sak build-site "CS 146 Spring 2027" preview --inactive
```

it also lists what is not on the web site, and links that go nowhere.

## students and grades

```bash
uncanvas-sak sync "CS 146 Spring 2027"               # preview
uncanvas-sak sync "CS 146 Spring 2027" --no-dryrun
```

this makes the gradebook and the calendar. then add the students to the `Roster` tab of the gradebook, and
run it again. a row has:

- `Name` and `Email`. the email is how everything else finds the student, so it has to be the one of their
  google account
- `Login`, which is what `list-grades` and `list-students --id` show. without one it is the email
- `Student ID`, which is how `upload-assignment-grades` finds a student, and what `export-letter-grade` writes. if you
  paste them from another sheet, use "paste special" > "values only", so that they keep a 0 at the start
- `Section`: the name of a section of the course. somebody in two sections has two rows
- `Role`: `Student`, `TA`, `Instructor`, `Designer`, or `Observer`. empty is a student

the grade commands work as with canvas: `list-students`, `list-grades`, `upload-assignment-grades`,
`derive-assignment-score`, `set-letter-grade`, `export-letter-grade`, and `collect-reference-info`.

you can also type grades in the `Grades` tab. it has a row for each student and a column for each published
assignment:

- type the points, also if students see a percentage: 40 of 50, and not 80%. empty is not graded yet. a formula has to
  give the points too, and not a word such as "complete"
- `Current score` has only what is graded, and `Final score` counts the rest as 0. they are formulas that
  calculate what canvas does, also with weighted groups
- you can sort it, move columns, and add your own. don't change the rows at the top, which say what each
  column is
- if the email of a student changes, change it in all of the tabs, with "find and replace" in all sheets.
  `sync` lists the emails that have grades or comments but are not in the roster

run `sync` after you changed something by hand, or added an assignment. it is safe to run it at any time.

github always builds the web site with the newest version of `canvas-sak` on pypi, also if yours is older. to stay with one version,
choose it when you make the course, such as `create-course --install 'canvas-sak[site]==1.11.0'`. `sync` leaves that as it is.

### what the students see

```bash
uncanvas-sak sync "CS 146 Spring 2027" --share               # shows who would get one
uncanvas-sak sync "CS 146 Spring 2027" --share --no-dryrun
```

this gives each student a sheet with only their own grades, which they can look at but not change. **google mails
each of them the link.** the grade commands update the sheets, and `sync` does it for what you typed in the
gradebook. a student sees their score so far, and for each published assignment the grade, the rubric, and **what is
in the `Comments` tab**.

`sync` stops sharing the sheet of somebody who is not in the roster any more.

### what the students hand in

`sync` makes a google form for each published assignment with the submission type `online_upload`, `online_url`, or
`online_text_entry`. the web site links to it from the day when the assignment is available. the forms are in your
google drive.

- students sign in with google, and it has to be the email that they have in the `Roster`
- they can hand in more than once. the last one before the `until` date counts, or before the `due` date if there is
  no `until`. a section can have its own dates. it is the time when google got it
- nothing is marked as late. what comes between the `due` and the `until` date counts like the rest, so if you take off points
  for that, look at the times in the `Responses` of the form
- for `online_upload` the form takes files, if you set that up as below. otherwise it asks for a link to the work

to let students hand in files:

1. run `uncanvas-sak help-me-setup`, and include `uploads`. this lets `uncanvas-sak` read every file in your google drive,
   because google has no permission that is only for what students uploaded
2. run `sync`. it makes a template, and shows a link to it
3. open the link, and add a question of the type `File upload`. choose how many files students can hand in, and how large
   they can be. a program can't add that question, but you only do this once, for all of your courses
4. run `sync` again. each assignment gets a copy of the template

the files use the space of your google drive. an assignment that already has a form keeps it. to replace a form that nobody
has used, delete the assignment under `forms` in `course.yml`, and run `sync`.

the commands for it:

- `download-submissions` writes the answers to text files, the files that they uploaded, and the comments. it lists who handed in too late, and who
  used an email that is not in the `Roster`, because that doesn't count
- `code-similarity` compares the files, and what the students typed in the form. it doesn't follow links
- `grade-submission` puts the grade and the comment in the gradebook, and the student sees them in their own sheet. use
  `--sisid` to say who it is, so the student needs a `Student ID` in the `Roster`. `--attachment` doesn't work: put a
  link in the message

you can add questions to a form by hand. if you change the submission type of an assignment after it has a form, `sync`
says which question is missing. a form stays open after the deadline, and when you unpublish or delete the assignment:
close it in google if you need to

### quizzes

a quiz is a google form that grades itself. write it in [text2qti](https://github.com/gpoore/text2qti) format, or use a
QTI file from canvas:

```bash
text2qti quizzes/week-1-quiz.md
uncanvas-sak upload-qti-quiz "CS 146 Spring 2027" quizzes/week-1-quiz.zip --inactive   # it has not started yet
```

this makes the form, which nobody can answer yet, and an assignment that is not published. set its dates with
`set-due-dates`, and publish it:

```bash
uncanvas-sak update-assignment "CS 146 Spring 2027" "Week 1 Quiz" --published --inactive
```

the questions and the answers are only in the form, not in the repo.

**give each quiz an `until` date.** without one it never closes, and everybody can read the questions, although answers after the
`due` date don't count.

**`sync` opens and closes the quizzes.** google can't open a form at a certain time, so a quiz opens when `sync
--no-dryrun` runs for the first time after its `available` date, and closes when it runs after the `until` date. there is one
form for all sections: it opens with the first one, and closes with the last one. if you open or close a form by hand,
`sync` changes it back.

to open a quiz on time without you, let your computer run `sync`. on linux and macOS, `crontab -e` opens the list of what runs by
itself. this line runs it every 10 minutes:

```
*/10 * * * * PATH=$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin uncanvas-sak sync "CS 146 Spring 2027" --no-dryrun
```

the computer has to be on, and not asleep. otherwise the quiz opens late.

to replace a quiz, delete its file in the directory `assignments` of the repo, but not the one in `quizzes`, which the modules
need. then upload the new one, check the settings of its form, set its dates, and publish it. the next `sync` closes the old form.

`upload-qti-quiz` lists what a form can't have, with the number of the question:

- a time limit, one question at a time, and an access code
- a number of attempts. only the first ones count, but students can answer as often as they want. for one attempt, turn on
  `Limit to 1 response` in the settings of the form
- **a question group that picks different questions for each student.** the upload picks them at random, and everybody gets
  the same ones
- short answers that are right in any mix of upper and lower case. google compares them exactly, so the form has the usual ways
  to write them
- images, and questions for files: add those by hand. formulas are shown as LaTeX, and text has no formatting
- points like 0.5. the points in the form are then a multiple of the ones in the course
- a range of numbers as the answer. you have to grade that in the form, as you do for an essay. google compares a number as
  text, so `16` and `1.6e1` are not the same. for a question with several
  right answers, google gives all of the points or none
- **whether students see the right answers.** google shows them after a student answered, if you don't change `Release
  grades` in the settings of the form

**`sync` also puts the scores in the gradebook.** it takes the best attempt, or what the quiz had in canvas: the last one, or the
average. what was sent after the deadline of the student doesn't count, and `sync` says whose it was. the details are in the
`Quiz scores` tab of the gradebook.

- google can't grade an essay. give it points in the form, in `Responses`. until then `sync` says who is waiting, and that
  attempt has no score. **for 0 points, also write feedback**, because google doesn't tell `sync` the difference between 0 points and not
  graded
- a grade that you change by hand in `Grades` stays. to get the one of the form back, delete it
- `set-fudge-points` adds points to the scores. google can't change those, so they are in the `Quiz scores` tab
- `update-quiz` changes the attempts and the type of a quiz. what students see after the quiz is a setting of the form, so it
  tells you what to change there
- `quiz` shows the answers. google only has what was handed in, and not when each question was answered, so all times are 00:00

### discussions

the discussions of a course are in a google group. everybody in the `Roster` is in it, and each discussion is a thread:
students get it as a mail, and everybody gets what they answer. the web site has the text of each discussion, and a link to the
thread.

1. upload them with `upload-course-content --discussions`, as for canvas
2. run `sync`. it makes the group, and shows you its settings. to choose another address, use `--group ADDRESS`
3. **change these settings of the group.** a program can't do that, but it is only once for each course:
   - `Who can view conversations`: only the members of the group. otherwise your whole school can read what students write
   - `Conversation history`: on. otherwise google keeps nothing, and the link on the web site doesn't work
   - `Post replies to`: `All group members`. otherwise an answer to another student only goes to that student
   - `Allow external members`: on, if students have an address that is not from your school. your school has to allow it
4. run `sync` again. it lets the students in the group, and posts the discussions that are available

after that, `sync` posts each discussion when it runs for the first time after its `available` or `publish_at` date, as it does
for [quizzes](#quizzes). it also adds who is new in the `Roster`, and removes who is not in it any more. who manages the group
stays. to let somebody else in, put them in the `Roster` as an `Observer`.

`grade-discussion` gives points for what the students wrote:

- it reads your gmail, because google lets no program read a group. so stay in the group with `Each email`, and don't
  delete its mail for good. the trash is fine for 30 days
- a post counts if the whole group got it, and if google had it before the due date of the student's section. who still has time gets no
  grade yet. the command lists who answered only to you without a new subject, and who used an address that is not in the `Roster`
- **look under `Pending` in the group before you grade.** google holds back a post that it takes for spam, and then neither you nor the
  students get it until you approve it there. the time when your gmail gets it counts, so if that is after the due date, the post is
  late for the command, and you have to give the points by hand
- text that somebody only quotes, and signatures, don't count
- anybody can write the address of somebody else into a mail. so a post only counts if google has checked who sent it, and the command lists
  the ones that fail. if google doesn't say anything about it, which can happen for posts on the web site of the group and for addresses of
  your school, the post counts, but the command lists it too

some things to know:

- a discussion that was posted doesn't change any more. if you edit it, the web site has the new text
- students can still post after the `until` date
- the students see the addresses of each other. to change that, use `Who can view members` in the settings of the group. an address is
  also in every post
- who joins the course later only finds what was posted before in google groups
- posts can't be liked

### announcements

the students get an announcement as a mail from the group of the course, which is the one for the [discussions](#discussions).
a course that has announcements but no discussions gets a group too, so change its settings as above.

`sync` makes the group when the course has a first announcement, also if that is for later. so before the course starts, write one
for the first day, such as `announcements/welcome.md`:

```
title: Welcome
publish_at: 2027-01-21-08:00

the first class is today at 9:00
```

`upload-course-content --announcements true` posts everything that is in `announcements`, so look at the preview first. without a
`publish_at` date, this one would only be on the web site.

- `announcement post` and `upload-course-content --announcements true` mail an announcement right away
- one with a `publish_at` date is mailed when `sync` runs for the first time after that, or another command changes the course
- what you announced before the course had a group is only on the web site, and is not mailed later
- an announcement that you write on github is only mailed if it has a date: `posted_at`, or `delayed_post_at` if nobody should see it
  before that. `publish_at` only works in the files that you upload
- if the mail can't be sent, the command says so, and `sync` does it later. no announcement is mailed twice
- an announcement that was mailed doesn't change any more. if you edit it, the web site has the new text
- if a student answers the mail, everybody in the group gets the answer. the mail says so. `announcement list --comments` shows what
  the students answered, but not your own answers
- if your school doesn't allow groups, `sync` says so, and the announcements are only on the web site

### calendar

the calendar has every published assignment that has a due date, and one for each section with its own date. every
command that changes the course updates it. events that you add yourself stay. **everybody can see it**, and the web
site has a link to it. if your school doesn't allow public calendars, or you left that out in `help-me-setup`, `sync`
says so, and you have to share the calendar with the students yourself.

### mail

- `message-students` sends a mail from your gmail to each student
- `archive-inbox` archives the threads in your inbox that have the name of the course in `[ ]` in the subject, which
  is how `message-students` writes it. other mail of students stays in your inbox
- `todo` lists what is due and not graded. it counts every student without a grade, also those who didn't hand in
  anything

## what everybody can see

**the web site is public.** it is not only for your students, and search engines are only asked not to
list it. it has:

- published pages, assignments, and modules, and announcements that are posted
- files that one of those refers to. other files are not on the web site
- a link to the calendar, which everybody can see too
- published discussions, but not what students wrote. the link to the thread only works for who is in the group
- a link to the form of each quiz that is available. **while a quiz is open, everybody can read its questions**. everybody who signs in
  can also answer it, and then google shows them the right answers, if you didn't change `Release grades`. only who is in the
  `Roster` gets a grade

the gradebook and the sheets of the students are not public, and there is nothing about students in the repo.

these stay in the private repo:

- what is not published, and pages with a `publish_at` that hasn't come yet
- the description of an assignment, and the text of a graded discussion, before its `available` date. its name, points, and dates are shown
- what is only in modules that are locked or not published. the names of a locked module and of what is in
  it are shown, and when it is available

github updates the web site when one of those dates comes. that is often a few minutes late, and can
take two hours or more if github is busy, so don't rely on it for something that has to appear on the
minute, such as an exam.

if you add a date by editing a file on github, instead of with `uncanvas-sak`, it can take a day. the next
command that changes the course sets the time.

if you unpublish something that was on the web site, somebody can still have a copy.

keep the repo private. `uncanvas-sak` doesn't work on a public one, because everybody could see what is
not published.

for the next semester make a new course with `create-course`, and bring the content over with
`download-course-content` and `upload-course-content`. a fork or another copy of the repo doesn't work.

when the course is over, archive the repo on github. the web site stays, but it is not built every day
anymore, which uses about 30 minutes a month of what your organization has for github actions.

## what is different from canvas

- quizzes have no time limit, and [more that a form can't have](#quizzes)
- quizzes, discussions, and announcements with a date wait for the next `sync`
- nothing is marked as late
- students can't choose how they are notified of announcements. everybody gets a mail, if the course has a group
- there are no peer reviews, and no external tools
- a comment can't have a file attached
- an assignment with letter grades or a GPA scale is not part of the totals
- only the account that made the gradebook can use `sync`, and the commands for students, grades, quizzes, and what was handed in,
  also if you share the sheet with somebody. on another computer, don't make a new client for google, because it can't open what the
  first one made. copy the file `uncanvas_sak_client.json` there, whose path `help-me-setup` showed, and type where it is when
  `help-me-setup` asks for the download. keep the file private
- modules are open for everybody even if they have prerequisites, because a web site doesn't know who
  is looking. `build-site` lists them
- a file can't be larger than 100 MB, and the web site not larger than 1 GB
