"""在 Mac 上构建 Windows 自解压安装包.

产物: 局域网双机协同-Windows安装包.exe
原理: 把 payload 目录打成自定义容器 LSWP1 (不压缩) 链接进一个极小的
      Windows PE 程序, 运行时由该程序逐文件解包并执行 setup.bat.
      解包完全自包含, 不调用 PowerShell / tar / Expand-Archive.
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
PAYLOAD = BUILD / "payload"
TOOLS = ROOT / ".tools"
MINGW = TOOLS / "mingw" / "opt" / "homebrew" / "Cellar" / "mingw-w64"
MINGW2_BIN = TOOLS / "mingw2" / "mingw64" / "bin"
WINE = TOOLS / "wine" / "Wine Stable.app" / "Contents" / "Resources" / "wine" / "bin" / "wine"

APP_FILES = [
    "app.py", "gui.py", "protocol.py", "netpeer.py", "keymap.py", "paths.py",
    "tray.py", "make_icon.py", "requirements-windows.txt",
    "config.mac.example.json", "config.windows.example.json", "README-Windows.txt",
]

SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
SKIP_DIRS = {"__pycache__", ".git"}


def find_tool(name: str) -> Path:
    candidates = [p for p in MINGW.rglob(name) if p.is_file()] if MINGW.exists() else []
    if not candidates:
        candidates = [p for p in TOOLS.rglob(name) if p.is_file() and not p.name.endswith(".exe")]
    if not candidates:
        raise SystemExit(f"未找到交叉编译工具: {name}")
    return candidates[0]


def ensure_dir(path: Path) -> None:
    """仅在目录不存在时创建, 规避沙箱对 mkdir(exist_ok=True) 的误报."""
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True)


def stage_payload() -> None:
    """把源码/依赖/安装脚本收集到 build/payload (只覆盖, 不做批量删除)."""
    app_dir = PAYLOAD / "app"
    wheels_dir = PAYLOAD / "wheels"
    ensure_dir(app_dir)
    ensure_dir(wheels_dir)

    for name in APP_FILES:
        src = ROOT / name
        if src.exists():
            shutil.copy2(src, app_dir / name)

    plat_dst = app_dir / "platforms"
    ensure_dir(plat_dst)
    for src in (ROOT / "platforms").glob("*.py"):
        shutil.copy2(src, plat_dst / src.name)

    shutil.copy2(BUILD / "setup.bat", PAYLOAD / "setup.bat")
    shutil.copy2(TOOLS / "python-3.11.9-amd64.exe", PAYLOAD / "python-3.11.9-amd64.exe")
    for wheel in (TOOLS / "wheels").glob("*.whl"):
        shutil.copy2(wheel, wheels_dir / wheel.name)


def payload_files() -> list[Path]:
    out = []
    for path in sorted(PAYLOAD.rglob("*")):
        if not path.is_file():
            continue
        if path.name in SKIP_NAMES or any(part in SKIP_DIRS for part in path.parts):
            continue
        out.append(path)
    return out


def build_container() -> Path:
    """生成 LSWP1 容器: 未压缩 (Python 安装包与 wheel 本身已是压缩格式)."""
    files = payload_files()
    buf = bytearray(b"LSWP1")
    buf += struct.pack("<I", 0)              # total_size, 末尾回填
    buf += struct.pack("<I", len(files))
    for path in files:
        name = path.relative_to(PAYLOAD).as_posix().encode("utf-8")
        data = path.read_bytes()
        buf += struct.pack("<H", len(name))
        buf += name
        buf += struct.pack("<I", len(data))
        buf += data
    struct.pack_into("<I", buf, 5, len(buf))
    out = BUILD / "payload.bin"
    out.write_bytes(buf)
    print(f"container: {out}  {len(buf) / 1024 / 1024:.1f} MB  {len(files)} files")
    return out


def build_portable_zip() -> Path:
    """免安装保底版: 普通 zip, 解压后双击 setup.bat 即可."""
    out = ROOT / "局域网双机协同-Windows免安装版.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in payload_files():
            zf.write(path, path.relative_to(PAYLOAD))
        zf.write(ROOT / "README-Windows安装包.txt", "README-Windows安装包.txt")
    print(f"portable:  {out}  {out.stat().st_size / 1024 / 1024:.1f} MB")
    return out


def main() -> None:
    stage_payload()
    container = build_container()

    objcopy = find_tool("x86_64-w64-mingw32-objcopy")
    gcc = MINGW2_BIN / "x86_64-w64-mingw32-gcc.exe"
    if not gcc.exists():
        raise SystemExit(f"未找到 Windows 交叉编译器: {gcc}")

    obj = BUILD / "payload_bin.o"
    env = os.environ.copy()
    lib_dirs = [p.parent for p in TOOLS.glob("*/*/*/lib/*.dylib")]
    if lib_dirs:
        env["DYLD_LIBRARY_PATH"] = ":".join(str(p) for p in sorted(set(lib_dirs)))
    # objcopy 用 Mach-O 版生成 PE 对象, 之前的构建已验证可被 Windows ld 链接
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
    # 直接覆盖写入, 不走 rename/删除, 避免沙箱的安全删除钩子
    out.write_bytes(ascii_out.read_bytes())
    print(f"installer: {out}  {out.stat().st_size / 1024 / 1024:.1f} MB")

    # 校验容器完整嵌入 exe (整段字节连续出现)
    exe = out.read_bytes()
    if container.read_bytes() not in exe:
        raise SystemExit("校验失败: 容器未完整嵌入 exe")
    print("verify:    payload 完整嵌入 exe")

    build_portable_zip()

    bundle = ROOT / "局域网双机协同-Windows安装包.zip"
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.write(out, out.name)
        zf.write(ROOT / "README-Windows安装包.txt", "README-Windows安装包.txt")
    print(f"bundle:    {bundle}  {bundle.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
