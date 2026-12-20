# SPDX-FileCopyrightText: 2026 RiftWii contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""One issue per app with a new release waiting, so it isn't missed.

The daily update puts every new release that passes the store's checks
straight into the store. One that fails is held on update/pins, and this
script, run after that commit, opens an issue for each held manifest naming
the old and new release and mentions the app's main developer, so they know
why their release hasn't reached the Rift Store yet. On later runs:

- an issue for the same release is left alone (no second mention);
- an issue for an older release is closed when a newer one is waiting;
- an issue whose release is now on main (it passed, or was merged) is closed.

Only the standard library: the workflow runs it with `python3 -I`.

    update_issues.py <base ref> <changed manifest> ...
"""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
LABEL = "app-update"
MARKER = re.compile(r"<!-- app:(?P<id>[A-Za-z0-9._-]+) tag:(?P<tag>[^ ]+) -->")


def api(method, path, body=None):
    request = urllib.request.Request(API + path, method=method)
    request.add_header("Authorization", "Bearer " + os.environ["GITHUB_TOKEN"])
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("User-Agent", "rift-store-update")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, data, timeout=30) as response:
            text = response.read()
            return json.loads(text) if text else None
    except urllib.error.HTTPError as error:
        # A missing repository or label is an answer, not a crash.
        if error.code in (404, 422):
            return None
        raise


def manifest_at(ref, path):
    """The manifest as it is at `ref`, or None when it isn't there."""
    shown = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True, text=True)
    return json.loads(shown.stdout) if shown.returncode == 0 else None


def github_repo(manifest):
    """The project's own repository: the page when it is on GitHub (a
    nightly fork's page is its upstream), else the download's."""
    page = manifest.get("page", "")
    found = re.match(r"https://github\.com/([^/]+/[^/#?]+)", page)
    if found:
        return found.group(1).removesuffix(".git")
    return manifest.get("source", {}).get("github")


def main_developer(repo):
    """The person to mention: the owner when it is a person, else the top
    contributor who isn't a bot. None when neither can be found."""
    if not repo:
        return None
    info = api("GET", f"/repos/{repo}")
    if not info:
        return None
    if info.get("owner", {}).get("type") == "User":
        return info["owner"]["login"]
    for person in api("GET", f"/repos/{repo}/contributors?per_page=10") or []:
        if person.get("type") == "User" and not person["login"].endswith("[bot]"):
            return person["login"]
    return None


def open_issues(store):
    issues = []
    page = 1
    while True:
        batch = api("GET", f"/repos/{store}/issues?labels={LABEL}&state=open&per_page=100&page={page}") or []
        issues += [i for i in batch if "pull_request" not in i]
        if len(batch) < 100:
            return issues
        page += 1


def close(store, issue, why):
    api("POST", f"/repos/{store}/issues/{issue['number']}/comments", {"body": why})
    api("PATCH", f"/repos/{store}/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})


def main():
    store = os.environ["GITHUB_REPOSITORY"]
    base, changed = sys.argv[1], sys.argv[2:]
    api("POST", f"/repos/{store}/labels",
        {"name": LABEL, "color": "1f6feb", "description": "A new release failed the store's checks and waits for a maintainer"})

    # What waits now: app id -> (manifest, old tag, new tag).
    waiting = {}
    for path in changed:
        new = manifest_at("HEAD", path)
        if not new:
            continue
        old = manifest_at(base, path) or {}
        waiting[new["id"]] = (new, old.get("pin", {}).get("tag", "?"), new.get("pin", {}).get("tag", "?"))

    # Issues already open: keep the current ones, close the rest.
    current = set()
    for issue in open_issues(store):
        found = MARKER.search(issue.get("body") or "")
        if not found:
            continue
        app, tag = found.group("id"), found.group("tag")
        if app in waiting and waiting[app][2] == tag:
            current.add(app)
            continue
        on_main = manifest_at(base, f"apps/{app}.json") or {}
        if on_main.get("pin", {}).get("tag") == tag:
            close(store, issue, f"{tag} is in the store now.")
        elif app in waiting:
            close(store, issue, f"A newer release, {waiting[app][2]}, is waiting instead.")
        else:
            close(store, issue, f"{tag} no longer waits in the update.")

    compare = f"https://github.com/{store}/compare/main...update/pins"
    for app, (manifest, old_tag, new_tag) in sorted(waiting.items()):
        if app in current:
            continue
        name = manifest.get("name", app)
        lines = [
            f"**{name}** has a new release, **{new_tag}** (the store has {old_tag}).",
            "",
        ]
        source = manifest.get("source", {}).get("github")
        if source:
            lines.append(f"- Release: https://github.com/{source}/releases/tag/{new_tag}")
        lines.append(f"- Held here: {compare}")
        lines.append("")
        lines.append("It didn't pass the store's checks (the file, its checksum, what it installs, "
                     "or its icon), so the store keeps the older release for now. The daily update's "
                     "run summary says what failed. This issue closes by itself once the release, "
                     "or a newer one, is in the store.")
        developer = main_developer(github_repo(manifest))
        if developer:
            lines += ["", f"@{developer}, a heads-up in case something in the release needs a fix."]
        lines += ["", f"<!-- app:{app} tag:{new_tag} -->"]
        made = api("POST", f"/repos/{store}/issues",
                   {"title": f"New release: {name} {new_tag}", "body": "\n".join(lines), "labels": [LABEL]})
        print(f"{app}: issue #{made['number'] if made else '?'}" + (f", mentions @{developer}" if developer else ""))


if __name__ == "__main__":
    main()
