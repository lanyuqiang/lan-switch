"""TCP 长连接对端: 服务端监听 / 客户端连接, 口令认证, 心跳, 自动重连.

握手流程 (server = 被动监听方):
  S -> C : HELLO(nonce)
  C -> S : HELLO(digest=sha256(token:nonce))
  S -> C : HELLO(ack=1)         # 校验通过后确认
双方收到 ack / 校验通过后触发 on_connected.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import socket
import struct
import sys
import threading
from typing import Callable, Optional

from protocol import MsgType, Peer, make_message

log = logging.getLogger("netpeer")


def _digest(token: str, nonce: str) -> str:
    return hashlib.sha256(f"{token}:{nonce}".encode("utf-8")).hexdigest()


def _set_send_timeout(sock: socket.socket, seconds: float) -> None:
    """只给「发送」加超时, 接收保持无限等待以维持长连接.

    socket.sendall 默认无超时: 对端不读时可能永久阻塞. 该调用方若位于
    输入钩子/界面线程上会直接冻结输入或页面, 因此必须在内核层设上限.
    """
    try:
        if sys.platform == "win32":
            # Windows: SO_SNDTIMEO 是 DWORD (毫秒)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                            struct.pack("<I", int(seconds * 1000)))
        else:
            # POSIX: struct timeval { long tv_sec; long tv_usec; }
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                            struct.pack("ll", int(seconds), 0))
    except (OSError, AttributeError, struct.error):
        pass


class NetPeer:
    """管理与唯一对端的连接."""

    def __init__(
        self,
        token: str,
        on_message: Callable[[dict], None],
        on_connected: Callable[[], None] | None = None,
        on_disconnected: Callable[[], None] | None = None,
    ):
        self.token = token
        self.on_message = on_message
        self.on_connected = on_connected
        self.on_disconnected = on_disconnected
        self.peer: Optional[Peer] = None
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._hello_ok = threading.Event()
        self._server_mode = False

    # ---------- 对外 API ----------
    def set_server_mode(self, enabled: bool) -> None:
        self._server_mode = enabled

    def is_connected(self) -> bool:
        return self._hello_ok.is_set() and self.peer is not None

    def start_server(self, host: str, port: int) -> None:
        t = threading.Thread(target=self._server_loop, args=(host, port), daemon=True)
        t.start()
        self._threads.append(t)

    def start_client(self, host: str, port: int) -> None:
        t = threading.Thread(target=self._client_loop, args=(host, port), daemon=True)
        t.start()
        self._threads.append(t)

    def send(self, msg: dict) -> bool:
        peer = self.peer
        if peer is None or not self._hello_ok.is_set():
            return False
        try:
            peer.send(msg)
            return True
        except OSError as exc:
            log.warning("send failed: %s", exc)
            return False

    def stop(self) -> None:
        self._stop.set()
        self._close()

    def heartbeat(self, interval: float = 10.0) -> None:
        def loop() -> None:
            while not self._stop.is_set():
                if self._stop.wait(interval):
                    break
                self.send(make_message(MsgType.PING))
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        self._threads.append(t)

    # ---------- 内部 ----------
    def _close(self) -> None:
        peer, self.peer = self.peer, None
        sock, self._sock = self._sock, None
        was_ok = self._hello_ok.is_set()
        self._hello_ok.clear()
        if peer:
            peer.close()
        elif sock:
            try:
                sock.close()
            except OSError:
                pass
        if was_ok and self.on_disconnected:
            try:
                self.on_disconnected()
            except Exception:
                log.exception("on_disconnected failed")

    def _server_loop(self, host: str, port: int) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, port))
        srv.listen(1)
        srv.settimeout(1.0)
        log.info("listening on %s:%d", host, port)
        while not self._stop.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            log.info("accepted from %s", addr)
            self._handle(conn)
        srv.close()

    def _client_loop(self, host: str, port: int) -> None:
        while not self._stop.is_set():
            try:
                conn = socket.create_connection((host, port), timeout=3)
                log.info("connected to %s:%d", host, port)
                self._handle(conn)
            except OSError as exc:
                log.debug("connect failed: %s", exc)
            if not self._stop.is_set():
                self._stop.wait(2.0)

    def _handle(self, conn: socket.socket) -> None:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # create_connection(timeout=3) 与 accept() 继承的 socket 超时会被
        # 长连接的 recv() 用到, 导致空闲 1~3 秒就误判断线、不断重连.
        # 恢复为阻塞读, 再单独给发送加超时, 避免 sendall 无限阻塞.
        try:
            conn.settimeout(None)
        except OSError:
            pass
        _set_send_timeout(conn, 2.0)
        peer = Peer(conn)
        self._sock = conn
        self.peer = peer
        nonce = secrets.token_hex(16) if self._server_mode else ""
        try:
            if self._server_mode:
                peer.send(make_message(MsgType.HELLO, nonce=nonce))
            while not self._stop.is_set():
                msg = peer.recv()
                kind = msg.get("t")

                if kind == MsgType.HELLO:
                    if self._server_mode:
                        if msg.get("ack"):
                            self._mark_connected()
                        elif msg.get("digest") == _digest(self.token, nonce):
                            peer.send(make_message(MsgType.HELLO, ack=1))
                            self._mark_connected()
                        else:
                            log.warning("auth failed from peer")
                            return
                    else:
                        if msg.get("ack"):
                            self._mark_connected()
                        elif msg.get("nonce"):
                            peer.send(make_message(
                                MsgType.HELLO,
                                digest=_digest(self.token, msg["nonce"]),
                            ))
                    continue

                if not self._hello_ok.is_set():
                    log.warning("drop message before handshake: %s", kind)
                    continue

                if kind == MsgType.PING:
                    peer.send(make_message(MsgType.PONG))
                    continue
                if kind == MsgType.PONG:
                    continue
                self.on_message(msg)
        except (EOFError, OSError, ValueError) as exc:
            log.debug("connection ended: %s", exc)
        finally:
            self._close()

    def _mark_connected(self) -> None:
        if self._hello_ok.is_set():
            return
        self._hello_ok.set()
        log.info("handshake ok")
        if self.on_connected:
            try:
                self.on_connected()
            except Exception:
                log.exception("on_connected failed")
