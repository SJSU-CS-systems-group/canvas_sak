"""The parts of Google that uncanvas-sak uses, in memory. It is used in place of a requests session"""

import itertools
import json
import re
from types import SimpleNamespace
from urllib.parse import unquote


class FakeGoogle:
    def __init__(self, email="prof@school.edu", groups=("staff@school.edu",)):
        self.email = email
        self.files, self.calendars, self.groups = {}, {}, {}
        self.denied = {}  # regular expression for "METHOD url": (status, message)
        self.calls = []
        self.ids = itertools.count(1)
        for address in groups:
            self.groups[f"groups/{next(self.ids)}"] = {"groupKey": {"id": address}, "parent": "customers/C01"}
        self.existing_groups = dict(self.groups)

    def request(self, method, url, json=None, params=None, timeout=None):
        assert timeout
        self.calls.append((method, url, json, params))
        for pattern, (status, message) in self.denied.items():
            if re.search(pattern, f"{method} {url}"):
                return self.response(status, {"error": {"code": status, "message": message}})
        for pattern, handler in self.handlers.items():
            m = re.fullmatch(pattern, f"{method} {url}")
            if m:
                result = handler(self, json or {}, params or {}, *(unquote(g) for g in m.groups()))
                return self.response(200, result) if result is not None else self.response(204, None)
        raise AssertionError(f"unexpected request: {method} {url}")

    @staticmethod
    def response(status, content):
        text = "" if content is None else json.dumps(content)
        return SimpleNamespace(status_code=status, content=text.encode(), text=text, json=lambda: json.loads(text))

    def about(self, body, params):
        return {"user": {"emailAddress": self.email}}

    def create_form(self, body, params):
        assert list(body["info"]) == ["title"]  # Google accepts nothing else here
        id = f"form{next(self.ids)}"
        self.files[id] = {"title": body["info"]["title"], "published": False, "settings": {}}
        return {"formId": id, "responderUri": f"https://docs.google.com/forms/d/e/{id}/viewform"}

    def update_form(self, body, params, id):
        for request in body["requests"]:
            self.files[id]["settings"].update(request["updateSettings"]["settings"])
        return {}

    def publish_form(self, body, params, id):
        self.files[id]["published"] = body["publishSettings"]["publishState"]["isPublished"]
        return {}

    def create_sheet(self, body, params):
        id = f"sheet{next(self.ids)}"
        self.files[id] = body
        return {"spreadsheetId": id}

    def delete_file(self, body, params, id):
        del self.files[id]

    def create_calendar(self, body, params):
        id = f"c{next(self.ids)}@group.calendar.google.com"
        self.calendars[id] = {**body, "acl": []}
        return {"id": id, **body}

    def share_calendar(self, body, params, id):
        self.calendars[id]["acl"].append(body)
        return body

    def delete_calendar(self, body, params, id):
        del self.calendars[id]

    def my_groups(self, body, params):
        assert self.email in params["query"]
        return {"memberships": [{"group": name} for name in self.groups]}

    def get_group(self, body, params, id):
        return {"name": f"groups/{id}", **self.groups[f"groups/{id}"]}

    def create_group(self, body, params):
        assert params == {"initialGroupConfig": "WITH_INITIAL_OWNER"} and body["parent"] == "customers/C01"
        name = f"groups/{next(self.ids)}"
        self.groups[name] = body
        return {"done": True, "response": {"name": name}}

    def delete_group(self, body, params, id):
        del self.groups[f"groups/{id}"]
        return {"done": True}

    def gmail_profile(self, body, params):
        return {"emailAddress": self.email, "messagesTotal": 3}

    handlers = {
        r"GET https://www.googleapis.com/drive/v3/about": about,
        r"DELETE https://www.googleapis.com/drive/v3/files/([^/]+)": delete_file,
        r"POST https://forms.googleapis.com/v1/forms": create_form,
        r"POST https://forms.googleapis.com/v1/forms/([^/:]+):batchUpdate": update_form,
        r"POST https://forms.googleapis.com/v1/forms/([^/:]+):setPublishSettings": publish_form,
        r"POST https://sheets.googleapis.com/v4/spreadsheets": create_sheet,
        r"POST https://www.googleapis.com/calendar/v3/calendars": create_calendar,
        r"POST https://www.googleapis.com/calendar/v3/calendars/([^/]+)/acl": share_calendar,
        r"DELETE https://www.googleapis.com/calendar/v3/calendars/([^/]+)": delete_calendar,
        r"GET https://cloudidentity.googleapis.com/v1/groups/-/memberships:searchDirectGroups": my_groups,
        r"GET https://cloudidentity.googleapis.com/v1/groups/([^/]+)": get_group,
        r"POST https://cloudidentity.googleapis.com/v1/groups": create_group,
        r"DELETE https://cloudidentity.googleapis.com/v1/groups/([^/]+)": delete_group,
        r"GET https://gmail.googleapis.com/gmail/v1/users/me/profile": gmail_profile,
    }
