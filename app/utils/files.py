"""
files.py — 通用文件工具
------------------------------------------------
SHA-256 计算、目录遍历、文件大小格式化、安全路径拼接。
"""

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path


def sha256_of_file(path: Path, chunk_size: int = 1 << 20) -> str:
    """
    计算文件的 SHA-256 摘要。
    分块读取，避免大文件一次性载入内存。
    """
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def iter_files(root: Path) -> Iterator[Path]:
    """
    递归遍历目录下所有文件（不含目录本身）。
    返回相对于 root 的 Path，便于两侧比对。
    """
    root = Path(root)
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            abs_path = Path(dirpath) / name
            yield abs_path.relative_to(root)


def human_size(num_bytes: int) -> str:
    """将字节数格式化为易读字符串，如 3.2 MB"""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def safe_join(root: Path, rel: Path) -> Path:
    """
    将相对路径安全地拼接到 root，防止 ../ 越权。
    若结果逃出 root，抛出 ValueError。
    """
    root = Path(root).resolve()
    target = (root / rel).resolve()
    if root != target and root not in target.parents:
        raise ValueError(f"非法路径: {rel}")
    return target

def _reveal_platform() -> str:
    """返回 win / mac / other。单独成函数，测试可以直接替换而不动 os.name
    （改 os.name 会让 pathlib 去实例化 WindowsPath，在 POSIX 上直接报错）。"""
    import sys

    if os.name == "nt":
        return "win"
    return "mac" if sys.platform == "darwin" else "other"


def reveal_in_file_manager(path: str | Path, *, select: bool = True) -> bool:
    """在系统文件管理器里显示这个文件（Windows 选中它，macOS 用 -R）。

    导出完成后必须让玩家能直接看到产物：只显示一行路径不够——玩家不知道
    怎么"拿到"这个文件。这里按平台选最直观的方式，失败返回 False（不能
    因为打不开资源管理器就把导出判成失败）。

    shell=False 但命令行自己拼：explorer 的 /select 只接受「路径部分带引号」的
    写法；路径里可能有空格/中文，不能把 /select 和路径整段一起加引号。
    """
    import subprocess

    target = Path(path).expanduser()
    try:
        if not target.exists():
            return False
        if not target.is_absolute():
            target = target.resolve()
        platform = _reveal_platform()
        if platform == "win":
            # explorer 对 /select 的解析很挑：必须只把路径部分引起来
            # （/select,"C:\a b\x.zip"）。如果直接把 f"/select,{target}" 放进
            # 参数列表，Python 会给整个参数加引号（"/select,C:\a b\x.zip"），
            # explorer 认不出 /select，就会退而打开默认文件夹（"文档"/"文件"）。
            # 这里自己拼命令行；shell=False 不受空格/中文/& 等影响，且
            # Windows 文件名里不能有双引号，所以不会破坏引号。
            subprocess.Popen(f'explorer /select,"{target}"', close_fds=True)
        elif platform == "mac":
            subprocess.Popen(["open", "-R", str(target)])
        else:
            folder = target if target.is_dir() else target.parent
            subprocess.Popen(["xdg-open", str(folder)])
        return True
    except Exception:                                  # noqa: BLE001
        return False
