# Changelog

## unreleased

- `uncanvas-sak`: pages and assignments without a `published` header are published as long as a published module
  has them, and the front page is without a module. they were uploaded, but stayed hidden, although the module was published. in
  canvas, publishing a module does that. `published: false` still hides them, because the web site is public
- `upload-course-content --modules`: `published: false` with a colon works as `published=False`. it was ignored, so the
  module was published. and if the file says `published=False` for a module that is published in the course, its new items
  are not published

## 1.11.1 - 2027-01-01

- the links in the README also work on pypi, which doesn't have the files that they were relative to

## 1.11.0 - 2027-01-01

- new program `uncanvas-sak`: the same commands for a course that isn't in canvas, so that the course
  files and the habits still work if a course has to leave canvas. the content is in a private repo on github with a
  public web site, and google has the rest: a sheet with the grades, forms for quizzes and for what
  students hand in, a group for discussions and the mail about announcements, and a calendar. it has three
  commands of its own: `create-course`, `sync`, and `build-site`. it is a package of its own, `pip install
  uncanvas-sak`, so `canvas-sak` needs nothing new. see the how-to guide "run a course without canvas"
- `grade-discussion` uses the due date of each student, because a section can have its own. it used the one
  of the assignment for everybody. who still has time gets no grade yet, and a discussion
  without a due date can be graded
- `quiz` shows the final answers, and leaves them out with `--no-final-answer`, as the help says. it was the
  other way around
- `upload-course-content` and `download-course-content` handle assignments and
  announcements, which were accepted and ignored. the files have the same
  headers as the ones from `export-to-md`. `--all` now uploads assignments, but
  not announcements, because students would be notified: use
  `--announcements true`
- discussions that `download-course-content` wrote can be uploaded: they have the
  headers that `upload-course-content` needs, including the points and dates of
  graded discussions, and when a discussion opens and closes (`publish_at` and
  `lock_at`). files without a `title:` header, such as the ones from
  earlier versions, are reported instead of stopping the upload
- removed the `min-grade-analyzer` command
- `announcement list --comments` shows comments as markdown instead of html, as `--contents` does
- `upload-course-content` exits with status 1 if something could not be uploaded, or a
  rubric could not be attached, and `--modules` no longer makes an empty assignment or
  discussion in its place. that includes files without a `title`
- `upload-course-content`: links to modules (`MODULE[Name]`) work in a new course too. the
  modules are created before everything else
- `upload-course-content --modules`: a published module that had another option, such as the
  ones that `download-course-content` writes, was made unpublished, and its `unlock` date was
  ignored, as were `sequential`, `prereqs`, and `published=False` of an item. a module that is in
  `prereqs` has to be in the course or earlier in the file
- `upload-course-content`: links to modules with `&` in their name work
- `upload-course-content --dryrun`: a file without a title doesn't make it look like the
  module items of the other ones would be skipped
- `upload-course-content --all` works without a `modules` file, and `--modules` says that
  there is none before it uploads anything, instead of crashing halfway
- `upload-course-content`: a `--source` that doesn't exist, or has no course content with
  `--all`, is an error, and so is a file where a directory should be, the other way
  around, or a link to something that is gone
- `upload-course-content`: links to something in the `files` directory work after
  uploading, like images do
- `upload-course-content --files`: downloaded files go back to the folder that they
  come from, instead of a folder called `course_files`, and `spec_1.pdf` is
  recognized as the `spec 1.pdf` that a module refers to, which used to get an empty
  file. files that are already in the course are only replaced with `--force`
- `download-course-content --files`: files whose names only differ in spaces are all
  downloaded
- `upload-course-content --modules` finds a file whose name is written without
  `course files/`, like `week 1/notes.pdf`. it was replaced with an empty one, or
  crashed if there was no folder at all
- `download-course-content --modules` leaves out items that refer to something that is
  not in the course, with a warning, instead of crashing
- `code-similarity` skips a submission that can't be downloaded, instead of
  comparing the error page
- `upload-course-content` and `download-course-content` handle rubrics with
  `--rubrics` (and `--all`): each rubric is a file in `rubrics/` named after
  its assignment, and `ASSIGNMENT_RUBRICS.md` has the assignments of each
  rubric in the format of the `rubrics` command. `export-to-md` writes them too
- `rubrics --update-with`: an assignment name that ends with a colon is no
  longer skipped
- `rubrics`: the listing has the same layout as `ASSIGNMENT_RUBRICS.md`. a title
  that several rubrics share is reported rather than attaching the last one
- `rubrics`: long descriptions can have several lines, indented as in markdown,
  instead of being joined into one. they are shown as text rather than as the
  html that canvas makes of them (`&#39;`, links)
- new `export-to-md` command: converts a canvas export (`.imscc`) into the
  directory of markdown files that `upload-course-content` and
  `download-course-content` work with, without accessing canvas. pages,
  discussions, assignments, announcements, the syllabus, files, and the modules
  file are written; `--template` recovers the headers of pages made from a page template.
  quizzes are written in text2qti format, ready for `upload-qti-quiz`
- `grade-submission --attachment`: the file is uploaded first and posted on
  the same comment as the message, so the student sees one comment with the
  file on it instead of the message followed by a second "Please see attached
  files." comment. a failed upload now stops the command before the grade is
  posted

## 1.10.0 - 2026-09-22

- markdown rendering: `--` and `---` in prose become en and em dashes
  (python-markdown's `smarty` extension with only `smart_dashes` on); quotes
  and ellipses are left as typed, and code spans and blocks are untouched

## 1.9.0 - 2026-09-15

- `derive-assignment-score`: parentheses in an assignment title now normalize
  to `_` like spaces and math operators, so "Quiz for addem (in-lab)" can be
  referenced as `Quiz_for_addem_in_lab`. Previously the parens survived
  normalization into a name no formula could write, which also blocked the
  exact-match tiebreak for a title that is a prefix of another one
- discussions: `upload-course-content --discussions` can create graded
  discussions — new headers `points`, `assignment_group`, `available`, `due`,
  `until` (due-dates file date format), `allow_rating`, and
  `only_graders_can_rate`

## 1.8.0 - 2026-08-25

- pages: `MODULE[Name]` macros in page bodies resolve to the course's module
  by that name at upload (as a markdown link target or href value), so pages
  can link modules without hardcoding course or module ids and stay portable
  across courses; unknown module names warn and leave the macro alone
- pages: template variable values are rendered as inline markdown, so header
  values can use links and emphasis instead of raw html

## 1.7.0 - 2026-08-25

- `rubrics` accepts an optional rubric name and displays that rubric's
  criteria and ratings in an editable text format
- `rubrics COURSE RUBRIC --update-with file` updates the named rubric's
  definition from the file, or creates the rubric if the course doesn't have
  one by that name (which also copies a rubric between courses); without a
  rubric name `--update-with` applies rubric-to-assignment associations as
  before
- new how-to guide: manage rubrics

## 1.6.0 - 2026-08-21

- markdown to html conversion now supports fenced code blocks, tables, sane
  lists (adjacent ordered/unordered lists stay separate), and GFM-style line
  breaks (single newlines become `<br>`)

## 1.5.0 - 2026-08-12

- `list-students --enrollments` shows how each student is enrolled in the class
  (Student/TA/Instructor/etc), added as a tab-separated column with
  comma-separated roles

## 1.4.0 - 2026-08-12

- `list-students --sections` lists the sections each student is in, added as a
  tab-separated column with comma-separated section names

## 1.3.0 - 2026-07-31

- `upload-course-content --pages` now resolves images referenced with relative
  paths in page markdown: the image file is looked up relative to the page's
  `.md` file, uploaded to the course files (reused if it is already there), and
  the img src is rewritten to the canvas file link. external and absolute srcs
  are left alone
- non-`.md` files in the `pages/` directory are no longer parsed as pages, which
  also fixes a `UnicodeDecodeError` crash when an image sat next to a page

## 1.2.0 - 2026-07-28

- fix `todo --remove` failing to import on python 3.10 and 3.11: two f-strings in
  `todo.py` had a backslash inside the expression, which is only legal from 3.12
  (pep 701). the whole package failed to import on those versions, so every
  command was affected, not just `todo`
- raise `requires-python` to `>=3.10` (was `>=3.7`): click 8.2+ requires 3.10 and
  the test suite already targets its `CliRunner` api, so the old floor advertised
  support that pip could not actually resolve
- add package metadata that was missing from every release so far: project urls
  (source, changelog, issues), trove classifiers, keywords, and an spdx license
  field, so the pypi page links back to the repository
- add github actions ci: tests on python 3.10-3.14, plus a job that builds the
  wheel and installs it into a clean interpreter — the check that would have
  caught the 1.0.29 and 1.0.30 install failures before release
- add `CONTRIBUTING.md` and `CONTRIBUTORS.md`
- add `docs/`: a getting-started tutorial, how-to guides for due dates, assignment
  groups, course reuse, quiz settings and ignore patterns, explanations of the
  dry-run convention and of how courses are matched, and a command reference
  generated from `--help` and checked in ci so it cannot drift
- move the reference material that was in `README.md` into `docs/`, and rewrite the
  readme as a pitch with a runnable example above the install instructions
- add issue and pull request templates, including one asking people how they use
  canvas-sak — five years with zero issues tells us nothing about who depends on it
- add a dev container so contributors get a working environment in one click, built
  and tested in ci so it cannot rot
- fix `upload-course-content --pages --force` silently not updating existing
  pages: the canvas pages API ignores attributes not wrapped in `wiki_page`,
  so page edits now send `wiki_page=...`
- add styling support to `upload-course-content` pages: a `template:` header
  names an html template file (relative to `--source`) whose `$body`
  placeholder receives the rendered markdown; other `$variables` in the
  template become additional page header keys (empty if unset), so pages can
  share a hand-styled wrapper while keeping plain markdown sources

## 1.1.0 - 2026-07-10

- add `settings-navigation` command with `list` and `update` subcommands to
  view and manage a course's navigation menu; `update` makes the given items
  visible (passed as arguments and/or piped on stdin) and hides the rest
- add `--active/--inactive` flag to `upload-qti-quiz` (defaults to active) so
  courses whose term has not started can be targeted with `--inactive`

## 1.0.30 - 2026-07-07

- relax all remaining exact dependency pins to `>=` floors so future python
  upgrades don't break installation
- fix tests for click >= 8.2 (CliRunner no longer takes mix_stderr; stderr is
  captured separately by default)

## 1.0.29 - 2026-07-07

- relax lxml pin to `>=4.9.3` so installation works on Python 3.13/3.14
  (lxml 4.9.3 has no wheels for those versions and fails to build from source)
