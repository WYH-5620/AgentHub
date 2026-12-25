# -*- coding: utf-8 -*-
"""SigninHub Windows 桌面版入口。

启动顺序严格保证：
  1. 第一行即声明 PerMonitorV2 DPI 感知（在任何 GUI / pythonnet 加载前完成）
  2. 单实例命名 Mutex，若已有实例则唤醒并前置已有窗口后退出
  3. 启动仅监听 127.0.0.1 的本地 API（带随机 Token + Origin/Host 校验）
  4. pywebview（WebView2 / EdgeChromium 内核）窗口 + pystray 系统托盘
"""
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path


def _set_dpi_awareness():
    if os.name != "nt":
        return
    # Windows 10 1703+：PER_MONITOR_AWARE_V2（支持 WM_DPICHANGED 子窗口自动重排）
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    # Windows 8.1 / 早期 Win10：PerMonitor DPI Aware
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    # Vista/7 回退：System DPI Aware
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_set_dpi_awareness()

from config import APP_NAME, APP_TITLE, APP_VERSION, data_dir, load_settings, static_dir  # noqa: E402

MUTEX_NAME = "Local\\AgentHubDesktop_SingleInstance_7C4E91"
ERROR_ALREADY_EXISTS = 183

_MUTEX_HANDLE = None
_QUITTING = False
_WINDOW = None
_ICON = None
_SERVER = None


def _acquire_single_instance() -> bool:
    global _MUTEX_HANDLE
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    # 默认固定互斥锁保证用户单实例；自动化测试可通过 SIGNINHUB_MUTEX_NAME 指定隔离锁名与运行中的实例并存
    mutex_name = (os.environ.get("SIGNINHUB_MUTEX_NAME") or "").strip() or MUTEX_NAME
    _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, mutex_name)
    err = kernel32.GetLastError()
    if err == ERROR_ALREADY_EXISTS:
        return False
    return True


def _window_matches_instance(hwnd) -> bool:
    """仅在显式设置 SIGNINHUB_MUTEX_NAME 时，限制窗口激活只针对同一 exe 路径的实例，避免干扰用户其它目录窗口。"""
    if not (os.environ.get("SIGNINHUB_MUTEX_NAME") or "").strip():
        return True
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(1024)
            sz = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return os.path.normcase(buf.value) == os.path.normcase(sys.executable)
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass
    return True


def _activate_existing_window() -> bool:
    user32 = ctypes.windll.user32
    found = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, lparam):
        if user32.IsWindow(hwnd) and _window_matches_instance(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 2)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if APP_TITLE in buf.value:
                    found.append(int(hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if not found:
        hwnd = user32.FindWindowW(None, APP_TITLE)
        if hwnd and _window_matches_instance(hwnd):
            found.append(int(hwnd))
    if not found:
        return False

    hwnd = found[0]
    SW_SHOW = 5
    SW_RESTORE = 9
    user32.ShowWindow(hwnd, SW_SHOW)
    user32.ShowWindow(hwnd, SW_RESTORE)
    # 解除前台锁限制的标准做法：模拟一次 Alt 按键释放再置前台
    try:
        VK_MENU = 0x12
        KEYEVENTF_KEYUP = 0x0002
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    except Exception:
        user32.SetForegroundWindow(hwnd)
    return True


def _asset_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / "assets"
        if p.is_dir():
            return p
    return Path(__file__).resolve().parent.parent / "assets"


def _load_pil_icon():
    from PIL import Image
    ad = _asset_dir()
    for name in ("icon.png", "icon.ico"):
        fp = ad / name
        if fp.is_file():
            return Image.open(fp)
    # 兜底内存绘制
    img = Image.new("RGBA", (128, 128), (79, 70, 229, 255))
    return img


def _logical_screen_size():
    """返回主屏逻辑分辨率（DIP），用于按分辨率自适应窗口初始尺寸。"""
    user32 = ctypes.windll.user32
    try:
        pw, ph = int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
        dpi = int(user32.GetDpiForSystem())
        scale = max(1.0, dpi / 96.0)
        return pw / scale, ph / scale
    except Exception:
        return 1366.0, 768.0


def _show_window(icon=None, item=None):
    try:
        if _WINDOW is None:
            return
        _WINDOW.show()
        if hasattr(_WINDOW, "restore"):
            try:
                _WINDOW.restore()
            except Exception:
                pass
        _WINDOW.show()
    except Exception:
        pass


def _cleanup_and_exit():
    try:
        import scheduler
        import runner
        scheduler.stop_scheduler()
    except Exception:
        pass
    try:
        import browser_mgr
        for j in browser_mgr.list_jobs():
            if j.get("status") == "running":
                try:
                    browser_mgr.cancel_login_job(j["id"])
                except Exception:
                    pass
    except Exception:
        pass
    try:
        if _ICON is not None:
            _ICON.stop()
    except Exception:
        pass
    try:
        if _SERVER is not None:
            threading.Thread(target=_SERVER.stop, daemon=True).start()
    except Exception:
        pass

    # 安全兜底：6 秒内若主循环仍未退出则强制结束进程，杜绝残留后台进程
    def _force_exit():
        time.sleep(6.0)
        os._exit(0)

    t = threading.Thread(target=_force_exit, daemon=True)
    t.start()


def _quit_app(icon=None, item=None):
    global _QUITTING
    if _QUITTING:
        return
    _QUITTING = True
    _cleanup_and_exit()
    try:
        if _WINDOW is not None:
            _WINDOW.destroy()
    except Exception:
        pass
    # 若 destroy 异步未触发主循环返回，直接兜底退出
    time.sleep(0.8)
    os._exit(0)


def _run_all_signin(icon=None, item=None):
    try:
        import runner
        runner.start_run("signin", None, "tray")
    except Exception:
        pass
    _show_window()


def _notify(title: str, message: str):
    try:
        if _ICON is not None:
            _ICON.notify(message, title)
    except Exception:
        pass


def _on_closing():
    """pywebview closing 事件：返回 False 拦截关闭实现最小化到托盘。"""
    if _QUITTING:
        return True
    st = load_settings()
    if st.get("close_to_tray", True):
        try:
            _WINDOW.hide()
        except Exception:
            pass
        return False
    # 不最小化到托盘时，关闭即退出
    _quit_app()
    return False


def main():
    global _WINDOW, _ICON, _SERVER

    # 给测试脚本使用的只读端点发现（不含 Token，Token 只注入首页 meta）
    port_file = os.environ.get("SIGNINHUB_PORT_FILE") or ""

    if not _acquire_single_instance():
        if not _activate_existing_window():
            time.sleep(0.5)
            _activate_existing_window()
        return 0

    # 清理上次异常退出残留的登录临时 profile（browser_profiles 持久目录不动）
    try:
        login_root = data_dir() / "login_profiles"
        if login_root.is_dir():
            import shutil
            for sub in login_root.iterdir():
                if sub.is_dir() and sub.name.startswith("login_"):
                    shutil.rmtree(sub, ignore_errors=True)
    except Exception:
        pass

    import api_server
    import runner
    import scheduler

    _SERVER = api_server.LocalServer().start()
    runner.set_notify_callback(_notify)
    scheduler.start_scheduler()

    if port_file:
        try:
            import json
            Path(port_file).write_text(json.dumps({"url": _SERVER.url, "pid": os.getpid()}), encoding="utf-8")
        except Exception:
            pass

    import webview
    import pystray

    lw, lh = _logical_screen_size()
    init_w = int(max(920, min(1380, lw * 0.86)))
    init_h = int(max(620, min(900, lh * 0.88)))
    min_w = int(min(920, lw - 24))
    min_h = int(min(600, lh - 48))
    min_w = max(800, min_w)
    min_h = max(520, min_h)

    start_hidden = ("--minimized" in sys.argv) or ("--tray" in sys.argv)

    _WINDOW = webview.create_window(
        title=APP_TITLE,
        url=_SERVER.url,
        width=init_w,
        height=init_h,
        min_size=(min_w, min_h),
        resizable=True,
        text_select=True,
        background_color="#0f1623",
        hidden=start_hidden,
    )
    _WINDOW.events.closing += _on_closing

    ico_pil = _load_pil_icon()
    menu = pystray.Menu(
        pystray.MenuItem("显示主窗口", _show_window, default=True),
        pystray.MenuItem("立即全部签到", _run_all_signin),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出 AgentHub", _quit_app),
    )
    _ICON = pystray.Icon("AgentHub", ico_pil, APP_TITLE, menu)
    try:
        _ICON.run_detached()
    except Exception:
        pass

    try:
        _ico_file = _asset_dir() / "icon.ico"
        _start_kw = {"gui": "edgechromium", "debug": False}
        if _ico_file.is_file():
            _start_kw["icon"] = str(_ico_file)
        webview.start(**_start_kw)
    except Exception as e:
        msg = str(e)
        if "WebView2" in msg or "edgechromium" in msg or "Runtime" in msg or "0x80070002" in msg:
            MB_YESNO = 0x4
            MB_ICONWARNING = 0x30
            r = ctypes.windll.user32.MessageBoxW(
                None,
                "未检测到 Microsoft Edge WebView2 运行库（Windows 10 部分精简版/LTSC 可能未预装）。\n\n"
                "点击「是」打开微软官方下载页安装 WebView2 Evergreen 运行库（约 2MB 引导程序，装完再打开本程序即可）。",
                APP_TITLE,
                MB_YESNO | MB_ICONWARNING,
            )
            if r == 6:
                try:
                    os.startfile("https://developer.microsoft.com/microsoft-edge/webview2/")
                except Exception:
                    pass
        else:
            ctypes.windll.user32.MessageBoxW(None, f"窗口初始化失败：{msg[:300]}", APP_TITLE, 0x10)
    finally:
        _QUITTING = True
        try:
            scheduler.stop_scheduler()
        except Exception:
            pass
        try:
            _ICON.stop()
        except Exception:
            pass
        try:
            _SERVER.stop()
        except Exception:
            pass
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
