"""unittest / pytest 共用的快捷打开历史隔离，不依赖 GUI 桩或测试运行器。"""

from pathlib import Path
import threading
from unittest import mock

from app.core import recent


def isolate_recent(case, tmpdir):
    """在用例自己的临时目录写历史；先等后台打开线程退出，再恢复用户路径。"""
    root = Path(tmpdir) / "recent-state"
    existing_threads = set(threading.enumerate())
    patch = mock.patch.multiple(recent, _CONFIG_DIR=root,
                                _RECENT_FILE=root / "recent.json")
    patch.start()
    recent._cached_pack_check.cache_clear()

    def restore():
        # dev.open 的识别线程不保存在 DevFlow._thread（后者仅用于导出）。
        # 包括后来居上时仍在收尾的旧识别线程，不能只看 phase=idle。
        for thread in threading.enumerate():
            if thread not in existing_threads and thread.name == "dev-open":
                thread.join(30)
                if thread.is_alive():
                    raise AssertionError("后台识别线程未退出，拒绝恢复真实历史路径")
        for owner_name in ("ctl", "flow"):
            owner = getattr(case, owner_name, None)
            flow = getattr(owner, "dev", owner)
            thread = getattr(flow, "_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(30)
                if thread.is_alive():
                    raise AssertionError("后台打开线程未退出，拒绝恢复真实历史路径")
        recent._cached_pack_check.cache_clear()
        patch.stop()

    case.addCleanup(restore)
