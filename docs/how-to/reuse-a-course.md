# reuse a course from a previous semester

canvas's own course copy gives you an opaque duplicate: to change the wording on one
page you click into canvas, find the page, and edit it in a rich-text box. that's fine
for one page and miserable for forty.

`download-course-content` and `upload-course-content` turn a course into markdown files
on disk. once it's text, you can edit it in your editor, search and replace across the
whole course, and keep it in git — then push it into next semester's shell.

## the workflow

```bash
# 1. pull last semester's course down
mkdir cs146-fall && cd cs146-fall
canvas-sak download-course-content "CS 146 Fall 2025" --all --no-dryrun

# 2. edit the files. change dates, fix typos, update the syllabus.

# 3. see what would be pushed into the new shell
canvas-sak upload-course-content "CS 146 Spring 2026" --all

# 4. push it
canvas-sak upload-course-content "CS 146 Spring 2026" --all --no-dryrun
```

both commands default to `--dryrun`, including the download — so step 1 needs
`--no-dryrun` to actually write files to disk.

both also find courses that are finished or haven't started. most of the other commands need
`--inactive` for that. see [how courses are found](../explanation/finding-courses.md).

the files also work with `uncanvas-sak`, if the new course is [not in
canvas](course-on-github.md).

## starting from a canvas export

if you have an export of the course (**settings → export course content**, a `.imscc`
file) you can convert it without accessing canvas:

```bash
canvas-sak export-to-md course-export.imscc --target cs146-fall              # preview
canvas-sak export-to-md course-export.imscc --target cs146-fall --no-dryrun
```

this writes the same layout: `modules`, `pages/`, `discussions/`, `assignments/`,
`announcements/`, `quizzes/`, `rubrics/`, and `files/`. existing files are skipped unless you pass `--force`.
some things to know:

- content that markdown can't express, such as styled blocks, stays as html inside the
  markdown file, so the page looks the same when it is uploaded.
- if the pages were made with a [template](#sharing-one-style-across-pages), pass it
  with `--template templates/week.html`. pages that match are written with the
  `template:` header, their variables, and just their own content.
- links to pages and files, and links from pages to modules, work in any course. an export
  usually doesn't have the canvas url of other links, so those point to the local file,
  and the command lists them for you to fix before uploading.
- quizzes are written in [text2qti](https://github.com/gpoore/text2qti) format, see below.
- `syllabus.md` is written for you to edit and keep, but `upload-course-content` doesn't
  upload it yet.

to put a quiz into a course, turn it into a qti file and upload that:

```bash
text2qti quizzes/week-1-quiz.md
canvas-sak upload-qti-quiz "CS 146 Spring 2026" quizzes/week-1-quiz.zip
```

upload the quizzes before the modules: `upload-course-content --modules` makes an empty
quiz for each quiz that the modules mention and the course doesn't have.

text2qti doesn't have settings such as due dates, allowed attempts, and time limits.
those are at the top of the file as comments (lines that start with `%`), for you to set
with `set-due-dates` and `update-quiz`. questions of a type that text2qti doesn't have,
such as fill in multiple blanks, are in the file as a `COMMENT` with their answers, and the
command lists them. questions that are only in a question bank are not converted.

## choosing what to transfer

`--all` covers everything, except that it doesn't upload announcements: canvas notifies the
students of each one, and last semester's are rarely what they need to hear. post them with
`--announcements true`. you can also pick individual kinds of content, each of which maps to
a subdirectory:

| flag | directory |
|---|---|
| `--pages` | `pages/` |
| `--assignments true` | `assignments/` |
| `--discussions` | `discussions/` |
| `--announcements true` | `announcements/` |
| `--files` | `files/` |
| `--modules` | `modules` |
| `--rubrics` | `rubrics/` and `ASSIGNMENT_RUBRICS.md` |

use `--target` (download) or `--source` (upload) to work somewhere other than the
current directory.

if something can't be uploaded, the rest still is. the command lists what is missing at the
end and exits with status 1.

## files

downloaded files are in `files/course_files/`, after the name that canvas has for the folder.
what is directly in `files/` goes to the same place. spaces in names become `_`, so
`spec 1.pdf` is downloaded as `spec_1.pdf`. it is still the same file for
`upload-course-content`, also where the `modules` file says `course files/spec 1.pdf`.

a file that is already in the course is only replaced with `--force`. canvas then changes the
modules and links that refer to it.

## page headers

each page file starts with optional header lines — `key: value`, one per line, before
the markdown body:

```markdown
title: Week 1 — Introduction
published: true
front_page: false

the actual content of the page starts here, in ordinary markdown.
```

recognised keys are `title`, `published`, `publish_at`, and `front_page`. parsing stops
at the first line that isn't a recognised key, and that line onward is treated as
content — so a document that happens to begin with `Note: something` won't lose it.

without `published`, canvas keeps a page or an assignment hidden until you publish it, or its
module. [without canvas](course-on-github.md#put-something-in-it) it is published with the
module that shows it.

## assignment headers

assignment files have a `title`, which is how `upload-course-content` finds the assignment
in the course, and any of these headers, followed by the description in markdown:

```markdown
title: Lab 1
points: 20
assignment_group: Labs
submission_types: online_upload,online_url
available: 2026-08-24-13:00
due: 2026-08-31-13:00
until: 2026-09-01-13:00
published: false

write a program that ...
```

`points`, `assignment_group`, and the dates mean the same as for
[discussions](#discussion-headers). `submission_types` are the names that canvas uses:
`online_upload`, `online_text_entry`, `online_url`, `on_paper`, `none`, and so on. a setting
without a header is left as it is in the course. other settings, such as letter grades
instead of points, allowed file extensions, and peer reviews, are not transferred.

only `.md` files are uploaded, so tests and starter code can be in the same directory. an
`.md` file without a `title`, also a discussion or announcement, is reported as not uploaded,
and `--modules` then skips the items that are missing, because the file can be one of them.
[ignore](ignore-files.md) the ones that are not for canvas.

quizzes and graded discussions are not downloaded as assignments.

images in the description, and links to something in the `files` directory, are uploaded
with it, also for discussions and announcements. what is downloaded refers to the files of
its course that way, so download it with `--files true` too: the students of another course
can't see the original files.

several assignments, discussions, or announcements can have the same title. they are all
created in a course that has none of them. after that it isn't clear which file is which, so
with `--force` they are reported and skipped.

## announcement headers

announcements have a `title` and optionally `publish_at` and `lock_at`, which work as for
[discussions](#discussion-headers). an announcement with `published: false` is not posted.

## discussion headers

discussion files work the same way: optional `key: value` header lines, then the
discussion description in markdown. discussions are always created threaded.

```markdown
title: Discussion: Week 3: Compute
points: 1
assignment_group: Study Discussion
available: 2026-08-24-13:00
due: 2026-08-31-13:00
until: 2026-08-31-13:00
allow_rating: true
only_graders_can_rate: true

reply with your own study question about this week's topic.
```

`title` and `published` work as for pages. `publish_at` and `lock_at` are when the
discussion opens and closes, in the due-dates file format. they work for discussions that
are not graded. the graded headers —
`points`, `assignment_group`, `available`, `due`, and `until` — make the discussion
a graded discussion: `points` is the score it is graded out of, `assignment_group`
names an assignment group that must already exist in the course, and the dates use
the due-dates file format (`YYYY-MM-DD-hh:mm`, local time) with the same meanings
as `set-due-dates`. `allow_rating` lets replies be liked, and
`only_graders_can_rate` restricts liking to graders.

## rubrics

each rubric is a file in `rubrics/`, named after the first assignment that uses it with
the special characters replaced: the rubric of `Simple Pub/Sub` is in
`rubrics/Simple_Pub_Sub.md`. a rubric that no assignment uses is named after its title.
the files are in the [rubric definition format](rubrics.md#the-rubric-definition-format).

`ASSIGNMENT_RUBRICS.md`, next to the `rubrics` directory, says which assignments use which
rubric, in the format of [the `rubrics` command](rubrics.md#attach-rubrics-to-assignments):

```
Pub/Sub Rubric (20 pts)
  - Simple Pub/Sub
```

rubrics are matched by the title in the file, not by the filename, so two different rubrics
need different titles: if they share one, neither is uploaded or attached. assignment names
have to match exactly. a rubric that is already in the course, or an assignment that already
has a different rubric, is only changed with `--force`. rubrics are uploaded last, because
the assignments have to exist.

## sharing one style across pages

markdown gives you a page canvas will render plainly. if you want a consistent visual
wrapper without hand-writing html in every file, add a `template:` header naming an html
file relative to your `--source` directory:

```markdown
title: Week 1 — Introduction
template: templates/week.html
week_number: 1

content in markdown, as usual.
```

in `templates/week.html`, `$body` receives the rendered markdown, and any other
`$variable` becomes an additional header key you can set per page:

```html
<div class="week">
  <h1>Week $week_number</h1>
  $body
</div>
```

variables you don't set come out empty. template variables must appear *after* the
`template:` line in the page's headers.

## keeping it in git

the point of having your course as text is that you can version it:

```bash
git init && git add . && git commit -m "cs146 fall 2025 as taught"
```

next year you diff instead of remembering.

## what could not be uploaded

when a file can't be uploaded, for example because its assignment group doesn't exist, the
others still are. the command lists the ones that failed at the end, and exits with status 1.
`--modules` leaves out the items for them, so fix the file and run the same command again.

## a caveat worth knowing

`upload-course-content` skips content that already exists unless you pass `--force`. if
you edit a page locally and re-upload without `--force`, nothing happens and the command
reports success — which reads as a silent failure. use `--force` when you mean to
overwrite.
