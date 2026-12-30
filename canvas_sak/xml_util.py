"""Helpers for reading the xml files of a canvas export"""

import datetime
import xml.etree.ElementTree as ET


def parse_xml(data):
    """Parse xml and drop the namespaces, which carry no information here."""
    root = ET.fromstring(data)
    for element in root.iter():
        if isinstance(element.tag, str):
            element.tag = element.tag.rpartition("}")[2]
    return root


def child_text(element, name):
    return (element.findtext(name) or "").strip()


def utc_to_local(date):
    """Convert an export date (UTC, usually without saying so) to the due-dates
    file format, which is local time."""
    dt = datetime.datetime.fromisoformat(date.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d-%H:%M")


def format_points(points):
    return f"{float(points):g}"
