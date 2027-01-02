# uncanvas-sak

the commands of [canvas-sak](https://pypi.org/project/canvas-sak/) for a course that isn't in canvas. the content is in a
private repo on github with a public web site, and google has the rest: the grades, quizzes, what students hand in,
discussions, and the calendar.

```bash
pipx install uncanvas-sak      # or: pip install uncanvas-sak
uncanvas-sak --help
```

**[run a course without canvas](https://github.com/SJSU-CS-systems-group/canvas_sak/blob/main/docs/how-to/course-on-github.md)**
says what you need, and goes through a semester step by step. it is new, and was not used in a real class yet.

this package only has the command. the code is in canvas-sak, which it installs in the same version. so to upgrade, use
`pipx upgrade uncanvas-sak` or `pip install --upgrade uncanvas-sak`, and not only canvas-sak.
