# put a course on github pages

`uncanvas-sak` has the same commands as `canvas-sak`, for a course that isn't in canvas. the
content is in a private repo on github, and the students see a public web site.

the students and their grades are in a google sheet that only you can see, and what is due is in a google
calendar.

**it is not finished.** quizzes and discussions don't work yet: `uncanvas-sak --help` says "not yet" for those
commands.

## before you start

- install it with `pip install 'canvas-sak[uncanvas]'`
- log in to github with `gh auth login`
- you need an organization on github that has the team plan, because the free plan can't have a web
  site for a private repo. teachers get the team plan for free from
  [github education](https://github.com/education)
- for the grades, the calendar, and mail, run `uncanvas-sak help-me-setup`. it logs in to google, and tells
  you what your school allows. the web site works without it

## make the course

```bash
uncanvas-sak create-course "CS 146 Spring 2027" --org my-org \
    --start 2027-01-21 --end 2027-05-20 --section "Section 1" --section "Section 2"
```

this only shows what would happen. add `--no-dryrun` to do it. if something goes wrong, run it again:
it continues where it stopped.

## put something in it

the files are the ones that `canvas-sak` uses, so a course can move from canvas
(see [reuse a course](reuse-a-course.md)):

```bash
canvas-sak download-course-content "CS 146 Fall 2026" --all --no-dryrun
uncanvas-sak upload-course-content "CS 146 Spring 2027" --all             # preview
uncanvas-sak upload-course-content "CS 146 Spring 2027" --all --no-dryrun
uncanvas-sak set-due-dates "CS 146 Spring 2027" dates.txt --inactive --no-dryrun   # it has not started yet
```

every command that changes the course makes one commit, so `git revert` undoes it. if a command is
interrupted, nothing is changed. the web site follows a few minutes later.

to look at the web site before the students can, build it on your computer:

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
- `GitHub`: the name of their github account, or a link to it. only assignments that are handed in with github need it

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

students hand in their work in repos on github, which [gh-class-sak](https://github.com/breed/gh-class-sak) makes. it is
for the published assignments with the submission type `online_upload`, `online_url`, or `online_text_entry`.

```bash
gh-class-sak course init "CS 146 Spring 2027" --org my-org --apply       # once
uncanvas-sak sync "CS 146 Spring 2027" --no-dryrun                       # adds the students to the assignments
gh-class-sak sync cs_146_spring_2027 --org my-org --apply                 # makes the repos, and invites the students
```

- a student needs their account in the `GitHub` column of the `Roster`. `sync` lists who has none
- `sync` finds a student who already has a repo by their email or their github account, whatever the row is called. it
  never removes anybody. teams are made with `gh-class-sak`, and `sync` lists who is in none
- `Lab 1`, `lab-1`, and `lab1` are the same assignment. if `gh-class-sak` has the course in another org or under another
  name, put `classroom: ORG/NAME` in `course.yml`

what counts is what was in the repo at the `until` date, or at the `due` date if there is none, or at the one of their
section. it is the time when github got it. a student can change the date of a commit, but not that one.

- `download-submissions` downloads each repo as a zip file, and the comments
- `code-similarity` compares the files in them
- `grade-submission` puts the grade and the comment in the gradebook, and the comment in an issue in the repo of the
  student too, so that github tells them. the grade is never in the issue. a team doesn't get one, because all of them
  could read it. use `--sisid` to say who it is. `--attachment` doesn't work: put a link in the message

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

the gradebook and the sheets of the students are not public, and there is nothing about students in the repo.

these stay in the private repo:

- what is not published, and pages with a `publish_at` that hasn't come yet
- the description of an assignment before its `available` date. its name, points, and dates are shown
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

- students are not notified of announcements yet
- there are no peer reviews, and no external tools
- students hand in work only with github, and a comment can't have a file attached
- an assignment with letter grades or a GPA scale is not part of the totals
- only the account that made the gradebook can use the commands for grades, also if you share the sheet
  with somebody
- modules are open for everybody even if they have prerequisites, because a web site doesn't know who
  is looking. `build-site` lists them
- a file can't be larger than 100 MB, and the web site not larger than 1 GB
