#!/usr/bin/env python3
"""Prove WAL snapshot restore, verified zstd publication, deduplication,
lossless gzip transcoding, retention and missing NAS refusal."""
import gzip
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import types
import unittest
from unittest import mock

PATH = Path(__file__).resolve().parents[1] / "stacks/jocasta/files/jocasta-backup"
loader = importlib.machinery.SourceFileLoader("jocasta_backup", str(PATH))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
backup = importlib.util.module_from_spec(spec)
loader.exec_module(backup)

BODY = b"# Plan\r\nUnicode: \\xc3\\xa9\r\n"


def live_database(path):
    live = sqlite3.connect(path)
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("CREATE TABLE revisions(id TEXT, body BLOB)")
    live.execute("INSERT INTO revisions VALUES(?,?)", ("stable-id@7", BODY))
    live.commit()
    return live


def restore(packed, plain):
    with open(plain, "wb") as output:
        subprocess.run(["zstd", "-q", "-d", "-c", str(packed)], stdout=output, check=True)
    return sqlite3.connect(plain)


class BackupTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        lock = mock.patch.object(backup, "LOCK", str(self.root / "lock"))
        lock.start()
        self.addCleanup(lock.stop)

    def run_backup(self, live_path):
        args = types.SimpleNamespace(database=str(live_path), mount="/", destination=str(self.root / "nas"))
        with mock.patch.object(backup, "require_nas"):
            backup.backup(args, self.root / "nas")
        latest = json.loads((self.root / "nas" / backup.LATEST).read_text())
        return self.root / "nas" / latest["path"]

    def test_live_wal_restore_and_retention(self):
        live = live_database(self.root / "live.db")
        backup.snapshot(self.root / "live.db", self.root / "snapshot.db")
        expected = backup.digest(self.root / "snapshot.db")
        packed = backup.publish(self.root / "snapshot.db", self.root / "nas", "2026-09-16.sqlite3.zst", expected)
        restored = restore(packed, self.root / "restored.db")
        self.assertEqual(restored.execute("SELECT * FROM revisions").fetchone(), ("stable-id@7", BODY))
        self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(backup.digest(self.root / "restored.db"), expected)
        self.assertEqual(packed.stat().st_mode & 0o777, 0o600)
        # Retention counts both formats by timestamp name.
        for day in range(1, 16):
            suffix = ".sqlite3.gz" if day < 10 else ".sqlite3.zst"
            (self.root / ("nas/2026-08-%02d%s" % (day, suffix))).touch()
        backup.prune(self.root / "nas", 3)
        kept = sorted(p.name for p in backup.points(self.root / "nas"))
        self.assertEqual(kept, ["2026-08-14.sqlite3.zst", "2026-08-15.sqlite3.zst", "2026-09-16.sqlite3.zst"])
        self.assertFalse(list((self.root / "nas").glob("*.partial")))
        live.close()
        restored.close()

    def test_unchanged_snapshot_is_a_link_and_daily_shares_the_hour(self):
        live = live_database(self.root / "live.db")
        first = self.run_backup(self.root / "live.db")
        time.sleep(1.1)  # names have one-second resolution
        second = self.run_backup(self.root / "live.db")
        self.assertNotEqual(first, second)
        self.assertEqual(first.stat().st_ino, second.stat().st_ino)
        dailies = backup.points(self.root / "nas/daily")
        self.assertEqual(len(dailies), 1)
        self.assertEqual(dailies[0].stat().st_ino, first.stat().st_ino)
        live.execute("INSERT INTO revisions VALUES('stable-id@8', x'00')")
        live.commit()
        time.sleep(1.1)
        third = self.run_backup(self.root / "live.db")
        self.assertNotEqual(third.stat().st_ino, first.stat().st_ino)
        restored = restore(third, self.root / "restored.db")
        self.assertEqual(restored.execute("SELECT count(*) FROM revisions").fetchone(), (2,))
        restored.close()
        live.close()

    def test_link_source_must_restore_to_the_snapshot(self):
        live = live_database(self.root / "live.db")
        first = self.run_backup(self.root / "live.db")
        live.execute("INSERT INTO revisions VALUES('stable-id@8', x'00')")
        live.commit()
        backup.snapshot(self.root / "live.db", self.root / "probe.db")
        # An index that claims the old file holds the new state is not trusted.
        (self.root / "nas" / backup.LATEST).write_text(json.dumps(
            {"sha256": backup.digest(self.root / "probe.db"), "path": str(first.relative_to(self.root / "nas"))}))
        time.sleep(1.1)
        second = self.run_backup(self.root / "live.db")
        self.assertNotEqual(first.stat().st_ino, second.stat().st_ino)
        restored = restore(second, self.root / "restored.db")
        self.assertEqual(restored.execute("SELECT count(*) FROM revisions").fetchone(), (2,))
        restored.close()
        live.close()

    def test_unverified_compression_is_never_published(self):
        live = live_database(self.root / "live.db")
        backup.snapshot(self.root / "live.db", self.root / "snapshot.db")
        with mock.patch.object(backup, "unpacked_digest", return_value="0" * 64):
            with self.assertRaises(RuntimeError):
                backup.publish(self.root / "snapshot.db", self.root / "nas", "x.sqlite3.zst",
                               backup.digest(self.root / "snapshot.db"))
        self.assertEqual(list((self.root / "nas").iterdir()), [])
        live.close()

    def test_transcode_legacy_is_lossless_and_deduplicated(self):
        live = live_database(self.root / "live.db")
        states = []
        for n in range(2):
            backup.snapshot(self.root / "live.db", self.root / ("state%d.db" % n))
            states.append((self.root / ("state%d.db" % n)).read_bytes())
            live.execute("INSERT INTO revisions VALUES(?, ?)", ("later-%d" % n, BODY))
            live.commit()
        legacy = {"hourly/2026-11-01T000000Z": 0, "hourly/2026-11-01T010000Z": 0,
                  "hourly/2026-11-01T020000Z": 1, "daily/2026-11-01": 0}
        for name, state in legacy.items():
            path = self.root / "nas" / (name + ".sqlite3.gz")
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wb") as packed:
                packed.write(states[state])
            os.utime(path, (1_700_000_000, 1_700_000_000))
        with mock.patch.object(backup, "require_nas") as require_nas:
            backup.transcode_legacy(self.root / "nas", "/")
            # rechecked per file, before staging and before the point is visible
            self.assertEqual(require_nas.call_count, 2 * len(legacy))
            # Transcoding keeps every gzip file; removal waits for the twins to age.
            self.assertEqual(len(list((self.root / "nas").rglob("*.gz"))), len(legacy))
            backup.remove_transcoded(self.root / "nas", "/")
            self.assertEqual(len(list((self.root / "nas").rglob("*.gz"))), len(legacy))
            backup.remove_transcoded(self.root / "nas", "/", min_age=0)
        self.assertEqual(list((self.root / "nas").rglob("*.gz")), [])
        for name, state in legacy.items():
            path = self.root / "nas" / (name + ".sqlite3.zst")
            restore(path, self.root / "restored.db").close()
            self.assertEqual((self.root / "restored.db").read_bytes(), states[state], name)
        inode = lambda name: (self.root / "nas" / (name + ".sqlite3.zst")).stat().st_ino
        self.assertEqual(inode("hourly/2026-11-01T000000Z"), inode("hourly/2026-11-01T010000Z"))
        self.assertEqual(inode("hourly/2026-11-01T000000Z"), inode("daily/2026-11-01"))
        self.assertNotEqual(inode("hourly/2026-11-01T000000Z"), inode("hourly/2026-11-01T020000Z"))
        self.assertEqual((self.root / "nas/hourly/2026-11-01T020000Z.sqlite3.zst").stat().st_mtime, 1_700_000_000)
        live.close()

    def test_mount_lost_after_the_hour_writes_no_daily_point(self):
        live = live_database(self.root / "live.db")
        self.addCleanup(live.close)
        args = types.SimpleNamespace(database=str(self.root / "live.db"), mount="/",
                                     destination=str(self.root / "nas"))
        lost = [None, None, RuntimeError("NAS mount is missing")]
        with mock.patch.object(backup, "require_nas", side_effect=lost) as require_nas:
            with self.assertRaises(RuntimeError):
                backup.backup(args, self.root / "nas")
        self.assertEqual(require_nas.call_count, 3)
        self.assertEqual(len(list((self.root / "nas" / "hourly").glob("*.zst"))), 1)
        self.assertEqual(list((self.root / "nas" / "daily").glob("*")), [])

    def test_missing_mount_does_not_create_destination(self):
        destination = self.root / "absent/jocasta"
        with mock.patch.object(backup.subprocess, "run", return_value=mock.Mock(
                stdout='{"filesystems":[{"fstype":"ext4"}]}')):
            with self.assertRaises(RuntimeError):
                backup.require_nas(self.root, destination)
        self.assertFalse(destination.exists())

    def test_stale_recovery_point(self):
        with self.assertRaises(RuntimeError):
            backup.check_freshness(self.root)
        (self.root / "hourly").mkdir()
        taken = 1_789_000_000  # 2026-09-09T22:13:20Z
        name = time.strftime("%Y-%m-%dT%H%M%SZ", time.gmtime(taken))
        for suffix in backup.SUFFIXES:
            snapshot = self.root / "hourly" / (name + suffix)
            snapshot.touch()
            # Freshness follows the name: a shared inode's mtime is not evidence.
            os.utime(snapshot, (taken + 86400, taken + 86400))
            with mock.patch.object(backup.time, "time", return_value=taken + 7000):
                backup.check_freshness(self.root)
            with mock.patch.object(backup.time, "time", return_value=taken + 7201):
                with self.assertRaises(RuntimeError):
                    backup.check_freshness(self.root)
            snapshot.unlink()

    def test_publication_never_overwrites_a_different_point(self):
        live = live_database(self.root / "live.db")
        backup.snapshot(self.root / "live.db", self.root / "a.db")
        live.execute("INSERT INTO revisions VALUES('stable-id@8', x'00')")
        live.commit()
        backup.snapshot(self.root / "live.db", self.root / "b.db")
        a, b = backup.digest(self.root / "a.db"), backup.digest(self.root / "b.db")
        point = backup.publish(self.root / "a.db", self.root / "nas", "p.sqlite3.zst", a)
        inode = point.stat().st_ino
        # A retried publication of the same bytes is accepted.
        backup.publish(self.root / "a.db", self.root / "nas", "p.sqlite3.zst", a)
        with self.assertRaises(RuntimeError):
            backup.publish(self.root / "b.db", self.root / "nas", "p.sqlite3.zst", b)
        self.assertEqual(point.stat().st_ino, inode)
        self.assertEqual(backup.unpacked_digest(point), a)
        # A damaged link source is caught before the new name appears.
        damaged = self.root / "nas" / "damaged.sqlite3.zst"
        damaged.write_bytes(point.read_bytes()[:-8])
        with self.assertRaises(RuntimeError):
            backup.publish(self.root / "a.db", self.root / "nas", "q.sqlite3.zst", a, link_from=damaged)
        self.assertFalse((self.root / "nas" / "q.sqlite3.zst").exists())
        live.close()

    def test_prune_counts_an_interrupted_transcode_once(self):
        nas = self.root / "nas"
        nas.mkdir()
        for hour in range(5):
            (nas / ("2026-11-01T%02d0000Z.sqlite3.gz" % hour)).touch()
        (nas / "2026-11-01T000000Z.sqlite3.zst").touch()  # twin of the oldest
        backup.prune(nas, 5)
        self.assertEqual(len(backup.points(nas)), 6)
        backup.prune(nas, 4)
        self.assertEqual(sorted(p.name for p in backup.points(nas))[0], "2026-11-01T010000Z.sqlite3.gz")

    def test_outside_mount_refused(self):
        with self.assertRaises(RuntimeError):
            backup.require_nas("/mnt/backup", "/tmp/jocasta")


if __name__ == "__main__":
    unittest.main()
