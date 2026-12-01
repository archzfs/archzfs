import copy
import unittest

from unittest.mock import patch

from history import CHECKPOINT, restore, trusted
from notify import changes, deliver, prepare
from observe import snapshot


def reconcile(repo, store, previous, current):
    checkpoint = prepare(repo, previous, current)
    deliver(store, checkpoint)
    return checkpoint


class Store:
    def __init__(self):
        self.items = []

    def list(self):
        return copy.deepcopy(self.items)

    def write(self, number=None, **fields):
        if number is None:
            self.items.append(dict(number=len(self.items) + 1, state="open", **fields))
        else:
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
        higher_old = dict(old, version="2.4.4-10")
        checkpoint = reconcile("example/repo", store, checkpoint, higher_old)
        self.assertEqual(store.items[0]["state"], "open")
        higher_fixed = record("2.4.4-11", "libcrypto.so.4", new["manifest"]["paths"] + ["usr/bin/other"])
        reconcile("example/repo", store, checkpoint, higher_fixed)
        self.assertEqual(store.items[0]["state"], "closed")

    def test_interrupted_delivery_then_higher_version(self):
        store = Store()
        initial = prepare("repo", None, record("1-1", "a", []))
        saved = prepare("repo", initial, record("1-1", "b", []))
        deliver(store, saved)
        # Replay persisted intent after an interrupted job, then process the next observation.
        deliver(store, saved)
        fixed = prepare("repo", saved, record("1-2", "b", []))
        deliver(store, fixed)
        deliver(store, fixed)
        self.assertEqual([issue["state"] for issue in store.items], ["closed"])
        self.assertEqual(store.items[0]["body"].count("Verified the recorded"), 1)

    def test_equivalent_versions_and_successive_changes(self):
        store = Store()
        checkpoint = None
        for record_ in (record("1-1", "a", []), record("1-01", "b", []), record("1-1", "b", ["new"])):
            checkpoint = reconcile("repo", store, checkpoint, record_)
        self.assertEqual(len(store.items), 1)
        with self.assertRaisesRegex(ValueError, "backwards"):
            reconcile("repo", store, checkpoint, record("1-0", "b", ["new"]))
        checkpoint = reconcile("repo", store, checkpoint, record("1-2", "a", ["new"]))
        self.assertEqual(store.items[0]["state"], "open")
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
            artifact["expired"] = True
            with self.assertRaisesRegex(RuntimeError, "retained"):
                restore("repo", 1, "master", 11, 6, "tmp", False)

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
