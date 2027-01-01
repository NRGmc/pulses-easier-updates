"""开发者端：从本地实例导出（instance 模式）的流程测试。"""

import json
import tempfile
import threading
import unittest
import zipfile

import packread
import stubs
from pathlib import Path
from unittest import mock

from app.ui_web import dev as dev_mod
from recent_isolation import isolate_recent


class FakeBus:
    def __init__(self):
        self.logs = []
        self.progress_calls = []

    def log(self, message, level="INFO"):
        self.logs.append((level, message))

    def progress(self, kind, label, value):
        self.progress_calls.append((kind, label, value))

    def emit(self, *args, **kwargs):
        pass


class FakeController:
    def __init__(self):
        self.pushes = 0

    def push_state(self):
        self.pushes += 1


def build_instance(root: Path) -> None:
    (root / "mods").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "screenshots").mkdir()
    (root / "mods" / "a.jar").write_bytes(b"A" * 1024)
    (root / "config" / "x.toml").write_text("k=1\n", encoding="utf-8")
    (root / "screenshots" / "s.png").write_bytes(b"S" * 10)


class InstanceModeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-devi-"))
        # 导出成功会记住此包的导出范围（程序级 config.json）；
        # 不隔离就会把临时实例写进玩家的真实配置。
        self._restore_user = stubs.isolate_user_dirs(self.tmp)
        self.addCleanup(self._restore_user)
        isolate_recent(self, self.tmp)
        self.root = self.tmp / "Pack"
        self.root.mkdir()
        build_instance(self.root)
        self.ctrl = FakeController()
        self.bus = FakeBus()
        self.flow = dev_mod.DevFlow(self.ctrl, self.bus)
        self.flow.import_instance(str(self.root))

    def test_snapshot_shape(self):
        snap = self.flow.snapshot()
        self.assertEqual(snap["mode"], "instance")
        inst = snap["instance"]
        self.assertEqual(inst["name"], "Pack")
        self.assertEqual(inst["totals"]["files"], 2)
        self.assertEqual({r["name"] for r in inst["rows"]},
                         {"mods", "config"})
        self.assertEqual(snap["strategies"][0]["name"], "config")
        rows = {r["name"]: r for r in snap["strategies"]}
        self.assertIn("智能剔除", rows["config"]["strategies"])
        self.assertEqual(rows["config"]["current"], "智能剔除")

        self.assertTrue(snap["ruleOptions"])
        self.assertIn("hasCfKey", snap)

    def test_missing_root_file_can_be_selected(self):
        (self.root / "servers.dat").write_bytes(b"D" * 16)
        self.flow._rescan()
        rows = {r["name"]: r for r in self.flow.snapshot()["strategies"]}
        self.assertIn("servers.dat", rows)
        self.assertTrue(rows["servers.dat"]["excluded"])
        snap = self.flow.set_scope(["mods", "servers.dat"])
        rows = {r["name"]: r for r in snap["strategies"]}
        self.assertFalse(rows["servers.dat"]["excluded"])

    def test_set_scope_only_keeps_selected_and_estimates(self):
        snap = self.flow.set_scope(["config"])
        rows = {r["name"]: r for r in snap["strategies"]}
        self.assertTrue(rows["config"]["excluded"] is False)
        self.assertTrue(rows["mods"]["excluded"] is True)
        info = self.flow.estimate()
        self.assertGreater(info["files"], 0)
        self.assertLessEqual(info["pack_low"], info["pack_high"])

    def test_scan_respects_default_rules(self):
        # 顶层文件夹首次全选，但特殊选项独立，未选的截图不会加入扫描。
        snap = self.flow.snapshot()
        rows = {r["name"] for r in snap["instance"]["rows"]}
        self.assertNotIn("screenshots", rows)
        self.assertFalse(next(r for r in snap["strategies"]
                             if r["name"] == "screenshots")["excluded"])
        special = {s["key"]: s["checked"] for s in snap["specials"]}
        self.assertFalse(special["screenshots"])
        self.assertFalse(special.get("tacz-default-gun", False))

    def test_options_in_scope_for_pcl_completeness(self):
        (self.root / "options.txt").write_text("fov:0.5\n", encoding="utf-8")
        self.flow._rescan()
        names = list(self.flow.tops) + list(self.flow.root_files)
        self.assertIn("options.txt", names)

    def test_set_rule_rescans(self):
        self.flow.set_rule("screenshots", True)
        rows = {r["name"] for r in self.flow.snapshot()["strategies"]}
        self.assertIn("screenshots", rows)

    def test_set_rule_rejects_unknown(self):
        with self.assertRaises(dev_mod.DevError):
            self.flow.set_rule("nope", True)

    def test_pcl_version_metadata_not_in_scope(self):
        (self.root / f"{self.root.name}.json").write_text("{}", encoding="utf-8")
        (self.root / f"{self.root.name}.jar").write_bytes(b"PCL")
        self.flow._rescan()
        names = set(self.flow.tops) | set(self.flow.root_files)
        self.assertNotIn(f"{self.root.name}.json", names)
        self.assertNotIn(f"{self.root.name}.jar", names)

    def test_import_requires_modpack_dir(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(dev_mod.DevError):
            self.flow.import_instance(str(empty))
        with self.assertRaises(dev_mod.DevError):
            self.flow.import_instance(str(self.tmp / "missing"))

    def test_export_produces_pack(self):
        out = self.tmp / "out" / "pack.eapack"
        with mock.patch.object(dev_mod.inst_export.lookup, "resolve",
                               return_value={}):
            self.flow._worker_instance(out)
        self.assertEqual(self.flow.phase, "done")
        self.assertTrue(out.is_file())
        names = set(packread.names(out))
        index = json.loads(packread.read(out, "modrinth.index.json"))
        self.assertIn("overrides/mods/a.jar", names)
        self.assertEqual(index["files"], [])
        self.assertEqual(index["name"], "Pack")

    def test_export_uses_strategies_and_skips_excluded(self):
        self.flow.set_strategy("config", "智能剔除")
        self.flow.set_strategy("mods", excluded=True)
        out = self.tmp / "out2.eapack"
        with mock.patch.object(dev_mod.inst_export.lookup, "resolve",
                               return_value={}):
            self.flow._worker_instance(out)
        settings = json.loads(packread.read(out, "ea_settings.json"))
        names = set(packread.names(out))
        self.assertEqual(settings["recommended_strategies"],
                         {"config": "智能剔除", "screenshots": "替换重名"})
        self.assertFalse(any(n.startswith("overrides/mods/") for n in names))

    def test_excluded_root_file_is_not_packed(self):
        (self.root / "servers.dat").write_bytes(b"D" * 32)
        self.flow.set_rule("servers", True)
        self.flow.set_strategy("servers.dat", excluded=True)
        out = self.tmp / "out3.eapack"
        with mock.patch.object(dev_mod.inst_export.lookup, "resolve",
                               return_value={}):
            self.flow._worker_instance(out)
        names = set(packread.names(out))
        self.assertNotIn("overrides/servers.dat", names)

    def test_rules_change_adds_new_rows_to_scope(self):
        # 现在完整展示所有顶层条目；默认不勾选的以 excluded 标记
        rows = {r["name"]: r for r in self.flow.snapshot()["strategies"]}
        self.assertIn("screenshots", rows)
        self.flow.set_rule("screenshots", True)
        rows = {r["name"]: r for r in self.flow.snapshot()["strategies"]}
        self.assertFalse(rows["screenshots"]["excluded"])

    def test_tacz_default_gun_not_packed_by_default(self):
        root = self.tmp / "PackTacz"
        (root / "mods").mkdir(parents=True)
        (root / "config").mkdir()
        (root / "mods" / "a.jar").write_bytes(b"A" * 64)
        (root / "config" / "x.toml").write_text("k=1\n")
        (root / "tacz" / "tacz_default_gun").mkdir(parents=True)
        (root / "tacz" / "tacz_default_gun" / "GunPackInfo.json").write_text("{}")
        (root / "tacz" / "custom_pack").mkdir(parents=True)
        (root / "tacz" / "custom_pack" / "gun.json").write_text("G")
        self.flow.import_instance(str(root))

        out = self.tmp / "tacz-default.eapack"
        with mock.patch.object(dev_mod.inst_export.lookup, "resolve",
                               return_value={}):
            self.flow._worker_instance(out)
        names = set(packread.names(out))
        self.assertIn("overrides/tacz/custom_pack/gun.json", names)
        self.assertFalse(any("tacz_default_gun" in n for n in names))

        self.flow.set_rule("tacz-default-gun", True)
        out2 = self.tmp / "tacz-default-in.eapack"
        with mock.patch.object(dev_mod.inst_export.lookup, "resolve",
                               return_value={}):
            self.flow._worker_instance(out2)
        names2 = set(packread.names(out2))
        self.assertIn("overrides/tacz/tacz_default_gun/GunPackInfo.json", names2)
        self.assertIn("overrides/tacz/custom_pack/gun.json", names2)

    def test_double_export_rejected(self):
        import threading as _th
        gate = _th.Event()

        def slow(*args, **kwargs):
            gate.wait(3)
            return None

        out = self.tmp / "double.eapack"
        with mock.patch.object(dev_mod.inst_export, "export_from_instance",
                               side_effect=slow):
            self.flow.start_export(str(out))
            with self.assertRaises(dev_mod.DevError):
                self.flow.start_export(str(out))
            gate.set()
            self.flow._thread.join(5)

    def test_export_pushes_exporting_state(self):
        import threading as _th
        gate = _th.Event()

        def slow(*args, **kwargs):
            gate.wait(3)
            return None

        before = self.ctrl.pushes
        with mock.patch.object(dev_mod.inst_export, "export_from_instance",
                               side_effect=slow):
            self.flow.start_export(str(self.tmp / "p.eapack"))
            self.assertEqual(self.flow.phase, "exporting")
            self.assertGreater(self.ctrl.pushes, before)
            gate.set()
            self.flow._thread.join(5)

    def test_abort_cancels_export(self):
        import threading as _th
        started = _th.Event()
        gate = _th.Event()

        def slow(*args, cancel=None, **kwargs):
            started.set()
            gate.wait(3)
            if cancel is not None and cancel.is_set():
                return None
            return None

        out = self.tmp / "abort.eapack"
        with mock.patch.object(dev_mod.inst_export, "export_from_instance",
                               side_effect=slow):
            self.flow.start_export(str(out))
            started.wait(3)
            self.flow.abort()
            self.assertTrue(self.flow._cancel.is_set())
            gate.set()
            self.flow._thread.join(5)

    def test_cancel_marks_idle_not_error(self):
        import threading as _th
        started = _th.Event()
        gate = _th.Event()

        def slow(*args, cancel=None, **kwargs):
            started.set()
            gate.wait(3)
            cancel.set()
            return None

        out = self.tmp / "cancel.eapack"
        with mock.patch.object(dev_mod.inst_export, "export_from_instance",
                               side_effect=slow):
            self.flow.start_export(str(out))
            started.wait(3)
            gate.set()
            self.flow._thread.join(5)
        self.assertEqual(self.flow.phase, "idle")
        self.assertIsNone(self.flow.error)

    def test_clear_resets_mode(self):
        self.flow.clear()
        snap = self.flow.snapshot()
        self.assertEqual(snap["mode"], "zip")
        self.assertIsNone(snap["instance"])

    def test_late_cancel_does_not_remember_or_report_done(self):
        import threading
        from app.core import export_presets
        out = self.tmp / "late.eapack"
        self.flow._cancel = threading.Event()
        out.write_bytes(b"previous good package")
        def exporter(root, staged, **kw):
            staged.write_bytes(b"late")
            self.flow._cancel.set()
            return staged
        with mock.patch.object(dev_mod.inst_export, "export_from_instance",
                               side_effect=exporter):
            self.flow._worker_instance(out)
        self.assertEqual(self.flow.phase, "idle")
        self.assertEqual(out.read_bytes(), b"previous good package")
        self.assertIsNone(export_presets.get_memory(str(self.root)))

    def test_root_file_special_toggle_tracks_scope_without_including_siblings(self):
        (self.root / "optionsof.txt").write_text("fov", encoding="utf-8")
        (self.root / "optionsshaders.txt").write_text("shaders", encoding="utf-8")
        self.flow.import_instance(str(self.root))
        snap = self.flow.set_scope(["mods", "optionsof.txt"])
        specials = {x["key"]: x["checked"] for x in snap["specials"]}
        self.assertTrue(specials["optifine"])
        rules = self.flow._current_rules()
        self.assertTrue(dev_mod.rules_mod.should_keep("optionsof.txt", rules))
        self.assertFalse(dev_mod.rules_mod.should_keep("optionsshaders.txt", rules))
        snap = self.flow.set_scope(["mods"])
        self.assertFalse({x["key"]: x["checked"] for x in snap["specials"]}["optifine"])
        self.assertTrue(next(r for r in snap["strategies"]
                             if r["name"] == "optionsof.txt")["excluded"])

    def test_cancel_preserves_existing_output(self):
        out = self.tmp / "existing.eapack"
        out.write_bytes(b"previous good package")
        self.flow._cancel = threading.Event()
        def exporter(*a, **kw):
            self.flow._cancel.set()
            return None
        with mock.patch.object(dev_mod.inst_export, "export_from_instance",
                               side_effect=exporter):
            self.flow._worker_instance(out)
        self.assertEqual(self.flow.phase, "idle")
        self.assertEqual(out.read_bytes(), b"previous good package")


if __name__ == "__main__":
    unittest.main()
