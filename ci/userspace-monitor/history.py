"""Find the most recent committed observation from this monitor on the default branch."""

import json
import os
from pathlib import Path
import subprocess


CHECKPOINT = "userspace-checkpoint-v1"


def pages(endpoint, key):
    page = 1
    while True:
        separator = "&" if "?" in endpoint else "?"
        url = f"{endpoint}{separator}per_page=100&page={page}"
        records = json.loads(subprocess.check_output(["gh", "api", url]))[key]
        yield from records
        if len(records) < 100:
            return
        page += 1


def trusted(run, repo_id, branch):
    return (run["event"] in {"workflow_run", "workflow_dispatch"}
            and run["head_branch"] == branch
            and run["repository"]["id"] == repo_id
            and (run.get("head_repository") or {}).get("id") == repo_id)


def restore(repo, repo_id, branch, run_id, run_number, directory, initialize):
    api = f"repos/{repo}/actions"
    # This endpoint scopes the history to the workflow registered by path.
    runs = pages(f"{api}/workflows/userspace-monitor.yml/runs?branch={branch}", "workflow_runs")
    for run in runs:
        if not trusted(run, repo_id, branch):
            continue
        artifacts = pages(f"{api}/runs/{run['id']}/artifacts?name={CHECKPOINT}", "artifacts")
        artifact = next((artifact for artifact in artifacts if artifact["name"] == CHECKPOINT), None)
        if not artifact and run["conclusion"] == "success":
            # A filtered completion can skip both jobs without ever writing a checkpoint.
            jobs = pages(f"{api}/runs/{run['id']}/jobs", "jobs")
            if not any(job["name"] == "notify" and job["conclusion"] == "success" for job in jobs):
                continue
        if artifact or run["conclusion"] == "success":
            if run["run_number"] > run_number:
                raise RuntimeError("A newer monitor run has finished. Use a fresh dispatch.")
            if artifact and not artifact["expired"]:
                if initialize and run["id"] != run_id:
                    raise RuntimeError("A retained checkpoint already exists. Dispatch again without initialize.")
                subprocess.run(["gh", "run", "download", str(run["id"]), "--repo", repo,
                                "--name", CHECKPOINT, "--dir", directory], check=True)
                if run["id"] == run_id:
                    return "retry"
                return "restored" if run["conclusion"] == "success" else "undelivered"
            # An expired/deleted checkpoint must not silently roll history back.
            break

    if not initialize:
        raise RuntimeError("No retained checkpoint. Review prior alerts, then dispatch with initialize enabled.")
    Path(directory, "checkpoint.json").write_text("null\n")
    return "initialized"


if __name__ == "__main__":
    env = os.environ
    result = restore(env["GITHUB_REPOSITORY"], int(env["GITHUB_REPOSITORY_ID"]), "master",
                     int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_NUMBER"]),
                     Path(env["RUNNER_TEMP"]), env["INITIALIZE"] == "true")
    with open(env["GITHUB_OUTPUT"], "a") as output:
        print(f"state={result}", file=output)
