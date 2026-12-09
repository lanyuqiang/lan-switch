"""网络层集成测试: 本地回环验证握手、消息收发、认证失败拒绝."""

import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from netpeer import NetPeer
from protocol import MsgType, make_message


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestNetPeer(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.server_msgs: list[dict] = []
        self.client_msgs: list[dict] = []
        self.server_up = threading.Event()
        self.client_up = threading.Event()
        self.server = NetPeer("secret", self.server_msgs.append,
                              on_connected=self.server_up.set)
        self.server.set_server_mode(True)
        self.client = NetPeer("secret", self.client_msgs.append,
                              on_connected=self.client_up.set)
        self.server.start_server("127.0.0.1", self.port)
        time.sleep(0.2)
        self.client.start_client("127.0.0.1", self.port)

    def tearDown(self):
        self.client.stop()
        self.server.stop()

    def test_handshake_and_message(self):
        self.assertTrue(self.client_up.wait(3), "client handshake timeout")
        self.assertTrue(self.server_up.wait(3), "server handshake timeout")
        sent = make_message(MsgType.KEY, name="a", down=True, mods={})
        self.assertTrue(self.client.send(sent))
        deadline = time.time() + 3
        while time.time() < deadline and not self.server_msgs:
            time.sleep(0.05)
        self.assertTrue(self.server_msgs, "server did not receive message")
        self.assertEqual(self.server_msgs[0]["name"], "a")

    def test_wrong_token_rejected(self):
        bad = NetPeer("wrong", lambda m: None, on_connected=self.client_up.clear)
        bad.start_client("127.0.0.1", self.port)
        time.sleep(1.0)
        self.assertFalse(bad._hello_ok.is_set(), "wrong token should not pass auth")
        bad.stop()


if __name__ == "__main__":
    unittest.main()
