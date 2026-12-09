"""跨平台按键码映射: 统一名称 <-> macOS 虚拟键码 / Windows 虚拟键码(VK).

统一名称采用类 X11 keysym 的小写写法, 便于两端一致.
"""

from __future__ import annotations

# macOS 虚拟键码 (ANSI 布局)
_MAC: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16,
    "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "9": 25, "7": 26, "8": 28, "0": 29,
    "equal": 24, "minus": 27, "bracketright": 30, "o": 31, "u": 32,
    "bracketleft": 33, "i": 34, "p": 35, "return": 36, "l": 37,
    "j": 38, "quote": 39, "k": 40, "semicolon": 41, "backslash": 42,
    "comma": 43, "slash": 44, "n": 45, "m": 46, "period": 47,
    "grave": 50, "tab": 48, "space": 49, "backspace": 51,
    "escape": 53, "delete": 117, "insert": 114, "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "shift": 56, "capslock": 57, "alt": 58, "ctrl": 59,
    "cmd": 55, "rightshift": 60, "rightalt": 61, "rightctrl": 62,
    "rightcmd": 54, "fn": 63,
    "kp0": 82, "kp1": 83, "kp2": 84, "kp3": 85, "kp4": 86,
    "kp5": 87, "kp6": 88, "kp7": 89, "kp8": 90, "kp9": 91,
    "kpperiod": 65, "kpmultiply": 67, "kpplus": 69, "kpminus": 78,
    "kpdivide": 75, "kpreturn": 76,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}

# Windows VK 码
_WIN: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "return": 0x0D, "shift": 0x10,
    "ctrl": 0x11, "alt": 0x12, "capslock": 0x14, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23,
    "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E,
    "cmd": 0x5B, "rightcmd": 0x5C,
    "semicolon": 0xBA, "equal": 0xBB, "comma": 0xBC, "minus": 0xBD,
    "period": 0xBE, "slash": 0xBF, "grave": 0xC0,
    "bracketleft": 0xDB, "backslash": 0xDC, "bracketright": 0xDD,
    "quote": 0xDE,
    "rightshift": 0xA1, "rightctrl": 0xA3, "rightalt": 0xA5,
    "kp0": 0x60, "kp1": 0x61, "kp2": 0x62, "kp3": 0x63, "kp4": 0x64,
    "kp5": 0x65, "kp6": 0x66, "kp7": 0x67, "kp8": 0x68, "kp9": 0x69,
    "kpmultiply": 0x6A, "kpplus": 0x6B, "kpminus": 0x6D,
    "kpperiod": 0x6E, "kpdivide": 0x6F, "kpreturn": 0x0D,
}

for _c in "abcdefghijklmnopqrstuvwxyz":
    _WIN[_c] = ord(_c.upper())
for _d in "0123456789":
    _WIN[_d] = ord(_d)
for _i in range(1, 13):
    _WIN[f"f{_i}"] = 0x6F + _i

MAC_CODE_TO_NAME: dict[int, str] = {v: k for k, v in _MAC.items()}
WIN_VK_TO_NAME: dict[int, str] = {v: k for k, v in _WIN.items()}

# _mac 按键码 -> 统一名称
def mac_code_to_name(code: int) -> str | None:
    return MAC_CODE_TO_NAME.get(code)


def name_to_mac_code(name: str) -> int | None:
    return _MAC.get(name)


def win_vk_to_name(vk: int) -> str | None:
    return WIN_VK_TO_NAME.get(vk)


def name_to_win_vk(name: str) -> int | None:
    return _WIN.get(name)
