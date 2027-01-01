"""The parts of GitHub that uncanvas-sak uses. The repos are bare git repos in a directory"""

import base64
import re
import subprocess

from canvas_sak.uncanvas.repo import GitHubError


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True, text=True).stdout


class FakeGitHub:
    def __init__(self, directory, plan="team"):
        self.directory = directory
        self.orgs = {"school": plan}
        self.repos = {}  # "org/name": what the API says
        self.pages = {}
        self.not_indexed = set()  # the search doesn't know them yet
        self.permission = {}  # "org/name": when it isn't ADMIN
        self.calls = []
        self.scopes = ["repo", "workflow"]
        # for the repos that are not in here. "org/name@commit": when it was made, and the commits of main, the oldest first
        self.dates = {}
        self.history = []
        self.fail_at = None  # the number of the change that fails
        self.changes = 0

    def call(self, method, path, body=None):
        self.calls.append(f"{method} {path}")
        if method != "GET" and path != "/graphql":
            self.changes += 1
            if self.changes == self.fail_at:
                raise GitHubError("it is raining", 500)
        for pattern, handler in self.handlers.items():
            m = re.fullmatch(pattern, f"{method} {path}")
            if m:
                return handler(self, body, *m.groups())
        raise AssertionError(f"unexpected request: {method} {path}")

    def path(self, name):
        return self.directory / f"{name}.git"

    def get_org(self, body, org):
        if org not in self.orgs:
            raise GitHubError("Not Found", 404)
        return {"login": org, "plan": {"name": self.orgs[org]}} if self.orgs[org] else {"login": org}

    def get_repo(self, body, name):
        if name not in self.repos:
            raise GitHubError("Not Found", 404)
        return self.repos[name]

    def create_repo(self, body, org):
        name = f"{org}/{body['name']}"
        assert name not in self.repos
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.path(name))], check=True)
        self.repos[name] = {"id": 1000 + len(self.repos), "full_name": name, "private": body["private"], "topics": [],
                            "clone_url": str(self.path(name)), "default_branch": "main"}
        return self.repos[name]

    def put_topics(self, body, name):
        self.repos[name]["topics"] = body["names"]
        return body

    def commits(self, body, name):
        log = subprocess.run(["git", "-C", str(self.path(name)), "log", "--format=%H"], capture_output=True, text=True)
        if log.returncode:
            raise GitHubError("Git Repository is empty.", 409)
        return [{"sha": sha} for sha in log.stdout.split()]

    def text(self, name, path="course.yml"):
        shown = subprocess.run(["git", "-C", str(self.path(name)), "show", f"HEAD:{path}"], capture_output=True)
        return None if shown.returncode else shown.stdout.decode()

    def contents(self, body, name, path):
        if self.text(name, path) is None:
            raise GitHubError("Not Found", 404)
        return {"path": path, "encoding": "base64", "content": base64.encodebytes(self.text(name, path).encode()).decode()}

    def get_pages(self, body, name):
        if name not in self.pages:
            raise GitHubError("Not Found", 404)
        return self.pages[name]

    def create_pages(self, body, name):
        assert body == {"build_type": "workflow"} and name not in self.pages
        # a workflow that runs before this fails
        assert self.text(name, ".github/workflows/site.yml") is None
        org, _, repo = name.partition("/")
        self.pages[name] = {"html_url": f"https://{org}.github.io/{repo}/", "build_type": "workflow"}
        return self.pages[name]

    def graphql(self, body):
        def node(name):
            text = self.text(name)
            return {"databaseId": self.repos[name]["id"], "nameWithOwner": name, "isPrivate": self.repos[name]["private"], "url": str(self.path(name))[:-4],
                    "viewerPermission": self.permission.get(name, "ADMIN"), "defaultBranchRef": {"name": "main"},
                    "object": text and {"text": text}}
        if "variables" in body:
            assert body["variables"]["q"].startswith("topic:uncanvas-course")
            return {"data": {"search": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [
                node(name) for name, repo in self.repos.items()
                if "uncanvas-course" in repo["topics"] and name not in self.not_indexed]}}}
        asked = re.findall(r'(r\d+): repository\(owner: "(.*?)", name: "(.*?)"\)', body["query"])
        assert asked
        return {"data": {alias: node(f"{owner}/{name}") if f"{owner}/{name}" in self.repos else None
                         for alias, owner, name in asked}}

    def get_commit(self, body, name, commit):
        if f"{name}@{commit}" not in self.dates:
            raise GitHubError("No commit found", 422)
        return {"commit": {"committer": {"date": self.dates[f"{name}@{commit}"]}}}

    def compare(self, body, name, base, head):
        for commit in base, head:
            if f"{name}@{commit}" not in self.dates:
                raise GitHubError("Not Found", 404)
        if base not in self.history or head not in self.history:
            return {"status": "diverged"}
        return {"status": "ahead" if self.history.index(head) > self.history.index(base) else "behind"}

    handlers = {
        "GET /orgs/([^/]*)": get_org, "POST /orgs/([^/]*)/repos": create_repo, "PUT /repos/(.*)/topics": put_topics,
        r"GET /repos/(.*)/commits\?per_page=1": commits, "GET /repos/(.*)/commits/([0-9a-f]+)": get_commit,
        r"GET /repos/(.*)/compare/([0-9a-f]+)\.\.\.([0-9a-f]+)": compare, "GET /repos/(.*)/contents/(.*)": contents,
        "GET /repos/(.*)/pages": get_pages, "POST /repos/(.*)/pages": create_pages, "GET /repos/([^/]*/[^/]*)": get_repo,
        "POST /graphql": graphql}
