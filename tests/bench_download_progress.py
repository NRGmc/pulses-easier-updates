#!/usr/bin/env python3
"""本地 HTTP 下载进度节流 A/B；不依赖公网，不宣称普遍提速。

运行：python3 tests/bench_download_progress.py --baseline-ref 38a2366 --reps 5

交替执行指定 Git 基线与工作区实现，下载预热过的同一份 32MiB 内容，
SHA-256 校验实际成品。分别测量无观察者、真实 Web EventBus 入队和受控的
1ms 同步观察者；该场景用于重现 UI/插件回调有开销时的下载线程阻塞，
不是对实际 UI 延迟的声称。连接、并发和磁盘策略参数两边完全相同。
另测 404 源 → 正常源回退，双方均保留默认 500ms 退避并关闭随机抖动。

参考 PCL tag 2.100.0.0 / f13b0f8 的 ModNet.vb:1684–1686：进度/速度约
0.1s 刷新一次。其相对 2.99.2.0 的改动集中于 HTTP 缓存恢复、308、取消，
并未提供此项提速补丁；这里修复本项目既有 100ms 节流被新字节绕过的问题。
"""

import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fixture_server import STATS, FixtureServer, payload
from app.core import downloader
from app.ui_web.events import EventBus


def baseline_at(ref):
    source = subprocess.check_output(
        ["git", "show", f"{ref}:app/core/downloader.py"], cwd=ROOT, text=True)
    name = "app.core._download_progress_baseline"
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(source, f"{ref}:app/core/downloader.py", "exec"), module.__dict__)
    return module


def run_once(module, server, data, mode):
    module._OPT_CACHE = dict(module._DEFAULTS, auto_slots=0,
                             disk_aware_slots=0, multi_slots=1,
                             backoff_jitter=0)
    STATS.reset()
    digest = hashlib.sha256(data).hexdigest()
    bus = EventBus()
    seen = []

    def observe(rel, got, total):
        seen.append(got)
        if mode == "eventbus":
            bus.emit("bytes", {"key": rel, "done": got, "total": total})
        elif mode == "observer_1ms":
            time.sleep(0.001)

    urls = [server.url("data", "progress-bench", len(data))]
    if mode == "missing_source":
        urls.insert(0, server.url("missing", "progress-bench", len(data)))
    use_observer = mode not in ("none", "missing_source")
    task = module.DownloadTask(
        "mods/fixture.jar", urls,
        sha256=digest, file_size=len(data))
    with tempfile.TemporaryDirectory(prefix="easier-progress-bench-") as temp:
        start = time.perf_counter()
        results = module.download_files(
            [task], target_dir=Path(temp), threads=1,
            byte_progress=observe if use_observer else None)
        elapsed = time.perf_counter() - start
        assert len(results) == 1 and results[0].ok, results
        assert hashlib.sha256((Path(temp) / task.rel_path).read_bytes()).hexdigest() == digest
    if use_observer:
        assert seen and seen[-1] == len(data) and seen == sorted(seen), seen
    return {"seconds": round(elapsed, 6), "callbacks": len(seen),
            "missing_requests": STATS.count("/missing/progress-bench")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", default="38a2366")
    parser.add_argument("--reps", type=int, default=5)
    args = parser.parse_args()
    if args.reps < 1:
        parser.error("--reps 必须 >= 1")
    baseline = baseline_at(args.baseline_ref)
    data = payload("progress-bench", 32 * 1024 * 1024)
    server = FixtureServer().start()
    report = {"baseline_ref": args.baseline_ref, "bytes": len(data), "scenarios": {}}
    try:
        for mode in ("none", "eventbus", "observer_1ms", "missing_source"):
            runs = {"before": [], "after": []}
            for rep in range(args.reps):
                order = (("before", baseline), ("after", downloader))
                for label, module in order if rep % 2 == 0 else reversed(order):
                    runs[label].append(run_once(module, server, data, mode))
            medians = {label: statistics.median(r["seconds"] for r in values)
                       for label, values in runs.items()}
            report["scenarios"][mode] = {
                "runs": runs, "median_seconds": medians,
                "ratio_before_over_after": round(medians["before"] / medians["after"], 3)}
    finally:
        server.stop()
        downloader.invalidate_options()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
