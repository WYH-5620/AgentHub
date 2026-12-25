# -*- coding: utf-8 -*-
"""用 GetExitCodeProcess(STILL_ACTIVE=259) 精确验证 AgentHub.exe close_to_tray=True/False 两种关闭行为。

严格隔离：独立数据目录、独立互斥锁、独立端口文件，不触碰真实 %LOCALAPPDATA% 下任何目录。
失败时退出码非零，绝不静默放过。
"""
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESK = ROOT / "desktop"
DATA = DESK / "build" / "exit_verify_data"
TMP = DESK / "build" / "tmp"
ART = DESK / "tests" / "exe_artifacts"


WM_CLOSE = 0x0010
STILL_ACTIVE = 259


def real_alive(pid):
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    code = wintypes.DWORD()
    ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return bool(ok and code.value == STILL_ACTIVE)


def find_visible_hwnd(pid):
    u32 = ctypes.windll.user32
    res = []
    CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lp):
        p = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid:
            n = u32.GetWindowTextLengthW(hwnd)
            if n > 0:
                b = ctypes.create_unicode_buffer(n + 2)
                u32.GetWindowTextW(hwnd, b, n + 1)
                if b.value.startswith("AgentHub") and u32.IsWindowVisible(hwnd):
                    res.append(int(hwnd))
        return True

    u32.EnumWindows(CB(cb), 0)
    return res


def main():
    for d in (DATA, TMP, ART):
        d.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True, exist_ok=True)
    pf = ART / f"exit_port_{os.getpid()}.json"
    if pf.exists():
        pf.unlink()

    env = dict(
        os.environ,
        SIGNINHUB_DATA=str(DATA),
        SIGNINHUB_MUTEX_NAME=f"Local\\AgentHubExitVerify_{os.getpid()}",
        SIGNINHUB_PORT_FILE=str(pf),
        TEMP=str(TMP),
        TMP=str(TMP),
    )
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "AGENTHUB_DATA"):
        env.pop(k, None)

    proc = subprocess.Popen([str(ROOT / "release" / "AgentHub.exe")], env=env, cwd=str(ROOT / "release"))
    out = {}
    app_pid = proc.pid
    try:
        t0 = time.time()
        url = None
        while time.time() - t0 < 40:
            if pf.exists():
                try:
                    info = json.loads(pf.read_text(encoding="utf-8"))
                    if info.get("url") and info.get("pid"):
                        url = info["url"]
                        app_pid = int(info["pid"])
                        break
                except Exception:
                    pass
            time.sleep(0.3)
        assert url, "40s 内未等到本地 HTTP 端口文件"

        # 关键修复：等待主窗口真正可见（WebView2 加载完成），而不只是端口起来
        t1 = time.time()
        hwnd = 0
        while time.time() - t1 < 30:
            hwnds = find_visible_hwnd(app_pid)
            if hwnds:
                hwnd = hwnds[0]
                break
            time.sleep(0.5)
        out["window_initially_visible"] = bool(hwnd and u32.IsWindowVisible(hwnd)) if (u32 := ctypes.windll.user32) else False
        assert hwnd, "30s 内未找到可见的 AgentHub 主窗口"

        # 1. 默认 close_to_tray=True：WM_CLOSE 应收起入托盘（窗口隐藏、进程仍活着）
        u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        time.sleep(2.5)
        out["close_to_tray_true_window_hidden"] = not bool(u32.IsWindowVisible(hwnd))
        out["close_to_tray_true_process_alive"] = real_alive(app_pid)

        # 2. 重新显示窗口并等可见后，改为 close_to_tray=False 再 WM_CLOSE，应完整退出并关闭 HTTP 端口
        u32.ShowWindow(hwnd, 5)
        u32.UpdateWindow(hwnd)
        t2 = time.time()
        while time.time() - t2 < 10 and not u32.IsWindowVisible(hwnd):
            time.sleep(0.3)
        time.sleep(0.8)

        html = urllib.request.urlopen(url, timeout=5).read().decode("utf-8")
        tok = re.search(r'name="sh-token"\s+content="([^"]+)"', html).group(1)
        req = urllib.request.Request(
            url + "api/settings",
            data=json.dumps({"close_to_tray": False}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Auth-Token": tok},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=10).read()
        time.sleep(0.5)

        te = time.time()
        u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        while time.time() - te < 22:
            if not real_alive(app_pid):
                break
            time.sleep(0.4)
        out["close_to_tray_false_exit_seconds"] = round(time.time() - te, 2)
        out["close_to_tray_false_process_exited"] = not real_alive(app_pid)

        http_closed = False
        try:
            urllib.request.urlopen(url + "api/state", timeout=3).read()
        except Exception:
            http_closed = True
        out["http_server_closed_after_exit"] = http_closed
    finally:
        # 无论成败都精确清理测试进程树，确保不在用户系统留下任何测试进程
        if real_alive(app_pid):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(app_pid)], capture_output=True, timeout=15)
        if proc.poll() is None:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
            except Exception:
                pass
        time.sleep(1.0)
        out["no_test_process_left_after_cleanup"] = not real_alive(app_pid)
        shutil.rmtree(DATA, ignore_errors=True)
        if pf.exists():
            try:
                pf.unlink()
            except Exception:
                pass

    keys_required = [
        "window_initially_visible",
        "close_to_tray_true_window_hidden",
        "close_to_tray_true_process_alive",
        "close_to_tray_false_process_exited",
        "http_server_closed_after_exit",
        "no_test_process_left_after_cleanup",
    ]
    out["all_passed"] = all(bool(out.get(k)) for k in keys_required)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    (ART / "exit_verify_results.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if out["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
