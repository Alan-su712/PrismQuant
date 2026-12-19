"""本地桌面端视觉验收抓图工具：调用 Win32 PrintWindow 截取运行中的 PrismQuant 窗口真实画面。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys

from PIL import Image


user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
PW_RENDERFULLCONTENT = 0x00000002
SW_RESTORE = 9
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def find_prismquant_hwnd(target_pid: int | None = None) -> tuple[int, str]:
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if target_pid is not None and pid.value != target_pid:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if "Chrome" in title or "Edge" in title or "Firefox" in title:
            return True
        if target_pid is not None or "PrismQuant" in title:
            found.append((hwnd, title))
        return True

    user32.EnumWindows(_enum_cb, 0)
    return found[0] if found else (0, "")


def capture_window(hwnd: int, out_path: Path) -> tuple[int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w = max(1, rect.right - rect.left)
    h = max(1, rect.bottom - rect.top)

    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old_bmp = gdi32.SelectObject(mem_dc, bmp)
    try:
        user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        raw = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem_dc, bmp, 0, h, raw, ctypes.byref(bmi), 0)
        img = Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_path, format="PNG")
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)
    return w, h


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--restore"]
    restore = "--restore" in sys.argv[1:]
    out_file = Path(args[0]) if len(args) > 0 else Path("desktop_audit.png")
    target_pid = int(args[1]) if len(args) > 1 and args[1].isdigit() else None
    hwnd, title = find_prismquant_hwnd(target_pid)
    if not hwnd:
        print("NO_PRISMQUANT_WINDOW")
        return 1
    if user32.IsIconic(hwnd):
        if restore:
            import time

            user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.35)
        else:
            print(f"MINIMIZED hwnd={hwnd} title={title!r} (pass --restore to restore before capture)")
            return 2
    w, h = capture_window(hwnd, out_file)
    print(f"CAPTURED hwnd={hwnd} title={title!r} size={w}x{h} path={out_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
