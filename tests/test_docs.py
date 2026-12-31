"""The commands in the documentation have to work"""

import re
import shlex
from pathlib import Path

import click
import pytest

from canvas_sak.uncanvas_sak import Uncanvas, make_program
import canvas_sak.core

ROOT = Path(__file__).parent.parent
PAGES = [path for path in (ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))) if path.name != "commands.md"]
PROGRAMS = {"canvas-sak": canvas_sak.core.canvas_sak, "uncanvas-sak": make_program(Uncanvas())}


def commands(path):
    """Yield (line number, words) of each command in the code blocks of a page"""
    in_code = False
    lines = enumerate(path.read_text().split("\n"), 1)
    for number, line in lines:
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif in_code and re.match(r"\s*(\$ )?(un)?canvas-sak ", line):
            while line.endswith("\\"):
                line = line[:-1] + next(lines)[1]
            words = shlex.split(line, comments=True)
            words = words[words[0] == "$":]
            end = next((i for i, word in enumerate(words) if word in ("|", ">", ">>", "&&", "<", ";")), len(words))
            yield number, words[:end]


@pytest.mark.parametrize("path", PAGES, ids=lambda path: path.stem)
def test_commands(path):
    for number, (program, name, *arguments) in commands(path):
        where = f"{path.name}:{number}"
        if name.startswith("-"):
            continue
        command = PROGRAMS[program].commands.get(name)
        assert command, f"{where}: there is no {name}"
        options = {option for param in command.params if isinstance(param, click.Option)
                   for option in (*param.opts, *param.secondary_opts)} | {"--help"}
        unknown = [word for word in arguments if re.match("--?[a-z]", word) and word.partition("=")[0] not in options]
        assert not unknown, f"{where}: {name} does not have {', '.join(unknown)}"


def test_they_are_found():
    assert sum(len(list(commands(path))) for path in PAGES) > 30
