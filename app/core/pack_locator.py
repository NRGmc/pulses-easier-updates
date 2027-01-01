"""
pack_locator.py — 整合包定位
------------------------------------------------
从任意文件/文件夹路径向上查找整合包根目录。

判定规则（满足任一）：
  1. 目录内同时存在 mods 和 config 两个文件夹
  2. 目录内存在以 -native 结尾的 .jar 文件
  3. versions/<实例>/ 下存在有效的同名版本 JSON（尚未生成 mods/config 也可定位）

异常情况返回 None，并通过 LocateResult 附加原因。
"""

import json
import os
from pathlib import Path
from typing import NamedTuple

# 最大向上查找层数（可配置）
MAX_DEPTH = 8


class LocateResult(NamedTuple):
    """定位结果：路径 + 失败原因（成功时 reason 为空）"""
    path: Path | None
    reason: str


# ----------------------------------------------------------------------
# 目录特征判定
# ----------------------------------------------------------------------
def is_modpack_dir(dir_path: Path) -> bool:
    """
    判定 dir_path 是否为整合包根目录。
    单层只读一次目录，用集合运算判定。
    """
    try:
        dir_path = Path(dir_path)
        dirs_lower: set[str] = set()
        has_native_jar = False
        version_json = None
        version_name = (dir_path.name + ".json").lower()
        with os.scandir(dir_path) as it:
            for sub in it:
                try:
                    name_lower = sub.name.lower()
                    if name_lower in ("mods", "config") and sub.is_dir():
                        dirs_lower.add(name_lower)
                    if name_lower.endswith(".jar") and "-native" in name_lower and sub.is_file():
                        has_native_jar = True
                    if (dir_path.parent.name.lower() == "versions"
                            and name_lower == version_name and sub.is_file()):
                        version_json = Path(sub.path)
                except OSError:
                    continue
    except (PermissionError, OSError):
        return False

    if {"mods", "config"} <= dirs_lower or has_native_jar:
        return True
    if version_json is not None:
        try:
            data = json.loads(version_json.read_text(encoding="utf-8-sig"))
            return isinstance(data, dict) and any(
                isinstance(data.get(key), str) and bool(data[key].strip())
                for key in ("id", "inheritsFrom"))
        except (OSError, ValueError, UnicodeError):
            pass
    return False


def _is_modpack_dir_from_path(dir_path: Path) -> bool:
    """兼容内部旧入口；快捷发现与玩家/开发者定位共用同一套判定。"""
    return is_modpack_dir(dir_path)


# ----------------------------------------------------------------------
# 主函数
# ----------------------------------------------------------------------
def locate_modpack(path: str | Path,
                   max_depth: int = MAX_DEPTH) -> str | None:
    """
    从 path 出发向上逐级查找整合包根目录。

    参数
    ----
    path        任意文件或文件夹路径
    max_depth   最大向上查找层数，默认 8

    返回
    ----
    整合包根目录的绝对路径（str），失败返回 None
    """
    result = locate_modpack_ex(path, max_depth)
    return str(result.path) if result.path else None


def locate_modpack_ex(path: str | Path,
                      max_depth: int = MAX_DEPTH) -> LocateResult:
    """
    与 locate_modpack 相同，但返回 LocateResult，
    额外携带失败原因，便于日志与调试。
    """
    # 1) 路径标准化
    try:
        p = Path(path)
    except (TypeError, ValueError) as e:
        return LocateResult(None, f"路径无效：{e}")

    try:
        p = p.expanduser()
        try:
            p = p.resolve(strict=False)
        except (OSError, RuntimeError):
            pass
    except Exception as e:  # noqa: BLE001
        return LocateResult(None, f"路径标准化失败：{e}")

    # 2) 路径存在性检查
    if not p.exists():
        return LocateResult(None, f"路径不存在：{p}")

    # 3) 判定起点：文件取其父目录，目录用自身
    try:
        if p.is_file():
            start = p.parent
        elif p.is_dir():
            start = p
        else:
            return LocateResult(None, f"路径不是文件或目录：{p}")
    except OSError as e:
        return LocateResult(None, f"无法访问路径：{e}")

    # 4) 向上逐级查找
    current = start
    for _depth in range(max_depth + 1):
        if _is_modpack_dir_from_path(current):
            return LocateResult(current, "")

        if current.parent == current:
            break
        current = current.parent

    return LocateResult(None, f"向上 {max_depth} 层未找到整合包根目录")


# ----------------------------------------------------------------------
# 兼容旧接口
# ----------------------------------------------------------------------
def locate_pack_root(path: str | Path) -> Path | None:
    """旧接口兼容：返回 Path 或 None"""
    r = locate_modpack_ex(path)
    return r.path
