"""快捷打开记录：显式打开后发现 versions 兄弟实例，按根目录 mtime 倒序。

不预置示例、不搜索磁盘、不截断记录。兄弟发现仅在 add_recent 时执行，
普通快照只读取已记录路径；再次打开实例可发现新加入的兄弟。
"""

import json
import os
import tempfile
import threading
from functools import lru_cache
from pathlib import Path

from . import pack_locator

_CONFIG_DIR = Path.home() / ".pulses_easier"
_RECENT_FILE = _CONFIG_DIR / "recent.json"
_LOCK = threading.RLock()
_SKIP_NAMES = frozenset({
    ".git", "__pycache__", "node_modules", "pcl", "logs", "cache",
})


def _norm(path: Path) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _looks_like_pack(path: Path) -> bool:
    """发现和打开共用单层判据；不把仅有 mods/config 的普通目录加入。"""
    return (not path.name.startswith(".")
            and path.name.lower() not in _SKIP_NAMES
            and pack_locator.is_modpack_dir(path))


def discover_versions_dir(pack_root: Path) -> Path | None:
    """仅从显式打开的 versions/<实例> 推导兄弟目录，不向外猜测。"""
    path = Path(pack_root).expanduser()
    parent = path.parent
    return parent if (parent.name.lower() == "versions"
                      and path.is_dir()) else None


def _version_siblings(pack_root: Path) -> list[Path]:
    versions = discover_versions_dir(pack_root)
    if versions is None:
        return []
    try:
        return [entry for entry in versions.iterdir()
                if not entry.name.startswith(".")
                and entry.name.lower() not in _SKIP_NAMES
                and entry.is_dir()]
    except OSError:
        return []


def version_siblings(pack_root: Path) -> list[Path]:
    """兼容入口：返回全部可定位的兄弟，含自身，按根目录修改时间倒序。"""
    return _valid_entries(_version_siblings(pack_root))


@lru_cache(maxsize=4096)
def _cached_pack_check(path: str, stamp: tuple) -> bool:
    # 根目录内容变化会改变目录时间；JSON 内容改写由额外的文件时间戳失效。
    # 缓存的是判定，不缓存返回列表，不会截断实例数。
    return pack_locator.is_modpack_dir(Path(path))


def _valid_rows(items: list[Path]) -> list[tuple[Path, float]]:
    rows: list[tuple[Path, float]] = []
    seen: set[str] = set()
    for item in items:
        try:
            path = Path(item).expanduser().resolve()
            key = _norm(path)
            if key in seen:
                continue
            seen.add(key)
            stat = path.stat()
            if path.is_dir():
                stamp = (stat.st_mtime_ns, stat.st_ctime_ns)
                if path.parent.name.lower() == "versions":
                    try:
                        meta = (path / (path.name + ".json")).stat()
                        stamp += (meta.st_mtime_ns, meta.st_ctime_ns, meta.st_size)
                    except OSError:
                        pass
                if not _cached_pack_check(key, stamp):
                    continue
            elif not path.is_file() or path.suffix.lower() not in (".zip", ".mrpack"):
                continue
            # ZIP/mrpack 历史仍保留，玩家端隐藏，开发者端可重新导入。
            rows.append((path, stat.st_mtime))
        except (OSError, RuntimeError, ValueError):
            continue
    rows.sort(key=lambda row: (-row[1], row[0].name.casefold(), str(row[0])))
    return rows


def _valid_entries(items: list[Path]) -> list[Path]:
    return [path for path, _ in _valid_rows(items)]


def _read_paths() -> list[Path]:
    try:
        data = json.loads(_RECENT_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [Path(p) for p in data if isinstance(p, str) and p.strip()]
    except (OSError, ValueError, UnicodeError):
        pass
    return []


def recent_entries() -> list[tuple[Path, float]]:
    """给 Web 快照复用校验时取得的 mtime，避免第二遍 stat。"""
    with _LOCK:
        return _valid_rows(_read_paths())


def load_recent() -> list[Path]:
    """兼容 API：过滤已失效路径，按根目录修改时间排序，不扫描 versions。"""
    return [path for path, _ in recent_entries()]


def _save(paths: list[Path]):
    tmp = None
    try:
        _RECENT_FILE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=_RECENT_FILE.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump([str(p) for p in paths], f, ensure_ascii=False, indent=2)
        os.replace(tmp, _RECENT_FILE)
    except OSError:
        pass
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def add_recent(pack_root: Path) -> list[Path]:
    """显式打开后合并所有可定位兄弟；单次去重、校验、排序，原子保存。"""
    with _LOCK:
        pack_root = Path(pack_root).expanduser()
        items = _valid_entries(_read_paths() + [pack_root] + _version_siblings(pack_root))
        _save(items)
        return items


def remove_recent(pack_root: Path) -> list[Path]:
    """只移除这一条；快照不会自动把兄弟重新加回来。"""
    with _LOCK:
        key = _norm(pack_root)
        items = [p for p in load_recent() if _norm(p) != key]
        _save(items)
        return items


def clear_recent():
    """清空记录；快照或重启不会重新发现，直到用户再次打开实例。"""
    with _LOCK:
        _save([])
