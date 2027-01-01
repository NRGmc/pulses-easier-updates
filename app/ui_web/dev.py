"""
dev.py — 开发者流程（导入整合包 ZIP → 选项 → 导出 .eapack）
------------------------------------------------
与 flow.py 同构：状态只在这里，UI 读快照、事件只走 EventBus。
导出本身是纯计算 + 大量 IO，全程后台线程，进度按"文件数"回报。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import zipfile
from pathlib import Path

from ..core import database as db
from ..core import eapack as eapack_mod
from ..core import export_rules as rules_mod
from ..core import export_presets
from ..core import export_specials
from ..core import instance_export as inst_export
from ..core import instance_scan
from ..core import cf_key
from ..core import pack_source
from ..core import recent as recent_mod
from ..config import (NEVER_PACK_FILES, STRATEGY_LIST,
                      default_strategy_for_dir, default_strategy_for_file,
                      is_instance_version_file, strategy_list_for)
from ..core.mrpack import (MRPack, is_reserved_root_name, merge_files,
                           parse_mrpack)

EXPORT_KEYS = ("include_hashes", "tamper_proof", "precompute_overrides",
               "min_size", "super_compress")


class DevError(RuntimeError):
    code = "DEV_ERROR"

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class DevFlow:
    def __init__(self, controller, bus):
        self.controller = controller
        self.bus = bus
        self._lock = threading.RLock()

        self.phase = "idle"           # idle | loading | exporting | done | error
        self.mode = "zip"             # zip（导入启动器整合包）| instance（本地实例）
        self.pending: dict | None = None   # loading 时的目标（kind / path / name / note）
        self._open_seq = 0                 # 连续拖入时只让最后一次生效
        self.scan: dict | None = None
        # Web 导出默认包含存档及各世界；保留核心规则的 PCL 默认值供旧界面使用。
        # 特殊选项（本机数据）仍默认不导出。
        self.rule_keys: set[str] = ((rules_mod.default_keys() | {"saves"})
                                    - export_specials.keys())
        self.specials: list[dict] = []
        self.cf_key = ""
        try:
            self.cf_key = str(db.load_app_config().get("cf_api_key") or "")
        except Exception:                                  # noqa: BLE001
            self.cf_key = ""
        self.source_zip: Path | None = None
        self.pack: MRPack | None = None
        self.merged: list[dict] = []
        self.tops: list[str] = []
        self.root_files: list[str] = []
        self.strategies: dict[str, str] = {}
        self.scope_force: set[str] = set()
        self.auto_excluded: set[str] = set()
        self.excluded: set[str] = set()
        # 动态子项：key = "saves/World" / "resourcepacks/foo.zip"
        #   {folder, name, kind: "dir"|"file", files, bytes, checked, strategy}
        # 没勾选的子项不进规则；strategy 为空表示跟随父目录。
        self.subs: dict[str, dict] = {}
        self.changelog = ""
        self.version = ""
        self.options: dict = {}
        self.out_path: str = ""
        self.selection_origin: str = "initial"
        self.error: str | None = None
        self.progress: dict = {}
        self._temp: Path | None = None
        self._thread: threading.Thread | None = None
        self._cancel: threading.Event | None = None

        try:
            self.options = {k: bool(db.get_export_options().get(k))
                            for k in EXPORT_KEYS}
        except Exception:                                  # noqa: BLE001
            self.options = {k: True for k in EXPORT_KEYS}
        self.options["min_size"] = False

    def _source_key(self) -> str:
        """当前日志所属来源；用于拒绝跨来源的延迟保存。

        同一路径重新导入也算新来源（清空/重新选择会递增 _open_seq），
        否则旧请求仍可能把草稿写进刚重新加载的包。
        """
        if self.mode == "instance" and self.scan:
            return f"instance:{self.scan.get('root') or ''}#{self._open_seq}"
        if self.source_zip is not None:
            return f"zip:{self.source_zip}#{self._open_seq}"
        return ""

    # ------------------------------------------------------------------
    def busy(self) -> bool:
        return self.phase in ("loading", "exporting")

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "phase": self.phase,
                "mode": self.mode,
                "pending": dict(self.pending) if self.pending else None,
                "instance": self._scan_summary(),
                "ruleOptions": [{"key": g.key, "title": g.title,
                                 "checked": g.key in self.rule_keys,
                                 "children": [{"key": c.key, "title": c.title,
                                               "checked": c.key in self.rule_keys}
                                              for c in g.children]}
                                for g in rules_mod.DEFAULT_OPTIONS],
                "specials": [dict(item, checked=item["key"] in self.rule_keys)
                             for item in self.specials],
                "presets": export_presets.names(),
                "selectionOrigin": self.selection_origin,
                "hasCfKey": bool(self.cf_key),
                "cfKeySource": cf_key.source(self.cf_key),
                "source": ({"path": str(self.source_zip),
                            "name": self.source_zip.name}
                           if self.source_zip else None),
                "sourceKey": self._source_key(),
                "name": getattr(self.pack, "name", "") or "",
                "version": self.version,
                "files": len(self.merged),
                "strategies": [self._row_payload(n, n in self.root_files)
                               for n in self.tops + self.root_files],
                "changelog": self.changelog,
                "options": dict(self.options),
                "outPath": self.out_path,
                "error": self.error,
                "progress": dict(self.progress),
            }

    # ------------------------------------------------------------------
    # 入口：统一判断 + 后台识别（界面只走这一个）
    # ------------------------------------------------------------------
    def open(self, raw: str) -> dict:
        """整合包定位：实例目录 / 启动器导出包都行。

        判断本身很便宜（见 `core.pack_source`），但"扫描 / 解析"是重活，
        所以这里只做到"认出是什么"，然后立刻返回（phase=loading），
        真正的读取交给后台线程，界面不会卡在点击上。
        """
        if self.phase == "exporting":
            raise DevError("上一步还没完成，稍等一下")
        try:
            ref = pack_source.classify(raw)
        except pack_source.SourceError as exc:
            raise DevError(exc.message, code=exc.code)

        with self._lock:
            if self.phase == "exporting":
                raise DevError("上一步还没完成，稍等一下")
            self._open_seq += 1
            seq = self._open_seq
            self.phase = "loading"
            self.error = None
            self.progress = {}
            self.pending = {"kind": ref.kind, "path": str(ref.path),
                            "name": ref.label, "note": ref.note}
        snap = self.snapshot()
        self.controller.push_state()
        threading.Thread(target=self._open_worker, args=(seq, ref),
                         name="dev-open", daemon=True).start()
        return snap

    def _open_worker(self, seq: int, ref: pack_source.SourceRef) -> None:
        try:
            if ref.kind == pack_source.KIND_INSTANCE:
                self._load_instance(ref.root, seq=seq)
            else:
                self._load_zip(ref.path, seq=seq)
        except Exception as exc:                        # noqa: BLE001
            with self._lock:
                if seq != self._open_seq:               # 后来居上，丢弃这次结果
                    return
                self.phase = "error"
                self.error = str(exc) or "识别失败"
                self.pending = None
            self.bus.log(f"整合包识别失败：{self.error}", "ERROR")
        else:
            with self._lock:
                if seq != self._open_seq:
                    return
                self.pending = None
        finally:
            self.controller.push_state()

    # ------------------------------------------------------------------
    def import_zip(self, raw: str) -> dict:
        """同步导入启动器导出的 zip（老入口，兼容脚本与用例；界面走 open）。"""
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        path = Path(str(raw or "")).expanduser()
        if not path.is_file():
            raise DevError(f"文件不存在：{path}")
        if path.suffix.lower() not in (".zip", ".mrpack"):
            raise DevError("请选择启动器导出的整合包（.zip / .mrpack）")
        self._load_zip(path)
        return self.snapshot()

    def _load_zip(self, path: Path, seq: int | None = None) -> None:
        pack, err = parse_mrpack(path)
        if pack is None:
            raise DevError(f"不是有效的整合包：{err}")
        merged = merge_files(pack)
        paths = [str(m.get("path", "")) for m in merged if m.get("path")]
        tops = sorted({p.split("/", 1)[0] for p in paths if "/" in p})
        files = sorted({p for p in paths
                        if "/" not in p and not is_reserved_root_name(p)})

        with self._lock:
            if seq is not None and seq != self._open_seq:
                return                                   # 后来居上：这次结果作废
            if seq is None:
                self._open_seq += 1                      # 直接导入也算新来源
            self.mode = "zip"
            self.scan = None
            self.specials = []
            self.source_zip = path
            self.pack = pack
            self.merged = merged
            self.tops = tops
            self.root_files = files
            self.version = str(getattr(pack, "version_id", "") or "")
            self.strategies = {
                **{n: default_strategy_for_dir(n).value for n in tops},
                **{n: default_strategy_for_file(n).value for n in files},
            }
            memory = self._memory_payload_for(str(path))
            names = list(tops) + list(files)
            mem_scope = None
            if isinstance(memory, dict):
                ms = [str(n) for n in (memory.get("scope") or []) if str(n) in names]
                mem_scope = set(ms)
            self.selection_origin = "remembered" if mem_scope is not None else "initial"
            if mem_scope is None:
                self.excluded = set()
            else:
                self.excluded = set(names) - mem_scope
            self.subs = {}
            # ZIP 模式不读规则；不能沿用上一个实例的规则/特殊项视图。
            self.rule_keys = set((rules_mod.default_keys() | {"saves"})
                                 - export_specials.keys())
            if isinstance(memory, dict):
                m_strats = memory.get("strategies")
                if isinstance(m_strats, dict):
                    for n in names:
                        value = str(m_strats.get(n) or "")
                        if value and value in {x.value for x in strategy_list_for(
                                n, n in files)}:
                            self.strategies[n] = value
            self.phase = "idle"
            self.pending = None
            self.error = None
            self.progress = {}
            self.out_path = ""
            self.changelog = ""
            self.scope_force = set()
            self.auto_excluded = set()
        try:
            recent_mod.add_recent(path)
        except Exception:                              # noqa: BLE001, S110
            pass
        self.bus.log(f"已导入整合包：{path.name}（{len(merged)} 个文件）", "SUCCESS")
        self.controller.push_state()

    # ------------------------------------------------------------------
    def _scan_summary(self) -> dict | None:
        if not self.scan:
            return None
        totals = dict(self.scan.get("totals") or {})
        rows: list[dict] = []
        for row in self.scan.get("rows", []):
            if not row.get("files"):
                continue
            out = dict(row)
            folder = out.get("name", "")
            if not out.get("isFile") and folder in rules_mod.SUB_SCOPE_TITLES:
                # 没勾选的子项：从 children 里拿掉，并从计数里减掉。
                # scan 本身是不带子项规则的（否则取消勾选后就看不见这一项了），
                # 所以这里只是"视图扣除"，导出时靠 _current_rules 再真正排除。
                dropped = {k for k, v in self.subs.items()
                           if v.get("folder") == folder
                           and not v.get("checked", True)}
                if dropped:
                    kept = []
                    sub_files = sub_bytes = sub_candidates = 0
                    for child in out.get("children") or []:
                        if child.get("path") in dropped:
                            sub_files += int(child.get("files") or 0)
                            sub_bytes += int(child.get("bytes") or 0)
                            sub_candidates += int(child.get("candidates") or 0)
                            continue
                        kept.append(child)
                    out["children"] = kept
                    out["files"] = max(0, int(out.get("files") or 0) - sub_files)
                    out["bytes"] = max(0, int(out.get("bytes") or 0) - sub_bytes)
                    out["candidates"] = max(0, int(out.get("candidates") or 0)
                                             - sub_candidates)
                    totals["files"] = totals.get("files", 0) - sub_files
                    totals["bytes"] = totals.get("bytes", 0) - sub_bytes
                    totals["candidates"] = (totals.get("candidates", 0)
                                            - sub_candidates)
                out["subs"] = self._sub_rows(folder)
            rows.append(out)
        return {
            "root": self.scan.get("root", ""),
            "name": Path(self.scan.get("root", "")).name,
            "minecraft": self.scan.get("minecraft", ""),
            "loader": self.scan.get("loader", ""),
            "loaderVersion": self.scan.get("loaderVersion", ""),
            "totals": totals,
            "unsafeLinks": list(self.scan.get("unsafeLinks") or []),
            "badNames": list(self.scan.get("badNames") or []),
            "rows": rows,
        }

    # ------------------------------------------------------------------
    # 动态子项：saves / resourcepacks / texturepacks / shaderpacks
    # ------------------------------------------------------------------
    def _sub_rows(self, folder: str) -> list[dict]:
        rows = []
        for path, item in self.subs.items():
            if item.get("folder") != folder:
                continue
            rows.append({
                "path": path,
                "name": item.get("name", ""),
                "kind": item.get("kind", "dir"),
                "files": int(item.get("files") or 0),
                "bytes": int(item.get("bytes") or 0),
                "checked": bool(item.get("checked", True)),
                "strategy": item.get("strategy") or "",
                "inherited": self.strategies.get(folder, ""),
                "strategies": [x.value for x in STRATEGY_LIST],
            })
        # 目录在前、按名字排（存档不按时间：扫描里没带 mtime，别伪造顺序）
        rows.sort(key=lambda r: (r["kind"] != "dir", r["name"].lower()))
        return rows

    def _row_payload(self, name: str, is_file: bool) -> dict:
        default = (default_strategy_for_file(name) if is_file
                   else default_strategy_for_dir(name))
        row = {"name": name,
               "current": self.strategies.get(name, default.value),
               "strategies": [s.value for s in strategy_list_for(name, is_file)],
               "excluded": name in self.excluded, "isFile": is_file}
        if not is_file and name in rules_mod.SUB_SCOPE_TITLES:
            row["title"] = rules_mod.SUB_SCOPE_TITLES[name]
            row["subs"] = self._sub_rows(name)
        return row

    def _sync_subs(self, scan: dict | None) -> None:
        """扫描结果 → 子项表：新出现的默认导出，已有的保留勾选/策略与计数。"""
        if not scan:
            return
        for row in scan.get("rows", []):
            folder = row.get("name", "")
            if row.get("isFile") or folder not in rules_mod.SUB_SCOPE_TITLES:
                continue
            for child in row.get("children") or []:
                path = str(child.get("path") or "")
                if not path.startswith(folder + "/"):
                    continue
                name = path.split("/", 1)[1]
                if not name or "/" in name:
                    continue
                if any(bad in name for bad in rules_mod.SUB_OPTION_BLACKLIST):
                    continue
                item = self.subs.get(path)
                if item is None:
                    item = self.subs[path] = {
                        "folder": folder,
                        "name": name,
                        "kind": ("file" if rules_mod.is_sub_archive(name)
                                 else "dir"),
                        "checked": True,
                        "strategy": "",
                    }
                item["files"] = int(child.get("files") or 0)
                item["bytes"] = int(child.get("bytes") or 0)
        for path in [k for k, v in self.subs.items()
                     if v.get("folder") not in rules_mod.SUB_SCOPE_TITLES]:
            self.subs.pop(path, None)

    def _current_rules(self, include_subs: bool = True) -> list[str]:
        # 目录用 `!dir\`（展开成 dir\*），顶层文件必须写裸名 `!file`，
        # 否则 `!file\*` 永远匹配不到文件本身。
        root = Path(self.scan["root"]) if self.scan else None

        def _is_file(name: str) -> bool:
            if name in self.root_files:
                return True
            if root is not None:
                try:
                    return (root / name).is_file()
                except OSError:
                    pass
            return False

        extra = self._special_excludes(self.rule_keys)
        extra += [rules_mod.sub_rule(name, _is_file(name)) for name in sorted(self.excluded)]
        if include_subs:
            for path, item in sorted(self.subs.items()):
                if not item.get("checked", True):
                    extra.append(rules_mod.sub_rule(
                        path, item.get("kind") == "file"))
        forced = [rules_mod.literal_path(name) + ("" if _is_file(name) else "/")
                  for name in sorted(self.scope_force)]
        # 手动选中的额外目录也要归一化；放在默认规则之前，让子项排除、
        # 已禁用 Mod 等规则与固定排除仍能覆盖整目录包含。
        return (rules_mod.standardize_lines(forced)
                + rules_mod.expand_rules(set(self.rule_keys), tuple(extra)))

    def _rescan(self) -> None:
        if not self.scan:
            return
        self.scan = instance_scan.scan_instance(
            self.scan["root"], self._current_rules(include_subs=False))
        self._sync_scope()

    def _sync_scope(self) -> None:
        """规则变化后刷新顶层清单：新增的补默认策略，消失的移除。"""
        if not self.scan:
            return
        self._sync_subs(self.scan)
        rows = [r for r in self.scan.get("rows", []) if r["files"]]
        scanned = {r["name"] for r in rows}
        tops = [r["name"] for r in rows if not r["isFile"]]
        # PCL 的导出范围应完整：即使某个目录/根文件不在默认规则里，
        # 也要出现在第一步供用户勾选，而不是悄悄消失。
        root = Path(self.scan["root"])
        # 永远不进包的文件（options.txt、PCL 版本元数据等）不该出现在范围里
        files = [r["name"] for r in rows
                 if r["isFile"] and r["name"] not in NEVER_PACK_FILES
                 and not is_instance_version_file(root, r["name"])]
        try:
            all_dirs = [e.name for e in root.iterdir()
                        if e.is_dir() and e.name not in instance_scan.ROOT_SKIP
                        and e.name not in instance_scan.ANY_SKIP]
            all_files = [e.name for e in root.iterdir()
                         if e.is_file() and e.name not in NEVER_PACK_FILES
                         and not is_instance_version_file(root, e.name)]
        except OSError:
            all_dirs, all_files = [], []
        tops = sorted(set(tops) | set(all_dirs))
        files = sorted(set(files) | set(all_files))
        with self._lock:
            for name in tops + files:
                if name not in self.strategies:
                    self.strategies[name] = (
                        default_strategy_for_file(name) if name in files
                        else default_strategy_for_dir(name)).value
                    if name not in set(r["name"] for r in rows):
                        self.excluded.add(name)       # 默认不导出，等用户勾选
                        self.auto_excluded.add(name)
            # 被排除的条目在扫描结果里本来就看不到，不能被"清理"掉
            kept_dirs = list(tops)
            kept_files = list(files)
            for name in sorted(self.excluded):
                if name in kept_dirs or name in kept_files:
                    continue
                if name in self.root_files:      # 之前识别为根散文件
                    kept_files.append(name)
                else:
                    kept_dirs.append(name)
                self.strategies.setdefault(name, "完全匹配")
            for name in list(self.auto_excluded):
                if name in scanned:
                    self.excluded.discard(name)
                    self.auto_excluded.discard(name)
            alive = set(tops) | set(files) | set(self.excluded)
            for name in list(self.strategies):
                if name not in alive:
                    self.strategies.pop(name, None)
            self.tops = kept_dirs
            self.root_files = kept_files

    def import_instance(self, raw: str) -> dict:
        """从本地整合包目录直接制作更新包（老入口，界面走 open）。"""
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        raw = str(raw or "").strip()
        if not raw:
            raise DevError("请选择整合包目录")
        path = Path(raw).expanduser()
        if not path.is_dir():
            raise DevError(f"目录不存在：{path}")
        self._load_instance(raw)
        return self.snapshot()

    def _load_instance(self, raw: str, seq: int | None = None) -> None:
        path = Path(str(raw or "")).expanduser()
        root = instance_scan.pack_locator.locate_modpack(path)
        if not root:
            raise DevError("这个目录里没有找到整合包（需要 mods/ 与 config/）")
        last_push = {"n": -1000}

        def _scan_progress(n, label):
            # 限流：每 500 个文件推一次，既不刷爆事件队列，也让界面有进度
            if n - last_push["n"] < 500 and n != 1:
                return
            last_push["n"] = n
            with self._lock:
                self.progress = {"done": int(n), "total": 0,
                                 "label": str(label)}
            self.controller.push_state()

        # 首次：顶层文件夹全选；特殊内容仍沿用安全默认（如 TaCZ 默认枪包
        # 不打包）。再次导出只恢复此实例最后一次成功导出的选择，不能借用上个实例。
        root_path = Path(root)
        available = self._available_entries(root_path)
        memory = self._memory_payload_for(str(root))
        default_keys = (rules_mod.default_keys() | {"saves"}) - export_specials.keys()
        rule_keys = set(default_keys)
        saved_strategies: dict = {}
        saved_subs: list = []
        remembered = memory is not None
        if memory is not None:
            scope = {str(n) for n in memory["scope"] if str(n) in available}
            rule_keys = set(memory["rules"]) & self._all_rule_keys()
            saved_strategies = memory["strategies"]
            saved_subs = memory["subs"]
        else:
            scope = {n for n in available if (root_path / n).is_dir()}
            # 根文件保留原默认规则，不把本地服务器地址、账号文件突然全打进去。
            scope |= {n for n in available if (root_path / n).is_file()
                      and rules_mod.should_keep(n, rules_mod.expand_rules(default_keys))}
        excluded = set(available) - scope
        scope_force = set(scope)
        files_set = {n for n in available if (root_path / n).is_file()}
        scan_rules = self._selection_rules(scope, excluded, files_set, rule_keys)
        scan = instance_scan.scan_instance(root, scan_rules, progress=_scan_progress)
        # 空的记忆选择也要能打开，让用户重新勾选；不能静默恢复全选。
        tops = [r["name"] for r in scan["rows"]
                if not r["isFile"] and r["files"]]
        files = [r["name"] for r in scan["rows"]
                 if r["isFile"] and r["files"]
                 and r["name"] not in NEVER_PACK_FILES]
        # 空存档目录也留在更新范围里，与默认选中的有内容存档保持一致。
        has_saves = (Path(root) / "saves").is_dir()
        if has_saves and "saves" not in tops:
            tops.append("saves")
        specials = export_specials.detect(root)
        with self._lock:
            if seq is not None and seq != self._open_seq:
                return                                   # 后来居上：这次结果作废
            if seq is None:
                self._open_seq += 1                      # 直接导入也算新来源
            self.mode = "instance"
            self.selection_origin = "remembered" if remembered else "initial"
            self.scan = scan
            self.specials = specials
            self.source_zip = None
            self.pack = None
            self.merged = []
            self.tops = tops
            self.root_files = files
            self.strategies = {
                **{n: default_strategy_for_dir(n).value for n in tops},
                **{n: default_strategy_for_file(n).value for n in files},
            }
            self.rule_keys = set(rule_keys)
            self.excluded = set(excluded)
            self.auto_excluded = set()
            self.scope_force = set(scope_force)
            self.subs = {}
            self._sync_scope()
            self.excluded = set(excluded)
            self.auto_excluded.clear()
            # 记忆里的每个顶层策略 / 动态子项（仅当前整合包存在的才生效）
            names_current = list(self.tops) + list(self.root_files)
            if saved_strategies:
                for n in names_current:
                    value = saved_strategies.get(n) or ""
                    if value:
                        allowed = {x.value for x in strategy_list_for(
                            n, n in self.root_files)}
                        if value in allowed:
                            self.strategies[n] = value
            if saved_subs:
                by_path = {str(x.get("path") or ""): x
                           for x in saved_subs if isinstance(x, dict)}
                # 父目录这次被排除时，扫描不会带出子项；先按记忆补齐占位，
                # 以后重新勾上父目录时 _sync_subs 只更新大小、不再重置勾选/策略。
                for spath, saved in by_path.items():
                    folder, _, name = spath.partition("/")
                    if (not name or name in (".", "..") or "/" in name or "\\" in name
                            or "\x00" in name
                            or folder not in rules_mod.SUB_SCOPE_TITLES
                            or any(bad in name for bad in rules_mod.SUB_OPTION_BLACKLIST)):
                        continue
                    if not (Path(root) / spath).exists():
                        continue              # 已删除的子项不做 0 文件幽灵占位
                    item = self.subs.get(spath)
                    if item is None:
                        item = self.subs[spath] = {
                            "folder": folder, "name": name,
                            "kind": ("file" if rules_mod.is_sub_archive(name)
                                     else "dir"),
                            "files": 0, "bytes": 0,
                        }
                    item["checked"] = bool(saved.get("checked", True))
                    value = str(saved.get("strategy") or "")
                    item["strategy"] = (value if value in {x.value for x in STRATEGY_LIST}
                                        else "")
            self.phase = "idle"
            self.pending = None
            self.error = None
            self.progress = {}
            self.out_path = ""
            self.changelog = ""
            # 每次定位都有独立的版本来源；不能沿用刚刚导入的其他实例或 ZIP。
            mc = scan.get("minecraft") or ""
            self.version = f"{mc}-1.0.0" if mc else "1.0.0"
        try:
            recent_mod.add_recent(Path(root))
        except Exception:                              # noqa: BLE001, S110
            pass
        if scan.get("unsafeLinks"):
            self.bus.log("已跳过指向实例外的链接：" +
                         "、".join(scan["unsafeLinks"][:5]), "WARN")
        if scan.get("badNames"):
            self.bus.log("有文件名不是 UTF-8，导出会失败：" +
                         "、".join(scan["badNames"][:5]), "WARN")
        self.bus.log(f"已载入实例：{Path(root).name}"
                     f"（{scan['totals']['files']} 个文件，"
                     f"候选 {scan['totals']['candidates']}）", "SUCCESS")
        self.controller.push_state()
        return self.snapshot()

    def set_rule(self, key: str, value: bool) -> dict:
        """勾选/取消一个「导出内容」选项，并立即重扫。"""
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        known = {g.key for g in rules_mod.DEFAULT_OPTIONS}
        for g in rules_mod.DEFAULT_OPTIONS:
            known.update(c.key for c in g.children)
        if key not in known:
            raise DevError(f"未知选项：{key}")
        if value:
            self.rule_keys.add(key)
            group = next((g for g in rules_mod.DEFAULT_OPTIONS if g.key == key), None)
            if group is not None:
                for rule in group.rules:
                    if rule.startswith("!"):
                        continue
                    top = rule.replace("\\", "/").strip("/").split("/", 1)[0]
                    if top in self.excluded:
                        self.excluded.discard(top)
                        self.auto_excluded.discard(top)
        else:
            self.rule_keys.discard(key)
            group = next((g for g in rules_mod.DEFAULT_OPTIONS if g.key == key), None)
            if group is not None:
                for rule in group.rules:
                    if rule.startswith("!"):
                        continue
                    top = rule.replace("\\", "/").strip("/").split("/", 1)[0]
                    if top in self.strategies:
                        self.excluded.add(top)
                        self.auto_excluded.add(top)
        self._rescan()
        with self._lock:
            self.selection_origin = "custom"
        self.controller.push_state()
        return self.snapshot()

    # ------------------------------------------------------------------
    # 导出预设：文件夹选择 + 策略 + 导出规则键 + 动态子项
    # ------------------------------------------------------------------
    def _known_export_names(self) -> list[str]:
        """当前整合包可选的顶层条目（含被排除的，顺序稳定）。"""
        out: list[str] = []
        seen: set[str] = set()
        for name in list(self.tops) + list(self.root_files):
            name = str(name or "")
            if name and name not in seen:
                seen.add(name)
                out.append(name)
        return out

    @staticmethod
    def _all_rule_keys() -> set[str]:
        """全部可选导出规则键（含默认可选/子项/特殊选项），首启全选时用。"""
        keys: set[str] = set(rules_mod.default_keys())
        for group in rules_mod.DEFAULT_OPTIONS:
            keys.add(group.key)
            for child in group.children:
                keys.add(child.key)
        keys |= set(export_specials.keys())
        keys.add("saves")
        return keys

    @staticmethod
    def _available_entries(root: Path) -> list[str]:
        """整合包根下所有可见顶层条目（与 _sync_scope 同一套过滤）。"""
        dirs: list[str] = []
        files: list[str] = []
        try:
            for e in root.iterdir():
                name = e.name
                if e.is_dir():
                    if name in instance_scan.ROOT_SKIP or name in instance_scan.ANY_SKIP:
                        continue
                    dirs.append(name)
                elif e.is_file():
                    if name in NEVER_PACK_FILES or is_instance_version_file(root, name):
                        continue
                    files.append(name)
        except OSError:
            pass
        return sorted(set(dirs)) + sorted(set(files))

    @staticmethod
    def _folder_special_map() -> dict[str, set[str]]:
        """以顶层条目表达全部内容的特殊项：key -> 它的全部顶层根。"""
        out: dict[str, set[str]] = {}
        for special in export_specials.SPECIALS:
            if special.patterns:
                continue
            # 顶层目录或根散文件本身就是该项全部内容时，顶层勾选与
            # 特殊开关必须一致；嵌套路径（tacz/tacz_default_gun/、config/jei/）
            # 仍由自己的特殊开关控制。
            top = [r for r in special.roots if "/" not in r]
            if top and len(top) == len(special.roots):
                out[special.key] = set(top)
        return out

    def _sync_changed_special_keys(self, scope) -> set[str]:
        """只同步显式更改的顶层勾选；首次全选不打开特殊内容。"""
        before = set(self._known_export_names()) - self.excluded
        chosen = set(scope)
        out = set(self.rule_keys)
        for key, roots in self._folder_special_map().items():
            if (chosen - before) & roots:
                out.add(key)
            elif before & roots and not chosen & roots:
                out.discard(key)
        return out

    @staticmethod
    def _special_excludes(rule_keys) -> list[str]:
        # 全选顶层目录不能越过用户关闭的特殊项（例如截图、默认枪包）。
        out: list[str] = []
        specials = export_specials.keys()
        for group in rules_mod.DEFAULT_OPTIONS:
            for option in (group, *group.children):
                if option.key in specials and option.key not in rule_keys:
                    out.extend("!" + r for r in option.rules if not r.startswith("!"))
        return out

    @staticmethod
    def _selection_rules(scope, excluded, files, rule_keys) -> list[str]:
        forced = [rules_mod.literal_path(n) + ("" if n in files else "/") for n in sorted(scope)]
        extra = tuple(DevFlow._special_excludes(rule_keys)) + tuple(
            rules_mod.sub_rule(n, n in files) for n in sorted(excluded))
        return (rules_mod.standardize_lines(forced)
                + rules_mod.expand_rules(set(rule_keys), extra))

    def _memory_payload_for(self, key: str) -> dict | None:
        data = export_presets.get_memory(key)
        if not isinstance(data, dict) or not isinstance(data.get("scope"), list):
            return None
        if not isinstance(data.get("rules"), list):
            return None
        if not isinstance(data.get("strategies"), dict):
            return None
        if not isinstance(data.get("subs"), list):
            return None
        return data

    def _preset_payload(self) -> dict:
        names = self._known_export_names()
        included = [n for n in names if n not in self.excluded]
        return {
            "format_version": export_presets.FORMAT_VERSION,
            "scope": included,
            "strategies": {n: str(self.strategies.get(n) or "")
                           for n in names if self.strategies.get(n)},
            "rules": sorted(str(k) for k in self.rule_keys),
            "subs": [
                {"path": str(path),
                 "checked": bool(item.get("checked", True)),
                 "strategy": str(item.get("strategy") or "")}
                for path, item in sorted(self.subs.items())
            ],
        }

    def save_preset(self, name: str,
                    included: list[str] | None = None,
                    overwrite: bool = False) -> dict:
        """把当前「勾选哪些文件夹 + 每个文件夹的策略 + 导出规则」存成预设。

        `included` 给了时用它作为文件夹勾选（界面第一步的勾选还没点
        「下一步」提交时，也能把眼前勾选原样存进预设）。
        """
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        if not self._known_export_names():
            raise DevError("请先选择要导出的整合包，再保存导出预设")
        payload = self._preset_payload()
        if included is not None:
            if not isinstance(included, list):
                raise DevError("导出范围必须是条目列表")
            known = set(self._known_export_names())
            chosen: list[str] = []
            for raw in included:
                name_part = str(raw or "")
                if name_part in known and name_part not in chosen:
                    chosen.append(name_part)
            payload["scope"] = chosen
            if self.mode == "instance":
                payload["rules"] = sorted(self._sync_changed_special_keys(chosen))
        if not payload["scope"]:
            raise DevError("当前没有勾选任何导出文件夹，无法保存导出预设")
        try:
            saved = export_presets.save(name, payload, overwrite=bool(overwrite))
        except ValueError as exc:
            raise DevError(str(exc)) from exc
        self.bus.log(f"已保存导出预设：{saved}（{len(payload['scope'])} 项）",
                     "SUCCESS")
        self.controller.push_state()
        return self.snapshot()

    def apply_preset(self, name: str) -> dict:
        """套用一个导出预设：改文件夹选择、策略、导出规则与动态子项。"""
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        data = export_presets.get(name)
        if data is None:
            raise DevError(f"没有这个导出预设：{str(name or '').strip()}")
        names = self._known_export_names()
        if not names:
            raise DevError("请先选择要导出的整合包，再套用导出预设")
        known = set(names)
        scope = [str(n) for n in (data.get("scope") or []) if str(n) in known]
        if not scope:
            raise DevError("这个预设里没有当前整合包可用的文件夹或文件")
        saved_strategies = data.get("strategies")
        if not isinstance(saved_strategies, dict):
            saved_strategies = {}
        rules = data.get("rules")
        with self._lock:
            if isinstance(rules, list):
                self.rule_keys = {str(k) for k in rules}
            self.excluded = known - set(scope)
            self.scope_force = set(scope)
            self.auto_excluded.difference_update(scope)
            for n in scope:
                if n in rules_mod.SUB_SCOPE_TITLES:
                    self.rule_keys.add(n)
            for n in names:
                value = str(saved_strategies.get(n) or "")
                if value:
                    allowed = {s.value for s in strategy_list_for(
                        n, n in self.root_files)}
                    if value in allowed:
                        self.strategies[n] = value
        if self.mode == "instance":
            self._rescan()
        saved_subs = {
            str(item.get("path")): item
            for item in (data.get("subs") or [])
            if isinstance(item, dict) and item.get("path")
        }
        if saved_subs:
            with self._lock:
                for path, item in self.subs.items():
                    saved = saved_subs.get(path)
                    if not saved:
                        continue
                    item["checked"] = bool(saved.get("checked", True))
                    strategy = str(saved.get("strategy") or "")
                    if strategy in {s.value for s in STRATEGY_LIST}:
                        item["strategy"] = strategy
                    else:
                        item["strategy"] = ""
        with self._lock:
            self.selection_origin = "preset"
        self.bus.log(f"已应用导出预设：{str(name).strip()}", "INFO")
        self.controller.push_state()
        return self.snapshot()

    def delete_preset(self, name: str) -> dict:
        """删除一个导出预设（不影响当前正在编辑的导出设置）。"""
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        key = str(name or "").strip()
        if not export_presets.delete(key):
            raise DevError(f"没有这个导出预设：{key}")
        self.bus.log(f"已删除导出预设：{key}", "INFO")
        self.controller.push_state()
        return self.snapshot()

    def set_cf_key(self, key: str) -> dict:
        """保存用户自己的 CurseForge API Key；传空串 = 清掉，回到内置默认。"""
        self.cf_key = str(key or "").strip()
        try:
            cfg = db.load_app_config()
            cfg["cf_api_key"] = self.cf_key
            db.save_app_config(cfg)
        except Exception:                                  # noqa: BLE001
            pass
        self.controller.push_state()
        return self.snapshot()

    def clear(self) -> dict:
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        self._cleanup_temp()
        with self._lock:
            self._open_seq += 1                          # 清空后，晚到的识别结果不再写入
            self.pending = None
            self.mode = "zip"
            self.scan = None
            self.specials = []
            self.source_zip = None
            self.pack = None
            self.merged = []
            self.tops = []
            self.root_files = []
            self.strategies = {}
            self.excluded = set()
            self.subs = {}
            self.selection_origin = "initial"
            self.version = ""
            self.changelog = ""
            self.phase = "idle"
            self.error = None
            self.progress = {}
            self.out_path = ""
        self.controller.push_state()
        return self.snapshot()

    # ------------------------------------------------------------------
    def set_option(self, key: str, value: bool) -> dict:
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        if key not in EXPORT_KEYS:
            raise DevError(f"未知选项：{key}")
        with self._lock:
            self.options[key] = bool(value)
        try:
            db.set_export_options({**db.get_export_options(), key: bool(value)})
        except Exception:                                  # noqa: BLE001, S110
            pass
        self.controller.push_state()
        return self.snapshot()

    def set_changelog(self, text: str, source: str = "") -> dict:
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        if source and source != self._source_key():
            raise DevError("更新日志所属来源已变化，旧草稿未保存",
                           code="STALE_SOURCE")
        with self._lock:
            self.changelog = str(text or "")
        self.controller.push_state()
        return self.snapshot()

    def set_strategy(self, name: str, value: str = "", excluded: bool | None = None) -> dict:
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        if name not in self.strategies and name not in self.excluded:
            raise DevError(f"没有这个条目：{name}")
        allowed = {s.value for s in strategy_list_for(
            name, name in self.root_files)}
        if value and value not in allowed:
            raise DevError(f"不支持的策略：{value}")
        before = set(self.excluded)
        with self._lock:
            if value:
                self.strategies[name] = value
            if excluded is not None:
                if excluded:
                    self.excluded.add(name)
                else:
                    self.excluded.discard(name)
                    if name in rules_mod.SUB_SCOPE_TITLES:
                        self.rule_keys.add(name)
        if self.mode == "instance" and set(self.excluded) != before:
            self._rescan()
        with self._lock:
            self.selection_origin = "custom"
        self.controller.push_state()
        return self.snapshot()

    def set_scope(self, included: list[str]) -> dict:
        """第一步（PCL 标准勾选）：一次提交要导出的顶层条目。

        只重扫一次；不要在每次勾选时扫描/计算，避免大实例上点一下卡一下。
        """
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        known = set(self.tops) | set(self.root_files)
        keep = {str(n) for n in (included or [])} & known
        if not keep:
            raise DevError("至少选择一个要导出的条目")
        with self._lock:
            if self.mode == "instance":
                self.rule_keys = self._sync_changed_special_keys(keep)
            self.excluded = known - keep
            self.scope_force = set(keep)
            self.auto_excluded.difference_update(keep)
            for name in keep:
                if name in rules_mod.SUB_SCOPE_TITLES:
                    self.rule_keys.add(name)
        self._rescan()
        with self._lock:
            self.selection_origin = "custom"
        self.controller.push_state()
        return self.snapshot()

    def estimate(self) -> dict:
        """确认页的粗略估算：选中文件数 / 原始体积 / 预计包大小区间。"""
        if self.mode == "zip":
            selected = eapack_mod.selected_files(self.merged, self.excluded)
            files = len(selected)
            sizes = self.pack.override_sizes if self.pack else {}
            raw = sum(sizes.get(m["path"], int(m.get("file_size") or 0)) for m in selected)
        else:
            scan = self.scan or {}
            rules = self._current_rules()
            items = [i for i in scan.get("items") or []
                     if rules_mod.should_keep(i["path"], rules)]
            files = len(items)
            raw = sum(int(i.get("size") or 0) for i in items)
        # 压缩比只是给用户一个量级；真实值由导出后统计。
        return {
            "files": files,
            "bytes": raw,
            "pack_low": int(raw * 0.40),
            "pack_high": int(raw * 0.72),
        }

    def set_sub_all(self, folder: str, checked: bool) -> dict:
        """一个目录下的子项全选 / 全不选（浮层底部的快捷操作）。"""
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        folder = str(folder or "")
        if folder not in rules_mod.SUB_SCOPE_TITLES:
            raise DevError(f"没有这个子项目录：{folder}")
        for item in self.subs.values():
            if item.get("folder") == folder:
                item["checked"] = bool(checked)
        with self._lock:
            self.selection_origin = "custom"
        self.controller.push_state()
        return self.snapshot()

    def _recommended_strategies(self) -> dict[str, str]:
        """写进 ea_settings.json 的推荐策略：顶层 + 逐项（只写显式设置过的）。"""
        out = {k: v for k, v in self.strategies.items()
               if k not in self.excluded}
        for path, item in self.subs.items():
            if (item.get("folder") not in self.excluded
                    and item.get("checked", True) and item.get("strategy")):
                out[path] = item["strategy"]
        return out

    def set_sub(self, path: str, checked: bool | None = None,
                strategy: str | None = None) -> dict:
        """子项（存档 / 资源包 / 光影包里的某一项）：是否导出 + 单独策略。

        `strategy` 传空串表示"跟随父目录"（不写进 ea_settings）。
        不改扫描结果，只改规则与视图计数 —— 所以是即时生效，不用等重扫。
        """
        if self.busy():
            raise DevError("上一步还没完成，稍等一下")
        item = self.subs.get(str(path or ""))
        if item is None:
            raise DevError(f"没有这个子项：{path}")
        if checked is not None:
            item["checked"] = bool(checked)
        if strategy is not None:
            value = str(strategy)
            if value and value not in {x.value for x in STRATEGY_LIST}:
                raise DevError(f"不支持的策略：{value}")
            item["strategy"] = value
        with self._lock:
            self.selection_origin = "custom"
        self.controller.push_state()
        return self.snapshot()

    # ------------------------------------------------------------------
    def start_export(self, out_path: str) -> dict:
        out = Path(out_path).expanduser()
        if out.suffix.lower() != ".eapack":
            out = out.with_suffix(".eapack")
        out.parent.mkdir(parents=True, exist_ok=True)
        total = (self.scan or {}).get("totals", {}).get("files", 0) \
            if self.mode == "instance" else len(self.merged)
        with self._lock:
            if self.phase == "exporting":
                raise DevError("正在导出中，稍等一下")
            if self.phase == "loading":
                raise DevError("还在识别整合包，稍等一下")
            if self.mode == "instance":
                if not self.scan:
                    raise DevError("请先选择整合包目录")
            elif self.pack is None or self.source_zip is None:
                raise DevError("请先导入整合包")
            self.phase = "exporting"
            self._cancel = threading.Event()
            self.error = None
            self.progress = {"done": 0, "total": total, "label": "准备中…"}
            self.out_path = str(out)
        target = self._worker_instance if self.mode == "instance" else self._worker
        self._thread = threading.Thread(target=target, args=(out,), daemon=True)
        self._thread.start()
        self.controller.push_state()        # 立刻让界面进入"导出中"
        return {"started": True, "out": str(out)}

    def abort(self) -> dict:
        """取消正在进行的导出（下一个文件边界生效）。"""
        with self._lock:
            running = self.phase == "exporting"
            if running and self._cancel is not None:
                self._cancel.set()
        if running:
            self.bus.log("正在取消导出…", "WARN")
        return self.snapshot()

    def _finish_export(self, staged: Path | None, out: Path, source: str,
                       selection: dict, total: int) -> None:
        # 与 abort 同一把锁：发布前可以取消，发布后只报告成功。
        with self._lock:
            cancelled = self._cancel is not None and self._cancel.is_set()
            if cancelled:
                self.phase = "idle"
                self.progress = {}
                self.error = None
            else:
                if staged is None:
                    raise DevError("导出失败（详见日志）")
                size = staged.stat().st_size
                os.replace(staged, out)
                self._remember_success(source, selection)
                self.phase = "done"
                self.progress = {"done": total, "total": total, "label": "完成"}
                self.out_path = str(out)
        if cancelled:
            self.bus.log("已取消导出", "WARN")
        else:
            self.bus.log(f"更新包已生成：{out.name}（{size:,} B）", "SUCCESS")

    def _remember_success(self, source: str, payload: dict) -> None:
        try:
            export_presets.save_memory(source, payload)
        except Exception as exc:                           # noqa: BLE001
            self.bus.log(f"更新包已生成，但选择记忆保存失败：{exc}", "WARNING")

    def _worker_instance(self, out: Path) -> None:
        try:
            selection = self._preset_payload()
            scan = self.scan or {}
            root = scan.get("root", "")
            if not root:
                raise DevError("没有可导出的实例")
            strategies = self._recommended_strategies()
            out.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".pe-export-", dir=out.parent) as temp:
                staged = Path(temp) / out.name
                res = inst_export.export_from_instance(
                    root, staged,
                    rules=self._current_rules(),
                    strategies=strategies,
                    whitelist=db.get_whitelist(),
                    changelog_md=self.changelog,
                    pack_name=Path(root).name,
                    pack_version=self.version or "1.0.0",
                    opts=dict(self.options),
                    excluded_tops=sorted(self.excluded),
                    cf_key=cf_key.resolve(self.cf_key),
                    cancel=self._cancel,
                    progress=self._progress,
                    scan=self.scan,
                    log=lambda level, msg: self.bus.log(msg, level.upper()))
                total = scan.get("totals", {}).get("files", 0)
                self._finish_export(res, out, str(root), selection, total)
        except Exception as exc:                           # noqa: BLE001
            msg = str(exc)
            notes = getattr(exc, "__notes__", None)
            if notes:
                msg = f"{msg}（{'；'.join(str(n) for n in notes)}）"
            with self._lock:
                self.phase = "error"
                self.error = msg
            self.bus.log(f"导出失败：{msg}", "ERROR")
        finally:
            self.controller.push_state()

    def _worker(self, out: Path) -> None:
        try:
            assert self.source_zip is not None and self.pack is not None
            selection = self._preset_payload()
            source_key = str(self.source_zip)
            self._cleanup_temp()
            self._temp = Path(tempfile.mkdtemp(prefix="pe-dev-"))
            with zipfile.ZipFile(self.source_zip) as zf:
                zf.extractall(self._temp)

            out.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".pe-export-", dir=out.parent) as temp:
                staged = Path(temp) / out.name
                res = eapack_mod.export_eapack(
                    source_dir=self._temp,
                    source_zip=self.source_zip,
                    out_path=staged,
                    pack=self.pack,
                    merged_files=self.merged,
                    strategies={k: v for k, v in self.strategies.items()
                                if k not in self.excluded},
                    changelog_md=self.changelog,
                    version=self.version,
                    excluded_folders=sorted(self.excluded),
                    opts=dict(self.options),
                    log=lambda level, msg: self.bus.log(msg, level.upper()),
                    progress=self._progress, cancel=self._cancel)
                total = len(eapack_mod.selected_files(self.merged, self.excluded))
                self._finish_export(res, out, source_key, selection, total)
        except Exception as exc:                           # noqa: BLE001
            msg = str(exc)
            notes = getattr(exc, "__notes__", None)
            if notes:
                msg = f"{msg}（{'；'.join(str(n) for n in notes)}）"
            with self._lock:
                self.phase = "error"
                self.error = msg
            self.bus.log(f"导出失败：{msg}", "ERROR")
        finally:
            self._cleanup_temp()
            self.controller.push_state()

    def _progress(self, done: int, total: int, label: str) -> None:
        with self._lock:
            self.progress = {"done": int(done), "total": int(total),
                             "label": str(label)}
        self.bus.progress("export", label or "导出中…",
                          (done / total) if total else 0.0)

    def _cleanup_temp(self) -> None:
        if self._temp is not None:
            shutil.rmtree(self._temp, ignore_errors=True)
            self._temp = None
