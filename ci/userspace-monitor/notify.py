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

    def list(self):
        pages = subprocess.check_output(["gh", "api", "--paginate", "--slurp",
                                         self.endpoint + "?state=all&creator=github-actions%5Bbot%5D&per_page=100"])
        return [issue for page in json.loads(pages) for issue in page
                if "pull_request" not in issue and issue["user"]["login"] == "github-actions[bot]"]

    def write(self, number=None, **fields):
        endpoint = self.endpoint if number is None else f"{self.endpoint}/{number}"
        subprocess.run(["gh", "api", "--silent", "--method", "POST" if number is None else "PATCH",
                        endpoint, "--input", "-"], input=json.dumps(fields), text=True, check=True)


MARKER = re.compile(r"^<!-- archzfs-userspace-v1 (\S+) -->$")


def facts(manifest):
    """Represent path presence and direct ELF requirements as individual facts."""
    paths = {(path,) for path in manifest["paths"]}
    libraries = {(path, library) for path, libraries in manifest["needed"].items() for library in libraries}
    return paths | libraries


def describe(repo, record):
    return (f"`{record['package']}`, SHA-256 `{record['sha256']}`, release ID {record['release_id']} "
            f"([monitor run](https://github.com/{repo}/actions/runs/{record['observer']}))")


def prepare(repo, checkpoint, current):
    previous = checkpoint["observation"] if checkpoint else None
    pending = dict(checkpoint["pending"]) if checkpoint else {}
    version = current["version"]
    order = version_order(version, previous["version"]) if previous else 1
    if order < 0:
        raise ValueError("Published utilities version went backwards. Retaining the verified baseline.")

    current_facts = facts(current["manifest"])
    delta = changes(previous["manifest"], current["manifest"]) if order == 0 else []
    operations = []
    if delta:
        label = next((v for v in pending if version_order(v, version) == 0), version)
        changed = facts(previous["manifest"]) ^ current_facts
        for values in pending.get(label, {}).values():
            changed.update(map(tuple, values))
        pending[label] = {"required": sorted(changed & current_facts),
                          "absent": sorted(changed - current_facts)}
        evidence = "\n".join(delta)
        if len(evidence) > 16000:
            evidence = evidence[:16000] + "\n… (full manifests are in the workflow artifacts)"
        body = (f"<!-- archzfs-userspace-v1 {label} -->\nThe published `zfs-utils {version}` changed under its "
                "existing pacman version. Review whether installed clients need a higher package release.\n\n"
                f"Previous observation: {describe(repo, previous)}\n\nCurrent observation: {describe(repo, current)}"
                f"\n\nLatest changed paths and ELF requirements:\n\n```text\n{evidence}\n```")
        operations.append({"version": label, "state": "open", "body": body})

    for label, expected in list(pending.items()):
        if (version_order(version, label) > 0 and current_facts.issuperset(map(tuple, expected["required"]))
                and current_facts.isdisjoint(map(tuple, expected["absent"]))):
            note = f"Verified the recorded path and ELF requirement changes in {describe(repo, current)}."
            operations.append({"version": label, "state": "closed", "note": note})
            del pending[label]
    return {"observation": current, "pending": pending, "operations": operations}


def deliver(issues, checkpoint):
    if not checkpoint["operations"]:
        return
    tracked = []
    for issue in issues.list():
        marker = MARKER.fullmatch((issue["body"] or "").partition("\n")[0])
        if marker:
            tracked.append((marker[1], issue))
    for op in checkpoint["operations"]:
        version = op["version"]
        issue = next((item for label, item in tracked if version_order(label, version) == 0), None)
        if op["state"] == "open":
            if issue is None:
                issues.write(title=f"Review same-version rebuild of zfs-utils {version}", body=op["body"])
            elif issue["state"] != "open" or issue["body"] != op["body"]:
                issues.write(issue["number"], state="open", body=op["body"])
        elif issue is None:
            raise RuntimeError(f"Cannot locate the recorded issue for zfs-utils {version}")
        elif issue["state"] == "open":
            issues.write(issue["number"], state="closed", state_reason="completed", body=issue["body"]+"\n\n"+op["note"])


if __name__ == "__main__":
    command, path, *args = sys.argv[1:]
    checkpoint_path = Path(path)
    checkpoint = json.loads(checkpoint_path.read_text())
    repo = os.environ["GITHUB_REPOSITORY"]
    if command == "prepare":
        result = prepare(repo, checkpoint, json.loads(Path(args[0]).read_text()))
        checkpoint_path.write_text(json.dumps(result, sort_keys=True))
    elif command == "deliver":
        deliver(Issues(repo), checkpoint)
    else:
        raise SystemExit(f"Unknown command {command}")
