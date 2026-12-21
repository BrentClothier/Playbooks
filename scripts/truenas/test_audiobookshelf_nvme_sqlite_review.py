"""Offline tests; never open a live NAS database."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import audiobookshelf_nvme_sqlite_review as review

SNAP = "before-nvme-abs-20261220T220000123456Z"


class SnapshotReviewTests(unittest.TestCase):
    def test_strict_snapshot_name(self):
        self.assertEqual(review.snapshot_name(SNAP), SNAP)
        for value in ("../config", "auto-2026-12-20_04-15", SNAP + "/bad", None):
            with self.assertRaises(ValueError):
                review.snapshot_name(value)

    def test_roots_fail_closed(self):
        for mismatch in ("guid", "written", "mount", "latest", "readonly"):
            def capture(args):
                dataset = review.DATASETS[1] if review.DATASETS[1] in " ".join(args) else review.DATASETS[0]
                ident = dataset + "@" + SNAP
                if args[0].endswith("findmnt"):
                    if args[-1] == "SOURCE,FSTYPE":
                        return dataset + " zfs"
                    return ident + (" zfs rw" if mismatch == "mount" else " zfs ro,relatime")
                if args[1] == "list":
                    return ident if mismatch != "latest" else ident + "\n" + dataset + "@later"
                if "written@" + SNAP in args:
                    return "1" if mismatch == "written" else "0"
                return "12" if mismatch == "guid" and dataset == review.DATASETS[1] else "11"
            with patch.object(review, "capture", side_effect=capture), \
                 patch.object(Path, "resolve", lambda self, **kw: self), \
                 patch.object(Path, "lstat"), \
                 patch.object(review.os, "statvfs", return_value=SimpleNamespace(
                     f_flag=0 if mismatch == "readonly" else review.os.ST_RDONLY)):
                with self.assertRaises(ValueError):
                    review.snapshot_roots(SNAP)

    def test_exact_readonly_matching_mounts(self):
        def capture(args):
            dataset = review.DATASETS[1] if review.DATASETS[1] in " ".join(args) else review.DATASETS[0]
            ident = dataset + "@" + SNAP
            if args[0].endswith("findmnt"):
                return dataset + " zfs" if args[-1] == "SOURCE,FSTYPE" else ident + " zfs ro,relatime"
            if args[1] == "list":
                return ident
            return "0" if "written@" + SNAP in args else "11"
        with patch.object(review, "capture", side_effect=capture), \
             patch.object(Path, "resolve", lambda self, **kw: self), patch.object(Path, "lstat"), \
             patch.object(review.os, "statvfs", return_value=SimpleNamespace(f_flag=review.os.ST_RDONLY)):
            roots, guids = review.snapshot_roots(SNAP)
            self.assertEqual(guids, ("11", "11"))
            self.assertEqual(roots[0].name, SNAP)

    def test_scratch_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with sqlite3.connect(path / review.DB) as con:
                con.execute("CREATE TABLE sample (id INTEGER)")
            review.integrity(path)


if __name__ == "__main__":
    unittest.main()
