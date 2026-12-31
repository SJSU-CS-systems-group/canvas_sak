"""The commands in the documentation have to work"""

import re
import shlex
from pathlib import Path

import click
import pytest

import canvas_sak.core
from canvas_sak.uncanvas_sak import Uncanvas, make_program, not_yet

ROOT = Path(__file__).parent.parent
PAGES = [path for path in (ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))) if path.name != "commands.md"]
PROGRAMS = {"canvas-sak": canvas_sak.core.canvas_sak, "uncanvas-sak": make_program(Uncanvas())}


def code(text):
    """Yield (line number, line) of what is in code blocks, with continued lines as one"""
    fence = None
    lines = enumerate(text.split("\n"), 1)
    for number, line in lines:
        mark = re.match(r"\s*(```+)", line)
        if mark and (fence is None or len(mark[1]) >= len(fence)):
            fence = mark[1] if fence is None else None
        elif fence:
            while line.endswith("\\"):
                line = line[:-1] + next(lines)[1]
            yield number, line


def commands(text):
    """Yield (line number, words) of each command, without the program"""
    for number, line in code(text):
        if not re.search(r"canvas-sak\b", line):
            continue
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        words = []
        for word in (*lexer, ";"):
            if not re.fullmatch(r"[();<>|&]+", word):
                words.append(word)
                continue
            start = next((i for i, w in enumerate(words) if w != "$"), 0)
            if words[start:] and words[start] in PROGRAMS:
                yield number, words[start], words[start + 1:]
            words = [] if word[0] in "();|&" else ["the file"]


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
    return "it does not work yet" if subcommand.callback is not_yet else problem(subcommand, rest[1:])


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
    ("uncanvas-sak list-students CS --emails", True), ("canvas-sak list-students CS --emails", False),
    ("pip install canvas-sak --bad", False)])
def test_mistakes_are_found(line, wrong):
    found = [problem(PROGRAMS[program], words) for _, program, words in commands(f"```bash\n{line}\n```\ncanvas-sak --bad\n")]
    assert any(found) == wrong, found
