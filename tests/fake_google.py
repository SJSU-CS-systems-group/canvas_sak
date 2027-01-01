"""The parts of Google that uncanvas-sak uses, in memory. It is used in place of a requests session"""

import copy
import itertools
import json
import json as json_module
import re
from types import SimpleNamespace
from urllib.parse import unquote


def canvas_scores(assignments, scores):
    """Return the current and the final score as canvas calculates them. assignments has (group, weight of the group,
    points) or None for one that doesn't count, and scores has None for what isn't graded"""
    result = []
    for entries in ([(a, s) for a, s in zip(assignments, scores) if a and isinstance(s, (int, float))],
                    [(a, s if isinstance(s, (int, float)) else 0) for a, s in zip(assignments, scores) if a]):
        weights = {group: weight or 0 for (group, weight, _), _ in entries}
        sums = {group: (sum(s for a, s in entries if a[0] == group), sum(a[2] for a, _ in entries if a[0] == group))
                for group in weights}
        if any(a and a[1] for a in assignments):
            sums = {group: sum_ for group, sum_ in sums.items() if sum_[1]}
            whole = sum(weights[group] for group in sums)
            total = sum(weights[group] * score / points for group, (score, points) in sums.items())
            result.append(round(total * 100 / min(whole, 100), 2) if whole else None)
        else:
            score, points = (sum(column) for column in zip(*sums.values())) if sums else (0, 0)
            result.append(round(score * 100 / points, 2) if points else None)
    return result


class FakeTab:
    """What is in the cells. it doesn't calculate formulas, but has the scores that canvas would have"""
    weights = {}  # id of an assignment group: weight

    def __init__(self, title, rowCount=1000, columnCount=26, **_):
        self.title, self.rows, self.columns = title, rowCount, columnCount
        self.cells = {}  # (row, column): a number, a text, a bool, or {"formulaValue": text}

    def set(self, row, column, value):
        self.cells.pop((row, column), None)
        if value:
            (kind, content), = value.items()
            assert (kind, type(content)) in [("numberValue", int), ("numberValue", float), ("stringValue", str), ("formulaValue", str)]
            self.cells[row, column] = value if kind == "formulaValue" else content

    def table(self):
        """as a list of lists, without the formulas"""
        rows = max((row for row, _ in self.cells), default=-1) + 1
        columns = max((column for _, column in self.cells), default=-1) + 1
        return [[self.value(row, column) for column in range(columns)] for row in range(rows)]

    def value(self, row, column):
        value = self.cells.get((row, column))
        if not isinstance(value, dict):
            return value
        columns = [c for c in range(self.columns) if isinstance(self.cells.get((1, c)), int)]
        scores = canvas_scores([(self.cells[3, c], self.weights.get(self.cells[3, c]), self.cells[4, c]) if (3, c) in self.cells
                                else None for c in columns], [self.cells.get((row, c)) for c in columns])
        return scores[["Current score", "Final score"].index(self.cells[0, column])]

    def read(self, number, has_data):
        properties = {"properties": {"sheetId": number, "title": self.title,
                                     "gridProperties": {"rowCount": self.rows, "columnCount": self.columns}}}
        if not has_data:
            return properties

        def extended(value):
            kind = "boolValue" if isinstance(value, bool) else "stringValue" if isinstance(value, str) else "numberValue"
            return {kind: value}

        def cell(row, column):
            entered = self.cells.get((row, column))
            if entered is None:
                return {}
            value = self.value(row, column)
            return {"userEnteredValue": entered if isinstance(entered, dict) else extended(entered),
                    "effectiveValue": extended("" if value is None else value)}
        table = self.table()
        return {**properties, "data": [{"rowData": [
            {"values": [cell(row, column) for column in range(len(line))]} if any(v is not None for v in line) else {}
            for row, line in enumerate(table)]}] if table else [{}]}


class FakeGoogle:
    def __init__(self, email="prof@school.edu", groups=("staff@school.edu",)):
        self.email = email
        self.files, self.calendars, self.groups = {}, {}, {}
        self.sheets = {}  # id: {number of the tab: FakeTab}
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

    # sheets

    def create_file(self, body, params):
        assert params == {"ignoreDefaultVisibility": "true"}  # the school can make new files visible for everybody in it
        assert body["mimeType"] == "application/vnd.google-apps.spreadsheet"
        id = f"sheet{next(self.ids)}"
        self.files[id] = {"name": body["name"], "permissions": [{"type": "user", "role": "owner", "emailAddress": self.email}]}
        self.sheets[id] = {77: FakeTab("Sheet1")}
        return {"id": id}

    def get_file(self, body, params, id):
        if id not in self.files:
            return self.response(404, {"error": {"code": 404, "message": f"File not found: {id}."}})
        return {"id": id, **self.files[id]}

    def read_sheet(self, body, params, id):
        if id not in self.sheets:
            return self.response(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
        return {"sheets": [tab.read(number, "data" in params["fields"]) for number, tab in self.sheets[id].items()]}

    def update_sheet(self, body, params, id):
        tabs = copy.deepcopy(self.sheets[id])
        for request in body["requests"]:
            (kind, request), = request.items()
            if kind == "addSheet":
                properties = request["properties"]
                assert properties["sheetId"] not in tabs and properties["title"] not in [tab.title for tab in tabs.values()]
                tabs[properties["sheetId"]] = FakeTab(properties["title"], **properties.get("gridProperties", {}))
            elif kind == "deleteSheet":
                del tabs[request["sheetId"]]
            elif kind == "updateCells":
                assert request["fields"] == "userEnteredValue"
                start = request["start"]
                tab = tabs[start["sheetId"]]
                for row, cells in enumerate(request["rows"], start["rowIndex"]):
                    for column, cell in enumerate(cells["values"], start["columnIndex"]):
                        if row >= tab.rows or column >= tab.columns:
                            return self.response(400, {"error": {"code": 400, "message": "it is outside of the grid"}})
                        tab.set(row, column, cell.get("userEnteredValue"))
            elif kind == "appendDimension":
                tab = tabs[request["sheetId"]]
                tab.rows += request["length"] * (request["dimension"] == "ROWS")
                tab.columns += request["length"] * (request["dimension"] == "COLUMNS")
            else:
                assert kind in ("repeatCell", "updateDimensionProperties"), kind  # only how it looks
        self.sheets[id] = tabs
        return {"replies": []}

    def gmail_profile(self, body, params):
        return {"emailAddress": self.email, "messagesTotal": 3}

    handlers = {
        r"GET https://www.googleapis.com/drive/v3/about": about,
        r"DELETE https://www.googleapis.com/drive/v3/files/([^/]+)": delete_file,
        r"POST https://forms.googleapis.com/v1/forms": create_form,
        r"POST https://forms.googleapis.com/v1/forms/([^/:]+):batchUpdate": update_form,
        r"POST https://forms.googleapis.com/v1/forms/([^/:]+):setPublishSettings": publish_form,
        r"POST https://sheets.googleapis.com/v4/spreadsheets": create_sheet,
        r"GET https://sheets.googleapis.com/v4/spreadsheets/([^/:]+)": read_sheet,
        r"POST https://sheets.googleapis.com/v4/spreadsheets/([^/:]+):batchUpdate": update_sheet,
        r"POST https://www.googleapis.com/drive/v3/files": create_file,
        r"GET https://www.googleapis.com/drive/v3/files/([^/]+)": get_file,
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
