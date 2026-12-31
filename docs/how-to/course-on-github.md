# put a course on github pages

`uncanvas-sak` has the same commands as `canvas-sak`, for a course that isn't in canvas. the
content is in a private repo on github, and the students see a public web site.

**it is not finished.** pages, assignments, modules, announcements, files, rubrics, and due dates
work. students, grades, submissions, quizzes, and discussions don't yet: `uncanvas-sak --help`
says "not yet" for those commands.

## before you start

- install it with `pip install 'canvas-sak[uncanvas]'`
- log in to github with `gh auth login`
- you need an organization on github that has the team plan, because the free plan can't have a web
  site for a private repo. teachers get the team plan for free from
  [github education](https://github.com/education)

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

## what everybody can see

**the web site is public.** it is not only for your students, and search engines are only asked not to
list it. it has:

- published pages, assignments, and modules, and announcements that are posted
- files that one of those refers to. other files are not on the web site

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
- modules are open for everybody even if they have prerequisites, because a web site doesn't know who
  is looking. `build-site` lists them
- a file can't be larger than 100 MB, and the web site not larger than 1 GB
