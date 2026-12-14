"""局域网双机协同工具 - 线协议定义.

帧格式: 4 字节大端长度 + UTF-8 JSON 载荷.
二进制数据(文件内容)用 base64 嵌在 JSON 中, 分片传输.
"""

from __future__ import annotations

import base64
import json
import struct
import time
from typing import Any

HEADER = struct.Struct(">I")
MAX_FRAME = 16 * 1024 * 1024  # 单帧上限 16MB


class MsgType:
    HELLO = "hello"          # 认证握手
    PING = "ping"
    PONG = "pong"
    KEY = "key"              # 键盘事件
    MOUSE = "mouse"          # 鼠标事件
    CLIP_TEXT = "clip_text"  # 文字剪贴板
    CLIP_FILES = "clip_files"  # 文件剪贴板元信息
    FILE_CHUNK = "file_chunk"  # 文件分片
    SWITCH = "switch"        # 本端已成功切换显示器, 通知对端转移焦点
    DISPLAY = "display"      # (兼容旧版) 请求对端把显示器切回本机
    STATE = "state"          # 状态同步
    SWITCH_REQUEST = "switch_request"  # 请对端代执行 DDC 切换 (rid/focus)
    SWITCH_RESULT = "switch_result"    # 代切结果回执, 成功后才允许转移焦点
    # 启动/重连时客户端查询显示器当前输入源, 服务端只读 DDC 回执,
    # 让菜单栏焦点与实际显示端一致. 绝不写 VCP.
    FOCUS_QUERY = "focus_query"
    FOCUS_REPLY = "focus_reply"
    # 跨屏协同模式: 不切显示器输入源, 两端各显示各的屏, 鼠标滑到拼接边缘
    # 时转移键鼠焦点. focus 为新的焦点端, u 是光标沿交界边的相对位置(0~1),
    # 接收端据此把光标放到交界边缘内侧, 保证跨屏手感连续.
    SPAN_FOCUS = "span_focus"


def now() -> float:
    return time.time()


def make_message(kind: str, **payload: Any) -> dict[str, Any]:
    msg: dict[str, Any] = {"t": kind, "ts": now()}
    msg.update(payload)
    return msg


def encode(msg: dict[str, Any]) -> bytes:
    raw = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_FRAME:
        raise ValueError(f"frame too large: {len(raw)}")
    return HEADER.pack(len(raw)) + raw


def recv_exact(sock, n: int) -> bytes:
    """从 socket 精确读取 n 字节, 连接关闭时抛 EOFError."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("connection closed")
        buf.extend(chunk)
    return bytes(buf)


def read_message(sock) -> dict[str, Any]:
    header = recv_exact(sock, HEADER.size)
    (length,) = HEADER.unpack(header)
    if length > MAX_FRAME:
        raise ValueError(f"illegal frame length: {length}")
    raw = recv_exact(sock, length)
    return json.loads(raw.decode("utf-8"))


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


class Peer:
    """线程安全的消息收发封装, 由网络层使用."""

    def __init__(self, sock):
        self.sock = sock
        self._send_lock = __import__("threading").Lock()

    def send(self, msg: dict[str, Any]) -> None:
        data = encode(msg)
        with self._send_lock:
            self.sock.sendall(data)

    def recv(self) -> dict[str, Any]:
        return read_message(self.sock)

    def close(self) -> None:
        try:
            self.sock.shutdown(2)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
