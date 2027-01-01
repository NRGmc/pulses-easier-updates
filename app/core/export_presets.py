"""导出预设：开发者端「文件夹 + 策略 + 导出规则」的命名快照。

预设存在程序级配置 ``~/.pulses_easier/config.json`` 的 ``export_presets``
键下，换整合包/重启都还能用。它不写进数据库，也不进更新包。

一个预设保存：
  scope       当前勾选的顶层目录/根文件（名称列表）；
  strategies  顶层条目各自的更新策略；
  rules       导出内容规则键（含特殊导出选项的开关）；
  subs        saves / resourcepacks / shaderpacks 等动态子项的勾选与策略。
"""

from __future__ import annotations

import json
from pathlib import Path

from . import database as db

_APP_KEY = "export_presets"
_MEMORY_KEY = "export_memory"
FORMAT_VERSION = 1
MAX_NAME_LEN = 40
_LOCK = db._CFG_LOCK


def _clean_name(name: str) -> str:
    value = str(name or "").strip()
    if not value:
        raise ValueError("预设名称不能为空")
    if len(value) > MAX_NAME_LEN:
        raise ValueError(f"预设名称不能超过 {MAX_NAME_LEN} 个字")
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("预设名称不能包含控制字符")
    return value


def _config(*, strict: bool = False) -> dict:
    """读程序配置；写入口用 strict，损坏时拒绝覆盖别的键（db_path 等）。"""
    path = Path(db._APP_CFG)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("配置根节点不是对象")
        return data
    except Exception as exc:  # noqa: BLE001
        if strict:
            raise OSError(f"应用配置读取失败，未覆盖原文件：{exc}") from exc
        return {}


def _write(cfg: dict) -> None:
    if not db._atomic_write_text(
            db._APP_CFG, json.dumps(cfg, ensure_ascii=False, indent=2)):
        raise OSError("导出配置保存失败，请检查目录权限和剩余空间")


def _stored() -> dict:
    cfg = _config()
    data = cfg.get(_APP_KEY)
    return data if isinstance(data, dict) else {}


def names() -> list[str]:
    """所有已保存预设的名称（按名称排序，便于界面稳定显示）。"""
    return sorted(str(k) for k in _stored())


def get(name: str) -> dict | None:
    data = _stored().get(str(name or "").strip())
    if not isinstance(data, dict):
        return None
    try:
        return _clean_payload(data)
    except ValueError:
        return None


def _clean_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("导出预设格式不正确")
    scope = data.get("scope")
    if not isinstance(scope, list):
        raise ValueError("导出预设缺少文件夹选择")
    strategies = data.get("strategies")
    if not isinstance(strategies, dict):
        strategies = {}
    rules = data.get("rules")
    if not isinstance(rules, list):
        rules = []
    subs = data.get("subs")
    if not isinstance(subs, list):
        subs = []
    return {
        "format_version": FORMAT_VERSION,
        "scope": [x for x in scope if isinstance(x, str) and x],
        "strategies": {str(k): str(v) for k, v in strategies.items()
                       if isinstance(k, str) and isinstance(v, str) and k and v},
        "rules": [x for x in rules if isinstance(x, str) and x],
        "subs": [
            {"path": str(item.get("path") or ""),
             "checked": bool(item.get("checked", True)),
             "strategy": str(item.get("strategy") or "")}
            for item in subs
            if isinstance(item, dict) and item.get("path")
        ],
    }


def save(name: str, data: dict, *, overwrite: bool = True) -> str:
    """保存（同名覆盖）一个导出预设，返回清理后的名称。"""
    key = _clean_name(name)
    payload = _clean_payload(data)
    with _LOCK:
        cfg = _config(strict=True)
        presets = cfg.get(_APP_KEY)
        if not isinstance(presets, dict):
            presets = {}
        if key in presets and not overwrite:
            raise ValueError("同名预设已存在，请换一个名称或使用保存修改")
        presets[key] = payload
        cfg[_APP_KEY] = presets
        _write(cfg)
    return key


def _memory_key(path: str) -> str:
    """同一整合包/zip 的路径归一（Windows 大小写不敏感由 normcase 处理）。"""
    import os
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except Exception:  # noqa: BLE001
        resolved = raw
    return os.path.normcase(resolved)


def get_memory(path: str) -> dict | None:
    """某个整合包上一次导出时的选择（首次导出前没有）。"""
    key = _memory_key(path)
    if not key:
        return None
    cfg = _config()
    mem = cfg.get(_MEMORY_KEY)
    if not isinstance(mem, dict):
        return None
    data = mem.get(key)
    if not isinstance(data, dict):
        return None
    try:
        return _clean_payload(data)
    except ValueError:
        return None


def save_memory(path: str, data: dict) -> bool:
    """记录某个整合包最后一次导出时的选择（用于下次导入恢复）。"""
    key = _memory_key(path)
    if not key:
        return False
    payload = _clean_payload(data)
    with _LOCK:
        cfg = _config(strict=True)
        mem = cfg.get(_MEMORY_KEY)
        if not isinstance(mem, dict):
            mem = {}
        mem[key] = payload
        cfg[_MEMORY_KEY] = mem
        _write(cfg)
    return True


def delete(name: str) -> bool:
    """删除一个导出预设；不存在返回 False。"""
    key = str(name or "").strip()
    if not key:
        return False
    with _LOCK:
        cfg = _config(strict=True)
        presets = cfg.get(_APP_KEY)
        if not isinstance(presets, dict) or key not in presets:
            return False
        del presets[key]
        cfg[_APP_KEY] = presets
        _write(cfg)
    return True
