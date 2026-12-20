"""导出产物在资源管理器里显示：命令构造与失败兜底。

玩家导出后要"拿到文件"，只给一行路径不够。Windows 用 `explorer /select,`
选中产物本身；这里钉住命令形状（引号/空格/中文路径不能拼坏）与失败路径
（打不开资源管理器不能把导出判成失败）。
"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.utils import files as files_mod


class RevealCommandCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-reveal-"))
        self.file = self.tmp / "Demo 更新 包.eapack"
        self.file.write_bytes(b"PK")

    def test_windows_selects_the_file_itself(self):
        with mock.patch.object(files_mod, "_reveal_platform", lambda: "win"), \
                mock.patch.object(subprocess, "Popen") as popen:
            ok = files_mod.reveal_in_file_manager(self.file)
        self.assertTrue(ok)
        argv = popen.call_args[0][0]
        # 只给路径加引号："/select,C:\a b\x" 整段加引号会被 explorer 当成
        # 未知参数，打开默认文件夹而不是产物所在目录。
        self.assertEqual(argv, f'explorer /select,"{self.file}"')
        self.assertIsInstance(argv, str, "命令行形状要能被 explorer 正确解析")
        self.assertFalse(popen.call_args.kwargs.get("shell"),
                         "绝不能走 shell=True（路径可能含 & / 空格）")

    def test_macos_uses_open_reveal(self):
        with mock.patch.object(files_mod, "_reveal_platform", lambda: "mac"), \
                mock.patch.object(subprocess, "Popen") as popen:
            ok = files_mod.reveal_in_file_manager(self.file)
        self.assertTrue(ok)
        self.assertEqual(popen.call_args[0][0], ["open", "-R", str(self.file)])

    def test_linux_opens_parent_folder(self):
        with mock.patch.object(files_mod, "_reveal_platform", lambda: "other"), \
                mock.patch.object(subprocess, "Popen") as popen:
            ok = files_mod.reveal_in_file_manager(self.file)
        self.assertTrue(ok)
        self.assertEqual(popen.call_args[0][0], ["xdg-open", str(self.tmp)])

    def test_missing_path_is_not_an_error(self):
        with mock.patch.object(subprocess, "Popen") as popen:
            ok = files_mod.reveal_in_file_manager(self.tmp / "gone.eapack")
        self.assertFalse(ok)
        popen.assert_not_called()

    def test_launcher_failure_is_swallowed(self):
        with mock.patch.object(files_mod, "_reveal_platform", lambda: "other"), \
                mock.patch.object(subprocess, "Popen", side_effect=OSError("no xdg")):
            ok = files_mod.reveal_in_file_manager(self.file)
        self.assertFalse(ok, "打不开文件管理器不能抛给调用方")


if __name__ == "__main__":
    unittest.main()
