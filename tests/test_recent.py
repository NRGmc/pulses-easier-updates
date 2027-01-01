"""快捷打开：完整发现、定位契约、排序、持久化、快照成本与历史隔离。"""

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import stubs

from app.core import pack_locator, pack_source, recent
from app.ui_web.controller import AppController
from app.ui_web.events import EventBus
from recent_isolation import isolate_recent


class RecentCase(unittest.TestCase):
    def setUp(self):
        # recent 返回真实路径；Windows TEMP 可能使用 8.3 短路径。
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-recent-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._restore_user = stubs.isolate_user_dirs(self.tmp)
        self.addCleanup(self._restore_user)
        isolate_recent(self, self.tmp)

    def pack(self, name, kind="modded", parent="versions"):
        path = self.tmp / parent / name
        path.mkdir(parents=True)
        if kind == "modded":
            (path / "mods").mkdir()
            (path / "config").mkdir()
        elif kind == "version":
            (path / (name + ".json")).write_text(json.dumps({"id": name}), encoding="utf-8")
        elif kind == "native":
            (path / "launcher-native.jar").write_bytes(b"jar")
        elif kind in ("mods", "config"):
            (path / kind).mkdir()
        return path

    def test_first_launch_has_no_records_or_fake_data(self):
        self.pack("Unopened")
        self.assertEqual(recent.load_recent(), [])
        self.assertEqual(AppController(EventBus())._recent_list(), [])
        self.assertFalse(recent._RECENT_FILE.exists())

    def test_discovery_only_lists_openable_instances(self):
        opened = self.pack("Opened")
        expected = {opened, self.pack("Vanilla", "version"), self.pack("Native", "native")}
        self.pack("ModsOnly", "mods")
        self.pack("ConfigOnly", "config")
        invalid = self.pack("EmptyJson", "empty")
        (invalid / "EmptyJson.json").write_text("{}")
        malformed = self.pack("Broken", "empty")
        (malformed / "Broken.json").write_text("{")
        self.pack(".Hidden")
        self.pack("PCL")
        (opened.parent / "UnopenedExport.zip").write_bytes(b"not an instance")
        self.assertEqual(set(recent.add_recent(opened)), expected)
        for path in recent.load_recent():
            self.assertEqual(pack_locator.locate_pack_root(path), path)
            ref = pack_source.classify(path)
            self.assertEqual(ref.kind, pack_source.KIND_INSTANCE)

    def test_large_versions_list_is_not_truncated(self):
        expected = {self.pack(f"Pack{i:03}") for i in range(225)}
        self.assertEqual(set(recent.add_recent(min(expected))), expected)
        self.assertEqual(len(json.loads(recent._RECENT_FILE.read_text())), 225)
        self.assertEqual(set(recent.load_recent()), expected)

    def test_mtime_order_not_open_order_and_stable_ties(self):
        a, b, c = [self.pack(n) for n in ("Alpha", "Beta", "Charlie")]
        os.utime(a, (100, 100))
        os.utime(b, (300, 300))
        os.utime(c, (300, 300))
        self.assertEqual(recent.add_recent(a), [b, c, a])
        self.assertEqual(recent.add_recent(a), [b, c, a])
        os.utime(a, (500, 500))
        self.assertEqual(recent.load_recent(), [a, b, c])
        rows = AppController(EventBus())._recent_list()
        self.assertEqual([r["mtime"] for r in rows], [500, 300, 300])

    def test_paths_are_canonical_deduplicated_and_missing_removed(self):
        path = self.pack("Pack")
        recent._save([path, path / ".." / path.name, self.tmp / "missing"])
        self.assertEqual(recent.add_recent(path), [path.resolve()])
        shutil.rmtree(path)
        self.assertEqual(recent.load_recent(), [])

    def test_snapshots_never_rediscover_siblings_and_clear_stays_empty(self):
        opened = self.pack("Opened")
        recent.add_recent(opened)
        later = self.pack("Later")
        with mock.patch.object(recent, "_version_siblings", side_effect=AssertionError("scan")):
            self.assertEqual(recent.load_recent(), [opened])
            self.assertEqual(len(AppController(EventBus())._recent_list()), 1)
        self.assertEqual(set(recent.add_recent(opened)), {opened, later})
        self.assertEqual(recent.remove_recent(later), [opened])
        self.assertEqual(recent.load_recent(), [opened])
        recent.clear_recent()
        self.assertEqual(recent.load_recent(), [])

    def test_snapshot_reuses_single_layer_check_until_directory_changes(self):
        opened = self.pack("Opened")
        with mock.patch.object(pack_locator, "is_modpack_dir", wraps=pack_locator.is_modpack_dir) as check:
            recent.add_recent(opened)
            self.assertEqual(check.call_count, 1)
            for _ in range(3):
                AppController(EventBus())._recent_list()
            self.assertEqual(check.call_count, 1)
            (opened / "config").rmdir()
            self.assertEqual(recent.load_recent(), [])
            self.assertEqual(check.call_count, 2)

    def test_json_edits_invalidate_cached_instance_shape(self):
        opened = self.pack("Vanilla", "version")
        recent.add_recent(opened)
        (opened / "Vanilla.json").write_text("{}")
        self.assertEqual(recent.load_recent(), [])

    def test_bad_history_is_empty_without_writing(self):
        recent._RECENT_FILE.parent.mkdir()
        for data in ("{", "{}", "null", '[null, false, 42, "", "missing"]'):
            recent._RECENT_FILE.write_text(data)
            self.assertEqual(recent.load_recent(), [])
            self.assertEqual(recent._RECENT_FILE.read_text(), data)

    def test_export_archive_history_is_preserved_for_developer(self):
        archive = self.tmp / "Imported.mrpack"
        archive.write_bytes(b"archive already validated by caller")
        self.assertEqual(recent.add_recent(archive), [archive])
        other = self.tmp / "wrong.txt"
        other.write_text("not an instance")
        self.assertEqual(recent.add_recent(other), [archive])

    def test_opening_archive_does_not_discover_nearby_instances(self):
        instance = self.pack("Unopened")
        archive = instance.parent / "Imported.mrpack"
        archive.write_bytes(b"previously validated")
        self.assertIsNone(recent.discover_versions_dir(archive))
        self.assertEqual(recent.add_recent(archive), [archive])

    def test_version_metadata_only_accepted_under_versions(self):
        ordinary = self.pack("Ordinary", "version", parent="elsewhere")
        self.assertFalse(pack_locator.is_modpack_dir(ordinary))
        impostor = self.pack("Impostor", "empty")
        (impostor / "mods").write_text("not a directory")
        (impostor / "config").write_text("not a directory")
        self.assertFalse(pack_locator.is_modpack_dir(impostor))

    def test_all_discovered_instances_open_in_player_and_developer(self):
        opened = self.pack("Opened")
        self.pack("FreshVanilla", "version")
        self.pack("Native", "native")
        paths = recent.add_recent(opened)
        self.ctl = AppController(EventBus())
        with mock.patch.object(self.ctl, "settings", return_value={}):
            for path in paths:
                self.ctl._role = "player"
                result = self.ctl.pick_pack(str(path))
                self.assertEqual(result["state"]["pack"]["path"], str(path))
                self.ctl._role = "developer"
                self.ctl.pick_pack(str(path))
                deadline = time.monotonic() + 10
                while self.ctl.dev.snapshot()["phase"] == "loading" and time.monotonic() < deadline:
                    time.sleep(0.01)
                snap = self.ctl.dev.snapshot()
                self.assertEqual(snap["phase"], "idle", snap.get("error"))
                self.assertEqual(snap["instance"]["root"], str(path))

    def test_isolation_never_reads_or_writes_outer_history(self):
        outer = self.tmp / "outer.json"
        outer.write_text('["user-owned-history"]')
        case = unittest.TestCase()
        with mock.patch.object(recent, "_RECENT_FILE", outer):
            isolate_recent(case, self.tmp / "inner")
            recent.add_recent(self.pack("OnlyInTest"))
            self.assertNotEqual(recent._RECENT_FILE, outer)
            case.doCleanups()
            self.assertEqual(recent._RECENT_FILE, outer)
        self.assertEqual(outer.read_text(), '["user-owned-history"]')


if __name__ == "__main__":
    unittest.main()
