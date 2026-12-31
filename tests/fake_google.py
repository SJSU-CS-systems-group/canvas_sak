"""The parts of Google that uncanvas-sak uses, in memory. It is used in place of a requests session"""

import itertools
import json
import json as json_module
import re
from types import SimpleNamespace
from urllib.parse import unquote


class FakeGoogle:
    def __init__(self, email="prof@school.edu", groups=("staff@school.edu",)):
        self.email = email
        self.files, self.calendars, self.groups = {}, {}, {}
        self.denied = {}  # regular expression for "METHOD url": (status, message)
        self.lost = []  # regular expressions for requests that work, but whose response doesn't arrive
        self.garbled = {}  # regular expression for requests that work: the text of the response
        self.starting = {}  # regular expression for "METHOD url": how many times its API is still turned off
        self.interrupt = []  # regular expressions for requests that work, but the user presses ctrl-c
        # how many lookups it takes until a group is there, or gone. None is never
        self.creating = self.deleting = 0
        self.operation_error = {}  # "create" or "delete": message
        self.pending = {}  # address: [lookups to go, what to do then]
        self.calls = []
        self.ids = itertools.count(1)
        for address in groups:
            customer = "C01" if address.endswith("school.edu") else "C99"
            self.groups[f"groups/{next(self.ids)}"] = {"groupKey": {"id": address}, "parent": f"customers/{customer}"}
        self.existing_groups = dict(self.groups)

    def request(self, method, url, json=None, params=None, timeout=None):
        assert timeout
        self.calls.append((method, url, json, params))
        for pattern, (status, message) in self.denied.items():
            if re.search(pattern, f"{method} {url}"):
                return self.response(status, {"error": {"code": status, "message": message}})
        for pattern, times in self.starting.items():
            if times and re.search(pattern, f"{method} {url}"):
                self.starting[pattern] -= 1
                return self.response(403, {"error": {
                    "code": 403, "message": "the API has not been used in project 1 before or it is disabled",
                    "status": "PERMISSION_DENIED", "details": [{"reason": "SERVICE_DISABLED"}]}})
        for pattern, handler in self.handlers.items():
            m = re.fullmatch(pattern, f"{method} {url}")
            if m:
                result = handler(self, json or {}, params or {}, *(unquote(g) for g in m.groups()))
                if any(re.search(lost, f"{method} {url}") for lost in self.lost):
                    raise ConnectionError("read timed out")
                if any(re.search(interrupt, f"{method} {url}") for interrupt in self.interrupt):
                    raise KeyboardInterrupt
                for garbled, text in self.garbled.items():
                    if re.search(garbled, f"{method} {url}"):
                        return SimpleNamespace(status_code=200, content=text.encode(), text=text,
                                               json=lambda: json_module.loads(text))
                if isinstance(result, SimpleNamespace):
                    return result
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
        # the documentation says that it needs a label too, but this is the only one that Google takes
        # an apostrophe would end the text
        if params["query"] != "member_key_id == '{}'".format(self.email.replace("'", "\\'")):
            return self.response(400, {"error": {"code": 400, "message": "Request contains an invalid argument."}})
        return {"memberships": [{"group": name, "groupKey": group["groupKey"]} for name, group in self.groups.items()]}

    def get_group(self, body, params, id):
        return {"name": f"groups/{id}", **self.groups[f"groups/{id}"]}

    def create_group(self, body, params):
        assert params == {"initialGroupConfig": "WITH_INITIAL_OWNER"}
        if body["parent"] != "customers/C01":
            return self.response(403, {"error": {"code": 403, "message": f"not a domain of {body['parent']}"}})
        if "create" in self.operation_error:
            return {"done": True, "error": {"code": 9, "message": self.operation_error["create"]}}
        name = f"groups/{next(self.ids)}"
        return self.operation(self.creating, body["groupKey"]["id"], lambda: self.groups.update({name: body}),
                              {"name": name})

    def delete_group(self, body, params, id):
        if "delete" in self.operation_error:
            return {"done": True, "error": {"code": 9, "message": self.operation_error["delete"]}}
        address = self.groups[f"groups/{id}"]["groupKey"]["id"]
        return self.operation(self.deleting, address, lambda: self.groups.pop(f"groups/{id}"), {})

    def operation(self, lookups, address, action, response):
        if lookups == 0:
            action()
            return {"done": True, "response": response}
        self.pending[address] = [lookups, action]
        return {"name": "operations/1"}

    def lookup_group(self, body, params):
        address = params["groupKey.id"]
        if self.pending.get(address, [None])[0]:
            self.pending[address][0] -= 1
            if self.pending[address][0] == 0:
                self.pending.pop(address)[1]()
        for name, group in self.groups.items():
            if group["groupKey"]["id"] == address:
                return {"name": name}
        # Google doesn't say which of the two it is
        return self.response(403, {"error": {"code": 403, "message": f"Permission denied for resource {address} (or it may not exist)."}})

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
        r"GET https://cloudidentity.googleapis.com/v1/groups:lookup": lookup_group,
        r"POST https://cloudidentity.googleapis.com/v1/groups": create_group,
        r"DELETE https://cloudidentity.googleapis.com/v1/groups/([^/]+)": delete_group,
        r"GET https://gmail.googleapis.com/gmail/v1/users/me/profile": gmail_profile,
    }
