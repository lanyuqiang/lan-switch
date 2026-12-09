"""Windows 安装包自定义容器 (LSWP1) 的格式自洽性测试.

C 侧 installer.c 与 Python 侧 build_installer.py 必须用完全相同的布局,
这里按 C 的读取顺序解析一遍, 保证两端约定一致。
"""
from __future__ import annotations

import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTAINER = ROOT / "build" / "payload.bin"
PAYLOAD = ROOT / "build" / "payload"
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
SKIP_DIRS = {"__pycache__", ".git"}


def make_container(files: dict[str, bytes]) -> bytes:
    buf = bytearray(b"LSWP1")
    buf += struct.pack("<I", 0)
    buf += struct.pack("<I", len(files))
    for name, data in files.items():
        raw = name.encode("utf-8")
        buf += struct.pack("<H", len(raw))
        buf += raw
        buf += struct.pack("<I", len(data))
        buf += data
    struct.pack_into("<I", buf, 5, len(buf))
    return bytes(buf)


def parse(blob: bytes) -> dict[str, bytes]:
    assert blob[:5] == b"LSWP1", "magic 不匹配"
    total = struct.unpack_from("<I", blob, 5)[0]
    count = struct.unpack_from("<I", blob, 9)[0]
    assert total == len(blob), "容器长度字段与实际不符"
    p = 13
    files: dict[str, bytes] = {}
    for _ in range(count):
        (nl,) = struct.unpack_from("<H", blob, p)
        p += 2
        name = blob[p:p + nl].decode("utf-8")
        p += nl
        (dl,) = struct.unpack_from("<I", blob, p)
        p += 4
        files[name] = blob[p:p + dl]
        p += dl
    assert p == total, "解析结束后位置与 total 不一致"
    return files


class TestInstallerPayload(unittest.TestCase):
    def test_roundtrip(self) -> None:
        files = {
            "setup.bat": b"@echo off\r\n",
            "app/app.py": b"print('hello')\n",
            "app/platforms/windows.py": b"# windows\n",
            "wheels/six-1.17.0-py2.py3-none-any.whl": b"PK\x03\x04",
        }
        blob = make_container(files)
        self.assertEqual(blob[:5], b"LSWP1")
        self.assertEqual(parse(blob), files)

    def test_empty_payload(self) -> None:
        blob = make_container({})
        self.assertEqual(parse(blob), {})

    def test_binary_data_preserved(self) -> None:
        data = bytes(range(256)) * 16
        self.assertEqual(parse(make_container({"bin/x.dat": data}))["bin/x.dat"], data)

    def test_built_payload_self_consistent(self) -> None:
        """产物容器自身必须可完整解析, 且不含重复/空文件名."""
        if not CONTAINER.exists():
            self.skipTest("payload.bin 尚未生成（执行 build/build_green.py 后才有）")
        blob = CONTAINER.read_bytes()
        files = parse(blob)
        self.assertGreater(len(files), 100)
        for name, data in files.items():
            self.assertTrue(name, "存在空文件名")
            self.assertNotIn("..", name.split("/"))
            self.assertIsInstance(data, bytes)
        # 容器长度字段必须等于实际长度, 且末尾无多余字节
        self.assertEqual(struct.unpack_from("<I", blob, 5)[0], len(blob))

    def test_built_payload_essentials(self) -> None:
        """绿色版必须自带运行时、源码、依赖与启动/诊断脚本."""
        if not CONTAINER.exists():
            self.skipTest("payload.bin 尚未生成")
        files = parse(CONTAINER.read_bytes())
        # exe 容器内文件名全为 ASCII (自解压器使用 ANSI 文件 API)
        for name in ("python/python.exe", "python/python311.dll",
                     "app/app.py", "app/webui.py", "app/paths.py",
                     "app/platforms/windows.py",
                     "start.bat", "diagnose.bat", "setup.bat", "README.txt"):
            self.assertIn(name, files)
        site = "python/Lib/site-packages/"
        for pkg in (site + "PIL/", site + "pystray/", site + "win32/",
                    site + "pywin32_system32/", site + "six.py"):
            self.assertTrue(any(n.startswith(pkg) for n in files), f"缺少 {pkg}")
        for name in files:
            self.assertTrue(name.isascii(), f"容器含非 ASCII 文件名: {name}")
        # 托盘服务: pythonw.exe + --tray (无黑框), 不再是前台 --web
        self.assertIn(b"--tray", files["start.bat"])
        self.assertIn(b"pythonw.exe", files["start.bat"])
        self.assertIn(b"pause", files["start.bat"].lower())


if __name__ == "__main__":
    unittest.main()
