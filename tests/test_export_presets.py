"""导出预设：文件级存储 + 名称校验（程序配置里，换会话还在）。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.core import database as db
from app.core import export_presets


class ExportPresetsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-presets-"))
        self._appcfg = mock.patch.object(db, "_APP_CFG",
                                         self.tmp / "config.json")
        self._appcfg.start()
        self.addCleanup(self._appcfg.stop)

    def payload(self, scope=("mods", "config")):
        return {
            "scope": list(scope),
            "strategies": {"mods": "完全匹配", "config": "智能剔除"},
            "rules": ["mods", "tacz", "tacz-default-gun"],
            "subs": [{"path": "saves/world", "checked": False,
                      "strategy": "跳过重名"}],
        }

    def test_save_list_get_delete(self):
        self.assertEqual(export_presets.names(), [])
        export_presets.save("我的预设", self.payload())
        self.assertEqual(export_presets.names(), ["我的预设"])
        data = export_presets.get("我的预设")
        self.assertEqual(data["scope"], ["mods", "config"])
        self.assertEqual(data["strategies"]["config"], "智能剔除")
        self.assertEqual(data["rules"], ["mods", "tacz", "tacz-default-gun"])
        self.assertEqual(data["subs"][0]["checked"], False)
        self.assertTrue(export_presets.delete("我的预设"))
        self.assertEqual(export_presets.names(), [])
        self.assertIsNone(export_presets.get("我的预设"))
        self.assertFalse(export_presets.delete("我的预设"))

    def test_names_are_trimmed_and_overwrite(self):
        export_presets.save("  预设 A  ", self.payload(("mods",)))
        self.assertEqual(export_presets.names(), ["预设 A"])
        export_presets.save("预设 A", self.payload(("config",)))
        self.assertEqual(export_presets.get("预设 A")["scope"], ["config"])
        self.assertEqual(export_presets.names(), ["预设 A"])

    def test_rejects_empty_and_too_long_names(self):
        with self.assertRaises(ValueError):
            export_presets.save("   ", self.payload())
        with self.assertRaises(ValueError):
            export_presets.save("x" * 41, self.payload())

    def test_saved_in_app_config(self):
        export_presets.save("p", self.payload())
        cfg = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        self.assertIn("p", cfg["export_presets"])

    def test_bad_payload_rejected(self):
        with self.assertRaises(ValueError):
            export_presets.save("p", {"scope": "mods"})
        with self.assertRaises(ValueError):
            export_presets.save("p", ["not", "a", "dict"])

    def test_failed_write_is_reported(self):
        with mock.patch.object(db, "_atomic_write_text", return_value=False):
            with self.assertRaises(OSError):
                export_presets.save("p", self.payload())
            with self.assertRaises(OSError):
                export_presets.save_memory(str(self.tmp), self.payload())

    def test_memory_is_detached_and_namespaced(self):
        export_presets.save("p", self.payload())
        export_presets.save_memory(str(self.tmp / "Pack"), self.payload())
        got = export_presets.get_memory(str(self.tmp / "Pack"))
        got["scope"].clear()
        self.assertEqual(export_presets.get_memory(str(self.tmp / "Pack"))["scope"],
                         ["mods", "config"])
        self.assertEqual(export_presets.names(), ["p"])
        self.assertIsNone(export_presets.get_memory(str(self.tmp / "Other")))

    def test_corrupt_config_is_not_clobbered(self):
        path = self.tmp / "config.json"
        path.write_text("{broken", encoding="utf-8")
        before = path.read_bytes()
        with self.assertRaises(OSError):
            export_presets.save("p", self.payload())
        with self.assertRaises(OSError):
            export_presets.save_memory(str(self.tmp), self.payload())
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(export_presets.names(), [])

    def test_malformed_memory_is_ignored_without_crashing(self):
        key = export_presets._memory_key(str(self.tmp / "Pack"))
        (self.tmp / "config.json").write_text(json.dumps({
            "export_memory": {key: {"scope": ["mods"], "subs": [None]}}}),
            encoding="utf-8")
        got = export_presets.get_memory(str(self.tmp / "Pack"))
        self.assertEqual(got["subs"], [])


if __name__ == "__main__":
    unittest.main()
