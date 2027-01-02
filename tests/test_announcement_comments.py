"""announcement list --comments of canvas-sak"""

from types import SimpleNamespace
from unittest.mock import patch

from click.testing import CliRunner

from canvas_sak.commands.announcement import list_announcements


def test_comments():
    """canvas has them as html, and none for one that was deleted"""
    entries = [SimpleNamespace(user_name="Ann", message="<p>I'm <b>late</b> &amp; sorry</p>"), SimpleNamespace(user_name="Bob", message=None),
               SimpleNamespace(user_name="Cy", message="<p>me too</p>")]
    topic = SimpleNamespace(title="No class", posted_at="2027-01-01T00:00:00Z", get_topic_entries=lambda: entries)
    with patch("canvas_sak.commands.announcement.get_canvas_object") as canvas, patch("canvas_sak.commands.announcement.get_course"):
        canvas.return_value.get_announcements.return_value = [topic]
        result = CliRunner().invoke(list_announcements, ["C", "--comments"])
    assert result.output.splitlines() == ["2027-01-01\tNo class", "  Ann: I'm **late** & sorry", "  Bob: ", "  Cy: me too"]
