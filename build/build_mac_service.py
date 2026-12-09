"""构建 Mac 后台常驻版 .app 与交付 zip。

要点：zipfile 必须显式写 Unix 权限位，否则解压后
.app/Contents/MacOS/... 和 .command 脚本没有 +x，用户双击会失败。
"""
from __future__ import annotations

import os
import stat
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
SPEC = ROOT / "局域网双机协同-后台服务.spec"
# 允许用新目录构建: PyInstaller --noconfirm 会清空旧 dist, 在某些环境里
# 会触发批量删除保护. 换一个全新目录即可, 不需要删任何历史产物.
DIST = ROOT / os.environ.get("LANSWITCH_DIST_DIR", "dist-service")
WORK = ROOT / os.environ.get("LANSWITCH_WORK_DIR", "build-service")
SERVICE = ROOT / "macservice"
OUT = ROOT / "局域网双机协同-Mac版-后台服务.zip"
APP_NAME = "局域网双机协同.app"


def build_app() -> Path:
    env = os.environ.copy()
    # 避免 PyInstaller 往 ~/Library/Application Support 写缓存导致 codesign 沙箱失败
    env["PYINSTALLER_CONFIG_DIR"] = str(ROOT / ".pyinstaller")
    subprocess.run([
        str(VENV / "bin" / "pyinstaller"),
        "--noconfirm",
        "--distpath", str(DIST),
        "--workpath", str(WORK),
        str(SPEC),
    ], cwd=ROOT, env=env, check=True)
    app = DIST / APP_NAME
    exe = app / "Contents" / "MacOS" / "局域网双机协同"
    if not exe.is_file():
        raise SystemExit(f"构建失败：缺少 {exe}")
    exe.chmod(0o755)
    return app


def add_tree(zf: zipfile.ZipFile, root: Path, prefix: str) -> None:
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        arc = f"{prefix}/{rel}"
        if path.is_symlink():
            zi = zipfile.ZipInfo(arc)
            zi.create_system = 3
            zi.external_attr = (0o777 | stat.S_IFLNK) << 16
            zf.writestr(zi, os.readlink(path).encode("utf-8"))
            continue
        if path.is_dir():
            zi = zipfile.ZipInfo(arc + "/")
            zi.create_system = 3
            zi.external_attr = (0o755 | stat.S_IFDIR) << 16
            zf.writestr(zi, b"")
            continue
        zi = zipfile.ZipInfo(arc)
        zi.create_system = 3
        mode = 0o755 if (path.stat().st_mode & 0o111) else 0o644
        zi.external_attr = (mode | stat.S_IFREG) << 16
        zi.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(zi, path.read_bytes())


def add_file(zf: zipfile.ZipFile, path: Path, arc: str, executable: bool = False) -> None:
    zi = zipfile.ZipInfo(arc)
    zi.create_system = 3
    zi.external_attr = ((0o755 if executable else 0o644) | stat.S_IFREG) << 16
    zi.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(zi, path.read_bytes())


def build_zip(app: Path) -> None:
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as zf:
        add_tree(zf, app, APP_NAME)
        add_file(zf, SERVICE / "com.lanswitch.agent.plist",
                 "com.lanswitch.agent.plist")
        add_file(zf, SERVICE / "安装后台服务.command",
                 "安装后台服务.command", executable=True)
        add_file(zf, SERVICE / "卸载后台服务.command",
                 "卸载后台服务.command", executable=True)
        add_file(zf, SERVICE / "README-Mac-后台服务.txt",
                 "README-Mac-后台服务.txt")
    with zipfile.ZipFile(OUT) as zf:
        assert zf.testzip() is None, "zip 损坏"
        names = zf.namelist()
        for required in (
            f"{APP_NAME}/Contents/MacOS/局域网双机协同",
            f"{APP_NAME}/Contents/Info.plist",
            "安装后台服务.command", "卸载后台服务.command",
            "com.lanswitch.agent.plist", "README-Mac-后台服务.txt",
        ):
            assert required in names, f"zip 缺少 {required}"
        for name in (f"{APP_NAME}/Contents/MacOS/局域网双机协同",
                     "安装后台服务.command", "卸载后台服务.command"):
            mode = zf.getinfo(name).external_attr >> 16
            assert mode & stat.S_IXUSR, f"{name} 缺少执行权限: {oct(mode)}"
    print(f"mac service zip: {OUT}  {OUT.stat().st_size / 1024 / 1024:.1f} MB")


def main() -> None:
    app = build_app()
    build_zip(app)


if __name__ == "__main__":
    main()
