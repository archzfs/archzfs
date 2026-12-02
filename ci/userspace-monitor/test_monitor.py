import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from unittest.mock import patch

from history import CHECKPOINT, restore, trusted
from notify import Issues, changes, deliver, prepare
from observe import snapshot


def reconcile(repo, store, previous, current):
    checkpoint = prepare(repo, previous, current)
    deliver(store, checkpoint)
    return checkpoint


class Store:
    def __init__(self):
        self.items = []
        self.comments = {}

    def list(self):
        return copy.deepcopy(self.items)

    def comment_once(self, number, body):
        comments = self.comments.setdefault(number, [])
        if body not in comments:
            comments.append(body)

    def create(self, title, body):
        number = len(self.items) + 1
        self.items.append(dict(number=number, state="open", title=title, body=body))
        return number

    def write(self, number, **fields):
        self.items[number-1].update(fields)


def record(version, library, paths):
    return {"version": version, "package": "zfs-utils-" + version, "sha256": "a" * 64,
            "release_id": 1, "observer": "2",
            "manifest": {"paths": paths, "needed": {"usr/lib/libzfs.so.7": [library]}}}


class MonitorTest(unittest.TestCase):
    def test_persistent_alert_and_resolution(self):
        old = record("2.4.4-3", "libcrypto.so.3", ["usr/lib/libzfs.so.7"])
        new = record("2.4.4-3", "libcrypto.so.4", ["usr/lib/libzfs.so.7"])
        store = Store()
        initial = reconcile("example/repo", store, None, old)
        checkpoint = reconcile("example/repo", store, initial, new)
        self.assertEqual(reconcile("example/repo", store, initial, new), checkpoint)
        checkpoint = reconcile("example/repo", store, checkpoint, new)
        self.assertEqual(len(store.items), 1)
        self.assertEqual(store.items[0]["state"], "open")
        self.assertIn("libcrypto.so.3 -> libcrypto.so.4", store.items[0]["body"])
        # An upstream version can replace the changed library and rename every path.
        upstream = record("2.4.5-1", "libcrypto.so.3", ["usr/lib/new/path"])
        upstream["manifest"]["needed"] = {"usr/lib/new/path": ["libcrypto.so.3"]}
        closed = reconcile("example/repo", store, checkpoint, upstream)
        self.assertEqual(store.items[0]["state"], "closed")
        self.assertEqual(closed["pending"], [])
        self.assertIn("Pacman now offers a higher version", store.comments[1][0])

    def test_legacy_checkpoint_with_an_older_unresolved_alert(self):
        current = record("2-1", "c", [])
        legacy = {"observation": current, "operations": [],
                  "pending": {"1-1": {"required": [["missing-path"]], "absent": []}}}
        saved = prepare("repo", legacy, current)
        self.assertEqual(saved["pending"], [])
        self.assertEqual([(op["state"], op["version"]) for op in saved["operations"]], [("closed", "1-1")])

    def test_failed_delivery_then_published_contents_revert(self):
        store = Store()
        old = record("1-1", "a", [])
        initial = prepare("repo", None, old)
        saved = prepare("repo", initial, record("1-1", "b", []))
        with patch.object(store, "create", side_effect=RuntimeError("API unavailable")):
            with self.assertRaisesRegex(RuntimeError, "API unavailable"):
                deliver(store, saved)
        reverted = prepare("repo", saved, old, undelivered=True)
        with patch.object(store, "list", return_value=[]) as listing:
            deliver(store, reverted)
            listing.assert_called_once()
        deliver(store, reverted)
        self.assertEqual(len(store.items), 1)
        self.assertIn("a -> b", store.items[0]["body"])
        self.assertEqual(len(store.comments[1]), 1)
        self.assertIn("b -> a", store.comments[1][0])

    def test_manually_closed_issue_receives_queued_resolution_evidence(self):
        store = Store()
        baseline = prepare("repo", None, record("1-1", "a", []))
        opened = reconcile("repo", store, baseline, record("1-1", "b", []))
        store.write(1, state="closed")
        changed = prepare("repo", opened, record("1-1", "c", []))
        closed = prepare("repo", changed, record("1-2", "d", []), undelivered=True)
        with patch.object(store, "write", wraps=store.write) as update:
            deliver(store, closed)
            deliver(store, closed)
            update.assert_not_called()
        self.assertEqual(store.comments[1], [changed["operations"][0]["body"], closed["operations"][-1]["note"]])

    def test_maintainer_edits_and_replay(self):
        store = Store()
        first = prepare("repo", None, record("1-1", "a", []))
        opened = reconcile("repo", store, first, record("1-1", "b", []))
        body = "Maintainer note.\r\n" + store.items[0]["body"].replace("\n", "\r\n")
        store.items[0]["body"] = body
        update = prepare("repo", opened, record("1-1", "c", []))
        deliver(store, update)
        deliver(store, update)
        closed = prepare("repo", update, record("1-2", "d", []))
        # Close comment succeeded, but the state update failed. Retry both.
        with patch.object(store, "write", side_effect=RuntimeError("API unavailable")):
            with self.assertRaisesRegex(RuntimeError, "API unavailable"):
                deliver(store, closed)
        deliver(store, closed)
        self.assertEqual(len(store.items), 1)
        self.assertEqual(store.items[0]["body"], body)
        self.assertEqual(store.items[0]["state"], "closed")
        self.assertEqual(len(store.comments[1]), 2)

    def test_comment_retry_ignores_deleted_authors(self):
        comments = b'[ [{"user":null,"body":"other"},{"user":{"login":"github-actions[bot]"},"body":"seen"}] ]'
        with patch("notify.subprocess.check_output", return_value=comments), patch("notify.subprocess.run") as post:
            Issues("repo").comment_once(1, "seen")
            post.assert_not_called()

    def test_failed_close_does_not_hide_next_versions_rebuild(self):
        store = Store()
        baseline = reconcile("repo", store, None, record("1-1", "x", []))
        opened = reconcile("repo", store, baseline, record("1-1", "y", []))
        original = record("1-2", "a", [])
        closing = prepare("repo", opened, original)
        with patch.object(store, "write", side_effect=RuntimeError("PATCH failed")):
            with self.assertRaisesRegex(RuntimeError, "PATCH failed"):
                deliver(store, closing)
            changed = prepare("repo", closing, record("1-2", "b", []), undelivered=True)
            with self.assertRaisesRegex(RuntimeError, "PATCH failed"):
                deliver(store, changed)
        recovered = prepare("repo", changed, original, undelivered=True)
        self.assertEqual([(op["version"], op["state"]) for op in recovered["operations"]],
                         [("1-1", "closed"), ("1-2", "open"), ("1-2", "open")])
        deliver(store, recovered)
        self.assertEqual([issue["state"] for issue in store.items], ["closed", "open"])
        self.assertIn("a -> b", store.items[1]["body"])
        self.assertIn("b -> a", store.comments[2][0])
        self.assertEqual(prepare("repo", recovered, original)["operations"], [])

    def test_rollback_leaves_undelivered_checkpoint_available(self):
        baseline = prepare("repo", None, record("1-2", "a", []))
        saved = prepare("repo", baseline, record("1-2", "b", []))
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory, "checkpoint.json")
            observation = Path(directory, "current.json")
            original = json.dumps(saved).encode()
            checkpoint.write_bytes(original)
            observation.write_text(json.dumps(record("1-1", "a", [])))
            result = subprocess.run([sys.executable, Path(__file__).with_name("notify.py"), "prepare",
                                     checkpoint, observation, "undelivered"], capture_output=True,
                                    text=True, env=dict(os.environ, GITHUB_REPOSITORY="repo"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("went backwards", result.stderr)
            self.assertEqual(checkpoint.read_bytes(), original)

    def test_retry_after_partially_delivered_open_and_close(self):
        store = Store()
        baseline = prepare("repo", None, record("1-1", "a", []))
        opening = prepare("repo", baseline, record("1-1", "b", []))
        closing = prepare("repo", opening, record("1-2", "a", []), undelivered=True)
        batch = prepare("repo", closing, record("1-2", "b", []), undelivered=True)
        create = store.create

        def fail_second_create(title, body):
            if title.endswith("1-2"):
                raise RuntimeError("POST failed")
            return create(title, body)

        with patch.object(store, "create", side_effect=fail_second_create):
            with self.assertRaisesRegex(RuntimeError, "POST failed"):
                deliver(store, batch)
        self.assertEqual([issue["state"] for issue in store.items], ["closed"])
        with patch.object(store, "write", wraps=store.write) as update:
            deliver(store, batch)
            update.assert_not_called()
        self.assertEqual([issue["state"] for issue in store.items], ["closed", "open"])
        self.assertEqual(len(store.comments[1]), 1)

    def test_missing_issue_does_not_block_next_alert(self):
        store = Store()
        initial = prepare("repo", None, record("1-1", "a", []))
        saved = reconcile("repo", store, initial, record("1-1", "b", []))
        store.items.clear()
        higher = prepare("repo", saved, record("2-1", "c", []))
        with patch("builtins.print") as warning:
            deliver(store, higher)
            warning.assert_called_once()
        reconcile("repo", store, higher, record("2-1", "d", []))
        self.assertEqual(store.items[0]["state"], "open")
        self.assertIn("2-1", store.items[0]["title"])

    def test_equivalent_versions_and_successive_changes(self):
        store = Store()
        checkpoint = None
        for record_ in (record("1-1", "a", []), record("1-01", "b", []), record("1-1", "b", ["new"])):
            checkpoint = reconcile("repo", store, checkpoint, record_)
        self.assertEqual(len(store.items), 1)
        with self.assertRaisesRegex(ValueError, "backwards"):
            reconcile("repo", store, checkpoint, record("1-0", "b", ["new"]))
        checkpoint = reconcile("repo", store, checkpoint, record("1-2", "a", ["new"]))
        self.assertEqual(store.items[0]["state"], "closed")
        reconcile("repo", store, checkpoint, record("1-3", "b", ["new", "other"]))
        self.assertEqual(store.items[0]["state"], "closed")

    def test_only_default_branch_monitor_events_can_supply_a_checkpoint(self):
        run = {"event": "workflow_run", "repository": {"id": 1}, "head_repository": {"id": 1}, "head_branch": "master"}
        self.assertTrue(trusted(run, 1, "master"))
        for changes_ in ({"event": "pull_request"}, {"head_repository": {"id": 2}}, {"head_branch": "other"}):
            self.assertFalse(trusted(dict(run, **changes_), 1, "master"))

    def test_checkpoint_retained_across_reruns(self):
        run = {"event": "workflow_dispatch", "repository": {"id": 1}, "head_repository": {"id": 1},
               "head_branch": "master", "id": 10, "run_number": 5, "conclusion": None}
        artifact = {"name": CHECKPOINT, "expired": False}
        def read_pages(endpoint, key):
            return iter([run] if key == "workflow_runs" else [artifact])
        with patch("history.pages", read_pages), patch("history.subprocess.run") as download:
            self.assertEqual(restore("repo", 1, "master", 10, 5, "tmp", False), "retry")
            download.assert_called_once()
            self.assertEqual(restore("repo", 1, "master", 11, 6, "tmp", False), "undelivered")
            with self.assertRaisesRegex(RuntimeError, "newer"):
                restore("repo", 1, "master", 9, 4, "tmp", False)
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                restore("repo", 1, "master", 11, 6, "tmp", True)
            artifact["expired"] = True
            with self.assertRaisesRegex(RuntimeError, "retained"):
                restore("repo", 1, "master", 11, 6, "tmp", False)

    def test_skipped_workflow_does_not_hide_retained_checkpoint(self):
        def run(id):
            return {"event": "workflow_run", "repository": {"id": 1}, "head_repository": {"id": 1},
                    "head_branch": "master", "id": id, "run_number": id, "conclusion": "success"}
        def read_pages(endpoint, key):
            if key == "workflow_runs":
                return iter([run(5), run(4)])
            if key == "jobs":
                return iter([{"name": "notify", "conclusion": "skipped"}])
            return iter([] if "/5/" in endpoint else [{"name": CHECKPOINT, "expired": False}])
        with patch("history.pages", read_pages), patch("history.subprocess.run"):
            self.assertEqual(restore("repo", 1, "master", 6, 6, "tmp", False), "restored")

    def test_python_relocation_and_metadata_churn(self):
        old = record("1-1", "libc.so.6", ["usr/lib/python3.13/site-packages/zfs.py"])
        new = record("1-1", "libc.so.6", ["usr/lib/python3.14/site-packages/zfs.py"])
        delta = changes(old["manifest"], new["manifest"])
        self.assertEqual(len(delta), 2)
        self.assertTrue(any("python3.14" in row for row in delta))
        store = Store()
        checkpoint = reconcile("example/repo", store, None, new)
        reconcile("example/repo", store, checkpoint, dict(new, sha256="b" * 64))
        self.assertEqual(store.items, [])

    def test_reject_bad_database_signature_before_package_access(self):
        read = []
        def download(asset, path):
            read.append(path.name)
            path.write_bytes(b"fixture")
        def verify(signature, path):
            raise ValueError("Invalid fixture signature")
        release = {"assets": [{"name": n} for n in ("archzfs.db.tar.xz", "archzfs.db.tar.xz.sig")]}
        with self.assertRaisesRegex(ValueError, "Invalid fixture signature"):
            snapshot(release, download, verify)
        self.assertEqual(read, ["archzfs.db.tar.xz", "archzfs.db.tar.xz.sig"])


if __name__ == "__main__":
    unittest.main()
