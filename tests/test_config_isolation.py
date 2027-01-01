"""用户配置隔离：测试里的写入不能碰到真实 config.json 的字节。"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import stubs

from app.core import database as db
from app.core import export_presets


class ConfigIsolationCase(unittest.TestCase):
    def test_isolated_writes_leave_real_config_bytes_unchanged(self):
        with tempfile.TemporaryDirectory(prefix="pe-home-") as home, \
                tempfile.TemporaryDirectory(prefix="pe-sandbox-") as sandbox:
            real_cfg = Path(home) / ".pulses_easier" / "config.json"
            real_cfg.parent.mkdir(parents=True)
            original = b'{"db_path": "/player/db", "ui_mode": "web"}\n'
            real_cfg.write_bytes(original)

            # 用一个临时文件扮演用户的真实配置，绝不读取真实 HOME。
            outer = mock.patch.multiple(
                db, _APP_DIR=real_cfg.parent, _APP_CFG=real_cfg)
            outer.start()
            try:
                restore = stubs.isolate_user_dirs(sandbox)
                try:
                    self.assertNotEqual(db._APP_CFG.resolve(), real_cfg.resolve())
                    sandbox_db = Path(sandbox) / "db"
                    db.create_database(sandbox_db)
                    db.set_db_path(sandbox_db)
                    db.set_ui_mode("tk")
                    export_presets.save_memory(
                        str(Path(sandbox) / "pack"),
                        {"scope": ["mods"], "strategies": {}})
                    self.assertEqual(real_cfg.read_bytes(), original)
                finally:
                    restore()
                self.assertEqual(db._APP_CFG.resolve(), real_cfg.resolve())
            finally:
                outer.stop()
            self.assertEqual(real_cfg.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
