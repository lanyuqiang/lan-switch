"""协议层与按键映射的单元测试. 可在任意平台运行: python -m unittest discover -s tests"""

import json
import os
import socket
import socketserver
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from protocol import HEADER, MsgType, encode, make_message, read_message
from keymap import (
    mac_code_to_name, name_to_mac_code, name_to_win_vk, win_vk_to_name,
)


class TestProtocol(unittest.TestCase):
    def test_roundtrip(self):
        msg = make_message(MsgType.KEY, name="a", down=True,
                           mods={"ctrl": True, "shift": False})
        raw = encode(msg)
        self.assertEqual(len(raw), HEADER.size + len(raw) - HEADER.size)
        decoded = json.loads(raw[HEADER.size:].decode("utf-8"))
        self.assertEqual(decoded["t"], MsgType.KEY)
        self.assertEqual(decoded["name"], "a")
        self.assertTrue(decoded["mods"]["ctrl"])

    def test_tcp_stream(self):
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.sendall(encode(make_message(MsgType.PONG)))

        srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            sock = socket.create_connection(srv.server_address, timeout=2)
            msg = read_message(sock)
            self.assertEqual(msg["t"], MsgType.PONG)
            sock.close()
        finally:
            srv.shutdown()
            srv.server_close()


class TestKeymap(unittest.TestCase):
    def test_mac_letters(self):
        for c in "abcdefghijklmnopqrstuvwxyz":
            self.assertEqual(mac_code_to_name(name_to_mac_code(c)), c)

    def test_win_letters(self):
        for c in "abcdefghijklmnopqrstuvwxyz":
            self.assertEqual(win_vk_to_name(name_to_win_vk(c)), c)

    def test_special_keys(self):
        for name in ("return", "space", "escape", "left", "up", "f12", "cmd"):
            self.assertIsNotNone(name_to_mac_code(name), name)
            self.assertIsNotNone(name_to_win_vk(name), name)


if __name__ == "__main__":
    unittest.main()
