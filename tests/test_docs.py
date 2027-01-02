"""The commands in the documentation have to work"""

import re
import shlex
from pathlib import Path

import click
import pytest

import canvas_sak.core
from canvas_sak.uncanvas_sak import Uncanvas, make_program

ROOT = Path(__file__).parent.parent
FILES = "https://github.com/SJSU-CS-systems-group/canvas_sak/blob/main/"
PAGES = [path for path in (ROOT / "README.md", ROOT / "packages/uncanvas-sak/README.md", *sorted((ROOT / "docs").rglob("*.md")))
         if path.name != "commands.md"]
PROGRAMS = {"canvas-sak": canvas_sak.core.canvas_sak, "uncanvas-sak": make_program(Uncanvas())}


QUOTED = r"""(?:"(?:\\.|[^"\\])*"|'[^']*')"""


def code(text):
    """Yield (line number, line) of what is in code blocks, with continued lines as one"""
    fence = start = None
    continued = ""
    for number, line in enumerate(text.split("\n"), 1):
        mark = re.match(r"\s*(```+)", line)
        if mark and (fence is None or len(mark[1]) >= len(fence)):
            fence = mark[1] if fence is None else None
        elif fence:
            start = start or number
            continued += line.removesuffix("\\")
            if line.endswith("\\"):
                continue
        if continued:
            yield start, continued
        start, continued = None, ""


def commands(text):
    """Yield (line number, words) of each command, without the program"""
    for number, line in code(text):
        if not re.search(r"canvas-sak\b", line):
            continue
        # the files are not for the command, and neither is what comes before it
        line = re.sub(rf"({QUOTED})|(\d*|&)([<>]+(&\d|\s*({QUOTED}|[^\s;|&()]+)))", lambda found: found[1] or " ", line)
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = []
        for word in (*lexer, ";"):
            if not re.fullmatch(r"[();|&<>]+", word):
                if words or word != "$" and not re.match(r"\w+=", word):
                    words.append(word)
                continue
            if words and words[0] in PROGRAMS:
                yield number, words[0], words[1:]
            words = []


def problem(command, words):
    """Return what click would say about the options and subcommands, without looking at the values"""
    try:
        _, rest, _ = command.make_parser(click.Context(command)).parse_args(list(words))
    except click.UsageError as e:
        return e.format_message()
    if not isinstance(command, click.Group):
        return f"unexpected {' '.join(rest)}" if rest else None
    if not rest:
        return None
    subcommand = command.commands.get(rest[0])
    if not subcommand:
        return f"there is no {rest[0]}"
    return problem(subcommand, rest[1:])


def without_blocks(text):
    return re.sub(r"(?ms)^ *(```+).*?^ *\1`* *$", "", text)


def anchors(path):
    """Return what a link to a part of a page can have after the #, as GitHub makes it of the titles"""
    titles = re.findall(r"(?m)^#+ (.+)$", without_blocks(path.read_text()))
    return {re.sub(r"[^\w -]", "", title.strip().lower()).replace(" ", "-") for title in titles}


@pytest.mark.parametrize("path", [*PAGES, *(ROOT / name for name in ("CHANGELOG.md", "CONTRIBUTING.md", "docs/reference/commands.md"))],
                         ids=lambda path: path.stem)
def test_links(path):
    """the ones to other pages, and to a part of a page. the web site of the project has no page for a directory"""
    text = re.sub(r"`[^`\n]+`", "", without_blocks(path.read_text()))
    for link in re.findall(r"\]\(([^)]*)\)", text):
        in_repo = link.startswith(FILES)
        if not in_repo and re.match(r"(https?|mailto):", link):
            continue
        target, _, anchor = link.removeprefix(FILES).partition("#")
        page = (ROOT if in_repo else path.parent) / target if target else path
        assert link and page.is_file(), link
        assert "#" not in link or anchor in anchors(page), link


@pytest.mark.parametrize("directory", [".", "packages/uncanvas-sak"])
def test_links_on_pypi(directory):
    """PyPI shows the README, but it doesn't have the other files"""
    links = re.findall(r"\]\(([^)]*)\)", (ROOT / directory / "README.md").read_text())
    assert links and [link for link in links if not link.startswith("https://")] == []


@pytest.mark.parametrize("path", PAGES, ids=lambda path: path.stem)
def test_commands(path):
    problems = [(number, program, *words[:1], problem(PROGRAMS[program], words))
                for number, program, words in commands(path.read_text())]
    assert not [found for found in problems if found[-1]]


def test_they_are_found():
    assert sum(len(list(commands(path.read_text()))) for path in PAGES) > 30


@pytest.mark.parametrize("line, wrong", [
    ("canvas-sak list-courses --inactive  # all of them", False), ("canvas-sak list-courses --bad", True),
    ("canvas-sak --bad", True), ("canvas-sak lst-courses", True), ("canvas-sak list-courses ---inactive", True),
    ("$ canvas-sak collect-reference-info CS -t 85 > out.txt", False), ("canvas-sak collect-reference-info CS -T 85", True),
    ("cd x && canvas-sak list-courses --bad", True), ("canvas-sak list-courses | canvas-sak list-courses --bad", True),
    ("canvas-sak list-courses \\\n  --bad", True), ("canvas-sak", False), ("canvas-sak # nothing", False),
    ("uncanvas-sak announcement post CS --subject a --message b", False), ("uncanvas-sak announcement create CS", True),
    ("uncanvas-sak grade-discussion CS", False), ("canvas-sak list-students CS --emails", False),
    ("pip install canvas-sak --bad", False), ("canvas-sak settings-navigation update CS < nav.txt --bad", True),
    ("canvas-sak list-courses > a.txt --bad", True), ("< a.txt canvas-sak list-courses --bad", True),
    ("TZ=UTC canvas-sak list-courses --bad", True), ("TZ=UTC canvas-sak list-courses", False),
    ("canvas-sak list-courses 2>/dev/null", False), ("canvas-sak list-courses 2>&1 | less", False),
    ("canvas-sak list-courses 2> a.txt --bad", True), ("canvas-sak set-course-image CS https://x.test/a.png", False),
    ("canvas-sak list-students FA26:CMPE-30,[x]", False), ("canvas-sak list-students CS '2' more", True),
    ('canvas-sak list-students CS > "a b.txt"', False), ('canvas-sak list-students CS > "a b.txt" --bad', True),
    ('canvas-sak list-students "a \\"b\\" > c"', False), ("canvas-sak list-courses &> a.txt --bad", True),
    ("diff <(canvas-sak list-courses) <(canvas-sak list-courses --bad)", True), ("cd x; canvas-sak list-courses --bad", True),
    ("canvas-sak list-students 'a > b' > 'a.txt'", False), ('canvas-sak list-students "a <b" --bad', True)])
def test_mistakes_are_found(line, wrong):
    found = [problem(PROGRAMS[program], words) for _, program, words in commands(f"```bash\n{line}\n```\ncanvas-sak --bad\n")]
    assert any(found) == wrong, found


def test_the_last_line_of_a_block_is_continued():
    """by mistake. what comes after the block is still seen"""
    text = "```\ncanvas-sak list-courses \\\n```\nprose\n```\ncanvas-sak list-courses --bad \\\n```"
    assert [words for _, _, words in commands(text)] == [["list-courses"], ["list-courses", "--bad"]]
