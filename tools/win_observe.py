"""启动 resolver 并把窗口摆到屏幕内，定时截图，便于观察界面。

用法：python tools/win_observe.py --seconds 40 --interval 3
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time
from pathlib import Path

user32 = ctypes.windll.user32

SWP_NOZORDER = 0x0004
SWP_SHOWWINDOW = 0x0040


def find_windows(pid: int) -> list[int]:
    result: list[int] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _lparam):  # type: ignore[no-untyped-def]
        wpid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                result.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return result


def move(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    user32.SetWindowPos(hwnd, 0, x, y, w, h, SWP_NOZORDER | SWP_SHOWWINDOW)
    user32.SetForegroundWindow(hwnd)


def press_space() -> None:
    VK_SPACE = 0x20
    KEYEVENTF_KEYUP = 0x0002
    user32.keybd_event(VK_SPACE, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_SPACE, 0, KEYEVENTF_KEYUP, 0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=40)
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--out", default="build/shots")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=800)
    ap.add_argument("--classpath", required=True)
    ap.add_argument("--xml", required=True)
    ap.add_argument("--extra", nargs=argparse.REMAINDER, default=[])
    args = ap.parse_args()

    root = Path.cwd()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for p in out.glob("obs*.png"):
        p.unlink()

    cmd = [
        "java",
        "-Dfile.encoding=UTF-8",
        "-cp",
        args.classpath,
        "org.icpc.tools.resolver.Resolver",
        args.xml,
        *args.extra,
    ]
    proc = subprocess.Popen(cmd, cwd=str(root))
    try:
        time.sleep(12)
        wins = find_windows(proc.pid)
        print(f"[observe] 找到窗口 {len(wins)} 个: {wins}", flush=True)
        for hwnd in wins:
            move(hwnd, 0, 0, args.width, args.height)
        time.sleep(2)
        press_space()
        time.sleep(1)

        frames: list[dict] = []  # noqa: PLC0415

        step = max(1.0, args.interval)
        count = max(1, int(args.seconds / step))
        for i in range(1, count + 1):
            time.sleep(step)
            img = ImageGrab.grab()
            path = out / f"obs{i:02d}.png"
            img.save(path)
            frames.append({"file": path.name, "epoch": round(time.time(), 1)})
            print(f"[observe] {path.name} {frames[-1]['epoch']}", flush=True)
    finally:
        try:
            import json as _json

            (out / "frames.json").write_text(
                _json.dumps(frames, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            pass
        proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
