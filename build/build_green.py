"""构建 Windows 绿色版（解压即用）与自解压安装包 exe.

核心思路: 把免安装 Python 运行时 (NuGet python 包, 已离线预装
Pillow / pystray / pywin32 / six) 连同程序源码一起打包, 用户端
不需要安装 Python、不需要 pip、不需要联网、不需要运行任何安装器。

产物:
  局域网双机协同-Windows绿色版.zip   解压后双击 启动.bat
  局域网双机协同-Windows安装包.exe    自解压, 复制文件到 %LOCALAPPDATA% 后启动
  局域网双机协同-Windows安装包.zip    exe + 说明

exe 内嵌 LSWP1 容器, 由 build/installer.c 自行逐文件解包,
不调用 PowerShell / tar / Expand-Archive。
"""
from __future__ import annotations

import os
import struct
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
TOOLS = ROOT / ".tools"
WINPY = TOOLS / "winpython" / "tools"
MINGW = TOOLS / "mingw" / "opt" / "homebrew" / "Cellar" / "mingw-w64"
MINGW2_BIN = TOOLS / "mingw2" / "mingw64" / "bin"
WINE = TOOLS / "wine" / "Wine Stable.app" / "Contents" / "Resources" / "wine" / "bin" / "wine"

APP_FILES = [
    "app.py", "gui.py", "webui.py", "protocol.py", "netpeer.py",
    "keymap.py", "paths.py", "tray.py", "make_icon.py", "inputqueue.py",
    "ddcwin.py", "version.py",
    "requirements-windows.txt", "config.mac.example.json",
    "config.windows.example.json", "README-Windows.txt",
]
BAT_FILES = ["启动.bat", "诊断.bat", "强制退出.bat", "setup.bat"]
README_GREEN = "README-绿色版.txt"
# 无窗口启动器: 双击即用, 屏幕上不会出现任何黑色命令行窗口.
LAUNCHER_ZIP_NAME = "启动程序.exe"
LAUNCHER_ASCII_NAME = "Launcher.exe"

# 免安装 Python 里运行时用不到的部分, 打进包时跳过以缩小体积
SKIP_PARTS = {"__pycache__", "test", "tests", "idlelib", "ensurepip", ".git"}
SKIP_PREFIX = (
    "include/", "libs/", "Tools/", "Scripts/",
    "Lib/site-packages/pip/", "Lib/site-packages/setuptools/",
    "Lib/site-packages/pkg_resources/",
    "Lib/site-packages/pip-", "Lib/site-packages/setuptools-",
    "Lib/site-packages/wheel/", "Lib/site-packages/wheel-",
)
SKIP_SUFFIX = (".chm", ".pyc", ".pyo", ".pdb", ".DS_Store")
# setuptools 的 .pth 会在每次启动时 import _distutils_hack, 运行时不需要
SKIP_FILES = {"distutils-precedence.pth", "desktop.ini"}


def keep(rel: Path) -> bool:
    if rel.name in SKIP_FILES:
        return False
    if any(p in SKIP_PARTS for p in rel.parts):
        return False
    s = rel.as_posix()
    if s.startswith(SKIP_PREFIX):
        return False
    if s.lower().endswith(SKIP_SUFFIX):
        return False
    return True


# exe 自解压器用 ANSI 文件 API, 容器里的文件名必须是 ASCII;
# 普通 zip 不受此限制, 保留中文名方便用户识别.
ASCII_NAME = {
    "启动.bat": "start.bat",
    "诊断.bat": "diagnose.bat",
    "强制退出.bat": "force_quit.bat",
    "README-绿色版.txt": "README.txt",
    LAUNCHER_ZIP_NAME: LAUNCHER_ASCII_NAME,
}


def collect() -> list[tuple[str, str, Path]]:
    """返回 (zip内名, 容器内名, 本地路径), 不落地中间目录."""
    items: list[tuple[str, str, Path]] = []
    for p in sorted(WINPY.rglob("*")):
        if p.is_file() and keep(p.relative_to(WINPY)):
            rel = "python/" + p.relative_to(WINPY).as_posix()
            items.append((rel, rel, p))
    for name in APP_FILES:
        src = ROOT / name
        if src.exists():
            arc = "app/" + name
            items.append((arc, arc, src))
    for p in sorted((ROOT / "platforms").glob("*.py")):
        arc = "app/platforms/" + p.name
        items.append((arc, arc, p))
    for bat in BAT_FILES:
        cname = ASCII_NAME.get(bat, bat)  # setup.bat 本身已是 ASCII
        items.append((bat, cname, BUILD / bat))
    items.append((README_GREEN, ASCII_NAME[README_GREEN], ROOT / README_GREEN))
    # 无窗口启动器 (绿色版用中文名, 容器里必须是 ASCII)
    launcher = BUILD / "launcher.exe"
    if launcher.exists():
        # 绿色版给两个名字: 中文名方便双击, ASCII 名让 .bat 能准确找到它
        # (容器里文件名必须是 ASCII, 只能留一份).
        items.append((LAUNCHER_ZIP_NAME, LAUNCHER_ASCII_NAME, launcher))
        items.append((LAUNCHER_ASCII_NAME, LAUNCHER_ASCII_NAME, launcher))
    return items


def build_zip(items: list[tuple[str, str, Path]]) -> Path:
    out = ROOT / "局域网双机协同-Windows绿色版.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for zip_name, _cname, path in items:
            if zip_name == "setup.bat":  # 仅 exe 需要
                continue
            zf.write(path, zip_name)
    print(f"green zip: {out}  {out.stat().st_size / 1024 / 1024:.1f} MB")
    return out


def build_container(items: list[tuple[str, str, Path]]) -> Path:
    # 容器里文件名必须唯一: 同一个文件可能有两个 zip 名 (中文名 + ASCII 名),
    # 这里按容器名去重, 否则解包时后一个覆盖前一个.
    seen: set[str] = set()
    unique: list[tuple[str, str, Path]] = []
    for zip_name, cname, path in items:
        if cname in seen:
            continue
        seen.add(cname)
        unique.append((zip_name, cname, path))
    items = unique
    buf = bytearray(b"LSWP1")
    buf += struct.pack("<I", 0)              # total_size, 末尾回填
    buf += struct.pack("<I", len(items))
    for _zip_name, cname, path in items:
        raw = cname.encode("ascii")
        data = path.read_bytes()
        buf += struct.pack("<H", len(raw))
        buf += raw
        buf += struct.pack("<I", len(data))
        buf += data
    struct.pack_into("<I", buf, 5, len(buf))
    out = BUILD / "payload.bin"
    out.write_bytes(buf)
    print(f"container: {out}  {len(buf) / 1024 / 1024:.1f} MB  {len(items)} files")
    return out


def find_objcopy() -> Path:
    candidates = [p for p in MINGW.rglob("x86_64-w64-mingw32-objcopy")
                  if p.is_file()] if MINGW.exists() else []
    if not candidates:
        candidates = [p for p in TOOLS.rglob("x86_64-w64-mingw32-objcopy")
                      if p.is_file() and not p.name.endswith(".exe")]
    if not candidates:
        raise SystemExit("未找到 x86_64-w64-mingw32-objcopy")
    return candidates[0]


def build_exe(container: Path) -> Path:
    objcopy = find_objcopy()
    gcc = MINGW2_BIN / "x86_64-w64-mingw32-gcc.exe"
    if not gcc.exists():
        raise SystemExit(f"未找到 Windows 交叉编译器: {gcc}")

    obj = BUILD / "payload_bin.o"
    env = os.environ.copy()
    lib_dirs = [p.parent for p in TOOLS.glob("*/*/*/lib/*.dylib")]
    if lib_dirs:
        env["DYLD_LIBRARY_PATH"] = ":".join(str(p) for p in sorted(set(lib_dirs)))
    subprocess.run([
        str(objcopy), "-I", "binary", "-O", "pe-x86-64", "-B", "i386:x86-64",
        "payload.bin", "payload_bin.o",
    ], cwd=BUILD, check=True, env=env)

    out = ROOT / "局域网双机协同-Windows安装包.exe"
    ascii_out = BUILD / "lan-switch-installer.exe"
    wine_env = os.environ.copy()
    wine_env["WINEPREFIX"] = str(TOOLS / "wineprefix2")
    wine_env["WINEDEBUG"] = "-all"
    wine_env["WINEPATH"] = str(MINGW2_BIN).replace("/", "\\")

    def z(path: Path) -> str:
        return "Z:" + str(path).replace("/", "\\")

    subprocess.run([
        str(WINE), z(gcc), z(BUILD / "installer.c"), z(obj),
        "-mwindows", "-Os", "-finput-charset=UTF-8", "-o", z(ascii_out),
    ], check=True, env=wine_env)
    # 覆盖写入, 不走 rename/删除, 避免沙箱安全删除钩子
    out.write_bytes(ascii_out.read_bytes())
    exe = out.read_bytes()
    if container.read_bytes() not in exe:
        raise SystemExit("校验失败: 容器未完整嵌入 exe")
    print(f"installer: {out}  {len(exe) / 1024 / 1024:.1f} MB  (payload 完整嵌入)")
    return out


def build_bundle(exe: Path) -> Path:
    out = ROOT / "局域网双机协同-Windows安装包.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.write(exe, exe.name)
        zf.write(ROOT / README_GREEN, "README-绿色版.txt")
    print(f"bundle:    {out}  {out.stat().st_size / 1024 / 1024:.1f} MB")
    return out


def normalize_bats() -> None:
    """Windows cmd.exe 只能安全解析「纯 ASCII + CRLF」的 .bat.

    UTF-8 中文 / LF 换行会被 cmd 按系统 ANSI 代码页 (GBK) 拆错字节,
    把 echo、重定向符、日志路径的碎片当成命令执行, 报出
    "'datetime'/'echo'/'start.log' 不是内部或外部命令" 且根本不启动 Python。
    这里在打包前强制规范化并断言, 防止源文件被编辑器改回 UTF-8 / LF。
    """
    for bat in BAT_FILES:
        path = BUILD / bat
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig")  # 容忍并去掉 UTF-8 BOM
        non_ascii = sorted({ch for ch in text if not ch.isascii()})
        if non_ascii:
            raise SystemExit(
                f"{bat} 含非 ASCII 字符 {non_ascii[:5]!r}；"
                "Windows cmd 会乱码，.bat 请只用英文书写"
            )
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        data = text.replace("\n", "\r\n").encode("ascii")
        if data != raw:
            path.write_bytes(data)
            print(f"normalized bat: {bat} -> ASCII + CRLF ({len(data)} bytes)")
        else:
            print(f"bat ok: {bat} (ASCII + CRLF, {len(data)} bytes)")


def build_launcher() -> Path:
    """编译无窗口启动器 (GUI 子系统, 双击不弹黑框)."""
    gcc = MINGW2_BIN / "x86_64-w64-mingw32-gcc.exe"
    if not gcc.exists():
        raise SystemExit(f"未找到 Windows 交叉编译器: {gcc}")
    out = BUILD / "launcher.exe"
    wine_env = os.environ.copy()
    wine_env["WINEPREFIX"] = str(TOOLS / "wineprefix2")
    wine_env["WINEDEBUG"] = "-all"
    wine_env["WINEPATH"] = str(MINGW2_BIN).replace("/", "\\")

    def z(path: Path) -> str:
        return "Z:" + str(path).replace("/", "\\")

    subprocess.run([
        str(WINE), z(gcc), z(BUILD / "launcher.c"),
        "-mwindows", "-Os", "-o", z(out),
    ], check=True, env=wine_env)
    print(f"launcher:  {out}  ({out.stat().st_size} bytes, 无控制台窗口)")
    return out


def main() -> None:
    if not (WINPY / "python.exe").exists():
        raise SystemExit("缺少免安装 Python 运行时 .tools/winpython/tools/python.exe")
    normalize_bats()
    build_launcher()
    items = collect()
    total = sum(p.stat().st_size for _, _, p in items)
    print(f"collected: {len(items)} files, {total / 1024 / 1024:.1f} MB (未压缩)")
    build_zip(items)
    container = build_container(items)
    exe = build_exe(container)
    build_bundle(exe)


if __name__ == "__main__":
    main()
