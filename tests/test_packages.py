"""canvas-sak and uncanvas-sak are two packages on PyPI, with the same version. all of the code is in canvas-sak"""

import re
from pathlib import Path

import pytest

from canvas_sak import host, uncanvas_sak
from canvas_sak.uncanvas import google, repo

ROOT = Path(__file__).parent.parent


@pytest.fixture
def projects():
    tomllib = pytest.importorskip("tomllib")  # Python 3.10 doesn't have it
    return [tomllib.loads((ROOT / directory / "pyproject.toml").read_text())["project"] for directory in (".", "packages/uncanvas-sak")]


def test_versions(projects):
    """an older canvas-sak must not stay when somebody upgrades uncanvas-sak"""
    canvas, uncanvas = projects
    assert (canvas["name"], uncanvas["name"]) == ("canvas-sak", "uncanvas-sak")
    assert uncanvas["version"] == canvas["version"] and uncanvas["requires-python"] == canvas["requires-python"]
    assert uncanvas["dependencies"] == [f"canvas-sak[uncanvas]=={canvas['version']}"]


def test_commands(projects):
    """with the command in both, the one of a canvas-sak without the libraries could come first"""
    canvas, uncanvas = projects
    assert list(canvas["scripts"]) == ["canvas-sak"] and list(uncanvas["scripts"]) == ["uncanvas-sak"]
    module, _, function = uncanvas["scripts"]["uncanvas-sak"].partition(":")
    assert callable(getattr(__import__(module, fromlist=[function]), function))


def test_library_that_is_missing(monkeypatch, capsys):
    """every message has to name the package that brings them all"""
    def make_program(host):
        raise ImportError(name="yaml")
    monkeypatch.setattr(uncanvas_sak, "make_program", make_program)
    monkeypatch.setattr(host, "_host", None)  # main changes it, and the other tests need the old one
    with pytest.raises(SystemExit):
        uncanvas_sak.main()
    texts = ["".join(capsys.readouterr()), repo.MISSING, Path(google.__file__).read_text()]
    assert "yaml is missing" in texts[0]
    for text in texts:
        assert re.findall(r"pip install [^\s\")]+", text) == ["pip install uncanvas-sak"]
