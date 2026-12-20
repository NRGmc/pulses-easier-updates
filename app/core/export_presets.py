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

import threading

from . import database as db

_APP_KEY = "export_presets"
FORMAT_VERSION = 1
MAX_NAME_LEN = 40
_LOCK = threading.RLock()


def _clean_name(name: str) -> str:
    value = str(name or "").strip()
    if not value:
        raise ValueError("预设名称不能为空")
    if len(value) > MAX_NAME_LEN:
        raise ValueError(f"预设名称不能超过 {MAX_NAME_LEN} 个字")
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("预设名称不能包含控制字符")
    return value


def _stored() -> dict:
    cfg = db.load_app_config() or {}
    data = cfg.get(_APP_KEY)
    return data if isinstance(data, dict) else {}


def names() -> list[str]:
    """所有已保存预设的名称（按名称排序，便于界面稳定显示）。"""
    return sorted(str(k) for k in _stored())


def get(name: str) -> dict | None:
    data = _stored().get(str(name or "").strip())
    return dict(data) if isinstance(data, dict) else None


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
        "scope": [str(x) for x in scope if str(x)],
        "strategies": {str(k): str(v) for k, v in strategies.items()
                       if str(k) and str(v)},
        "rules": [str(x) for x in rules if str(x)],
        "subs": [
            {"path": str(item.get("path") or ""),
             "checked": bool(item.get("checked", True)),
             "strategy": str(item.get("strategy") or "")}
            for item in subs
            if isinstance(item, dict) and item.get("path")
        ],
    }


def save(name: str, data: dict) -> str:
    """保存（同名覆盖）一个导出预设，返回清理后的名称。"""
    key = _clean_name(name)
    payload = _clean_payload(data)
    with _LOCK:
        cfg = db.load_app_config() or {}
        presets = cfg.get(_APP_KEY)
        if not isinstance(presets, dict):
            presets = {}
        presets[key] = payload
        cfg[_APP_KEY] = presets
        db.save_app_config(cfg)
    return key


def delete(name: str) -> bool:
    """删除一个导出预设；不存在返回 False。"""
    key = str(name or "").strip()
    if not key:
        return False
    with _LOCK:
        cfg = db.load_app_config() or {}
        presets = cfg.get(_APP_KEY)
        if not isinstance(presets, dict) or key not in presets:
            return False
        del presets[key]
        cfg[_APP_KEY] = presets
        db.save_app_config(cfg)
    return True
