# -*- coding: utf-8 -*-
"""本机 Microsoft Edge 浏览器调度：
  1. 网页登录 / OAuth 授权抓取（独立临时 profile，登录完成或取消后彻底清理；支持「立即抓取」与「取消」）
  2. 豆包签到会话（按账号隔离的持久 profile + 干净 Edge UA + 页面内 fetch 自动 a_bogus 签名）
  3. 12 平台匿名只读连通性自检（绝不使用用户凭据、绝不调用签到写接口）
"""
import base64
import contextlib
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
import winreg
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import psutil

from playwright.sync_api import sync_playwright

from config import data_dir, load_settings
from platforms import (
    workbuddy, doubao, teleagent, raccoon, loomy, astudio,
    trae, qoder, minimax, huawei, zhipu, dumate,
)
from platforms.common import (
    NetError, UnsafeUrl, http_call, is_json_dict, jwt_payload,
    num, parse_cookie, result, truthy, cookie_dict_to_str,
)

EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def find_edge_exe() -> str:
    for p in EDGE_CANDIDATES:
        if os.path.isfile(p):
            return p
    # 注册表 App Paths 兜底
    for root, sub in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
                      (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe")):
        try:
            with winreg.OpenKey(root, sub) as k:
                v, _ = winreg.QueryValueEx(k, "")
                if v and os.path.isfile(v):
                    return v
        except OSError:
            pass
    return ""


_UA_CACHE = {"ua": ""}


def _edge_file_version() -> str:
    """直接读取本机 msedge.exe 文件版本（最可靠，HKLM BLBeacon 在部分机器上不存在导致旧代码回退 131 造成 UA 131 vs UA-CH 159 矛盾）。"""
    exe = find_edge_exe()
    if not exe or not os.path.isfile(exe):
        return ""
    try:
        ver_dll = ctypes.WinDLL("version")
        ver_dll.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        ver_dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        ver_dll.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        ver_dll.GetFileVersionInfoW.restype = wintypes.BOOL
        ver_dll.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        ver_dll.VerQueryValueW.restype = wintypes.BOOL

        size = wintypes.DWORD(0)
        if not ver_dll.GetFileVersionInfoSizeW(exe, ctypes.byref(size)) or not size.value:
            return ""
        buf = ctypes.create_string_buffer(size.value)
        if not ver_dll.GetFileVersionInfoW(exe, 0, size.value, buf):
            return ""
        lp = ctypes.c_void_p()
        ln = wintypes.UINT(0)
        if not ver_dll.VerQueryValueW(buf, "\\", ctypes.byref(lp), ctypes.byref(ln)) or not lp.value:
            return ""

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD), ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD), ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD), ("dwProductVersionLS", wintypes.DWORD),
                ("dwFileFlagsMask", wintypes.DWORD), ("dwFileFlags", wintypes.DWORD),
                ("dwFileOS", wintypes.DWORD), ("dwFileType", wintypes.DWORD),
                ("dwFileSubtype", wintypes.DWORD), ("dwFileDateMS", wintypes.DWORD),
                ("dwFileDateLS", wintypes.DWORD),
            ]

        fi = _VS_FIXEDFILEINFO.from_address(lp.value)
        return (f"{int(fi.dwFileVersionMS) >> 16}.{int(fi.dwFileVersionMS) & 0xFFFF}."
                f"{int(fi.dwFileVersionLS) >> 16}.{int(fi.dwFileVersionLS) & 0xFFFF}")
    except Exception:
        return ""


def _edge_version_str() -> str:
    ver = _edge_file_version()
    if ver:
        return ver
    probes = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Edge\BLBeacon", "version"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Edge\BLBeacon", "version"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Edge\BLBeacon", "version"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{56EB18F8-B008-4CBD-B6D2-8C97FE7E9062}", "pv"),
    )
    for root, key_path, val_name in probes:
        try:
            with winreg.OpenKey(root, key_path) as k:
                v, _ = winreg.QueryValueEx(k, val_name)
                s = str(v or "").strip()
                if s.split(".")[0].isdigit() and s != "0.0.0.0":
                    return s
        except OSError:
            pass
    return "159.0.0.0"


def clean_edge_ua() -> str:
    """构造与真实桌面 Edge 完全一致的无 Headless 标识 UA（主版本号取自 msedge.exe 真实文件版本，匹配 UA-CH）。"""
    if _UA_CACHE["ua"]:
        return _UA_CACHE["ua"]
    ver = _edge_version_str()
    major = ver.split(".")[0] if ver.split(".")[0].isdigit() else "159"
    ua = (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36 Edg/{major}.0.0.0")
    _UA_CACHE["ua"] = ua
    return ua


# Playwright 原版 disabledFeatures（读取内置 playwright coreBundle.js 核实）：
# Chromium 命令行同名 --disable-features 后者覆盖前者，若只写 msEdgeWelcomePage 会把 ThirdPartyStoragePartitioning 等
# 19 项默认禁用特性全部重新启用（影响跨域微信二维码 iframe 存储/隐私分区及风控指纹）。必须合并成单个完整列表。
DEFAULT_DISABLED_FEATURES = (
    "AvoidUnnecessaryBeforeUnloadCheckSync",
    "DestroyProfileOnBrowserClose",
    "HttpsUpgrades",
    "HttpsFirstBalancedModeAutoEnable",
    "LensOverlay",
    "MediaRouter",
    "PaintHolding",
    "SuppressFullscreenFromUnfocusedView",
    "ThirdPartyStoragePartitioning",
    "AvoidCorsURLLoaderRestartOnRedirect",
    "TcpPortRandomizationWin",
    "OptimizationHints",
    "NetworkTimeServiceQuerying",
    "AimEnabled",
    "PreconnectToSearch",
    "msForceBrowserSignIn",
    "msEdgeUpdateLaunchServicesPreferredVersion",
    "msEdgeWelcomePage",
    "msEdgeOnboardingFRE",
)


def _launch_args(proxy: str = "", window_w: int = 0, window_h: int = 0) -> tuple:
    args = ["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check",
            "--disable-features=" + ",".join(DEFAULT_DISABLED_FEATURES),
            # 关闭 QUIC(HTTP/3 over UDP)：部分网络 UDP 丢包/限速会导致微信二维码图片只收到响应头而 body 传输卡死
            "--disable-quic"]
    if window_w > 0 and window_h > 0:
        args.append(f"--window-size={int(window_w)},{int(window_h)}")
    proxy_cfg = None
    if proxy:
        proxy_cfg = {"server": proxy}
    return args, proxy_cfg


STEALTH_JS = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"


# ---------------- 豆包签到持久会话 ----------------

_DOUBAO_PROFILE_LOCKS = {}
_DOUBAO_LOCKS_GUARD = threading.Lock()


def _profile_lock_for(key: str) -> threading.Lock:
    with _DOUBAO_LOCKS_GUARD:
        lk = _DOUBAO_PROFILE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _DOUBAO_PROFILE_LOCKS[key] = lk
        return lk


def _cookie_objs_for_domain(cookie_str: str, domain: str) -> list:
    out = []
    m = parse_cookie(cookie_str)
    for k, v in m.items():
        v = str(v)
        if not k or v is None:
            continue
        # Playwright cookie value 不能含换行/分号控制符
        v_clean = v.strip().strip('"')
        if "\n" in v_clean or "\r" in v_clean:
            continue
        out.append({
            "name": k, "value": v_clean, "domain": domain, "path": "/",
            "secure": True, "sameSite": "Lax",
        })
    return out


class _DoubaoSession:
    def __init__(self, cookie: str, proxy: str = "", headless: bool = True,
                 account_id: str = "", on_cookie=None):
        self.cookie = cookie
        self.proxy = proxy
        self.headless = headless
        self.account_id = account_id
        self.on_cookie = on_cookie
        ident = account_id or ("ck_" + hashlib.sha256(cookie.encode("utf-8", "ignore")).hexdigest()[:16])
        safe_id = re.sub(r"[^A-Za-z0-9_\-]", "_", ident)[:40]
        self.profile_dir = data_dir() / "browser_profiles" / f"doubao_{safe_id}"
        self.lock = _profile_lock_for(safe_id)
        self.pw = None
        self.ctx = None
        self.page = None

    def __enter__(self):
        self.lock.acquire()
        try:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            edge_exe = find_edge_exe()
            args, proxy_cfg = _launch_args(self.proxy)
            self.pw = sync_playwright().start()
            self.ctx = self.pw.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                executable_path=(edge_exe or None),
                channel=(None if edge_exe else "msedge"),
                headless=self.headless,
                user_agent=clean_edge_ua(),
                viewport={"width": 1366, "height": 860},
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                args=args,
                proxy=proxy_cfg,
                accept_downloads=False,
                ignore_https_errors=False,
            )
            objs = _cookie_objs_for_domain(self.cookie, ".doubao.com")
            if objs:
                self.ctx.add_cookies(objs)
            pages = self.ctx.pages
            self.page = pages[0] if pages else self.ctx.new_page()
            return self.page
        except Exception:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.ctx is not None:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self.pw is not None:
                self.pw.stop()
        except Exception:
            pass
        try:
            self.lock.release()
        except Exception:
            pass


# ---------------- 登录任务管理 ----------------

_JOBS = {}
_JOBS_LOCK = threading.Lock()

LOGIN_URL_LABELS = {
    "workbuddy": "WorkBuddy 官方授权",
    "doubao": "豆包网页登录",
    "teleagent": "TeleAgent 网页登录",
    "raccoon": "小浣熊网页登录",
    "loomy": "Loomy 网页登录",
    "astudio": "AStudio 网页登录",
    "trae": "Trae 网页登录",
    "qoder": "Qoder 官方授权",
    "minimax": "MiniMax 官方授权",
    "huawei": "华为码道网页登录",
    "zhipu": "智谱清言网页登录",
    "dumate": "百度智能云 / 搭子登录",
}


def list_jobs() -> list:
    with _JOBS_LOCK:
        out = []
        for jid, j in _JOBS.items():
            item = {k: v for k, v in j.items() if not k.startswith("_")}
            out.append(item)
        out.sort(key=lambda x: x.get("started_at", 0), reverse=True)
        return out[:12]


def _set_job(job_id: str, **patch) -> None:
    with _JOBS_LOCK:
        j = _JOBS.get(job_id)
        if j is not None:
            j.update(patch)


def _get_job(job_id: str):
    with _JOBS_LOCK:
        return _JOBS.get(job_id)


def start_login_job(platform: str, variant: str = "", account_id: str = "", display_name: str = "") -> tuple:
    # 同平台未完成的登录任务最多允许并存 2 个，防用户连点弹出一堆浏览器
    with _JOBS_LOCK:
        running_same = [j for j in _JOBS.values() if j["platform"] == platform and j["status"] == "running"]
        if len(running_same) >= 2:
            return None, f"{platform} 已有正在进行的登录窗口，请先完成或取消后再发起"
        # 清理过期已完成任务
        old_ids = [k for k, v in _JOBS.items() if v["status"] != "running" and time.time() - v.get("finished_at", time.time()) > 3600]
        for k in old_ids:
            _JOBS.pop(k, None)

        job_id = uuid.uuid4().hex[:12]
        j = {
            "id": job_id,
            "platform": platform,
            "label": LOGIN_URL_LABELS.get(platform, platform),
            "variant": variant,
            "account_id": account_id,
            "display_name": display_name,
            "status": "running",
            "message": "正在打开 Edge 登录窗口…",
            "started_at": int(time.time()),
            "finished_at": 0,
            "created_account_id": "",
            "force_capture": False,
            "captcha_hint": "",
            "_cancel": threading.Event(),
            "_force": threading.Event(),
        }
        _JOBS[job_id] = j

    t = threading.Thread(target=_login_worker, args=(job_id,), daemon=True, name=f"login-{platform}-{job_id[:6]}")
    t.start()
    return job_id, ""


def force_login_job(job_id: str) -> tuple:
    j = _get_job(job_id)
    if not j:
        return False, "登录任务不存在或已结束"
    if j["status"] != "running":
        return False, "该登录任务已经结束"
    j["_force"].set()
    _set_job(job_id, message="正在按你的确认立即读取凭据…")
    return True, ""


def cancel_login_job(job_id: str) -> tuple:
    j = _get_job(job_id)
    if not j:
        return False, "登录任务不存在"
    if j["status"] == "running":
        j["_cancel"].set()
        _set_job(job_id, status="cancelled", message="已取消登录并关闭浏览器", finished_at=int(time.time()))
    return True, ""


def _save_login_result(j: dict, cred: dict, name_hint: str = "") -> tuple:
    """登录/抓取成功后落盘账号（DPAPI 加密）。"""
    import storage
    account_id = j.get("account_id") or None
    name = j.get("display_name") or name_hint or ""
    meta, created = storage.upsert_account(j["platform"], name, cred, j.get("variant") or "", account_id=account_id)
    return meta.get("id") or "", ("已添加账号「%s」" if created else "已更新账号「%s」") % (meta.get("name") or "新账号")


def _cleanup_profile(profile_dir: Path, ctx=None, pw=None):
    try:
        if ctx is not None:
            ctx.close()
    except Exception:
        pass
    try:
        if pw is not None:
            pw.stop()
    except Exception:
        pass
    if profile_dir and profile_dir.exists():
        for _ in range(6):
            try:
                shutil.rmtree(profile_dir, ignore_errors=True)
                if not profile_dir.exists():
                    break
            except Exception:
                pass
            time.sleep(0.5)


def _open_visible_ctx(pw, profile_dir: Path, proxy: str = ""):
    profile_dir.mkdir(parents=True, exist_ok=True)
    edge_exe = find_edge_exe()
    args, proxy_cfg = _launch_args(proxy, window_w=1080, window_h=880)
    # 可选自动化测试挂钩：仅在显式设置环境变量 SIGNINHUB_CDP_PORT 时额外开放本机 CDP 端口（正常使用不开启）
    launch_args_final = list(args)
    cdp_port = (os.environ.get("SIGNINHUB_CDP_PORT") or "").strip()
    if cdp_port == "auto":
        launch_args_final.append("--remote-debugging-port=0")
    elif cdp_port.isdigit() and 1024 <= int(cdp_port) <= 65535:
        launch_args_final.append(f"--remote-debugging-port={int(cdp_port)}")
    ctx = pw.chromium.launch_persistent_context(
        user_data_dir=str(profile_dir),
        executable_path=(edge_exe or None),
        channel=(None if edge_exe else "msedge"),
        headless=False,
        # 原生 Edge UA 与 sec-ch-ua 完全一致（不再注入不一致的 UA 覆盖或 STEALTH_JS 自有属性，防瑞数/阿里云/腾讯验证码判机器）
        # 修复 WorkBuddy 二维码不显示：固定 viewport 会启用 CDP 设备尺寸仿真，令跨域微信 iframe 读取到错误的窗口尺寸，
        # 导致二维码向右偏移约 170px 并被外层 200px overflow:hidden 容器裁成边缘细竖条（视觉上近似空白）。
        # 改用真实原生窗口视口 no_viewport=True，并用 --window-size 指定初始窗口大小。
        no_viewport=True,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        args=launch_args_final,
        # 去除 Playwright 默认追加的 --no-sandbox，消除浏览器顶部黄色安全警告条并恢复沙箱保护
        ignore_default_args=["--no-sandbox"],
        proxy=proxy_cfg,
        accept_downloads=False,
    )
    return ctx


def _first_alive_page(ctx):
    for p in reversed(ctx.pages):
        try:
            if not p.is_closed():
                return p
        except Exception:
            pass
    try:
        return ctx.new_page()
    except Exception:
        return None


def _cookie_filter_hosts(domain_filters) -> list:
    hosts = []
    for f in domain_filters or ():
        s = (f or "").strip().lower()
        if not s:
            continue
        if "://" in s:
            s = urllib.parse.urlparse(s).hostname or ""
        else:
            s = s.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0]
        s = s.strip().lstrip(".")
        if s and s not in hosts:
            hosts.append(s)
    return hosts


def _all_cookies_str(ctx, domain_filters=()) -> str:
    """读取上下文 Cookie 并按域名过滤拼接。

    修复：Playwright 的 ctx.cookies(urls) 要求 urls 为带协议头的完整 URL（如 https://...），
    直接传裸域名（如 'doubao.com'）会抛 BrowserContext.cookies: Invalid URL。
    因此统一无参调用 ctx.cookies() 取全量 Cookie，再在 Python 端按 cookie 自身 domain 做后缀边界过滤。
    """
    try:
        raw = ctx.cookies()
    except Exception:
        return ""
    filters = _cookie_filter_hosts(domain_filters)
    m = {}
    for c in raw or []:
        d = (c.get("domain") or "").lower()
        cd = d.lstrip(".")
        if filters:
            matched = False
            for fd in filters:
                # 安全后缀边界匹配：cookie 域等于目标域或为子域，或 cookie 是父域（如 .doubao.com 对 www.doubao.com 生效）
                if cd == fd or cd.endswith("." + fd) or fd.endswith("." + cd):
                    matched = True
                    break
            if not matched:
                continue
        n = c.get("name")
        if n:
            m[n] = c.get("value", "")
    return "; ".join(f"{k}={v}" for k, v in m.items())


# ---------------- 关窗检测（兼容 Edge 启动加速/后台驻留导致进程不退、ctx.pages 残留的情况） ----------------

_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _profile_edge_pids(profile_dir: Path) -> set:
    pids = set()
    try:
        want_dir = os.path.normcase(os.path.abspath(str(profile_dir)))
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                nm = str(proc.info.get("name") or "").lower()
                if nm != "msedge.exe":
                    continue
                cmd = proc.info.get("cmdline") or []
                for a in cmd:
                    s = str(a or "")
                    if s.lower().startswith("--user-data-dir="):
                        v = s.split("=", 1)[1].strip().strip('"')
                        if v and os.path.normcase(os.path.abspath(v)) == want_dir:
                            pids.add(int(proc.info["pid"]))
                            break
            except Exception:
                continue
    except Exception:
        pass
    return pids


def _visible_top_window_count(profile_dir: Path) -> int | None:
    """统计指定 user-data-dir 下 msedge.exe 拥有的可见主窗口数（宽>200 高>150 的 Chrome_WidgetWin_1）。失败返回 None（绝不误判关窗）。"""
    try:
        pids = _profile_edge_pids(profile_dir)
        if not pids:
            return 0
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
        u32.EnumWindows.restype = wintypes.BOOL
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
        u32.GetWindowRect.restype = wintypes.BOOL

        count = {"n": 0}

        class _RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        def _cb(hwnd, lparam):
            try:
                if not u32.IsWindowVisible(hwnd):
                    return True
                pid = wintypes.DWORD(0)
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) not in pids:
                    return True
                buf = ctypes.create_unicode_buffer(256)
                u32.GetClassNameW(hwnd, buf, 256)
                if buf.value != "Chrome_WidgetWin_1":
                    return True
                rc = _RECT()
                if not u32.GetWindowRect(hwnd, ctypes.byref(rc)):
                    return True
                if (rc.right - rc.left) > 200 and (rc.bottom - rc.top) > 150:
                    count["n"] += 1
            except Exception:
                pass
            return True

        cb = _ENUM_PROC(_cb)
        if not u32.EnumWindows(cb, 0):
            # EnumWindows 返回 0 也可能只是回调异常，但这里回调恒返回 True；0 表示系统级失败则返回 None
            if ctypes.get_last_error():
                return None
        return int(count["n"])
    except Exception:
        return None


def _attach_close_listener(ctx, close_state: dict) -> None:
    try:
        if callable(getattr(ctx, "on", None)):
            ctx.on("close", lambda *a: close_state.__setitem__("closed", True))
    except Exception:
        pass


def _login_window_closed(prof_dir, ctx, opened_at: float, close_state: dict, win_state: dict) -> bool:
    """判断登录窗口是否已被用户关闭（含 Edge 后台驻留无可见窗口的场景）。测试假上下文仅按 pages 判空。"""
    try:
        if getattr(ctx, "_impl_obj", None) is None:
            try:
                return not [p for p in ctx.pages if not p.is_closed()]
            except Exception:
                return False
        if close_state.get("closed"):
            return True
        try:
            if not [p for p in ctx.pages if not p.is_closed()]:
                return True
        except Exception:
            pass
        if time.time() - opened_at < 15 or prof_dir is None:
            return False
        now = time.time()
        if now - float(win_state.get("last_check") or 0.0) < 2.5:
            return False
        win_state["last_check"] = now
        vc = _visible_top_window_count(prof_dir)
        if vc == 0:
            win_state["zero_streak"] = int(win_state.get("zero_streak", 0)) + 1
            # 连续 2 次（间隔 >=2.5 秒）可见窗口数为 0 才判定关窗，防瞬时窗口重建误判
            return win_state["zero_streak"] >= 2
        win_state["zero_streak"] = 0
        return False
    except Exception:
        return False


def _minimax_qr_guard(page, now: float, st_dict: dict) -> str:
    """MiniMax 微信二维码偶发加载不出来的守护兜底：
    - 只在登录/授权页且微信二维码 frame 存在、且连续 >=15s 未加载出图时触发；
    - 页面上存在可见 TCaptcha 滑块/拼图时绝不触发（不干扰用户拼图与拼图加载）；
    - 只重设微信 iframe 自身的 src（绝不 page.reload() 整页），冷却 >=20s，最多 2 次。
    返回需要提示用户的动作文案（无动作返回空串）。"""
    try:
        if getattr(page, "_impl_obj", None) is None:
            return ""
        if now - float(st_dict.get("last_check") or 0.0) < 4.0:
            return ""
        st_dict["last_check"] = now
        u = str(page.url or "")
        host = (urllib.parse.urlparse(u).hostname or "").lower()
        path_l = urllib.parse.urlparse(u).path or ""
        # 已回到工作台或切到非登录页则不动
        if host.endswith("agent.minimax.cn") and "/login" not in path_l.lower():
            st_dict["bad_since"] = 0.0
            return ""

        # 检查 TCaptcha 滑块是否可见
        cap_js = """() => {
          const sels = ['iframe[src*="turing.captcha"]', 'iframe[src*="tcaptcha"]', '#tcaptcha_transform_dy', '.tcaptcha-transform'];
          for (const sel of sels) {
            const els = document.querySelectorAll(sel);
            for (const el of els) {
              const r = el.getBoundingClientRect();
              const cs = getComputedStyle(el);
              if (r.width > 120 && r.height > 100 && cs.display !== 'none' && cs.visibility !== 'hidden') return true;
            }
          }
          return false;
        }"""
        try:
            if page.evaluate(cap_js):
                st_dict["bad_since"] = now  # 用户在滑拼图期间不计时
                return ""
        except Exception:
            pass

        qr_js = """() => {
          if ((location.hostname || '') !== 'open.weixin.qq.com') return null;
          const imgs = Array.from(document.querySelectorAll('img'));
          let shownOk = false, shownCnt = 0;
          for (const im of imgs) {
            const r = im.getBoundingClientRect();
            let p = im, vis = true;
            while (p && p !== document.body) {
              if (getComputedStyle(p).display === 'none') { vis = false; break; }
              p = p.parentElement;
            }
            if (vis && r.width > 40 && r.height > 40) {
              shownCnt++;
              if (im.complete && im.naturalWidth > 50) shownOk = true;
            }
          }
          return {ok: shownOk, cnt: shownCnt};
        }"""
        found_qr = False
        qr_ok = False
        try:
            for fr in list(page.frames):
                try:
                    r = fr.evaluate(qr_js)
                    if isinstance(r, dict):
                        found_qr = True
                        if r.get("ok"):
                            qr_ok = True
                            break
                except Exception:
                    continue
        except Exception:
            return ""

        if not found_qr:
            st_dict["bad_since"] = 0.0  # 用户切到手机号登录页等无二维码场景，不处理
            return ""
        if qr_ok:
            st_dict["bad_since"] = 0.0
            return ""
        if not st_dict.get("bad_since"):
            st_dict["bad_since"] = now
            return ""
        lr_raw = st_dict.get("last_reload")
        if lr_raw is not None:
            last_reload = float(lr_raw)
        else:
            lr_raw2 = st_dict.get("opened_at")
            last_reload = float(lr_raw2) if lr_raw2 is not None else now
        if (now - float(st_dict["bad_since"]) >= 15.0 and now - last_reload >= 20.0
                and int(st_dict.get("reloads", 0)) < 2):
            reloaded = False
            try:
                for el in page.query_selector_all("iframe"):
                    try:
                        src = el.get_attribute("src") or ""
                        if "open.weixin.qq.com" in src:
                            el.evaluate("(el) => { try { el.src = el.src; } catch (e) {} }")
                            reloaded = True
                            break
                    except Exception:
                        continue
            except Exception:
                pass
            st_dict["last_reload"] = now
            st_dict["bad_since"] = now
            if reloaded:
                st_dict["reloads"] = int(st_dict.get("reloads", 0)) + 1
                return f"微信二维码加载缓慢，已单独刷新二维码组件（第 {st_dict['reloads']}/2 次，不影响页面输入）…"
        return ""
    except Exception:
        return ""


def _raccoon_guard_captcha_visible(page) -> bool:
    """只读检测阿里云滑块窗口是否正在展示：滑块打开期间绝不点击页面任何东西。"""
    js = r"""() => {
      const sels = ['[id*="aliyunCaptcha-window"]', '[class*="aliyunCaptcha-window"]',
                    '[id*="aliyunCaptcha"] [class*="popup"]', 'iframe[src*="captcha"]'];
      for (const s of sels) {
        for (const el of document.querySelectorAll(s)) {
          try {
            const st = getComputedStyle(el);
            const r = el.getBoundingClientRect();
            if (st.display !== 'none' && st.visibility !== 'hidden' && r.width >= 100 && r.height >= 80) return true;
          } catch (e) {}
        }
      }
      return false;
    }"""
    try:
        return bool(page.evaluate(js))
    except Exception:
        return False


def _raccoon_login_guard(ctx, page, net_hits: dict, now: float, st_dict: dict) -> str:
    """小浣熊登录页专属守护（仅对 raccoon 生效，不代填手机号、不发短信、不代滑滑块）：
      1) 在 /login 页清理残留的 HttpOnly 游客 raccoon_token / 游客 refresh_token Cookie（防与正式 IAM xhx_token 冲突）；
      2) 未弹出滑块时，若官网弹出「请先阅读并同意」协议弹窗，自动点击一次官方「同意并继续」按钮让二维码正常渲染。
    """
    if getattr(page, "_impl_obj", None) is None:
        return ""  # 非真实 Playwright 页（单测桩）不动作
    if now < float(st_dict.get("next_check") or 0.0):
        return ""
    st_dict["next_check"] = now + 2.0
    try:
        u = urllib.parse.urlparse(str(page.url or ""))
        host = (u.hostname or "").lower()
        if host != "xiaohuanxiong.com" and not host.endswith(".xiaohuanxiong.com"):
            return ""
        path = u.path or "/"
        if not (path.startswith("/login") or path.startswith("/agreement")):
            return ""

        # 1) 游客 Cookie 清理（HttpOnly 只能走浏览器上下文 clear_cookies）：仅当所有同名 Cookie 都是游客才清，绝不误删正式 raccoon_token
        if now - float(st_dict.get("ck_clean_at") or 0.0) >= 4.0:
            st_dict["ck_clean_at"] = now
            raw_c = _raw_cookies_list(ctx, ("xiaohuanxiong.com",))
            rt_all = [c for c in raw_c if str(c.get("name") or "").lower() == "raccoon_token"]
            if rt_all and all(raccoon.is_guest(str(c.get("value") or "")) for c in rt_all):
                try:
                    ctx.clear_cookies(name="raccoon_token")
                    net_hits["rac_guest_ck_cleared"] = int(net_hits.get("rac_guest_ck_cleared") or 0) + 1
                except Exception:
                    pass
            rr_all = [c for c in raw_c if str(c.get("name") or "").lower() in ("raccoon_refresh_token", "refresh_token")]
            if rr_all and all(raccoon.is_guest(str(c.get("value") or "")) for c in rr_all):
                try:
                    ctx.clear_cookies(name="raccoon_refresh_token")
                except Exception:
                    pass

        # 2) 协议弹窗自动确认（滑块打开期间不点）
        if int(st_dict.get("consent_clicks") or 0) >= 2:
            return ""
        if now - float(st_dict.get("consent_try_at") or 0.0) < 3.0:
            return ""
        if _raccoon_guard_captcha_visible(page):
            return ""
        st_dict["consent_try_at"] = now
        clicked = False
        try:
            for b in page.query_selector_all("button")[:30]:
                try:
                    txt = re.sub(r"\s+", "", b.inner_text() or "")
                    if txt in ("同意并继续", "同意", "同意并登录"):
                        if b.is_visible():
                            b.click(timeout=1500)
                            clicked = True
                            break
                except Exception:
                    continue
        except Exception:
            clicked = False
        if clicked:
            st_dict["consent_clicks"] = int(st_dict.get("consent_clicks") or 0) + 1
            net_hits["rac_consent_clicked"] = time.time()
            return "已为你确认小浣熊登录协议弹窗，请用微信扫码或手机号验证码登录（成功后自动抓取）…"
        return ""
    except Exception:
        return ""


# 小浣熊短信验证码滑块票据守护（实测验证）：
# 官网 83661 预热时先跑 startTracelessVerification 无痕预检，票据未做滑块就被送 /sms/send，
# 服务端回 COMMON_INVALID_ARGUMENT: captcha_token invalid，官网 hQ 映射兜底成「暂时无法完成登录」。
# 本脚本不拦截无痕预检本身（避免 SDK 内部状态异常），只包装 captchaVerifyCallback：
# 对 6s 内触发的首次无痕预检票据返回 {captchaResult:false,bizResult:false} 一次，促使阿里云弹出原生滑块；
# 用户手动滑完产生的第二次滑块真票据原样交给官方 oCb 执行官方发送逻辑。
RAC_SMS_CAPTCHA_GUARD_JS = r"""
(() => {
    if (!location.hostname.endsWith('xiaohuanxiong.com')) return;
    let _origInit = null;
    const wrap = (origFn) => {
        if (typeof origFn !== 'function' || origFn.__ahRacSmsGuard) return origFn;
        const wrapped = function(cfg) {
            try {
                cfg = Object.assign({}, cfg);
                let tracelessAt = 0;
                let skippedOnce = false;
                const origGet = cfg.getInstance;
                cfg.getInstance = function(inst) {
                    try {
                        if (inst && typeof inst.startTracelessVerification === 'function' && !inst.__ahTlWrapped) {
                            inst.__ahTlWrapped = true;
                            const oTl = inst.startTracelessVerification.bind(inst);
                            inst.startTracelessVerification = function() {
                                tracelessAt = Date.now();
                                return oTl();
                            };
                        }
                    } catch (e) {}
                    if (origGet) return origGet.apply(this, arguments);
                };
                const oCb = cfg.captchaVerifyCallback;
                cfg.captchaVerifyCallback = async function(param) {
                    try {
                        const now = Date.now();
                        const isFreshTraceless = tracelessAt > 0 && (now - tracelessAt) < 6000 && !skippedOnce;
                        tracelessAt = 0;
                        if (isFreshTraceless) {
                            skippedOnce = true;
                            window.__ahSkippedTracelessCount = (window.__ahSkippedTracelessCount || 0) + 1;
                            return { captchaResult: false, bizResult: false };
                        }
                    } catch (e) {}
                    return oCb ? oCb.apply(this, arguments) : { captchaResult: false, bizResult: false };
                };
            } catch (e) {}
            return origFn.apply(this, arguments);
        };
        wrapped.__ahRacSmsGuard = true;
        return wrapped;
    };
    Object.defineProperty(window, 'initAliyunCaptcha', {
        configurable: true,
        get() { return _origInit; },
        set(v) { _origInit = wrap(v); },
    });
})();
"""


def _huawei_login_guard(ctx, page, now: float, st_dict: dict) -> str:
    """华为云 CAS 登录页守护（只作用于 auth.huaweicloud.com/authui/login 页面，绝不代点获取验证码）：
      1) 关闭码道/工作台权限申请系统弹窗页（edge://permission-request-dialog/...），防止抢焦点；
      2) 首次打开 CAS 登录页且尚未进入任何发短信/滑块/验证码输入状态时，自动做一次干净的初始化自检刷新
         （复刻用户实测「手动刷新一次网页就能正常获取验证码」的行为，发生在用户点击之前）；
      3) 自检刷新若用户已输入手机号，刷新后用原生 setter 恢复原手机号并触发 input/change（不写日志不外显号码）。
    """
    if getattr(page, "_impl_obj", None) is None:
        return ""
    if now < float(st_dict.get("next_check") or 0.0):
        return ""
    st_dict["next_check"] = now + 1.2
    try:
        # 1) 关闭权限申请系统弹窗页（不碰普通标签页）
        for p in list(getattr(ctx, "pages", None) or []):
            try:
                pu = str(p.url or "")
                if pu.startswith("edge://permission-request-dialog") or pu.startswith("chrome://permission-request-dialog"):
                    p.close(timeout=2000)
            except Exception:
                continue

        u = urllib.parse.urlparse(str(page.url or ""))
        if (u.hostname or "").lower() != "auth.huaweicloud.com" or not (u.path or "").startswith("/authui/login"):
            return ""
        q_params = urllib.parse.parse_qs(u.query or "")
        if "ticket" in q_params or "ticket=" in str(page.url or "").lower():
            return ""

        opened_at = float(st_dict.get("opened_at") or now)

        # 2) 首次初始化自检刷新（至多一次）
        if not st_dict.get("reloaded"):
            if now - opened_at > 45.0:
                st_dict["reloaded"] = True
                return ""
            if now - opened_at < 4.0:
                return ""
            st_form = page.evaluate("""() => {
                const cands = Array.from(document.querySelectorAll('input[name="username"], input[name="fieldPhone"]'));
                const el = cands.find(e => { const r = e.getBoundingClientRect(); return r.width > 20 && r.height > 10 && getComputedStyle(e).visibility !== 'hidden'; }) || cands[0];
                if (!el) return null;
                const r = el.getBoundingClientRect();
                if (!r.width) return null;
                const allInp = Array.from(document.querySelectorAll('input'));
                const codeTyped = allInp.some(i => {
                    const ph = (i.placeholder || '') + ' ' + (i.name || '');
                    return !/username|fieldPhone|手机号|请输入手机号/.test(ph) && /验证码|code|sms/i.test(ph) && (i.value || '').trim().length > 0;
                });
                const bodyTxt = document.body ? (document.body.innerText || '') : '';
                const counting = /\\d{1,3}\\s*秒后|剩余\\s*\\d{1,3}\\s*秒|已发送至|重新发送\\s*\\(\\d+/.test(bodyTxt);
                const capVis = (() => {
                    const isShown = (e) => { if (!e) return false; const cs = getComputedStyle(e); const r = e.getBoundingClientRect(); return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 30 && r.height > 20; };
                    const ids = ['aliyunCaptcha-window-popup', 'tcaptcha_popup', 'tcaptcha_transformdy', 'geetest_popup'];
                    for (const id of ids) { if (isShown(document.getElementById(id))) return true; }
                    for (const f of Array.from(document.querySelectorAll('iframe'))) {
                        if (/captcha|verify|turing/i.test(f.src || '') && isShown(f)) return true;
                    }
                    return false;
                })();
                return { phone: (el.value || '').replace(/\\D/g, '').slice(0, 11), busy: codeTyped || counting || capVis };
            }""")
            if st_form and st_form.get("busy"):
                # 用户已在获取/输入验证码，绝不刷新打断
                st_dict["reloaded"] = True
                return ""
            if st_form is None:
                return ""
            st_dict["reloaded"] = True
            st_dict["restore_phone"] = str(st_form.get("phone") or "")
            page.reload(wait_until="domcontentloaded", timeout=30000)
            st_dict["restore_at"] = time.time() + 3.0
            st_dict["restore_tries"] = 0
            st_dict["restore_ok_ticks"] = 0
            st_dict["next_check"] = time.time() + 2.8
            return "华为登录页正在自动完成初始化自检，马上就好…"

        # 3) 刷新后恢复原手机号（只找可见框、仅在空值时填、连续两轮复核值还在才标记完成，绝不覆盖用户已输入值）
        restore_at = float(st_dict.get("restore_at") or 0)
        if restore_at > 0 and now >= restore_at and not st_dict.get("restore_done"):
            if now - restore_at > 25.0 or int(st_dict.get("restore_tries") or 0) >= 4:
                st_dict["restore_done"] = True
                st_dict["restore_phone"] = ""
                return "华为登录页已就绪：输入手机号点「获取验证码」即可，也可扫码或密码登录（登录成功后自动采集）"
            rstate = page.evaluate("""(phoneVal) => {
                const cands = Array.from(document.querySelectorAll('input[name="username"], input[name="fieldPhone"]'));
                const el = cands.find(e => { const r = e.getBoundingClientRect(); return r.width > 20 && r.height > 10 && getComputedStyle(e).visibility !== 'hidden'; });
                if (!el) return { state: 'not_ready' };
                const v = (el.value || '').trim();
                if (v) return { state: 'has_value', len: v.replace(/\\D/g, '').length };
                if (phoneVal) {
                    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                    setter.call(el, phoneVal);
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    return { state: 'filled_now' };
                }
                return { state: 'empty_no_phone' };
            }""", st_dict.get("restore_phone") or "")
            rk = (rstate or {}).get("state")
            if rk == "has_value" or rk == "empty_no_phone":
                # 框内已有号码（恢复值或用户刚输的号码）且非本轮刚写入：累计连续确认次数，跨 ≥2s 两次确认不被 Vue 异步重置
                st_dict["restore_ok_ticks"] = int(st_dict.get("restore_ok_ticks") or 0) + 1
                if st_dict["restore_ok_ticks"] >= 2 and now - float(st_dict.get("restore_first_seen_at") or 0) >= 2.0:
                    st_dict["restore_done"] = True
                    st_dict["restore_phone"] = ""
                    st_dict["restore_at"] = 0
                    return "华为登录页已就绪（已完成自动初始化自检）：输入手机号点「获取验证码」即可，也可扫码或密码登录（登录成功后自动采集）"
                if not st_dict.get("restore_first_seen_at"):
                    st_dict["restore_first_seen_at"] = now
            elif rk == "filled_now":
                st_dict["restore_tries"] = int(st_dict.get("restore_tries") or 0) + 1
                st_dict["restore_ok_ticks"] = 0
                st_dict["restore_first_seen_at"] = 0.0
            st_dict["next_check"] = time.time() + 1.2
        return ""
    except Exception:
        return ""


# ---------------- 智谱清言专用干净 Edge 登录通道（绕过瑞数对 Playwright pipe 风控特征识别） ----------------

def _zhipu_http_json_no_proxy(url: str, timeout: float = 2.0):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Cache-Control": "no-store"})
    with opener.open(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else None


def _zhipu_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ws_recv_exact(sock, leftover: bytearray, n: int) -> bytes:
    while len(leftover) < n:
        chunk = sock.recv(max(4096, n - len(leftover)))
        if not chunk:
            raise RuntimeError("cdp ws socket closed")
        leftover.extend(chunk)
    out = bytes(leftover[:n])
    del leftover[:n]
    return out


def _cdp_ws_call_once(ws_url: str, method: str, params: dict | None = None, timeout: float = 6.0) -> dict:
    """本机 CDP WebSocket 极短连接（纯标准库 RFC6455 实现）：
    只握手 -> 发单个指定 method -> 读响应 -> 关闭连接。
    绝不发送 Runtime.enable / Page.enable / Network.enable，避免触发瑞数等 WAF 的自动化特征检测。
    """
    u = urllib.parse.urlparse(ws_url)
    host = u.hostname or "127.0.0.1"
    port = u.port or 80
    path = (u.path or "/") + (("?" + u.query) if u.query else "")
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("cdp ws handshake closed")
            buf.extend(chunk)
        head, rest = bytes(buf).split(b"\r\n\r\n", 1)
        if "101" not in head.split(b"\r\n", 1)[0].decode("latin1", errors="ignore"):
            raise RuntimeError("cdp ws handshake non-101")
        leftover = bytearray(rest)

        data = json.dumps({"id": 1, "method": method, "params": params or {}}, separators=(",", ":")).encode("utf-8")
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", n))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", n))
        mk = os.urandom(4)
        sock.sendall(bytes(hdr) + mk + bytes(b ^ mk[i % 4] for i, b in enumerate(data)))

        chunks = bytearray()
        in_msg = False
        deadline = time.time() + timeout
        while time.time() < deadline:
            b0, b1 = _ws_recv_exact(sock, leftover, 2)
            fin = bool(b0 & 0x80)
            op = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", _ws_recv_exact(sock, leftover, 2))
            elif length == 127:
                (length,) = struct.unpack("!Q", _ws_recv_exact(sock, leftover, 8))
            mkey = _ws_recv_exact(sock, leftover, 4) if masked else None
            payload = _ws_recv_exact(sock, leftover, length) if length else b""
            if mkey:
                payload = bytes(b ^ mkey[i % 4] for i, b in enumerate(payload))
            if op == 0x8:
                raise RuntimeError("cdp ws close frame")
            if op == 0x9:  # ping -> pong
                ph = bytearray([0x8A, 0x80 | len(payload)])
                pmk = os.urandom(4)
                sock.sendall(bytes(ph) + pmk + bytes(b ^ pmk[i % 4] for i, b in enumerate(payload)))
                continue
            if op == 0xA:
                continue
            if op == 0x1 or op == 0x0:
                if op == 0x1:
                    chunks = bytearray(payload)
                    in_msg = True
                elif in_msg:
                    chunks.extend(payload)
                if in_msg and fin:
                    msg_txt = bytes(chunks).decode("utf-8", errors="ignore")
                    chunks = bytearray()
                    in_msg = False
                    j = json.loads(msg_txt)
                    if isinstance(j, dict) and j.get("id") == 1:
                        return j
        raise TimeoutError(f"cdp {method} timeout")
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _kill_clean_edge_proc(proc, prof: Path | None = None) -> None:
    if proc is not None:
        pid = getattr(proc, "pid", None)
        if pid:
            try:
                # 无窗口执行 taskkill，避免 GUI 程序拉起控制台窗口派生多余 conhost.exe
                subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
        except Exception:
            pass
    if prof is not None:
        for _ in range(8):
            shutil.rmtree(prof, ignore_errors=True)
            if not prof.exists():
                break
            time.sleep(0.35)


def _zhipu_clean_login_flow(j, proxy: str, cancel_ev, force_ev, prof: Path) -> None:
    """智谱清言专用登录抓取：干净命令行 Popen Edge（不带 Playwright pipe/视口/UA 注入）过瑞数 WAF，
    之后仅通过短连接裸 WebSocket 发送 Storage.getCookies 读取 Cookie（每 2.5s 一次，不常驻连接、不开 Runtime）。
    已实测连续 12 轮轮询 + 页面导航均保持正常页面标题，不触发瑞数滑块拦截页。
    """
    start_url = "https://chatglm.cn/"
    prof.mkdir(parents=True, exist_ok=True)
    port = _zhipu_free_port()
    dfeat = ",".join(DEFAULT_DISABLED_FEATURES) + ",msEdgeWelcomePage,msEdgeOnboardingFRE,msEdgeSyncConfirmation,msEdgeSignin"
    args = [
        str(find_edge_exe()), f"--user-data-dir={prof}", f"--remote-debugging-port={port}",
        "--no-first-run", "--no-default-browser-check", "--disable-quic",
        "--disable-sync", "--disable-extensions", "--disable-default-apps",
        "--disable-component-extensions-with-background-pages",
        "--disable-blink-features=AutomationControlled", f"--disable-features={dfeat}",
        "--window-size=1000,820", start_url,
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    opened_at = time.time()
    deadline = opened_at + 420
    last_try = 0.0
    last_note = ""
    http_fail_streak = 0
    zero_page_streak = 0
    waf_retry_done = False
    last_bad_rt = ""
    last_bad_rt_at = 0.0

    _set_job(j["id"], url=start_url, message="正在为你打开智谱清言专用登录窗口（已启用登录页兼容加载模式）…")

    def _finish_cancelled(msg_c: str):
        cur = _get_job(j["id"]) or {}
        if cur.get("status") == "running" and not cancel_ev.is_set():
            _set_job(j["id"], status="cancelled", message=msg_c, finished_at=int(time.time()))
        elif cancel_ev.is_set():
            _set_job(j["id"], status="cancelled", message="已取消登录并关闭窗口", finished_at=int(time.time()))

    try:
        # 等 CDP HTTP 端点就绪
        for _ in range(45):
            if cancel_ev.is_set() or proc.poll() is not None:
                _finish_cancelled("登录窗口已关闭，已自动取消本次登录")
                return
            try:
                _zhipu_http_json_no_proxy(f"http://127.0.0.1:{port}/json/version", timeout=1.2)
                break
            except Exception:
                time.sleep(0.3)

        while time.time() < deadline:
            if cancel_ev.is_set():
                _finish_cancelled("已取消登录并关闭窗口")
                return
            if proc.poll() is not None:
                _finish_cancelled("登录窗口已关闭，已自动取消本次登录")
                return

            try:
                tabs = _zhipu_http_json_no_proxy(f"http://127.0.0.1:{port}/json/list", timeout=2.0) or []
                http_fail_streak = 0
            except Exception:
                http_fail_streak += 1
                if http_fail_streak >= 8 and time.time() - opened_at > 10:
                    _finish_cancelled("登录窗口已关闭，已自动取消本次登录")
                    return
                cancel_ev.wait(0.7)
                continue

            pages = [t for t in tabs if isinstance(t, dict) and t.get("type") == "page"]
            non_internal = [t for t in pages if not str(t.get("url") or "").startswith(
                ("edge://", "chrome://", "devtools://", "chrome-extension://", "about:"))]
            now = time.time()
            if not non_internal and now - opened_at > 12:
                zero_page_streak += 1
                if zero_page_streak >= 5:
                    _finish_cancelled("登录窗口已关闭，已自动取消本次登录")
                    return
            else:
                zero_page_streak = 0

            target = None
            for t in non_internal:
                if "chatglm.cn" in str(t.get("url") or ""):
                    target = t
                    break
            if target is None and non_internal:
                target = non_internal[0]

            # 罕见情况下首屏仍被瑞数首跳卡住 25s 以上：用一次干净的 Page.navigate 重新过一遍（实测可正常放行）
            if target and not waf_retry_done and now - opened_at > 25:
                ttl = str(target.get("title") or "")
                if "滑动验证" in ttl or "访问验证" in ttl:
                    waf_retry_done = True
                    try:
                        _cdp_ws_call_once(str(target.get("webSocketDebuggerUrl") or ""), "Page.navigate", {"url": start_url}, timeout=6.0)
                    except Exception:
                        pass

            forced = force_ev.is_set()
            if forced:
                force_ev.clear()

            if target and (forced or now - last_try >= 2.5):
                last_try = now
                ws_url = str(target.get("webSocketDebuggerUrl") or "")
                ck = ""
                try:
                    resp_ck = _cdp_ws_call_once(ws_url, "Storage.getCookies", {}, timeout=6.0) if ws_url else {}
                    cks = (resp_ck.get("result") or {}).get("cookies") or []
                    parts = []
                    seen_k = set()
                    for c in cks:
                        dom = str(c.get("domain") or "").lower()
                        if "chatglm.cn" not in dom:
                            continue
                        nm = str(c.get("name") or "")
                        if not nm or nm in seen_k:
                            continue
                        seen_k.add(nm)
                        parts.append(f"{nm}={c.get('value') or ''}")
                    ck = "; ".join(parts)
                except Exception:
                    ck = ""

                pr_msg = ""
                if ck:
                    m_ck = parse_cookie(ck)
                    rt = m_ck.get("chatglm_refresh_token") or ""
                    if rt and not zhipu.is_guest_jwt(rt):
                        skip_repeat = (not forced and rt == last_bad_rt and now - last_bad_rt_at < 20.0)
                        if not skip_repeat:
                            ok, pr, final_cred = _probe_verify("zhipu", {"cookie": ck}, proxy)
                            pr_msg = str(pr.get("message") or "")
                            if cancel_ev.is_set():
                                _finish_cancelled("已取消登录并关闭窗口")
                                return
                            if ok:
                                aid, msg = _save_login_result(j, final_cred, name_hint="")
                                extra = f"（已验证：{pr_msg[:60]}）" if pr_msg else ""
                                _set_job(j["id"], status="done", message=msg + extra,
                                         created_account_id=aid, finished_at=int(time.time()))
                                # 入库成功立即退出工作线程：finally 负责关闭窗口并清理临时 profile，绝不留窗空转
                                return
                            elif pr.get("auth_failed"):
                                last_bad_rt, last_bad_rt_at = rt, time.time()
                            elif forced:
                                # 用户主动确认抓取且非鉴权拒绝（如临时网络错误）
                                if not cancel_ev.is_set():
                                    aid, msg = _save_login_result(j, final_cred, name_hint="")
                                    _set_job(j["id"], status="done",
                                             message=msg + "（已按你的确认抓取保存，可在卡片上点体检复查）",
                                             created_account_id=aid, finished_at=int(time.time()))
                                    return
                            note_k = f"zhipu_verify_fail:{pr_msg[:90]}"
                            if note_k != last_note or forced:
                                last_note = note_k
                                _set_job(j["id"], message=(
                                    f"抓到智谱凭据但服务端校验暂未通过（{pr_msg[:70] or '请重新登录'}）："
                                    "若刚登录成功请稍等几秒自动重试，或在窗口内重新登录"))
                        else:
                            last_note = "retry_wait"
                            _set_job(j["id"], message="智谱登录凭据正在等待重新验证：若登录态仍异常请在窗口内退出后重新扫码登录…")
                    else:
                        note_g = "guest_or_not_logged_in"
                        if note_g != last_note or forced:
                            last_note = note_g
                            _set_job(j["id"], message=(
                                "智谱清言当前仍是游客/未登录状态：请点击页面上的「登录」按钮，用微信扫码或手机号完成正式登录"
                                "（成功后程序会自动识别并保存，无需手动点立即抓取）"))
                else:
                    if forced or "reading" != last_note:
                        last_note = "reading"
                        _set_job(j["id"], message="智谱清言窗口已打开，正在读取登录状态：请扫码或手机号登录（成功后自动抓取）…")

            cancel_ev.wait(1.0)
    except Exception as e:
        if cancel_ev.is_set():
            _finish_cancelled("已取消登录并关闭窗口")
        else:
            _set_job(j["id"], status="error", message=f"智谱登录窗口异常：{type(e).__name__}: {str(e)[:120]}", finished_at=int(time.time()))
    else:
        if time.time() >= deadline:
            cur = _get_job(j["id"]) or {}
            if cur.get("status") == "running":
                _set_job(j["id"], status="error", message="智谱登录抓取超时（7 分钟未完成）：请重试", finished_at=int(time.time()))
    finally:
        _kill_clean_edge_proc(proc, prof)


def _login_worker(job_id: str):
    j = _get_job(job_id)
    if not j:
        return
    platform = j["platform"]
    variant = j.get("variant") or ""
    proxy = (load_settings().get("proxy") or "").strip()
    cancel_ev: threading.Event = j["_cancel"]
    force_ev: threading.Event = j["_force"]
    prof = data_dir() / "login_profiles" / f"login_{job_id}"

    try:
        if platform == "workbuddy":
            _wb_oauth_flow(j, variant, proxy, cancel_ev, force_ev, prof)
            return
        if platform == "qoder":
            _qoder_oauth_flow(j, proxy, cancel_ev, force_ev, prof)
            return
        if platform == "zhipu":
            _zhipu_clean_login_flow(j, proxy, cancel_ev, force_ev, prof)
            return

        with sync_playwright() as pw:
            ctx = None
            try:
                ctx = _open_visible_ctx(pw, prof, proxy)
                _browser_capture_flow(j, ctx, platform, variant, proxy, cancel_ev, force_ev, prof_dir=prof)
            finally:
                _cleanup_profile(prof, ctx, pw=None)
    except Exception as e:
        if cancel_ev.is_set():
            _set_job(job_id, status="cancelled", message="已取消登录", finished_at=int(time.time()))
        else:
            msg = f"登录窗口异常：{type(e).__name__}: {str(e)[:200]}"
            if "Executable doesn't exist" in str(e) or "msedge" in str(e).lower() and "not found" in str(e).lower():
                msg = "未找到 Microsoft Edge 浏览器：请确认系统已安装 Edge，或安装 WebView2/Edge 后重试"
            _set_job(job_id, status="error", message=msg, finished_at=int(time.time()))
    finally:
        try:
            shutil.rmtree(prof, ignore_errors=True)
        except Exception:
            pass


_WB_QR_DOM_JS = """() => {
  const u = location.href || '';
  if (u.indexOf('open.weixin.qq.com') === -1) return null;
  const imgs = Array.from(document.querySelectorAll('img'));
  const cand = imgs.filter(im => im.classList.contains('qrcode') || im.classList.contains('js_qrcode_img'));
  const list = cand.map(im => {
    const r = im.getBoundingClientRect();
    let p = im, shown = true;
    while (p && p !== document.body) {
      if (getComputedStyle(p).display === 'none') { shown = false; break; }
      p = p.parentElement;
    }
    return {cls: im.className, complete: im.complete, nw: im.naturalWidth, w: r.width, h: r.height, shown};
  });
  const shownImgs = list.filter(i => i.shown);
  const best = list.find(i => i.shown && i.complete && i.nw > 50 && i.w > 50) || shownImgs[0] || null;
  return {shownCount: shownImgs.length, count: list.length, best};
}"""


def _wb_qr_dom_state(page) -> dict:
    """在 frame 内部 JS 里读 location.href 定位微信二维码 iframe（OOPIF 下 Python 端 frame.url 常为 ''，不可用于过滤）。"""
    try:
        if page is None or page.is_closed():
            return {"closed": True, "ready": False, "shown": 0, "nw": 0}
    except Exception:
        return {"closed": True, "ready": False, "shown": 0, "nw": 0}
    for f in page.frames:
        try:
            r = f.evaluate(_WB_QR_DOM_JS)
        except Exception:
            continue
        if isinstance(r, dict) and r.get("count"):
            best = r.get("best") or {}
            ready = bool(best.get("complete") and num(best.get("nw"), 0) > 50 and num(best.get("w"), 0) > 50)
            return {"ready": ready, "shown": int(r.get("shownCount") or 0), "nw": int(num(best.get("nw"), 0))}
    return {"ready": False, "shown": 0, "nw": 0}


def _wb_oauth_flow(j, variant, proxy, cancel_ev, force_ev, prof: Path):
    global_base = (variant == "ai")
    base = "https://www.workbuddy.ai" if global_base else "https://www.codebuddy.cn"
    platform_code = "workbuddy-ai" if global_base else "workbuddy"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": workbuddy.CLIENT_UA,
        "Origin": base,
        "Referer": base + "/",
    }
    _set_job(j["id"], message="正在向 WorkBuddy 官方申请 OAuth 授权链接…")
    st, text, _ = http_call("POST", f"{base}/v2/plugin/auth/state?platform={platform_code}",
                            headers=headers, body={}, timeout=25, proxy=proxy,
                            allowed_suffixes=("codebuddy.cn", "workbuddy.ai", "workbuddy.cn"))
    doc = is_json_dict(text) or {}
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    state = data.get("state") or ""
    auth_url = data.get("authUrl") or data.get("auth_url") or ""
    if not state or not auth_url:
        _set_job(j["id"], status="error", message=f"获取 OAuth state 失败（HTTP {st} code={doc.get('code')}）：{(doc.get('msg') or text[:120])}",
                 finished_at=int(time.time()))
        return

    with sync_playwright() as pw:
        ctx = None
        try:
            ctx = _open_visible_ctx(pw, prof, proxy)
            page = _first_alive_page(ctx)
            try:
                page.goto(auth_url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            _set_job(j["id"], url=auth_url, message="已打开授权页：微信二维码正在加载（若长时间未显示将自动刷新重试）")

            deadline = time.time() + 600
            last_err = ""
            page_opened_at = time.time()
            qr_ready_seen = False
            qr_reload_count = 0
            last_qr_check = 0.0
            last_qr_reload = time.time()
            close_state = {"closed": False}
            win_state = {"last_check": 0.0, "zero_streak": 0}
            _attach_close_listener(ctx, close_state)
            while time.time() < deadline and not cancel_ev.is_set():
                if _login_window_closed(prof, ctx, page_opened_at, close_state, win_state):
                    _set_job(j["id"], status="cancelled", message="登录窗口已关闭，已自动取消本次登录", finished_at=int(time.time()))
                    return
                st2, txt2, _ = http_call("GET", f"{base}/v2/plugin/auth/token?state={urllib.parse.quote(state)}",
                                         headers={"User-Agent": workbuddy.CLIENT_UA, "Accept": "application/json"},
                                         timeout=20, proxy=proxy,
                                         allowed_suffixes=("codebuddy.cn", "workbuddy.ai", "workbuddy.cn"))
                d2 = is_json_dict(txt2) or {}
                code = num(d2.get("code"), -1)
                if code == 0 and isinstance(d2.get("data"), dict) and (d2["data"].get("accessToken") or d2["data"].get("access_token")):
                    td = d2["data"]
                    at = td.get("accessToken") or td.get("access_token")
                    rt = td.get("refreshToken") or td.get("refresh_token") or ""
                    exp = num(td.get("expiresAt"), 0) or 0
                    if exp and exp < 1e10:
                        exp = int(exp * 1000)
                    dom = td.get("domain") or ("www.workbuddy.ai" if global_base else "")
                    uid = ""
                    eid = ""
                    # 取账号资料接口拿 uid / enterpriseId
                    hh = {"Authorization": "Bearer " + at, "Accept": "application/json", "User-Agent": workbuddy.CLIENT_UA}
                    if dom:
                        hh["X-Domain"] = str(dom)
                    try:
                        st3, txt3, _ = http_call("GET", f"{base}/v2/plugin/login/account?state={urllib.parse.quote(state)}",
                                                headers=hh, timeout=15, proxy=proxy,
                                                allowed_suffixes=("codebuddy.cn", "workbuddy.ai", "workbuddy.cn"))
                        ad = (is_json_dict(txt3) or {}).get("data") or {}
                        if isinstance(ad, dict):
                            uid = str(ad.get("uid") or ad.get("userId") or ad.get("user_id") or "")
                            eid = str(ad.get("enterpriseId") or ad.get("enterprise_id") or "")
                            if not eid and isinstance(ad.get("enterprise"), dict):
                                eid = str(ad["enterprise"].get("id") or "")
                    except Exception:
                        pass
                    if not uid:
                        p = jwt_payload(at)
                        uid = str(p.get("userId") or p.get("user_id") or p.get("sub") or p.get("uid") or "")
                        eid = eid or str(p.get("enterpriseId") or p.get("enterprise_id") or "")
                    cred = {"access_token": at, "refresh_token": rt, "expires_at": exp,
                            "uid": uid, "enterprise_id": eid, "domain": dom,
                            "variant": "ai" if global_base else "cn"}
                    aid, msg = _save_login_result(j, cred, name_hint="")
                    _set_job(j["id"], status="done", message=msg + "，登录态已加密保存",
                             created_account_id=aid, finished_at=int(time.time()))
                    return

                last_err = str(d2.get("msg") or d2.get("message") or f"code={code} HTTP {st2}")
                # code=11217 表示用户尚未完成授权，属正常等待态
                status_msg = ("等待你在浏览器完成登录与授权…" if str(code) == "11217" else f"等待授权中（{last_err[:60]}）")

                # 微信二维码守护：仅在扫码面板可见且二维码迟迟未加载出来时自动刷新（最多 2 次，间隔 >=14s）。
                # 若用户切换到手机号/SSO/QQ/邮箱（微信二维码 <img> 不再 shown），绝不刷新页面以免打断输入。
                now_ts = time.time()
                if now_ts - last_qr_check >= 4.0:
                    last_qr_check = now_ts
                    qs = _wb_qr_dom_state(page)
                    if not qs.get("closed") and qs.get("shown", 0) > 0:
                        if qs.get("ready"):
                            qr_ready_seen = True
                            status_msg = "微信二维码已加载完成，请用微信扫码登录（完成后自动识别）"
                        elif (not qr_ready_seen and now_ts - page_opened_at >= 14
                              and now_ts - last_qr_reload >= 14 and qr_reload_count < 2):
                            qr_reload_count += 1
                            last_qr_reload = now_ts
                            try:
                                page.reload(wait_until="domcontentloaded", timeout=30000)
                            except Exception:
                                pass
                            status_msg = f"二维码加载超时，已自动刷新重试（第 {qr_reload_count}/2 次）…"
                _set_job(j["id"], message=status_msg)
                cancel_ev.wait(2.2)

            if cancel_ev.is_set():
                _set_job(j["id"], status="cancelled", message="已取消登录", finished_at=int(time.time()))
            else:
                _set_job(j["id"], status="error", message="授权超时（10 分钟未完成）：请重试", finished_at=int(time.time()))
        finally:
            _cleanup_profile(prof, ctx, pw=None)


def _qoder_oauth_flow(j, proxy, cancel_ev, force_ev, prof: Path):
    alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    verifier = "".join(secrets.choice(alpha) for _ in range(64))
    nonce = "".join(secrets.choice(alpha) for _ in range(64))
    import hashlib as _hl
    challenge = base64.urlsafe_b64encode(_hl.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    machine_id = str(uuid.uuid4())
    q = urllib.parse.urlencode({
        "challenge": challenge, "challenge_method": "S256", "nonce": nonce,
        "machine_id": machine_id, "client_id": "732aef47-9cf2-46a2-95fe-4cebb5d0d1fa", "sourceType": "Qoder",
    })
    auth_url = "https://qoder.cn/device/selectAccounts?" + q
    poll_url = ("https://openapi.qoder.com.cn/api/v1/deviceToken/poll?nonce=" + urllib.parse.quote(nonce)
                + "&verifier=" + urllib.parse.quote(verifier) + "&challenge_method=S256")

    _set_job(j["id"], message="正在打开 Qoder 官方授权页…")
    with sync_playwright() as pw:
        ctx = None
        try:
            ctx = _open_visible_ctx(pw, prof, proxy)
            page = _first_alive_page(ctx)
            try:
                page.goto(auth_url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            _set_job(j["id"], url=auth_url, message="请在 Edge 窗口登录 Qoder 并点击授权（完成后自动抓取 Token）")
            deadline = time.time() + 300
            q_opened_at = time.time()
            q_close_state = {"closed": False}
            q_win_state = {"last_check": 0.0, "zero_streak": 0}
            _attach_close_listener(ctx, q_close_state)
            while time.time() < deadline and not cancel_ev.is_set():
                if _login_window_closed(prof, ctx, q_opened_at, q_close_state, q_win_state):
                    _set_job(j["id"], status="cancelled", message="登录窗口已关闭，已自动取消本次登录", finished_at=int(time.time()))
                    return
                try:
                    st, txt, _ = http_call("GET", poll_url, headers={"Accept": "application/json", "User-Agent": qoder.UA},
                                           timeout=20, proxy=proxy, allowed_suffixes=("qoder.com.cn", "qoder.sh"))
                    if st == 200:
                        d = is_json_dict(txt) or {}
                        tok = str(d.get("token") or d.get("device_token") or "").strip()
                        rt = str(d.get("refresh_token") or d.get("refreshToken") or "").strip()
                        if tok:
                            cred = {"token": tok, "refresh": rt, "machineId": machine_id, "region": "cn"}
                            aid, msg = _save_login_result(j, cred, name_hint="")
                            _set_job(j["id"], status="done", message=msg + "，Token 已加密保存",
                                     created_account_id=aid, finished_at=int(time.time()))
                            return
                    elif st not in (404, 202, 204):
                        pass
                except Exception:
                    pass
                cancel_ev.wait(2.0)
            if cancel_ev.is_set():
                _set_job(j["id"], status="cancelled", message="已取消登录", finished_at=int(time.time()))
            else:
                _set_job(j["id"], status="error", message="Qoder 授权超时（5 分钟未完成）：请重试", finished_at=int(time.time()))
        finally:
            _cleanup_profile(prof, ctx, pw=None)


def _probe_verify(platform: str, cred: dict, proxy: str) -> tuple:
    """用平台只读 probe 验证刚抓到的凭据。返回 (ok_to_save, probe_result_dict, updated_cred)。"""
    holder = {"cred": dict(cred)}

    def save_cred(nc):
        if isinstance(nc, dict) and nc:
            holder["cred"] = dict(nc)

    ctx = {"proxy": proxy, "account_id": "", "save_cred": save_cred, "doubao_show_browser": False,
           "open_doubao_session": open_doubao_session}
    from platforms import get_adapter
    ad = get_adapter(platform)
    try:
        pr = ad.probe(holder["cred"], ctx)
    except Exception as e:
        pr = {"status": "fail", "message": str(e)[:100], "auth_failed": False}
    st = pr.get("status")
    # success / already 视为凭据已验证可用；probe 报 wait（平台未开窗）且非鉴权失效也允许保存
    ok = (st in ("success", "already")) or (st == "wait" and not pr.get("auth_failed")) or (st == "fail" and not pr.get("auth_failed") and "网络" in pr.get("message", ""))
    return ok, pr, holder["cred"]


def _teleagent_sso_login_url() -> str:
    """TeleAgent 官方直达 SSO 授权链接（实测跳转 master-auth 出现手机号/账号登录界面；旧链接停在空白 SPA 或营销下载页）。"""
    inner = ("https://agent.teleai.com.cn/superCowork/sapi/cowork/auth?source=4&state="
             + urllib.parse.quote("https://agent.teleai.com.cn/teleagent", safe=""))
    return ("https://www.teleai.com.cn/teleai-api/upms/public/auth/authorize"
            "?client_id=Z2veLLEHhZfq3hb5hWIwqJuPajIuasYi&redirect_uri=" + urllib.parse.quote(inner, safe=""))


def _peek_alive_page(ctx):
    """只返回当前仍存活的页面，绝不 new_page() 新开页（否则用户关窗后会被程序自己新开空白页掩盖）。"""
    try:
        pages = list(getattr(ctx, "pages", None) or [])
    except Exception:
        return None
    for p in reversed(pages):
        try:
            if not p.is_closed():
                return p
        except Exception:
            continue
    return None


def _browser_capture_flow(j, ctx, platform: str, variant: str, proxy: str, cancel_ev, force_ev, prof_dir: Path | None = None):
    urls = {
        "doubao": "https://www.doubao.com/chat/",
        "teleagent": _teleagent_sso_login_url(),
        "raccoon": "https://xiaohuanxiong.com/login?product_code=work&redirect_url=%2Fwork%2Fhome",
        "loomy": "https://loomy.xunfei.cn/login",
        "astudio": "https://agent.xfyun.cn/",
        "trae": ("https://www.trae.ai/login" if variant == "global" else "https://www.trae.cn/login"),
        "minimax": None,  # 下面单独生成 OAuth URL
        "huawei": "https://auth.huaweicloud.com/authui/login.html?service=https%3A%2F%2Fdevcloud.cn-north-4.huaweicloud.com%2Fchat%2Fhome#/login",
        "zhipu": "https://chatglm.cn/",
        "dumate": "https://console.bce.baidu.com/",
    }
    start_url = urls.get(platform) or "https://www.bing.com"
    if platform == "minimax":
        state_obj = {"redirect_uri": "https://agent.minimax.cn/", "csrf": str(uuid.uuid4())}
        state_b64 = urllib.parse.quote(base64.b64encode(json.dumps(state_obj).encode("utf-8")).decode("ascii"), safe="")
        start_url = ("https://account.minimax.cn/oauth2/authorize?client_id=agent-minimax"
                     "&redirect_uri=https%3A%2F%2Fagent.minimax.cn%2Fauth%2Fcallback&response_type=code"
                     "&source=agent_desktop&state=" + state_b64)

    # 被动捕获工作台自身发出的真实请求头令牌（用户正常操作即触发，无额外探测请求）
    net_hits = {"ta_tokens": [], "ta_device_id": "", "rac_bearer": [], "loomy_token": "",
                "rac_iam_tokens": [], "rac_sms_diag": [], "rac_qr_status": ""}

    def _on_req(req):
        try:
            u = str(getattr(req, "url", "") or "")
            pu = urllib.parse.urlparse(u)
            host = (pu.hostname or "").lower()
            hdrs = getattr(req, "headers", {}) or {}
            low_h = {str(k).lower(): str(v) for k, v in hdrs.items()}
            if host.endswith("teleai.com.cn") and ("/superCowork/" in (pu.path or "") or host.startswith("agent.")):
                xt = (low_h.get("x-token") or "").strip().strip('"')
                if xt and len(xt) >= 16 and xt.lower() not in ("undefined", "null", "none"):
                    if xt in net_hits["ta_tokens"]:
                        net_hits["ta_tokens"].remove(xt)
                    net_hits["ta_tokens"].append(xt)
                    if len(net_hits["ta_tokens"]) > 10:
                        net_hits["ta_tokens"].pop(0)
                dv = (low_h.get("x-superagent-device-id") or "").strip()
                if dv and len(dv) >= 8:
                    net_hits["ta_device_id"] = dv
            elif host.endswith("xiaohuanxiong.com"):
                au = (low_h.get("authorization") or "").strip()
                if au.lower().startswith("bearer "):
                    bt = au[7:].strip()
                    # 放宽 eyJ 限制：新 IAM JWT 或 opaque token 均收录（候选阶段过滤游客并由 probe 服务端实测）
                    if len(bt) >= 16 and bt.lower() not in ("undefined", "null", "none"):
                        if bt in net_hits["rac_bearer"]:
                            net_hits["rac_bearer"].remove(bt)
                        net_hits["rac_bearer"].append(bt)
                        if len(net_hits["rac_bearer"]) > 30:
                            net_hits["rac_bearer"].pop(0)
            elif host.endswith("xunfei.cn"):
                tk = (low_h.get("token") or "").strip()
                if tk and len(tk) >= 16 and tk.lower() not in ("undefined", "null", "none"):
                    net_hits["loomy_token"] = tk
                au = (low_h.get("authorization") or "").strip()
                if au.lower().startswith("bearer ") and len(au) > 23:
                    net_hits["loomy_token"] = au[7:].strip()
        except Exception:
            pass

    def _on_resp(resp):
        """小浣熊专属只读响应监听：不改请求、不碰页面脚本，仅提取正式登录 token、扫码状态与短信发送真实错误码。"""
        if platform != "raccoon":
            return
        try:
            u = str(getattr(resp, "url", "") or "")
            low = u.lower()
            host = (urllib.parse.urlparse(low).hostname or "")
            if host != "xiaohuanxiong.com" and not host.endswith(".xiaohuanxiong.com"):
                return
            if "/api/" not in low:
                return

            # a) 短信发送结果透传（揭开官网把多种错误码统一映射成「暂时无法完成登录」的黑盒）
            if (urllib.parse.urlparse(low).path or "").endswith("/sms/send"):
                code_s, msg_s = "", ""
                try:
                    jj = resp.json()
                    if isinstance(jj, dict):
                        code_s = str(jj.get("code") or "")
                        msg_s = str(jj.get("message") or jj.get("msg") or "")[:80]
                except Exception:
                    msg_s = f"HTTP {getattr(resp, 'status', 0)}"
                msg_s = re.sub(r"\b1\d{10}\b", "***", msg_s)
                st_code = int(getattr(resp, "status", 0) or 0)
                ok_s = code_s == "OK" and st_code in (200, 201)
                ev = {"ts": time.time(), "ok": ok_s, "status": st_code, "code": code_s, "msg": msg_s}
                net_hits["rac_sms_diag"].append(ev)
                del net_hits["rac_sms_diag"][:-5]
                return

            # b) 二维码登录轮询状态（pending / logging / success / canceled）
            if "/qrcode/login" in low:
                try:
                    jq = resp.json()
                    dq = jq.get("data") if isinstance(jq, dict) else None
                    if isinstance(dq, dict) and dq.get("status"):
                        net_hits["rac_qr_status"] = str(dq.get("status"))
                except Exception:
                    pass

            # c) 正式登录/会话确认成功响应里的 access_token（排除 visitor 接口并确认非游客）
            if "visitor" in low:
                return
            if any(k in low for k in ("qrcode/login", "login/sms", "login/password", "login/mobile", "auth/login", "token", "iam/confirm")):
                try:
                    jj = resp.json()
                except Exception:
                    jj = None
                if not isinstance(jj, dict):
                    return
                code_raw = jj.get("code")
                code_ok = (str(code_raw) == "OK") or (isinstance(code_raw, (int, float)) and not isinstance(code_raw, bool) and code_raw == 0)
                data_obj = jj.get("data") if isinstance(jj.get("data"), dict) else {}
                at_raw = (data_obj.get("access_token") or jj.get("access_token")) if code_ok else ""
                at = str(at_raw or "").strip()
                if len(at) >= 16 and not raccoon.is_guest(at):
                    if at not in net_hits["rac_iam_tokens"]:
                        net_hits["rac_iam_tokens"].append(at)
                        del net_hits["rac_iam_tokens"][:-10]
                    if at not in net_hits["rac_bearer"]:
                        net_hits["rac_bearer"].append(at)
                    net_hits["rac_login_resp_at"] = time.time()
        except Exception:
            pass

    try:
        if callable(getattr(ctx, "on", None)):
            ctx.on("request", _on_req)
            if platform == "raccoon":
                ctx.on("response", _on_resp)
    except Exception:
        pass
    close_state = {"closed": False}
    win_state = {"last_check": 0.0, "zero_streak": 0}
    _attach_close_listener(ctx, close_state)
    opened_at = time.time()
    mm_qr_state = {"opened_at": opened_at, "last_reload": opened_at, "last_check": 0.0, "bad_since": 0.0, "reloads": 0}
    rac_guard_state = {"opened_at": opened_at}
    hw_guard_state = {"opened_at": opened_at}

    # 小浣熊短信滑块票据守护：跳过官方首次无痕预检票据，让阿里云原生滑块真正弹出并拿到滑块真票据
    if platform == "raccoon":
        try:
            if callable(getattr(ctx, "add_init_script", None)):
                ctx.add_init_script(RAC_SMS_CAPTCHA_GUARD_JS)
        except Exception:
            pass

    page = _first_alive_page(ctx)
    try:
        if page is not None:
            page.goto(start_url, wait_until="domcontentloaded", timeout=45000)
    except Exception:
        pass

    _set_job(j["id"], url=start_url,
             message=f"已打开登录窗口，请在 Edge 中登录{LOGIN_URL_LABELS.get(platform, platform)}（登录成功将自动抓取并关闭窗口）")

    deadline = time.time() + 420
    last_note = ""
    last_try = 0.0

    while time.time() < deadline:
        if cancel_ev.is_set():
            _set_job(j["id"], status="cancelled", message="已取消登录并关闭窗口", finished_at=int(time.time()))
            return
        # 检查窗口是否已被用户关掉（含 Edge 后台驻留无可见窗口场景；绝不在这里新开页面）
        if _login_window_closed(prof_dir, ctx, opened_at, close_state, win_state):
            _set_job(j["id"], status="cancelled", message="登录窗口已关闭，已自动取消本次登录", finished_at=int(time.time()))
            return
        try:
            alive_pages = [p for p in ctx.pages if not p.is_closed()]
        except Exception:
            alive_pages = []
        if not alive_pages:
            _set_job(j["id"], status="cancelled", message="登录窗口已关闭，未抓取到凭据", finished_at=int(time.time()))
            return

        forced = force_ev.is_set()
        now = time.time()

        # MiniMax 微信二维码偶发加载不出守护（仅在无滑块遮挡且 15s 未就绪时单独刷新 iframe）
        if platform == "minimax" and not forced and now - opened_at >= 18:
            try:
                p_qr = _peek_alive_page(ctx)
                if p_qr is not None:
                    mm_msg = _minimax_qr_guard(p_qr, now, mm_qr_state)
                    if mm_msg:
                        last_note = mm_msg
                        _set_job(j["id"], message=mm_msg)
            except Exception:
                pass

        # 小浣熊登录页守护：清游客 HttpOnly Cookie + 滑块未弹出时自动确认一次官方协议弹窗
        if platform == "raccoon":
            try:
                p_rac = _peek_alive_page(ctx)
                if p_rac is not None:
                    rac_msg = _raccoon_login_guard(ctx, p_rac, net_hits, now, rac_guard_state)
                    if rac_msg and rac_msg != last_note:
                        last_note = rac_msg
                        _set_job(j["id"], message=rac_msg)
            except Exception:
                pass

        # 华为云 CAS 登录页守护：首次加载自动做一次初始化自检刷新（保留用户已输入手机号）+ 关闭权限申请弹窗
        if platform == "huawei":
            try:
                p_hw = _peek_alive_page(ctx)
                if p_hw is not None:
                    hw_msg = _huawei_login_guard(ctx, p_hw, now, hw_guard_state)
                    if hw_msg and hw_msg != last_note:
                        last_note = hw_msg
                        _set_job(j["id"], message=hw_msg)
            except Exception:
                pass

        if not forced and (now - last_try) < 1.8:
            cancel_ev.wait(0.8)
            continue
        last_try = now
        force_ev.clear()

        try:
            p = _peek_alive_page(ctx)
            if p is None:
                cancel_ev.wait(0.6)
                continue

            # 汇总候选凭据（TeleAgent / 小浣熊多来源候选排序，最多每次挑前 3 个不同候选只读验证）
            cands = []
            pending_note = ""
            if platform == "teleagent":
                cands = _teleagent_candidates(ctx, net_hits)
                if not cands:
                    _, _, pending_note = _try_extract_one(platform, ctx, p, variant, force=forced, net_hits=net_hits)
            elif platform == "raccoon":
                cands, _has_guest_r = _raccoon_candidates(ctx, net_hits, include_guest=False)
                if not cands:
                    cred_one, _, pending_note = _try_extract_one("raccoon", ctx, p, variant, force=False, net_hits=net_hits)
                    if cred_one:
                        cands = [(cred_one, "", "")]
            else:
                cred, name_hint, pending_note = _try_extract_one(platform, ctx, p, variant, force=forced, net_hits=net_hits)
                if cred:
                    cands = [(cred, name_hint, pending_note)]

            if cands:
                # 需要只读验证的平台走 probe 验证；未列入验证名单的平台（如豆包）抓到有效凭据后同样保存并结束任务
                verify_platforms = {"teleagent", "raccoon", "loomy", "astudio", "huawei", "zhipu", "dumate", "minimax", "trae"}
                if platform in verify_platforms:
                    last_pr_msg = ""
                    forced_backup = None
                    seen_creds = set()
                    tried = 0
                    auth_bad_cnt = 0
                    for cand_cred, cand_nh, _pn in cands:
                        key_c = str(cand_cred.get("token") or "")[:80] + "|" + str(cand_cred.get("cookie") or "")[-80:]
                        if key_c in seen_creds:
                            continue
                        seen_creds.add(key_c)
                        if tried >= 3:
                            break
                        tried += 1
                        ok, pr, final_cred = _probe_verify(platform, cand_cred, proxy)
                        last_pr_msg = pr.get("message", "") or ""
                        if ok:
                            aid, msg = _save_login_result(j, final_cred, name_hint=cand_nh)
                            extra = f"（已验证：{last_pr_msg[:60]}）"
                            _set_job(j["id"], status="done", message=msg + extra,
                                     created_account_id=aid, finished_at=int(time.time()))
                            return
                        if pr.get("auth_failed"):
                            auth_bad_cnt += 1
                        if forced_backup is None and not pr.get("auth_failed"):
                            forced_backup = (final_cred, cand_nh)
                    if forced:
                        # 小浣熊：若候选全部被判鉴权失败（游客/过期 token），绝不硬存坏卡；保持任务与窗口存活等用户完成正式登录
                        if platform == "raccoon" and (forced_backup is None and (tried == 0 or auth_bad_cnt >= tried)):
                            _set_job(j["id"], message=(
                                f"抓到了小浣熊凭据但服务端校验未通过（{last_pr_msg[:90] or '游客态/登录已失效'}）："
                                "请在 Edge 窗口内完成微信扫码或手机号登录，程序会自动识别；也可重新点「我已登录，立即抓取」"))
                        else:
                            pick_cred, pick_nh = forced_backup if forced_backup is not None else (cands[0][0], cands[0][1])
                            aid, msg = _save_login_result(j, pick_cred, name_hint=pick_nh)
                            _set_job(j["id"], status="done",
                                     message=msg + "（已按你的确认抓取保存，可在卡片上点体检复查）",
                                     created_account_id=aid, finished_at=int(time.time()))
                            return
                    pending_note = f"抓到了候选凭据，但平台校验未通过：{last_pr_msg[:90]}"
                else:
                    cred0, nh0, pn0 = cands[0]
                    aid, msg = _save_login_result(j, cred0, name_hint=nh0)
                    extra = "（已按你的确认抓取保存，可在卡片上点体检复查）" if (forced and pn0) else "（Cookie 已加密保存）"
                    _set_job(j["id"], status="done", message=msg + extra,
                             created_account_id=aid, finished_at=int(time.time()))
                    return
            if forced:
                msg_now = pending_note or "尚未在当前页面检测到有效登录凭据：请确认已在该 Edge 窗口内登录完成后再点「我已登录，立即抓取」"
                _set_job(j["id"], message=msg_now)
            elif pending_note and pending_note != last_note:
                last_note = pending_note
                _set_job(j["id"], message=pending_note)
        except Exception as e:
            msg_err = f"读取浏览器状态重试中…（{str(e)[:60]}）"
            if "closed" in str(e).lower() or "target" in str(e).lower():
                # 浏览器上下文/页面被关闭立即结束，避免空转
                _set_job(j["id"], status="cancelled", message="登录窗口已关闭，已自动取消本次登录", finished_at=int(time.time()))
                return
            _set_job(j["id"], message=msg_err)

        cancel_ev.wait(0.8)

    if cancel_ev.is_set():
        _set_job(j["id"], status="cancelled", message="已取消登录", finished_at=int(time.time()))
    else:
        _set_job(j["id"], status="error", message="登录抓取超时（7 分钟未完成）。请重试，或在窗口内登录后点「我已登录，立即抓取」",
                 finished_at=int(time.time()))


def _ls_all(page) -> dict:
    try:
        d = page.evaluate("() => { const o = {}; for (let i=0;i<localStorage.length;i++){ const k=localStorage.key(i); try{o[k]=localStorage.getItem(k);}catch(e){} } return o; }")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _raw_cookies_list(ctx, domain_filters=()) -> list:
    try:
        raw = ctx.cookies()
    except Exception:
        return []
    filters = _cookie_filter_hosts(domain_filters)
    out = []
    for c in raw or []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        cd = (c.get("domain") or "").lower().lstrip(".")
        if filters and not any(cd == fd or cd.endswith("." + fd) or fd.endswith("." + cd) for fd in filters):
            continue
        out.append(c)
    return out


def _all_storage_kv(ctx) -> dict:
    """汇总上下文所有存活页面 localStorage + sessionStorage（登录页/工作台跳转不同域都能覆盖）。"""
    out = {}
    try:
        pages = list(getattr(ctx, "pages", None) or [])
    except Exception:
        pages = []
    js = """() => {
      const o = {};
      for (const st of [window.localStorage, window.sessionStorage]) {
        try {
          for (let i = 0; i < st.length; i++) {
            const k = st.key(i);
            try { o[k] = st.getItem(k); } catch (e) {}
          }
        } catch (e) {}
      }
      return o;
    }"""
    for p in pages[:8]:
        try:
            if p.is_closed():
                continue
            d = p.evaluate(js)
            if isinstance(d, dict):
                for k, v in d.items():
                    if isinstance(v, str) and v and k not in out:
                        out[k] = v
        except Exception:
            continue
    return out


def _teleagent_candidates(ctx, net_hits=None) -> list:
    net_hits = net_hits or {}
    ck_all = _all_cookies_str(ctx, ("teleai.com.cn",))
    raw_c = _raw_cookies_list(ctx, ("teleai.com.cn",))
    ls = _all_storage_kv(ctx)

    toks = []
    # 1) 工作台真实 API 请求携带的 X-Token（最新优先）
    for t in reversed(net_hits.get("ta_tokens") or []):
        if isinstance(t, str) and len(t) >= 16 and t not in toks:
            toks.append(t)
    # 2) Cookie（优先 operationToken，其次 x-token / sso_token 等）
    for want in ("operationtoken", "x-token", "sso_token", "console_token", "opertoken"):
        for c in raw_c:
            if str(c.get("name") or "").lower() == want and c.get("value"):
                v = str(c["value"]).strip().strip('"')
                if len(v) >= 16 and v.lower() not in ("undefined", "null", "none") and v not in toks:
                    toks.append(v)
    # 3) 全页面 localStorage/sessionStorage
    for k, v in ls.items():
        kl = str(k).lower()
        s = v.strip().strip('"')
        if kl in ("x-token", "xtoken", "operationtoken", "sso_token", "console_token", "access_token", "token", "accessToken".lower()):
            if len(s) >= 16 and not s.startswith("{"):
                if s not in toks:
                    toks.append(s)
        if s.startswith("{"):
            for mm in re.finditer(r'"(?:x-token|xtoken|operationToken|sso_token|console_token|access_token|token)"\s*:\s*"([^"]{16,})"', s, re.I):
                tv = mm.group(1)
                if tv not in toks:
                    toks.append(tv)

    dev = str(net_hits.get("ta_device_id") or "").strip()
    if not dev:
        for k in ("x-superagent-device-id", "device_id", "deviceid"):
            for kk, vv in ls.items():
                if str(kk).lower() == k and vv.strip():
                    dev = vv.strip().strip('"')
                    break
            if dev:
                break

    out = []
    for t in toks:
        if t.lower() in ("undefined", "null", "none"):
            continue
        ck = ck_all if "x-token=" in ck_all.lower() else merge_cookie_str(ck_all, "x-token", t)
        cred = {"token": t, "cookie": ck}
        if dev:
            cred["device_id"] = dev
        out.append((cred, "", ""))
    return out


def _raccoon_candidates(ctx, net_hits=None, include_guest: bool = False) -> tuple:
    """小浣熊登录候选提取（返回 (候选[(cred, name_hint, note)], 是否见过游客 token)）：
    优先级：登录成功响应下发的 IAM access_token > 非游客 xhx_token Cookie > 非游客 Bearer 请求头
            > localStorage 正式 token 键 > 非游客 raccoon_token Cookie。
    统一用 raccoon._build_cookie 清洗 Cookie（IAM 模式剔除旧 raccoon_token/游客 refresh_token 并保证 xhx_token 一致），
    默认排除游客 token（游客 owner_type=visitors 无每日积分权限，绝不当作正式账号自动保存）。
    """
    net_hits = net_hits or {}
    raw_c = _raw_cookies_list(ctx, ("xiaohuanxiong.com",))
    raw_ck_str = _all_cookies_str(ctx, ("xiaohuanxiong.com",))
    try:
        ls = _all_storage_kv(ctx)
    except Exception:
        ls = {}

    iam_set = set()
    toks = []  # list of (tier:int, sub_order:int, token:str)

    def valid_tok(v, allow_opaque: bool = False) -> str:
        if not isinstance(v, str):
            return ""
        s = v.strip().strip('"').strip()
        if not (16 <= len(s) <= 8192) or re.search(r"[\s;,]", s):
            return ""
        if s.lower() in ("undefined", "null", "none"):
            return ""
        if s.startswith("eyJ") and s.count(".") >= 2:
            return s
        return s if (allow_opaque and len(s) >= 24) else ""

    def add(tier: int, order: int, v, allow_opaque: bool = False):
        s = valid_tok(v, allow_opaque=allow_opaque)
        if s:
            toks.append((tier, order, s))

    # Tier 0: 登录成功响应里的 IAM access_token（倒序最新优先）
    for idx, t in enumerate(reversed(net_hits.get("rac_iam_tokens") or [])):
        add(0, idx, t, allow_opaque=True)
        st0 = valid_tok(t, allow_opaque=True)
        if st0:
            iam_set.add(st0)

    # Tier 1: xhx_token Cookie
    for c in raw_c:
        if str(c.get("name") or "").strip().lower() == "xhx_token":
            v = str(c.get("value") or "").strip()
            add(1, 0, v, allow_opaque=False)
            if v.startswith("eyJ") and raccoon.is_iam_jwt(v):
                iam_set.add(v)

    # Tier 2: 网络请求 Bearer（倒序最新优先）
    for idx, t in enumerate(reversed(net_hits.get("rac_bearer") or [])):
        add(2, idx, t, allow_opaque=False)

    # Tier 3: localStorage / sessionStorage 精确命名的 token 键（防误抓埋点 id）
    exact_token_keys = {"xhx_token", "raccoon_token", "access_token", "rac_token", "auth_token", "id_token"}
    for k, v in (ls or {}).items():
        kl = str(k).strip().lower()
        if kl in exact_token_keys:
            s = str(v or "").strip()
            if s.startswith("{"):
                m_j = re.search(r'"(?:access_token|accessToken|token)"\s*:\s*"([^"\\]{16,})"', s)
                if m_j:
                    add(3, 0, m_j.group(1), allow_opaque=True)
            else:
                add(3, 0, s, allow_opaque=False)
        else:
            # 组合存储 JSON 里明确叫 access_token / raccoon_token 字段（含 JWT 或 >=24 长度）
            if isinstance(v, str) and v.startswith("{") and len(v) < 20000 and ("access_token" in v or "raccoon_token" in v or "xhx_token" in v):
                for mm in re.finditer(r'"(?:access_token|accessToken|raccoon_token|raccoonToken|xhx_token)"\s*:\s*"([^"\\]{16,})"', v):
                    add(3, 0, mm.group(1), allow_opaque=False)

    # Tier 4: 旧版正式 raccoon_token / access_token Cookie（非游客才有效，排序时过滤）
    for c in raw_c:
        if str(c.get("name") or "").strip().lower() in ("raccoon_token", "access_token"):
            add(4, 0, str(c.get("value") or "").strip(), allow_opaque=False)

    # 非游客 refresh_token（仅用于非 IAM 旧 token 会话续期，IAM 会话绝不带游客 rt）
    rt_ok = ""
    for c in raw_c:
        if str(c.get("name") or "").strip().lower() in ("raccoon_refresh_token", "refresh_token"):
            v = str(c.get("value") or "").strip()
            if v and not raccoon.is_guest(v):
                rt_ok = v
                break
    if not rt_ok:
        for k, v in (ls or {}).items():
            if str(k).strip().lower() in ("raccoon_refresh_token", "refresh_token") and isinstance(v, str):
                sv = v.strip().strip('"')
                if sv and not raccoon.is_guest(sv):
                    rt_ok = sv
                    break

    now_s = time.time()

    def rank_key(item):
        tier, order, t = item
        g = 1 if raccoon.is_guest(t) else 0
        p = jwt_payload(t) or {}
        exp = num(p.get("exp"), None)
        expired = 1 if (exp is not None and exp < now_s - 10) else 0
        return (g, expired, tier, order)

    has_guest = False
    ordered = []
    seen = set()
    for item in sorted(toks, key=rank_key):
        t = item[2]
        if t in seen:
            continue
        seen.add(t)
        if raccoon.is_guest(t):
            has_guest = True
            continue
        # 已过期 JWT 跳过（非 JWT 不透明 token 无 exp，留给 probe 实测）
        p = jwt_payload(t) or {}
        exp = num(p.get("exp"), None)
        if exp is not None and exp < now_s - 10:
            continue
        ordered.append(t)

    out = []
    for t in ordered:
        is_iam = (t in iam_set) or raccoon.is_iam_jwt(t)
        ck_clean = raccoon._build_cookie(t, raw_ck_str, is_iam)
        cred = {"token": t, "cookie": ck_clean}
        if is_iam:
            cred["token_kind"] = "iam"
        elif rt_ok:
            cred["refresh_token"] = rt_ok
        out.append((cred, "", ""))

    if not out and has_guest and include_guest:
        # 仅显式 include_guest 时提供游客兜底（抓取流程不调用，仅外部诊断兼容）
        for c in raw_c:
            if str(c.get("name") or "").strip().lower() in ("raccoon_token", "xhx_token") and raccoon.is_guest(str(c.get("value") or "")):
                gt = str(c.get("value") or "").strip()
                ck_g = raccoon._build_cookie(gt, raw_ck_str, c.get("name") == "xhx_token")
                out.append(({"token": gt, "cookie": ck_g}, "", ""))
                break
    return out, has_guest


def _try_extract_one(platform: str, ctx, page, variant: str, force: bool = False, net_hits: dict | None = None):
    """返回 (cred_or_None, name_hint, note)。只抓取用户刚登录的会话；force=True 时允许跳过页面文案误判。"""
    if platform == "doubao":
        ck = _all_cookies_str(ctx, ("doubao.com",))
        if doubao.has_cookie_session(ck):
            try:
                is_login = page.evaluate(doubao.JS_IS_LOGIN) if "doubao.com" in (page.url or "") else False
            except Exception:
                is_login = False
            if not is_login or force:
                # name_hint 留空 -> 使用平台统一默认名（不再自动生成「UID xxxxxx」）
                note = "已按你的确认抓取保存" if (force and is_login) else ""
                return {"cookie": ck}, "", note
            return None, "", "已检测到豆包 Cookie，但当前页面仍显示登录入口：若你已完成登录，请点「我已登录，立即抓取」直接保存"
        return None, "", "等待你在打开的 Edge 窗口中登录豆包（扫码或手机号登录后自动识别）…"

    if platform == "teleagent":
        cands = _teleagent_candidates(ctx, net_hits)
        if cands:
            return cands[0]
        return None, "", "请在 TeleAgent 页面完成登录（登录进入工作台后自动采集 operationToken / x-token）"

    if platform == "raccoon":
        cands, has_guest = _raccoon_candidates(ctx, net_hits, include_guest=False)
        if cands:
            return cands[0]
        # 优先把只读监听到的真实短信发送结果 / 游客态原因 / 扫码进度反馈到小卡片（避免互相遮挡）
        nh = net_hits or {}
        sms_ev = (nh.get("rac_sms_diag") or [])[-1] if nh.get("rac_sms_diag") else None
        sms_recent = bool(sms_ev and (time.time() - float(sms_ev.get("ts") or 0)) < 120.0)
        sms_msg_line = ""
        if sms_recent:
            if sms_ev.get("ok"):
                sms_msg_line = "小浣熊短信验证码已发送成功：请在窗口内输入 6 位验证码完成登录"
            else:
                scode = str(sms_ev.get("code") or "")
                smsg = str(sms_ev.get("msg") or "")
                st_http = int(sms_ev.get("status") or 0)
                if "captcha_token invalid" in smsg.lower():
                    tip = "滑块票据未通过服务端校验，请在弹出的滑块中手动拖到最右侧后再试"
                elif scode in ("CAPTCHA_FAILED", "AUTH_CAPTCHA_FAILED") or "CAPTCHA" in scode.upper() or "captcha" in smsg.lower():
                    tip = "滑块验证未通过，请在窗口内的滑块中按住拖到最右侧重试"
                elif scode in ("COMMON_RATE_LIMITED",) or st_http == 429:
                    tip = "触发服务端发送频率限制，请等 1–2 分钟后再点「获取验证码」"
                elif scode == "COMMON_INVALID_ARGUMENT":
                    tip = "手机号格式或参数未被接受，请核对手机号后重试"
                elif st_http == 200 or sms_ev.get("ok"):
                    tip = "服务端已发送"
                else:
                    tip = f"服务端返回 {scode or ('HTTP ' + str(st_http or ''))}"
                code_seg = f"{scode} · " if (scode and scode not in tip and smsg) else ""
                sms_msg_line = f"小浣熊验证码发送未成功：{tip}（{code_seg}{smsg[:40] or '-'}）"
        if has_guest:
            extra = f"；另外，{sms_msg_line}（也可切到「微信扫码」登录）" if sms_msg_line else ""
            return None, "", f"当前仅有小浣熊游客身份 Cookie（游客无每日积分，不能直接保存）{extra}。请在窗口内用微信扫码或手机号验证码完成正式登录，成功后自动识别入库"
        if sms_recent:
            if sms_ev.get("ok"):
                return None, "", "✅ 小浣熊验证码已发送成功（服务端已受理）：请在窗口内输入 6 位短信验证码完成登录，成功后自动入库"
            return None, "", f"{sms_msg_line}。如滑块未自动弹出，请再点一次「获取验证码」；也可直接切到「微信扫码」登录（扫码后自动入库）"
        qr_st = str(nh.get("rac_qr_status") or "")
        if qr_st in ("pending", "logging"):
            return None, "", "小浣熊二维码已就绪：请用微信扫码并在手机微信内点击确认登录（登录成功后自动识别入库）…"
        return None, "", "等待你在小浣熊窗口用微信扫码或手机号验证码登录（登录成功后自动识别，无需手动点立即抓取）…"

    if platform == "loomy":
        ck = _all_cookies_str(ctx, ("xunfei.cn", "xfyun.cn"))
        net_t = str((net_hits or {}).get("loomy_token") or "").strip()
        t = loomy.extract_token({"cookie": ck, "token": net_t} if net_t else {"cookie": ck})
        sess_v = loomy.extract_session_cookie_value({"cookie": ck})
        if t and "UNAUTHENTICATED" not in ck and t not in ("undefined", "null", "None"):
            return {"token": t, "cookie": ck}, "", ""
        if sess_v and "UNAUTHENTICATED" not in ck:
            # 纯网页登录会话（HttpOnly loomy_web_session）
            return {"token": sess_v, "cookie": ck}, "", ""
        return None, "", "等待在 Loomy 页面完成登录（登录成功进入工作台后自动采集会话 Cookie）"

    if platform == "astudio":
        ck = _all_cookies_str(ctx, ("xfyun.cn",))
        m_low = {k.lower(): v for k, v in parse_cookie(ck).items()}
        sso = m_low.get("ssosessionid") or m_low.get("sso_sessionid") or ""
        acc = m_low.get("account_id") or m_low.get("accountid") or ""
        tok = m_low.get("token") or ""
        # localStorage 兜底（讯飞系页面有时把会话存 JSON）
        if not (sso and (tok or acc)):
            ls = _ls_all(page)
            for k, v in ls.items():
                if isinstance(v, str) and ("ssosession" in v.lower() or "accountid" in v.lower()):
                    try:
                        obj = json.loads(v)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        sso = sso or str(obj.get("ssoSessionId") or obj.get("ssoSessionID") or "")
                        acc = acc or str(obj.get("accountID") or obj.get("accountId") or obj.get("account_id") or "")
                        tok = tok or str(obj.get("token") or obj.get("accessToken") or "")
                        if sso and (tok or acc):
                            break
        if sso and (tok or acc):
            cookie = f"ssoSessionId={sso}; sso_sessionid={sso}" + (f"; account_id={acc}" if acc else "") + (f"; token={tok}" if tok else "")
            return {"cookie": cookie}, "", ""
        return None, "", "请在星辰智能体平台完成登录（跳转登录成功回到工作空间后自动采集）"

    if platform == "trae":
        sess = ""
        tok = ""
        for c in ctx.cookies():
            if c.get("name", "").lower() == "x-cloudide-session" and c.get("value"):
                sess = urllib.parse.unquote(c["value"])
                break
        if not sess:
            ls = _ls_all(page)
            for k, v in ls.items():
                if re.search(r"cloud-?ide-?token", k, re.I) and isinstance(v, str):
                    sv = v.strip().strip('"')
                    if sv.startswith("{"):
                        try:
                            jo = json.loads(sv)
                            sv = jo.get("token") or jo.get("Token") or ""
                        except Exception:
                            pass
                    if isinstance(sv, str) and len(sv) > 30:
                        tok = sv
                        break
        did = trae.local_aha_device_id()
        if not did and sess:
            did = trae.derive_device_id(sess)
        region = "global" if variant == "global" else "cn"
        if sess or tok:
            uid = ""
            for cand in (tok, sess):
                p = jwt_payload(cand)
                if p.get("uid") or p.get("sub"):
                    uid = str(p.get("uid") or p.get("sub"))
                    break
            return {"token": tok, "session": sess, "deviceId": did, "region": region, "uid": uid}, "", ""
        return None, "", "请在 Trae 页面完成登录（登录跳转完成后自动抓取会话 Cookie）"

    if platform == "minimax":
        u = page.url or ""
        # 只在 agent.minimax.cn 且非登录/授权页时读取 localStorage，防误抓 account.minimax.cn 的临时串
        host = urllib.parse.urlparse(u).hostname or ""
        path_l = urllib.parse.urlparse(u).path or ""
        if host.endswith("agent.minimax.cn") and "/login" not in path_l.lower():
            ls = _ls_all(page)
            raw_tok = ls.get("_token") or ""
            info = {}
            try:
                ud = ls.get("user_detail_agent")
                if ud:
                    info = json.loads(ud) if isinstance(ud, str) else (ud or {})
            except Exception:
                info = {}
            if not raw_tok:
                raw_tok = info.get("token") or info.get("access_token") or ""
            tok = str(raw_tok or "").strip().strip('"')
            is_uuid = bool(re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", tok))
            if 20 <= len(tok) <= 512 and not is_uuid and "{" not in tok and '"' not in tok and " " not in tok:
                uid = str(info.get("realUserID") or info.get("real_user_id") or info.get("user_id") or ls.get("UNIQUE_USER_ID") or ls.get("unique_user_id") or "")
                uid_digits = "".join(ch for ch in uid if ch.isdigit()) or uid
                did = str(ls.get("tab_device_id") or "")
                nick = str(info.get("nickname") or info.get("name") or ls.get("USER_NAME") or "")
                cred = {"token": tok}
                if uid_digits:
                    cred["userId"] = uid_digits
                if did:
                    cred["deviceId"] = did
                if nick:
                    cred["nickname"] = nick
                return cred, nick, ""
        return None, "", "请在 MiniMax 授权页登录并点击「授权/同意」，跳回 agent.minimax.cn 后自动提取 Token"

    if platform == "huawei":
        ck = _all_cookies_str(ctx, ("huaweicloud.com",))
        m = parse_cookie(ck)
        if huawei.has_session(ck) and (m.get("devclouddevuibjtcftk") or m.get("devclouddevuibtcftk") or m.get("cftk")):
            return {"cookie": ck}, "", ""
        if huawei.has_session(ck):
            # 有 session 还没见 cftk 时继续等页面初始化发请求种下 cftk
            return None, "", "已检测到华为登录会话，正在等待安全令牌 cftk 写入完成…"
        return None, "", "请在华为云页面登录账号（登录进入码道页面后自动采集会话）"

    if platform == "zhipu":
        ck = _all_cookies_str(ctx, ("chatglm.cn",))
        m = parse_cookie(ck)
        rt = m.get("chatglm_refresh_token") or ""
        if rt:
            if zhipu.is_guest_jwt(rt):
                return None, "", "当前是智谱游客会话（未登录正式账号）：请点页面上的「登录」扫码/手机号登录"
            return {"cookie": ck}, "", ""
        return None, "", "请在 chatglm.cn 页面登录智谱清言账号（游客模式不支持签到，需正式登录）"

    if platform == "dumate":
        # BDUSS 在 .baidu.com，bce-user-info 在 .baidu.com / console.bce.baidu.com
        ck = _all_cookies_str(ctx, ("baidu.com",))
        m = parse_cookie(ck)
        if m.get("BDUSS") and m.get("bce-user-info"):
            return {"cookie": ck}, "", ""
        return None, "", "请在打开的百度智能云窗口完成登录（登录成功并进入控制台后自动采集 BDUSS 与 bce-user-info）"

    return None, "", "请在窗口中完成登录"


def merge_cookie_str(ck: str, k: str, v: str) -> str:
    from platforms.common import merge_cookie
    return merge_cookie(ck, {k: v})


def open_doubao_session(cookie: str, proxy: str = "", headless: bool = True,
                        account_id: str = "", on_cookie=None):
    return _DoubaoSession(cookie, proxy=proxy, headless=headless, account_id=account_id, on_cookie=on_cookie)


# ---------------- 12 平台匿名只读连通性自检 ----------------

_CONNECTIVITY_CACHE = {"ts": 0.0, "data": {}}
_CONNECTIVITY_LOCK = threading.Lock()


def _check_one_anonymous(key: str, proxy: str) -> dict:
    t0 = time.time()
    try:
        if key == "workbuddy":
            st, txt, _ = http_call("POST", "https://www.codebuddy.cn/v2/plugin/auth/state?platform=workbuddy",
                                   headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": workbuddy.CLIENT_UA},
                                   body={}, timeout=15, proxy=proxy, allowed_suffixes=("codebuddy.cn",))
            j = is_json_dict(txt) or {}
            ok = st == 200 and num(j.get("code"), -1) == 0 and bool((j.get("data") or {}).get("state"))
            return {"reachable": ok, "http": st, "detail": "官方 OAuth state 握手正常（code=0）" if ok else f"响应异常 code={j.get('code')} HTTP {st}"}

        if key == "doubao":
            st, txt, _ = http_call("GET", "https://www.doubao.com/chat/", timeout=15, proxy=proxy,
                                   allowed_suffixes=("doubao.com",),
                                   headers={"User-Agent": clean_edge_ua()})
            ok = st == 200 and ("doubao" in (txt or "").lower() or len(txt or "") > 2000)
            return {"reachable": ok, "http": st, "detail": "豆包网页与登录页可达（签到走 Edge 页面 SDK 签名）" if ok else f"HTTP {st}"}

        if key == "teleagent":
            st, txt, _ = http_call("GET", "https://agent.teleai.com.cn/superCowork/sapi/user/portal/companyStore/v2/checkDayTask",
                                   headers=teleagent._headers("probe_invalid_token_0123456789"), timeout=15, proxy=proxy,
                                   allowed_suffixes=("teleai.com.cn",))
            j = is_json_dict(txt) or {}
            ok = st == 401 and str(j.get("code") or "") == "4001"
            return {"reachable": ok, "http": st, "detail": "接口与鉴权网关正常（返回预期 401/4001 未授权码）" if ok else f"HTTP {st} code={j.get('code')}"}

        if key == "raccoon":
            st, txt, _ = http_call("GET", "https://xiaohuanxiong.com/api/web/points/v1/balance",
                                   headers={"accept": "application/json", "origin": "https://xiaohuanxiong.com"},
                                   timeout=15, proxy=proxy, allowed_suffixes=("xiaohuanxiong.com",))
            ok = st in (200, 401, 403)
            return {"reachable": ok, "http": st, "detail": "小浣熊积分接口可达" if ok else f"HTTP {st}"}

        if key == "loomy":
            st, txt, _ = http_call("GET", "https://loomyad.xunfei.cn/api/v1/points/records?pageNo=1&pageSize=1&recordType=all",
                                   headers={"token": "probe_invalid", "Authorization": "Bearer probe_invalid", "accept": "application/json"},
                                   timeout=15, proxy=proxy, allowed_suffixes=("xunfei.cn",))
            j = is_json_dict(txt) or {}
            ok = st in (200, 401) and isinstance(j, dict) and ("code" in j or "desc" in j)
            return {"reachable": ok, "http": st, "detail": "Loomy 积分服务可达" if ok else f"HTTP {st}"}

        if key == "astudio":
            st, txt, _ = http_call("GET", "https://agent.xfyun.cn/xingchen-studio/points/balance",
                                   headers={"Accept": "application/json", "User-Agent": "AStudio/3.6.4", "clientType": "21"},
                                   timeout=15, proxy=proxy, allowed_suffixes=("xfyun.cn",))
            j = is_json_dict(txt) or {}
            ok = st == 200 and "code" in j
            return {"reachable": ok, "http": st, "detail": f"积分接口可达（未登录返回预期 code={j.get('code')}）" if ok else f"HTTP {st}"}

        if key == "trae":
            st, txt, _ = http_call("POST", "https://api.trae.cn/trae/api/v2/ug/checkin_credits/status",
                                   headers={"Content-Type": "application/json", "Authorization": "Cloud-IDE-JWT invalid_probe",
                                            "X-User-Region": "cn", "User-Agent": "Trae/1.107.1"},
                                   body='{"req_source":1}', timeout=15, proxy=proxy, allowed_suffixes=("trae.cn",))
            ok = st in (200, 401, 403, 400)
            return {"reachable": ok, "http": st, "detail": f"Trae 签到接口可达（HTTP {st}）" if ok else f"HTTP {st}"}

        if key == "qoder":
            st, txt, _ = http_call("GET", "https://openapi.qoder.com.cn/sash/api/v1/me/campaigns?clientType=10",
                                   headers={"Authorization": "Bearer invalid_probe", "User-Agent": qoder.UA},
                                   timeout=15, proxy=proxy, allowed_suffixes=("qoder.com.cn",))
            ok = st in (200, 400, 401, 403, 404)
            return {"reachable": ok, "http": st, "detail": f"Qoder 开放接口可达（HTTP {st}）" if ok else f"HTTP {st}"}

        if key == "minimax":
            st, txt = minimax._signed_request(minimax.STATUS_PATH, "probe_invalid_token_000", "0", "",
                                              "", "GET", proxy)
            j = is_json_dict(txt) or {}
            # 官方网关对无效 token 回 401，证明 yy/x-signature 通道与鉴权网关工作
            ok = st in (401, 403, 400) or (st == 200 and isinstance(j, dict))
            return {"reachable": ok, "http": st, "detail": f"MiniMax 签名接口在线（HTTP {st}，鉴权网关正常响应）" if ok else f"HTTP {st}"}

        if key == "huawei":
            st, raw = huawei._request(huawei.HW_BASE + huawei.DELIVERY_PATH, "devclouddevuibjtcftk=probe", "GET", None, proxy)
            j = is_json_dict(raw)
            ok = st in (200, 401, 403, 400)
            return {"reachable": ok, "http": st, "detail": f"华为码道活动接口可达（HTTP {st}）" if ok else f"HTTP {st}"}

        if key == "zhipu":
            h = zhipu.sign_headers("probe-device-id")
            h["Authorization"] = "Bearer invalid_probe"
            st, text, _ = http_call("GET", "https://chatglm.cn" + zhipu.P_MEMBER, headers=h, timeout=15,
                                    proxy=proxy, allowed_suffixes=("chatglm.cn",))
            j = is_json_dict(text) or {}
            # 实测 X-Sign 被接受且到达 token 鉴权层时，返回 HTTP 401 + status=40102
            ok = st == 401 and num(j.get("status"), -1) == 40102
            return {"reachable": ok, "http": st, "detail": f"X-Sign 签名网关正常（到达鉴权层返回 status={j.get('status')}）" if ok else f"HTTP {st} status={j.get('status')}"}

        if key == "dumate":
            st, txt, hdrs = http_call("GET", "https://console.bce.baidu.com" + dumate.P_INFO,
                                      headers={"X-Requested-With": "XMLHttpRequest", "User-Agent": clean_edge_ua()},
                                      timeout=15, proxy=proxy, allowed_suffixes=("bce.baidu.com", "baidu.com"))
            ok = st in (200, 301, 302, 401, 403)
            return {"reachable": ok, "http": st, "detail": f"百度智能云控制台接口可达（HTTP {st}）" if ok else f"HTTP {st}"}
    except Exception as e:
        return {"reachable": False, "http": 0, "detail": f"连接失败：{str(e)[:100]}"}

    return {"reachable": False, "http": 0, "detail": "未知平台"}


_CONNECTIVITY_RUNNING = False


def _do_connectivity_run(proxy: str) -> dict:
    global _CONNECTIVITY_RUNNING
    from platforms import PLATFORMS
    out = {}

    def run_one(k):
        t0 = time.time()
        r = _check_one_anonymous(k, proxy)
        r["ms"] = int((time.time() - t0) * 1000)
        r["checked_at"] = int(time.time())
        return k, r

    try:
        with ThreadPoolExecutor(max_workers=12) as ex:
            futs = {ex.submit(run_one, p["key"]): p["key"] for p in PLATFORMS}
            for f in as_completed(futs):
                k_expected = futs[f]
                try:
                    k, r = f.result(timeout=30)
                    out[k_expected] = r if isinstance(r, dict) else {"reachable": False, "http": 0, "detail": "返回格式异常"}
                except Exception as e:
                    out[k_expected] = {"reachable": False, "http": 0, "detail": f"自检异常：{str(e)[:80]}"}
    finally:
        with _CONNECTIVITY_LOCK:
            _CONNECTIVITY_CACHE["ts"] = time.time()
            if out:
                merged = dict(_CONNECTIVITY_CACHE["data"] or {})
                merged.update(out)
                _CONNECTIVITY_CACHE["data"] = merged
            _CONNECTIVITY_RUNNING = False
    return dict(_CONNECTIVITY_CACHE["data"] or out)


def connectivity_check(force: bool = False, proxy: str = "") -> dict:
    """前端轮询（force=False）永远立即返回已有缓存、绝不阻塞首屏，缺缓存或过期时后台单飞刷新；
    用户手动点「重新自检」（force=True）时同步等待一次全新结果并合并返回。
    并发约束：无论 force 为何，任何分支都明确初始化局部变量；已在跑的批次由 force 请求复用等待，
    不会并发叠两套 12 平台请求，也不会因未初始化局部变量抛 UnboundLocalError。"""
    global _CONNECTIVITY_RUNNING
    now = time.time()
    px = proxy if proxy is not None else (load_settings().get("proxy") or "").strip()
    with _CONNECTIVITY_LOCK:
        cached = dict(_CONNECTIVITY_CACHE["data"] or {})
        fresh = bool(cached) and (now - _CONNECTIVITY_CACHE["ts"] < 300)
        should_start = bool((force or not fresh) and not _CONNECTIVITY_RUNNING)
        if should_start:
            _CONNECTIVITY_RUNNING = True

    if not force:
        if should_start:
            threading.Thread(target=_do_connectivity_run, args=(px,), daemon=True).start()
        return cached

    if should_start:
        return _do_connectivity_run(px)

    # force=True 且已有后台自检正在执行：同步复用等待其完成（单批 12 路并发、单请求超时 15s，通常 3~18s 完成）
    deadline = time.time() + 40.0
    while time.time() < deadline:
        with _CONNECTIVITY_LOCK:
            running = _CONNECTIVITY_RUNNING
            data = dict(_CONNECTIVITY_CACHE["data"] or {})
        if not running:
            return data
        time.sleep(0.25)

    # 极端超时兜底：返回当前缓存，避免继续叠加并发请求
    with _CONNECTIVITY_LOCK:
        return dict(_CONNECTIVITY_CACHE["data"] or {})
