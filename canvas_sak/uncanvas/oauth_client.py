"""The OAuth client that uncanvas-sak logs in with: how the user makes it, and where it is kept.

there is no API to make one, so the user has to do that in the Google Cloud console. the rest is done here"""

import glob
import json
import os
import re
import shutil
import subprocess
import time

import click

from canvas_sak.core import error, info
from canvas_sak.uncanvas import google

# what uncanvas-sak uses, with the names that they have in the console
APIS = {
    "forms.googleapis.com": "Google Forms API",
    "sheets.googleapis.com": "Google Sheets API",
    "drive.googleapis.com": "Google Drive API",
    "calendar-json.googleapis.com": "Google Calendar API",
    "cloudidentity.googleapis.com": "Cloud Identity API",
    "gmail.googleapis.com": "Gmail API",
}
API_NAMES = ", ".join(APIS.values())

DOWNLOADS = os.path.join("~", "Downloads", "client_secret*.json")

PERSONAL_PAGE = "https://console.cloud.google.com/auth/overview/personal?clientType=desktop"

PERSONAL = f"""
uncanvas-sak logs in to Google as you. for that it needs an "OAuth client", which you make once, on one page:

{PERSONAL_PAGE}

1. check the picture at the top right. it has to be your school account, because only that one can use the client
2. leave "Create a new project" selected, and Desktop app as the application type
3. agree to the policy, and click Continue. it can take a minute
4. click Download JSON before you close the window, because Google doesn't show the secret again

you don't need the free trial, or anything else about billing.
"""

BY_HAND = """
this makes the same without that page. do all of it with your school account, and check the picture at the top
right of every page, because the links can open with another account.

1. create a project

   open https://console.cloud.google.com/projectcreate
   the first time, Google asks for your country, and to agree to its terms

   - Project name: uncanvas-sak
   - Location: your school. it can also be called Organization or Parent resource. don't leave it at
     "No organization", because step 2 needs it

   click Create, wait until it is done, and select the new project at the top left of the page

2. describe the app

   open https://console.cloud.google.com/auth/overview and click Get started

   - App name: uncanvas-sak
   - User support email: choose your address, and click Next
   - Audience: Internal, and click Next
   - Contact information: your address, and click Next
   - agree to the user data policy, click Continue, and then Create

3. create the client

   open https://console.cloud.google.com/auth/clients and click Create client

   - Application type: Desktop app
   - Name: uncanvas-sak

   leave everything else as it is, and click Create. then click Download JSON before you close the window,
   because Google doesn't show the secret again. if you missed it, create another client

if you can't create a project, or your school or Internal can't be chosen, your school doesn't allow it:

- ask its IT department for a Google Cloud project in the school's organization that you own, to create an OAuth
  client with the audience Internal
- if they can't help, do the steps with a personal Google account, without a location, and with the audience
  External. then open https://console.cloud.google.com/auth/audience, click Add users under Test users, and add
  your school address. you still log in to uncanvas-sak with your school account, but again every 7 days, and
  your school might block it
"""


def read_client(path):
    """Return the client in a file, or raise ValueError with what is wrong with the file"""
    try:
        with open(path) as fd:
            content = json.load(fd)
    except OSError as e:
        raise ValueError(f"can't read {path}: {e.strerror}")
    except ValueError:
        content = None
    if not isinstance(content, dict) or not isinstance(content.get("installed"), dict):
        raise ValueError(f"{path} is not the JSON file of a client of the type Desktop app")
    for key in "client_id", "client_secret":
        if not content["installed"].get(key) or not isinstance(content["installed"][key], str):
            raise ValueError(f"there is no {key} in {path}. download the file again, or create another client")
    return content["installed"]


def project_of(path):
    """Return the id of the project that a client belongs to, or None if the file doesn't tell"""
    project = str(read_client(path).get("project_id"))
    return project if project != "None" and re.fullmatch(r"[a-z][a-z0-9.:-]+", project) else None


def configured_client():
    """Return the file of the client in the config, or raise ValueError if there isn't a usable one"""
    path = google.google_config().get("client")
    if not path:
        raise ValueError(f"there is no OAuth client in {google.config_ini}")
    path = os.path.expanduser(path)
    read_client(path)
    return path


def downloaded_client():
    """Return the newest file of a client in the downloads, or None"""
    def date(path):
        try:
            return os.path.getmtime(path)
        except OSError:  # it is a link to nothing, or was deleted
            return 0

    for path in sorted(glob.glob(os.path.expanduser(DOWNLOADS)), key=date, reverse=True):
        try:
            read_client(path)
            return path
        except ValueError:
            continue
    return None


def configure(client):
    """Set the client in the config, and leave everything else as it is"""
    lines = []
    if os.path.exists(google.config_ini):
        with open(google.config_ini) as fd:
            lines = fd.read().splitlines()
    if "GOOGLE" not in google.config():
        lines += [""] * bool(lines and lines[-1]) + ["[GOOGLE]"]
    start = next(i for i, line in enumerate(lines) if line.strip().startswith("[GOOGLE]")) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    # a line that is indented more than the one before it belongs to it, so the new one is indented like the others
    options = [line for line in lines[start:end] if line.strip() and line.lstrip()[0] not in "#;"]
    indent = re.match(r"\s*", options[0])[0] if options else ""
    section, old = [], None  # old is the indent of the client that is left out, as long as there can be more of it
    for line in lines[start:end]:
        if line.lstrip()[:1] in "#;":  # or there is nothing in it
            section.append(line)
        elif old is None or len(re.match(r"\s*", line)[0]) <= old:
            is_client = re.match(r"(\s*)client\s*[=:]", line, re.IGNORECASE)
            old = len(is_client[1]) if is_client else None
            if not is_client:
                section.append(line)
    lines[start:end] = [f"{indent}client=" + client.replace("%", "%%"), *section]
    text = "\n".join(lines) + "\n"
    if not os.path.exists(google.config_ini):
        google.write_private(google.config_ini, text)  # the token for canvas can be added to it
        return
    with open(google.config_ini, "w") as fd:
        fd.write(text)


def use_client(path):
    """Move the file of a client to where it is kept, and configure it, if the user agrees. returns whether it did"""
    kept = os.path.join(os.path.dirname(google.config_ini), "uncanvas_sak_client.json")
    project = project_of(path) or "unknown"
    date = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
    # the same file can have another name, such as with other cases on a mac
    in_place = os.path.exists(kept) and os.path.samefile(path, kept)
    move = "" if in_place else f"move it to {kept}, " + ("replace the file that is there, " if os.path.exists(kept) else "")
    if not click.confirm(f"found {path}, from {date}, for the project {project}.\n"
                         f"{move}and set it as the client in {google.config_ini}?", default=True):
        return False
    if in_place:
        os.chmod(kept, 0o600)
    else:
        with open(path) as fd:
            google.write_private(kept, fd.read())
    configure(kept)
    if not in_place:
        os.remove(path)
    return True


def get_client():
    """Guide the user through making a client, until it is configured"""
    info(PERSONAL)
    path = downloaded_client()
    if path and use_client(path):
        return
    if click.confirm("open the page now? n shows how to do it without this page, which takes more steps", default=True):
        click.launch(PERSONAL_PAGE)
    else:
        info(BY_HAND)
    while True:
        answer = click.prompt("press enter when you have downloaded the file, or type where it is. "
                              "type n if the page doesn't work", default="", show_default=False).strip()
        if answer == "n":
            info(BY_HAND)
            continue
        path = os.path.expanduser(answer.strip("'\"")) if answer else downloaded_client()
        if not path:
            error(f"there is no file of a Desktop app called {DOWNLOADS}. press enter to look again, or type "
                  "where it is")
            continue
        try:
            if use_client(path):
                return
        except ValueError as e:
            error(e)


def gcloud(*args, **kwargs):
    """Run gcloud. returns None if it isn't installed, or doesn't work"""
    program = shutil.which("gcloud")
    try:
        result = program and subprocess.run([program, *args], text=True, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None
    return result if result and result.returncode == 0 else None


def enable_with_gcloud(project, account):
    """Turn on the APIs, and return whether that worked"""
    # it prints a token, which nobody should see
    if not gcloud("auth", "print-access-token", account, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, timeout=60):
        if not click.confirm(f"the login of gcloud for {account} has expired. log in again?", default=True):
            return False
        if not gcloud("auth", "login", account, "--no-activate", "--force"):
            return False
    # it can ask for the password, so it gets the terminal
    return bool(gcloud("services", "enable", *APIS, f"--project={project}", f"--account={account}"))


def enable_apis(path):
    """Turn on what uncanvas-sak uses, in the project of the client. the user chooses the account, or does it"""
    project = project_of(path)
    accounts = project and gcloud("auth", "list", "--format=value(account)", stdout=subprocess.PIPE, timeout=60)
    accounts = accounts.stdout.split() if accounts else []
    if accounts:
        info(f"\ngcloud can turn on what uncanvas-sak uses in the project {project}: {API_NAMES}.\n"
             "it needs the account that you made the client with:")
        for number, account in enumerate(accounts, 1):
            info(f"{number}. {account}")
        info("0. none of them, i'll do it in the browser")
        choice = click.prompt("which one", type=click.IntRange(0, len(accounts)))
        if choice:
            if enable_with_gcloud(project, accounts[choice - 1]):
                return
            error("gcloud did not do it. you can do it in the browser")
    page = f"https://console.cloud.google.com/flows/enableapi?apiid={','.join(APIS)}"
    if project:
        page += f"&project={project}"
    info(f"\nturn on what uncanvas-sak uses, with the account that you made the client with:\n\n{page}\n\n"
         f"confirm the project {project or 'of the client'}, and click Enable. if that page doesn't work, search for each "
         f"of these at\nhttps://console.cloud.google.com/apis/library, and click Enable: {API_NAMES}\n")
    click.launch(page)
    click.prompt("press enter when it is done", default="", show_default=False)
