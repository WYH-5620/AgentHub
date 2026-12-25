# -*- coding: utf-8 -*-
"""每日定时签到 + 启动补签 + Windows 开机自启注册表管理。"""
import datetime
import os
import sys
import threading
import time
import winreg
from pathlib import Path

from config import data_dir, load_settings, load_runtime_state, save_runtime_state
import runner
import browser_mgr

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AgentHubDesktop"
LEGACY_RUN_VALUE_NAME = "SigninHubDesktop"

_STOP = threading.Event()
_STARTED = False


def _launch_command() -> str:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        return f'"{exe}" --minimized'
    # 开发态：用 pythonw 运行 src/app.py
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    if not pyw.is_file():
        pyw = py
    app_py = Path(__file__).resolve().parent / "app.py"
    return f'"{pyw}" "{app_py}" --minimized'


def get_autostart() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, RUN_VALUE_NAME)
            return bool(str(val or "").strip())
    except OSError:
        return False


def _delete_legacy_value(k) -> None:
    try:
        winreg.DeleteValue(k, LEGACY_RUN_VALUE_NAME)
    except OSError:
        pass


def _autostart_isolated() -> bool:
    return bool((os.environ.get("AGENTHUB_DATA") or os.environ.get("SIGNINHUB_DATA") or "").strip())


def migrate_legacy_autostart() -> bool:
    """把旧 SigninHubDesktop 开机自启项迁移到 AgentHubDesktop，并清理旧值。隔离数据目录时不操作真实注册表。"""
    if _autostart_isolated():
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            try:
                legacy_val, _ = winreg.QueryValueEx(k, LEGACY_RUN_VALUE_NAME)
            except OSError:
                return False
            has_new = False
            try:
                cur_new, _ = winreg.QueryValueEx(k, RUN_VALUE_NAME)
                has_new = bool(str(cur_new or "").strip())
            except OSError:
                pass
            migrated = False
            if not has_new and str(legacy_val or "").strip():
                winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ, _launch_command())
                migrated = True
            _delete_legacy_value(k)
            return migrated
    except OSError:
        return False


def set_autostart(enable: bool) -> tuple:
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ, _launch_command())
                _delete_legacy_value(k)
            else:
                try:
                    winreg.DeleteValue(k, RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
                _delete_legacy_value(k)
        from config import save_settings
        save_settings({"auto_start": bool(enable)})
        return True, ("已开启开机自启（登录 Windows 后静默驻留托盘）" if enable else "已关闭开机自启")
    except OSError as e:
        return False, f"写入开机自启注册表失败：{e}"


def start_scheduler():
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    try:
        migrate_legacy_autostart()
    except Exception:
        pass
    t = threading.Thread(target=_loop, daemon=True, name="sh-scheduler")
    t.start()


def stop_scheduler():
    _STOP.set()


def _loop():
    # 启动 3 秒后做一次匿名连通性预热（后台只读，不阻塞首屏）
    if _STOP.wait(3):
        return
    try:
        browser_mgr.connectivity_check(force=True)
    except Exception:
        pass

    # 记录补签检查时间点
    boot_ts = time.time()
    catchup_checked = False

    while not _STOP.is_set():
        try:
            st = load_settings()
            now = datetime.datetime.now()
            today = now.strftime("%Y-%m-%d")
            hhmm = now.strftime("%H:%M")
            rst = load_runtime_state()

            if st.get("auto_signin") and not runner.is_running():
                # 1) 定时触发（当前时间已过设定时间且今天没跑过自动批次）
                if hhmm >= st.get("daily_time", "08:30") and rst.get("auto_run_date") != today:
                    ok, _ = runner.start_run("signin", None, trigger="auto")
                    if ok:
                        save_runtime_state({"auto_run_date": today})
                        continue
                # 2) 启动补签：启动 45 秒后且当天已过设定时间、今天还没自动签过
                if (not catchup_checked and time.time() - boot_ts >= 45
                        and st.get("catchup_on_start") and hhmm >= st.get("daily_time", "08:30")
                        and rst.get("auto_run_date") != today):
                    ok, _ = runner.start_run("signin", None, trigger="catchup")
                    if ok:
                        save_runtime_state({"auto_run_date": today})
            catchup_checked = True
        except Exception:
            pass
        _STOP.wait(20)
