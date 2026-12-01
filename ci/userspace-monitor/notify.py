"""Reconcile bot-owned version alerts after a verified observation."""

import json
from pathlib import Path
import os
import re
import subprocess
import sys


def version_order(left, right):
    return int(subprocess.check_output(["vercmp", left, right], text=True))


def changes(before, after):
    old_paths = set(before["paths"])
    new_paths = set(after["paths"])
    lines = ["- " + path for path in sorted(old_paths - new_paths)]
    lines.extend("+ " + path for path in sorted(new_paths - old_paths))
    libs, new_libs = before["needed"], after["needed"]
    for path in sorted(libs.keys() | new_libs.keys()):
        old, new = libs.get(path, []), new_libs.get(path, [])
        if old != new:
            lines.append(f"{path}: {', '.join(old) or '(none)'} -> {', '.join(new) or '(none)'}")
    return lines


class Issues:
    def __init__(self, repo):
        self.endpoint = f"repos/{repo}/issues"

    def bot_entries(self, endpoint):
        pages = subprocess.check_output(["gh", "api", "--paginate", "--slurp", endpoint])
        return [entry for page in json.loads(pages) for entry in page
                if (entry.get("user") or {}).get("login") == "github-actions[bot]"]

    def list(self):
        query = "?state=all&creator=github-actions%5Bbot%5D&per_page=100"
        return [issue for issue in self.bot_entries(self.endpoint + query) if "pull_request" not in issue]

    def comment_once(self, number, body):
        endpoint = f"{self.endpoint}/{number}/comments"
        if any(comment["body"] == body for comment in self.bot_entries(endpoint + "?per_page=100")):
            return
        subprocess.run(["gh", "api", "--silent", endpoint, "--input", "-"],
                       input=json.dumps({"body": body}), text=True, check=True)

    def create(self, title, body):
        response = subprocess.check_output(["gh", "api", self.endpoint, "--input", "-"],
                                           input=json.dumps({"title": title, "body": body}), text=True)
        return json.loads(response)["number"]

    def get(self, number, *, closing):
        path = f"{self.endpoint}/{number}"
        result = subprocess.run(["gh", "api", "--include", path], stdout=subprocess.PIPE, text=True)
        headers, _, body = result.stdout.partition("\n\n")
        status = headers.partition("\n")[0].split()
        if closing and status[1:2] in (["404"], ["410"]):
            return None
        result.check_returncode()
        issue = json.loads(body)
        if issue["url"].endswith("/" + path) and (issue.get("user") or {}).get("login") == "github-actions[bot]":
            return issue
        return None

    def write(self, number, **fields):
        subprocess.run(["gh", "api", "--silent", "--method", "PATCH", f"{self.endpoint}/{number}", "--input", "-"],
                       input=json.dumps(fields), text=True, check=True)


MARKER = re.compile(r"^<!-- archzfs-userspace-v1 (\S+) -->\r?$", re.MULTILINE)


def describe(repo, record):
    return (f"`{record['package']}`, SHA-256 `{record['sha256']}`, release ID {record['release_id']} "
            f"([monitor run](https://github.com/{repo}/actions/runs/{record['observer']}))")


def prepare(repo, checkpoint, current):
    previous = checkpoint["observation"] if checkpoint else None
    pending = list(checkpoint["pending"]) if checkpoint else []
    version = current["version"]
    order = version_order(version, previous["version"]) if previous else 1
    if order < 0:
        raise ValueError("Published utilities version went backwards. Retaining the verified baseline.")

    delta = changes(previous["manifest"], current["manifest"]) if order == 0 else []
    operations = []
    if delta:
        label = next((v for v in pending if version_order(v, version) == 0), version)
        if label not in pending:
            pending.append(label)
        evidence = "\n".join(delta)
        if len(evidence) > 16000:
            evidence = evidence[:16000] + "\n… (full manifests are in the workflow artifacts)"
        body = (f"<!-- archzfs-userspace-v1 {label} -->\nThe published `zfs-utils {version}` changed under its "
                "existing pacman version. Review whether installed clients need a higher package release.\n\n"
                f"Previous observation: {describe(repo, previous)}\n\nCurrent observation: {describe(repo, current)}"
                f"\n\nLatest changed paths and ELF requirements:\n\n```text\n{evidence}\n```")
        operations.append({"version": label, "state": "open", "body": body})

    for label in pending.copy():
        if version_order(version, label) > 0:
            note = f"Pacman now offers a higher version than `{label}`: {describe(repo, current)}."
            operations.append({"version": label, "state": "closed", "note": note})
            pending.remove(label)
    return {"observation": current, "pending": pending, "operations": operations}


def deliver(issues, checkpoint, recent=()):
    if not checkpoint["operations"]:
        return []
    created = []
    indexed = {issue["number"]: issue for issue in issues.list()}
    # A fresh POST can take time to appear in the issue list. Use its returned
    # number if a second delivery in this job needs the issue immediately.
    for number in recent:
        if number not in indexed:
            issue = issues.get(number, closing=all(op["state"] == "closed" for op in checkpoint["operations"]))
            if issue is not None:
                indexed[number] = issue
    tracked = []
    for issue in indexed.values():
        marker = MARKER.search(issue["body"] or "")
        if marker:
            tracked.append((marker[1], issue))
    for op in checkpoint["operations"]:
        version = op["version"]
        issue = next((item for label, item in tracked if version_order(label, version) == 0), None)
        if op["state"] == "open":
            if issue is None:
                created.append(issues.create(f"Review same-version rebuild of zfs-utils {version}", op["body"]))
            else:
                if op["body"] not in (issue["body"] or ""):
                    issues.comment_once(issue["number"], op["body"])
                if issue["state"] != "open":
                    issues.write(issue["number"], state="open")
        elif issue is None:
            print(f"::warning::Could not locate the alert for zfs-utils {version} to close it.")
        elif issue["state"] == "open":
            issues.comment_once(issue["number"], op["note"])
            issues.write(issue["number"], state="closed", state_reason="completed")
    return created


if __name__ == "__main__":
    command, path, *args = sys.argv[1:]
    checkpoint_path = Path(path)
    checkpoint = json.loads(checkpoint_path.read_text())
    repo = os.environ["GITHUB_REPOSITORY"]
    if command == "prepare":
        result = prepare(repo, checkpoint, json.loads(Path(args[0]).read_text()))
        checkpoint_path.write_text(json.dumps(result, sort_keys=True))
    elif command == "deliver":
        receipts = checkpoint_path.with_name("created-issues.json")
        recent = json.loads(receipts.read_text()) if receipts.exists() else []
        created = deliver(Issues(repo), checkpoint, recent)
        if created:
            receipts.write_text(json.dumps(created))
    else:
        raise SystemExit(f"Unknown command {command}")
