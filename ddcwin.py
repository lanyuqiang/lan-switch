"""Windows 内置 DDC/CI: 切换显示器输入源无需任何第三方 exe.

原理 (Windows Vista+ 系统自带, 不用下载 ControlMyMonitor):
  user32!EnumDisplayMonitors                       -> HMONITOR
  dxva2!GetNumberOfPhysicalMonitorsFromHMONITOR   -> 物理显示器数量
  dxva2!GetPhysicalMonitorsFromHMONITOR           -> PHYSICAL_MONITOR 句柄
  dxva2!GetVCPFeatureAndVCPFeatureReply / SetVCPFeature
                                                  -> 读写 VCP 0x60 (Input Select)

重要: 所有 Win32 函数都显式声明 argtypes/restype. 64 位 Windows 上
HANDLE / HMONITOR 是 8 字节, ctypes 默认 c_int 会把句柄截断成 32 位
(之前剪贴板模块踩过同款坑). 本模块只在 win32 下加载 DLL, 在 macOS 上
import 是安全的 —— 不调用任何 Win32 函数, 便于单元测试做结构校验.
"""
from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger("ddcwin")

VCP_INPUT_SELECT = 0x60
_PHYSICAL_MONITOR_DESCRIPTION_SIZE = 128
_CCHDEVICENAME = 32

# 全部用固定宽度类型显式定义. wintypes 的 DWORD / LONG / WCHAR 在 macOS
# 上宽度与 Windows 不同 (LLP64 vs LP64), 用它写结构体在 Mac 上 size 会变,
# 也无法做跨平台 ABI 断言. 下面这些宽度与 Windows x64 ABI 严格一致.
_DWORD = ctypes.c_uint32
_BOOL = ctypes.c_int32
_BYTE = ctypes.c_ubyte
_HANDLE = ctypes.c_void_p

# WINFUNCTYPE 只存在于 Windows; macOS 上退化为 CFUNCTYPE 以便安全导入.
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)


class RECT(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int32)
                for n in ("left", "top", "right", "bottom")]


class PHYSICAL_MONITOR(ctypes.Structure):
    # sizeof = 8 + 128*2 = 264 (Windows x64)
    _fields_ = [
        ("hPhysicalMonitor", _HANDLE),
        ("szPhysicalMonitorDescription",
         ctypes.c_uint16 * _PHYSICAL_MONITOR_DESCRIPTION_SIZE),
    ]


class MONITORINFOEXW(ctypes.Structure):
    # sizeof = 4 + 16 + 16 + 4 + 32*2 = 104 (Windows x64)
    _fields_ = [
        ("cbSize", _DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", _DWORD),
        ("szDevice", ctypes.c_uint16 * _CCHDEVICENAME),
    ]


def _wstr(buf) -> str:
    """把 UTF-16 定宽数组解码成 Python 字符串 (截掉第一个 NUL 之后)."""
    try:
        raw = bytes(bytearray(buf)).decode("utf-16-le", errors="replace")
    except Exception:
        return ""
    return raw.split("\x00", 1)[0].strip()


MONITORENUMPROC = _FUNCTYPE(
    _BOOL,
    ctypes.c_void_p,                  # HMONITOR
    ctypes.c_void_p,                  # HDC
    ctypes.POINTER(RECT),             # LPRECT
    ctypes.c_ssize_t,                 # LPARAM
)

_user32 = None
_dxva2 = None
_load_error = ""


def _load() -> None:
    """延迟加载并声明所有 Win32 签名. 只调用一次, 失败也绝不抛异常."""
    global _user32, _dxva2, _load_error
    if sys.platform != "win32":
        _load_error = "内置 DDC 仅支持 Windows"
        return
    try:
        u = ctypes.WinDLL("user32", use_last_error=True)
        d = ctypes.WinDLL("dxva2", use_last_error=True)
    except Exception as exc:
        # 非 Windows (或裁剪过的 Python) 上没有 WinDLL / 没有 dxva2.dll,
        # 一律降级为「不可用」, 绝不把异常抛给网页/切换流程.
        _load_error = f"无法加载 user32/dxva2.dll：{exc}"
        log.warning("%s", _load_error)
        return

    u.EnumDisplayMonitors.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(RECT),
        MONITORENUMPROC, ctypes.c_ssize_t,
    ]
    u.EnumDisplayMonitors.restype = _BOOL
    u.GetMonitorInfoW.argtypes = [ctypes.c_void_p,
                                  ctypes.POINTER(MONITORINFOEXW)]
    u.GetMonitorInfoW.restype = _BOOL

    d.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_DWORD),
    ]
    d.GetNumberOfPhysicalMonitorsFromHMONITOR.restype = _BOOL
    d.GetPhysicalMonitorsFromHMONITOR.argtypes = [
        ctypes.c_void_p, _DWORD, ctypes.POINTER(PHYSICAL_MONITOR),
    ]
    d.GetPhysicalMonitorsFromHMONITOR.restype = _BOOL
    d.DestroyPhysicalMonitors.argtypes = [
        _DWORD, ctypes.POINTER(PHYSICAL_MONITOR),
    ]
    d.DestroyPhysicalMonitors.restype = _BOOL
    d.GetVCPFeatureAndVCPFeatureReply.argtypes = [
        _HANDLE, _BYTE, ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(_DWORD), ctypes.POINTER(_DWORD),
    ]
    d.GetVCPFeatureAndVCPFeatureReply.restype = _BOOL
    d.SetVCPFeature.argtypes = [_HANDLE, _BYTE, _DWORD]
    d.SetVCPFeature.restype = _BOOL

    _user32, _dxva2 = u, d


_load()


def available() -> bool:
    return _dxva2 is not None


def _enum_hmonitors() -> list[tuple[int, str]]:
    """枚举 HMONITOR 及其 Windows 设备名 (如 \\\\.\\DISPLAY1)."""
    if _user32 is None:
        return []
    found: list[tuple[int, str]] = []

    def _cb(hmon, _hdc, _lprc, _lparam):
        device = ""
        try:
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                device = _wstr(info.szDevice)
        except Exception:
            pass  # 设备名只是用来生成 key, 拿不到不影响读写
        found.append((hmon, device))
        return True

    proc = MONITORENUMPROC(_cb)
    try:
        _user32.EnumDisplayMonitors(None, None, proc, 0)
    except Exception as exc:
        log.warning("EnumDisplayMonitors failed: %s", exc)
    return found


def _read_vcp(handle) -> tuple[int | None, str]:
    """读 VCP 0x60 当前值, 返回 (值, 错误)."""
    cur = _DWORD(0)
    maximum = _DWORD(0)
    try:
        ok = _dxva2.GetVCPFeatureAndVCPFeatureReply(
            handle, VCP_INPUT_SELECT, None,
            ctypes.byref(cur), ctypes.byref(maximum),
        )
    except Exception as exc:
        return None, f"读取异常：{exc}"
    if not ok:
        return None, f"读取失败（GetLastError={ctypes.get_last_error()}，DDC/CI 可能未开启）"
    return int(cur.value), ""


def _physical(hmon):
    """返回 (数组, 数量, 错误). 调用方必须在 finally 里 DestroyPhysicalMonitors."""
    count = _DWORD(0)
    try:
        ok = _dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(
            hmon, ctypes.byref(count))
    except Exception as exc:
        return None, 0, f"枚举物理显示器异常：{exc}"
    if not ok or count.value <= 0:
        return None, 0, "该显示设备下没有物理显示器"
    n = int(count.value)
    arr = (PHYSICAL_MONITOR * n)()
    try:
        if not _dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, n, arr):
            return None, 0, "无法获取物理显示器句柄"
    except Exception as exc:
        return None, 0, f"获取物理显示器句柄异常：{exc}"
    return arr, n, ""


def _destroy(n: int, arr) -> None:
    try:
        _dxva2.DestroyPhysicalMonitors(n, arr)
    except Exception:
        pass


def _auto_key() -> str:
    """默认目标: 第一个枚举到的物理显示器 (通常就是主显示器/外接屏)."""
    for hmon, dev in _enum_hmonitors():
        arr, n, err = _physical(hmon)
        if arr is None:
            continue
        try:
            return f"{dev or 'DISPLAY'}#{0}"
        finally:
            _destroy(n, arr)
    return ""


def list_monitors() -> list[dict]:
    """列出物理显示器及其 VCP 60 当前输入源值 (纯数据, 不含句柄)."""
    if _dxva2 is None:
        return []
    out: list[dict] = []
    for hmon, dev in _enum_hmonitors():
        arr, n, err = _physical(hmon)
        if arr is None:
            log.warning("physical monitors for %s: %s", dev, err)
            continue
        try:
            for i in range(n):
                desc = (_wstr(arr[i].szPhysicalMonitorDescription)
                        or f"Monitor{i}")
                value, verr = _read_vcp(arr[i].hPhysicalMonitor)
                out.append({
                    "key": f"{dev or 'DISPLAY'}#{i}",
                    "device": dev,
                    "description": desc,
                    "current": value,
                    "error": verr,
                })
        finally:
            _destroy(n, arr)
    return out


def get_input_source(monitor_key: str = "") -> tuple[int | None, str]:
    """只读当前 VCP 0x60. 返回 (当前值, 详情), 绝不写 VCP.

    monitor_key 为空 / auto / primary 时取第一块可读取的物理显示器; 这与
    set_input_source() 的目标选择规则一致. 读取失败时返回 (None, 原因),
    调用方必须保持原状态, 不能据此转移焦点.
    """
    if sys.platform != "win32" or _dxva2 is None:
        return None, _load_error or "内置 DDC 不可用"
    wanted = (monitor_key or "").strip()
    auto = wanted.lower() in ("", "auto", "primary", "主显示器")
    last_error = "没有检测到可读取的物理显示器"
    for hmon, dev in _enum_hmonitors():
        arr, n, err = _physical(hmon)
        if arr is None:
            last_error = err
            continue
        try:
            for i in range(n):
                key = f"{dev or 'DISPLAY'}#{i}"
                if not auto and key != wanted:
                    continue
                value, verr = _read_vcp(arr[i].hPhysicalMonitor)
                if value is None:
                    last_error = f"{key}: {verr}"
                    continue
                return value, f"{key}: VCP 60 当前输入源值 = {value}"
        finally:
            _destroy(n, arr)
    return None, last_error


def probe() -> dict:
    """只读探测: 给网页「探测显示器」按钮用, 绝不写 VCP."""
    if sys.platform != "win32":
        return {"ok": False, "monitors": [],
                "message": "内置 DDC 探测仅支持 Windows；Mac 端请在 Windows 端探测。"}
    if _dxva2 is None:
        return {"ok": False, "monitors": [],
                "message": f"内置 DDC 不可用：{_load_error or 'dxva2.dll 未加载'}"
                           "。可在配置里把切换方式改回「外部命令」。"}
    mons = list_monitors()
    if not mons:
        return {"ok": False, "monitors": [],
                "message": "没有检测到支持 DDC/CI 的物理显示器。请确认："
                           "1) 显示器 OSD 菜单已开启 DDC/CI；"
                           "2) 视频线直连（DisplayLink 扩展坞不传 DDC）；"
                           "3) 没有走 KVM/转接器。"}
    lines = ["内置 DDC 探测完成（只读，未切换输入源）：", ""]
    for m in mons:
        if m["current"] is None:
            lines.append(f"- {m['description']}  [{m['key']}]  "
                         f"VCP 60 读取失败：{m['error']}")
        else:
            lines.append(f"- {m['description']}  [{m['key']}]  "
                         f"VCP 60 当前输入源值 = {m['current']}")
    lines += [
        "",
        "怎么拿两个值（必须人工按显示器 OSD 按键，程序代替不了）：",
        "  1. 现在屏幕显示 Windows，上面的当前值 = 值 B（切回 Windows 用）。",
        "  2. 按显示器 OSD 按键切到 Mac，再点一次本按钮，新的当前值 = 值 A。",
        "  3. 把值 A 填进「切到 Mac 的输入源值」，值 B 填进「切回 Windows 的输入源值」。",
        "",
        "提示：若屏幕显示 Mac 时这里读不到值，说明显示器不允许非活跃输入口",
        "访问 DDC，此时「Mac 由 Windows 代切」不可用，需改用 OSD 按键手动切。",
    ]
    return {"ok": True, "monitors": mons, "message": "\n".join(lines)}


def set_input_source(monitor_key: str, value: int) -> tuple[bool, str]:
    """把目标显示器的 VCP 0x60 写成 value. 返回 (成功, 详情).

    monitor_key 为空 / auto / primary 时自动选第一个物理显示器.
    """
    try:
        value = int(value)
    except (TypeError, ValueError):
        return False, "输入源值必须是 0-255 的整数（请先在网页里填好两个值）"
    if not 0 <= value <= 255:
        return False, "输入源值必须在 0-255 之间"
    if _dxva2 is None:
        return False, f"内置 DDC 不可用：{_load_error or 'dxva2.dll 未加载'}"

    wanted = (monitor_key or "").strip()
    auto = wanted.lower() in ("", "auto", "primary", "主显示器")
    seen: list[str] = []
    for hmon, dev in _enum_hmonitors():
        arr, n, err = _physical(hmon)
        if arr is None:
            continue
        try:
            for i in range(n):
                key = f"{dev or 'DISPLAY'}#{i}"
                seen.append(key)
                if not auto and key != wanted:
                    continue
                try:
                    ok = _dxva2.SetVCPFeature(
                        arr[i].hPhysicalMonitor, VCP_INPUT_SELECT, value)
                except Exception as exc:
                    return False, f"写入 VCP 60 异常：{exc}"
                if not ok:
                    return False, (f"写入 VCP 60 失败"
                                   f"（GetLastError={ctypes.get_last_error()}，"
                                   f"目标 {key}，值 {value}）。"
                                   "请确认显示器 OSD 已开启 DDC/CI、"
                                   "视频线直连，且该值确实是这台显示器的输入源编号。")
                return True, (f"内置 DDC 已把 {key} 的输入源写为 {value}"
                              "（未调用任何外部程序）")
        finally:
            _destroy(n, arr)
        if auto:
            break  # 自动模式只用第一个有物理显示器的设备
    if seen:
        return False, f"找不到指定的显示器「{wanted}」，当前检测到：{', '.join(seen)}"
    return False, ("没有检测到物理显示器：请确认显示器 OSD 已开启 DDC/CI，"
                   "且视频线直连（DisplayLink 扩展坞不传 DDC）。")
