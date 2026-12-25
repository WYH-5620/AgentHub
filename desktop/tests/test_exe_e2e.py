# -*- coding: utf-8 -*-
"""对 PyInstaller 打包后的真 AgentHub.exe 做端到端实机测试。

所有测试数据、TEMP、缓存均隔离在项目目录内，绝不触碰 %LOCALAPPDATA%\\AgentHub（或旧 %LOCALAPPDATA%\\SigninHub）正式用户数据。
已加标准 main() 保护：import 本模块只读取路径常量与函数定义，不会删除或创建任何文件。
"""
import ctypes
import ctypes.wintypes as wintypes
import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESK = ROOT / "desktop"
DIST_EXE = DESK / "dist" / "AgentHub.exe"
RELEASE_DIR = ROOT / "release"
RELEASE_EXE = RELEASE_DIR / "AgentHub.exe"
ART_DIR = DESK / "tests" / "exe_artifacts"
SHOT_DIR = ART_DIR / "screenshots"
DATA_DIR = DESK / "build" / "exe_test_data"
TMP_DIR = DESK / "build" / "tmp"
PORT_FILE = ART_DIR / "port_file.json"
PORT_FILE2 = ART_DIR / "port_file2.json"

RESULTS = []


def check(name: str, ok: bool, detail: str = ""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
    line = f"[{'PASS' if ok else 'FAIL'}] {name}: {str(detail)[:240]}"
    print(line, flush=True)
    with open(ART_DIR / "live.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()


def read_pe_subsystem(path: Path):
    data = path.read_bytes()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    machine = struct.unpack_from("<H", data, e_lfanew + 4)[0]
    magic = struct.unpack_from("<H", data, e_lfanew + 24)[0]
    subsys = struct.unpack_from("<H", data, e_lfanew + 24 + 68)[0]
    return machine, magic, subsys, data


def read_embedded_manifest(exe_path: str) -> str:
    kernel32 = ctypes.windll.kernel32
    kernel32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    kernel32.LoadLibraryExW.restype = wintypes.HMODULE
    kernel32.FindResourceW.argtypes = [wintypes.HMODULE, wintypes.LPCWSTR, wintypes.LPCWSTR]
    kernel32.FindResourceW.restype = wintypes.HANDLE
    kernel32.LoadResource.argtypes = [wintypes.HMODULE, wintypes.HANDLE]
    kernel32.LoadResource.restype = wintypes.HANDLE
    kernel32.LockResource.argtypes = [wintypes.HANDLE]
    kernel32.LockResource.restype = wintypes.LPVOID
    kernel32.SizeofResource.argtypes = [wintypes.HMODULE, wintypes.HANDLE]
    kernel32.SizeofResource.restype = wintypes.DWORD
    kernel32.FreeLibrary.argtypes = [wintypes.HMODULE]
    LOAD_LIBRARY_AS_DATAFILE = 0x00000002
    h = kernel32.LoadLibraryExW(exe_path, None, LOAD_LIBRARY_AS_DATAFILE)
    if not h:
        return ""
    try:
        hrsrc = kernel32.FindResourceW(h, wintypes.LPCWSTR(1), wintypes.LPCWSTR(24))
        if not hrsrc:
            hrsrc = kernel32.FindResourceW(h, wintypes.LPCWSTR(1), wintypes.LPCWSTR(24))
        if not hrsrc:
            return ""
        sz = kernel32.SizeofResource(h, hrsrc)
        hdata = kernel32.LoadResource(h, hrsrc)
        ptr = kernel32.LockResource(hdata)
        raw = ctypes.string_at(ptr, sz)
        return raw.decode("utf-8", "ignore")
    finally:
        kernel32.FreeLibrary(h)


def make_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


OPENER = make_opener()


def http_json(url, method="GET", body=None, token="", headers=None, timeout=20):
    hdrs = dict(headers or {})
    if token:
        hdrs["X-Auth-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8", "replace")
            try:
                return r.status, json.loads(txt)
            except Exception:
                return r.status, txt
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(txt)
        except Exception:
            return e.code, txt


def find_main_hwnd(pid: int):
    user32 = ctypes.windll.user32
    found = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        p = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindow(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 2)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if "AgentHub" in buf.value:
                    found.append((int(hwnd), bool(user32.IsWindowVisible(hwnd)), buf.value))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return found


def localappdata_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or "") / "AgentHub"


def legacy_localappdata_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or "") / "SigninHub"


def _set_process_dpi_pm2():
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _find_edge_windows_for_job(jid: str):
    """仅查找命令行中带有本测试 job 专属 login_<jid> profile 的 Edge 进程与其可见主窗口（绝不触碰用户自己的浏览器）。"""
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" "
        "| Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd],
                         capture_output=True, text=True, timeout=20).stdout.strip()
    procs = []
    if out:
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        for d in data:
            cmd = str(d.get("CommandLine") or "")
            if f"login_{jid}" in cmd:
                procs.append({"pid": int(d["ProcessId"]), "cmd": cmd})
    root_pids = [p["pid"] for p in procs if "--user-data-dir=" in p["cmd"] and "--type=" not in p["cmd"]]
    pids = root_pids or [p["pid"] for p in procs]

    user32 = ctypes.windll.user32
    hwnds = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    target_pids = set(pids)

    def cb(hwnd, lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in target_pids and user32.IsWindowVisible(hwnd):
            rc = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            w, h = rc.right - rc.left, rc.bottom - rc.top
            if w >= 600 and h >= 450:
                hwnds.append(int(hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return procs, root_pids, hwnds


def _capture_window_pixels(hwnd: int):
    from PIL import ImageGrab
    user32 = ctypes.windll.user32
    SW_RESTORE = 9
    VK_MENU = 0x12
    KEYEVENTF_KEYUP = 0x0002
    user32.ShowWindow(hwnd, SW_RESTORE)
    try:
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    except Exception:
        pass
    time.sleep(0.4)
    rc = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rc))
    l, t, r, b = rc.left, rc.top, rc.right, rc.bottom
    if r - l < 500 or b - t < 400:
        return None
    return ImageGrab.grab(bbox=(l, t, r, b), all_screens=True)


def main():
    for d in (ART_DIR, SHOT_DIR, TMP_DIR, RELEASE_DIR):
        d.mkdir(parents=True, exist_ok=True)
    if DATA_DIR.exists():
        shutil.rmtree(DATA_DIR, ignore_errors=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for pf in (PORT_FILE, PORT_FILE2):
        if pf.exists():
            pf.unlink()

    t_all = time.time()
    _set_process_dpi_pm2()
    parser = argparse.ArgumentParser(description="AgentHub 真 exe 黑盒 E2E 测试")
    parser.add_argument("--exe", default=str(DIST_EXE), help="被测 exe 路径（默认 desktop/dist/AgentHub.exe）")
    parser.add_argument("--skip-copy", action="store_true", help="不从被测路径复制到 release，直接在原位测试被测 exe")
    cli = parser.parse_args()

    TARGET_EXE = Path(cli.exe).resolve()
    check("dist_exe_exists", TARGET_EXE.is_file(), str(TARGET_EXE))
    if not TARGET_EXE.is_file():
        return

    # 1. PE 与 manifest 静态检查
    machine, magic, subsys, raw_bytes = read_pe_subsystem(TARGET_EXE)
    check("pe_is_x64", machine == 0x8664, f"machine=0x{machine:x}, opt_magic=0x{magic:x}")
    check("pe_gui_subsystem_no_console", subsys == 2, f"PE Subsystem={subsys} (2=WINDOWS_GUI 无黑框)")

    manifest = read_embedded_manifest(str(TARGET_EXE))
    check("manifest_embedded_pm2_dpi", "PerMonitorV2" in manifest and "dpiAware" in manifest,
          f"manifest_len={len(manifest)}")
    check("manifest_win10_11_supportedos", "8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a" in manifest and "asInvoker" in manifest,
          "supportedOS Win10/11 GUID + asInvoker")
    (ART_DIR / "extracted_manifest.xml").write_text(manifest, encoding="utf-8")

    size_mb = round(len(raw_bytes) / 1024 / 1024, 2)
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    print(f"EXE size={size_mb} MB sha256={sha256} path={TARGET_EXE}", flush=True)

    # 交付副本与实际运行 exe
    if cli.skip_copy:
        RUN_EXE = TARGET_EXE
    else:
        RUN_EXE = RELEASE_EXE
        if TARGET_EXE.resolve() != RELEASE_EXE.resolve():
            shutil.copy2(TARGET_EXE, RELEASE_EXE)
    check("release_copied", RUN_EXE.is_file(), f"RUN_EXE={RUN_EXE} (skip_copy={cli.skip_copy})")

    la_dir = localappdata_dir()
    la_pre_existed = la_dir.exists()
    la_accounts_mtime = (la_dir / "accounts.json").stat().st_mtime if (la_dir / "accounts.json").exists() else None
    legacy_la_dir = legacy_localappdata_dir()
    legacy_pre_existed = legacy_la_dir.exists()
    legacy_accounts_mtime = (legacy_la_dir / "accounts.json").stat().st_mtime if (legacy_la_dir / "accounts.json").exists() else None

    # 2. 启动真 exe
    env = os.environ.copy()
    env["SIGNINHUB_DATA"] = str(DATA_DIR)
    env["TEMP"] = str(TMP_DIR)
    env["TMP"] = str(TMP_DIR)
    env["SIGNINHUB_PORT_FILE"] = str(PORT_FILE)
    # 测试实例使用独立互斥锁名：与用户可能正在运行的旧版 SigninHub.exe 并存而不互抢单实例、不唤醒/关闭用户窗口
    env["SIGNINHUB_MUTEX_NAME"] = f"Local\\SigninHubE2E_{os.getpid()}_{int(time.time())}"
    # 测试专用：仅本测试实例的环境变量开启 CDP 自动空闲端口（用于向测试拉起的登录浏览器注入模拟登录 Cookie 验证闭环；正式用户环境不设此变量）
    env["SIGNINHUB_CDP_PORT"] = "auto"
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)

    t0 = time.time()
    proc = subprocess.Popen([str(RUN_EXE)], env=env, cwd=str(RUN_EXE.parent))
    port_info = None
    base_url = ""
    token = ""
    try:
        while time.time() - t0 < 60:
            if proc.poll() is not None:
                break
            if PORT_FILE.exists():
                try:
                    port_info = json.loads(PORT_FILE.read_text(encoding="utf-8"))
                    if port_info.get("url"):
                        st, _ = http_json(port_info["url"] + "api/state", token="bad", timeout=3)
                        if st == 401:
                            base_url = port_info["url"]
                            break
                except Exception:
                    pass
            time.sleep(0.5)
        cold_sec = round(time.time() - t0, 2)
        check("exe_cold_start_http_up", bool(base_url) and proc.poll() is None,
              f"首启到 HTTP 就绪耗时 {cold_sec}s, pid={proc.pid}, port_info={port_info}")
        if not base_url:
            return

        # 从首页提取 meta token
        with OPENER.open(urllib.request.Request(base_url), timeout=10) as r:
            html = r.read().decode("utf-8")
        m = re.search(r'name="sh-token"\s+content="([^"]+)"', html)
        token = m.group(1) if m else ""
        check("homepage_injects_token", len(token) >= 32 and "Content-Security-Policy" in str(r.headers), f"token_len={len(token)}, csp={('default-src' in str(r.headers))}")

        # 3. 安全与端口隔离
        st_no, _ = http_json(base_url + "api/state", token="")
        check("api_no_token_401", st_no == 401, f"HTTP {st_no}")
        st_bad_host, _ = http_json(base_url + "api/state", token=token, headers={"Host": "evil.example.com"})
        check("api_bad_host_403", st_bad_host == 403, f"HTTP {st_bad_host}")
        st_bad_orig, _ = http_json(base_url + "api/state", token=token, headers={"Origin": "http://evil.example.com"})
        check("api_bad_origin_403", st_bad_orig == 403, f"HTTP {st_bad_orig}")

        u = urllib.parse.urlparse(base_url)
        port = u.port
        lan_ips = []
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in lan_ips:
                lan_ips.append(ip)
        lan_reachable = False
        for ip in lan_ips:
            try:
                s = socket.create_connection((ip, port), timeout=2)
                s.close()
                lan_reachable = True
            except Exception:
                pass
        check("server_loopback_only_not_lan", not lan_reachable, f"LAN ips={lan_ips}, port={port} 外部不可达")

        st_ok, state0 = http_json(base_url + "api/state", token=token)
        plats = state0.get("platforms") or []
        check("api_state_12_platforms_order", st_ok == 200 and len(plats) == 12 and plats[0]["key"] == "workbuddy" and plats[1]["key"] == "doubao",
              f"platforms={[p['key'] for p in plats]}")
        check("api_state_edge_detected", bool(state0.get("app", {}).get("edge_installed")), str(state0.get("app")))

        # 4. Playwright 驱动 UI 测试
        sys.path.insert(0, str(DESK / "src"))
        from playwright.sync_api import sync_playwright
        edge_path = None
        try:
            import browser_mgr
            edge_path = browser_mgr.find_edge_exe()
        except Exception:
            pass
        if not edge_path:
            edge_path = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
        check("edge_for_playwright_found", Path(edge_path).is_file(), edge_path)

        console_errors = []
        page_errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=edge_path, headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1.0, locale="zh-CN", bypass_csp=True)
            page = ctx.new_page()
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" and "favicon" not in msg.text else None)

            page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function("document.getElementById('edgeBadge').textContent.indexOf('Edge') >= 0 && document.getElementById('edgeBadge').textContent !== 'Edge 检测中'", timeout=30000)
            check("ui_first_screen_loaded_fast", page.inner_text("#edgeBadge") == "Edge 就绪 · 可网页登录",
                  f"edgeBadge={page.inner_text('#edgeBadge')}, accountCount={page.inner_text('#accountCountBadge')}")
            check("ui_empty_state_visible_initial", page.is_visible("#emptyAccounts") and page.is_visible("#btnEmptyAddWb") and page.is_visible("#btnEmptyAddDb"),
                  "空状态含「添加 WorkBuddy」「添加豆包」直达按钮")
            page.screenshot(path=str(SHOT_DIR / "01_empty_dashboard_dark.png"))

            # 等待后台自动连通自检完成（12/12）
            prefetch_ok = True
            try:
                page.wait_for_function("document.getElementById('connOkBadge').textContent.indexOf('/12') >= 0 && document.getElementById('connOkBadge').textContent.indexOf('待自检') < 0", timeout=45000)
            except Exception as e:
                prefetch_ok = False
                print("wait connOkBadge err:", e, flush=True)
            st_c, state_c = http_json(base_url + "api/state", token=token)
            conn = state_c.get("connectivity") or {}
            reachable_cnt = sum(1 for v in conn.values() if isinstance(v, dict) and v.get("reachable"))
            check("ui_connectivity_auto_prefetch", prefetch_ok and reachable_cnt == 12 and len(conn) == 12,
                  f"{reachable_cnt}/{len(conn)} 在线; " + ", ".join(f"{k}:{(v or {}).get('http')}" for k, v in sorted(conn.items())))
            (ART_DIR / "connectivity_snapshot.json").write_text(json.dumps(conn, ensure_ascii=False, indent=2), encoding="utf-8")

            # 并发强制自检竞态回归（真 exe 黑盒）：同时发 2 个 force=True 请求，一个启动批次、一个复用等待，均须 HTTP 200 且返回完整 12 平台
            import concurrent.futures, threading
            _u = urllib.parse.urlparse(base_url)
            _barrier = threading.Barrier(2)
            def _force_conn_req(_idx):
                _barrier.wait(timeout=10)
                _c = http.client.HTTPConnection(_u.hostname, _u.port, timeout=90)
                try:
                    _c.request("POST", "/api/connectivity", body=b"{}", headers={"X-Auth-Token": token, "Content-Type": "application/json"})
                    _r = _c.getresponse()
                    return _r.status, _r.read().decode("utf-8", "replace")
                finally:
                    _c.close()
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as _ex2:
                _res2 = list(_ex2.map(_force_conn_req, [0, 1]))
            def _conn_len_ok(s, t):
                if s != 200:
                    return False
                try:
                    j = json.loads(t)
                    c = j.get("connectivity") or {}
                    return isinstance(c, dict) and len(c) == 12 and all(isinstance(v, dict) for v in c.values())
                except Exception:
                    return False
            check("api_concurrent_force_connectivity_no_500",
                  all(_conn_len_ok(s, t) for s, t in _res2),
                  f"statuses={[s for s, _ in _res2]}, " + "; ".join((f"len={len((json.loads(t) or {}).get('connectivity', {}))}" if s == 200 else t[:120]) for s, t in _res2))

            # 平台页检查
            page.click('.tabs .tab[data-tab="platforms"]')
            page.wait_for_timeout(400)
            cards = page.locator("#platformsGrid .plat-card")
            card_count = cards.count()
            wb_card_txt = cards.nth(0).inner_text()
            db_card_txt = cards.nth(1).inner_text()
            ok_pills = page.locator("#platformsGrid .conn-pill.ok").count()
            no_title_trunc = page.evaluate("""() => {
              return Array.from(document.querySelectorAll('#platformsGrid .plat-card')).every(card => {
                const name = card.querySelector('.acc-name');
                if (!name) return false;
                if (name.scrollWidth > name.clientWidth + 1) return false;
                const tags = Array.from(card.querySelectorAll('.acc-name-row .tag'));
                const cardRect = card.getBoundingClientRect();
                return tags.every(t => {
                  const r = t.getBoundingClientRect();
                  return r.left >= cardRect.left && r.right <= cardRect.right + 1 && r.width > 0;
                });
              });
            }""")
            plat_page_txt = page.locator("#tab-platforms").inner_text()
            check("ui_platforms_tab_12_cards_online_no_must_badges",
                  card_count == 12 and "必保" not in plat_page_txt and ok_pills == 12 and no_title_trunc,
                  f"cards={card_count}, okPills={ok_pills}, 含必保={'必保' in plat_page_txt}, 无标题截断={no_title_trunc}")

            plat_layout_info = page.evaluate(r"""() => {
                const grid = document.getElementById('platformsGrid');
                const cards = Array.from(grid.querySelectorAll('.plat-card'));
                const logoKeys = [];
                let allLogoImgsOk = true, allCardHas4Kv = true, allNoTags = true;
                const heights = [], footerBottomsByRow = new Map(), heightsByRow = new Map();
                const kvHeightsSig = new Set();
                for (const c of cards) {
                    const key = c.getAttribute('data-plat-card');
                    const img = c.querySelector('.plat-avatar.plat-logo-avatar img.plat-logo-img');
                    const av = c.querySelector('.plat-avatar');
                    logoKeys.push(key + ':' + (img ? img.getAttribute('src') : 'NO_IMG'));
                    if (!img || !img.complete || img.naturalWidth <= 0 || img.getAttribute('src') !== '/logos/' + key + '.png'
                        || !av || av.textContent.trim() !== '') allLogoImgsOk = false;
                    const kvs = c.querySelectorAll('.plat-kv');
                    if (kvs.length !== 4) allCardHas4Kv = false;
                    kvHeightsSig.add(Array.from(kvs).map(k => Math.round(k.getBoundingClientRect().height * 10) / 10).join('|'));
                    if (c.querySelectorAll('.acc-name-row .tag').length !== 0) allNoTags = false;
                    const r = c.getBoundingClientRect();
                    const fb = c.querySelector('.plat-card-actions').getBoundingClientRect().bottom;
                    heights.push(r.height);
                    const rk = Math.round(r.top / 5);
                    if (!heightsByRow.has(rk)) { heightsByRow.set(rk, []); footerBottomsByRow.set(rk, []); }
                    heightsByRow.get(rk).push(r.height);
                    footerBottomsByRow.get(rk).push(fb);
                }
                let rowSpreadMax = 0, footSpreadMax = 0;
                for (const [rk, arr] of heightsByRow.entries()) {
                    rowSpreadMax = Math.max(rowSpreadMax, Math.max(...arr) - Math.min(...arr));
                    const fa = footerBottomsByRow.get(rk);
                    footSpreadMax = Math.max(footSpreadMax, Math.max(...fa) - Math.min(...fa));
                }
                return {
                    n: cards.length, allLogoImgsOk, allCardHas4Kv, allNoTags,
                    globalHMin: Math.min(...heights), globalHMax: Math.max(...heights),
                    globalHSpread: Math.max(...heights) - Math.min(...heights),
                    rowSpreadMax, footSpreadMax, kvSigCount: kvHeightsSig.size,
                    noOverflowX: document.documentElement.scrollWidth <= window.innerWidth + 1
                        && document.getElementById('tab-platforms').scrollWidth <= document.getElementById('tab-platforms').clientWidth + 1,
                };
            }""")
            check("ui_platforms_cards_official_logos_and_neat_alignment",
                  plat_layout_info["n"] == 12 and plat_layout_info["allLogoImgsOk"]
                  and plat_layout_info["allCardHas4Kv"] and plat_layout_info["allNoTags"]
                  and plat_layout_info["globalHSpread"] <= 2.0
                  and plat_layout_info["rowSpreadMax"] <= 1.5 and plat_layout_info["footSpreadMax"] <= 1.5
                  and plat_layout_info["kvSigCount"] == 1 and plat_layout_info["noOverflowX"],
                  json.dumps(plat_layout_info, ensure_ascii=False)[:280])
            page.screenshot(path=str(SHOT_DIR / "02_platforms_tab.png"), full_page=True)
            # 浅色主题下平台自检页截图（核验官方 LOGO 与工整排版在浅色下同样清晰工整）
            page.click("#btnTheme")
            page.wait_for_timeout(450)
            page.screenshot(path=str(SHOT_DIR / "platforms_light_official_logos_neat.png"), full_page=True)
            page.click("#btnTheme")
            page.wait_for_timeout(450)

            # 豆包添加弹窗：本机导入隐藏、非法粘贴被拒、合法格式保存
            page.locator('#platformsGrid [data-act="open-login-plat"][data-plat="doubao"]').click()
            page.wait_for_selector("#accountModal:not(.hidden)", timeout=5000)
            db_import_hidden = not page.is_visible("#btnImportLocal")
            page.click('#accModeTabs .mode-tab[data-accmode="paste"]')
            page.fill("#pasteTextInput", "hello_not_a_valid_cookie")
            page.click("#btnSavePaste")
            page.wait_for_timeout(1000)
            modal_still_open = page.is_visible("#accountModal")
            err_toast_visible = page.locator("#toastWrap .toast.error").count() > 0
            cnt_after_bad = page.inner_text("#accountCountBadge")
            check("ui_doubao_paste_validation_and_local_btn",
                  db_import_hidden and modal_still_open and err_toast_visible and cnt_after_bad == "0",
                  f"豆包本机导入按钮隐藏={db_import_hidden}, 非法粘贴拦截弹窗未关={modal_still_open}, 错误toast={err_toast_visible}, 账号数={cnt_after_bad}")
            page.screenshot(path=str(SHOT_DIR / "03_paste_validation_toast.png"))

            page.fill("#pasteTextInput", "sessionid=e2e_dummy_doubao_0123456789abcdef0123456789; sid_tt=e2e_dummy_sid")
            page.fill("#pasteNameInput", "测试豆包号A")
            page.click("#btnSavePaste")
            page.wait_for_function("document.getElementById('accountModal').classList.contains('hidden')", timeout=10000)
            page.wait_for_function("document.getElementById('accountCountBadge').textContent === '1'", timeout=10000)

            # WorkBuddy 添加弹窗：本机导入可见、双版本选择（先切回「我的账号」页）
            page.click('.tabs .tab[data-tab="accounts"]')
            page.wait_for_timeout(250)
            page.click("#btnOpenAdd")
            page.wait_for_selector("#accountModal:not(.hidden)", timeout=5000)
            wb_import_visible = page.is_visible("#btnImportLocal")
            wb_variant_opts = page.locator("#loginVariantSelect option").count()
            page.click('#accModeTabs .mode-tab[data-accmode="paste"]')
            wb_paste_variant_visible = page.is_visible("#pasteVariantSelect")
            page.select_option("#pasteVariantSelect", "cn")
            page.fill("#pasteTextInput", '{"accessToken":"e2e_dummy_wb_at_1234567890abcdef","refreshToken":"e2e_dummy_wb_rt","uid":"123456","enterpriseId":"","expiresAt":1799999999000}')
            page.fill("#pasteNameInput", "测试WorkBuddy号A")
            page.click("#btnSavePaste")
            page.wait_for_function("document.getElementById('accountModal').classList.contains('hidden')", timeout=10000)
            page.wait_for_function("document.getElementById('accountCountBadge').textContent === '2'", timeout=10000)
            check("ui_workbuddy_modal_variants_and_add",
                  wb_import_visible and wb_variant_opts == 2 and wb_paste_variant_visible,
                  f"本机导入可见={wb_import_visible}, 版本下拉选项数={wb_variant_opts}, 粘贴页版本选择可见={wb_paste_variant_visible}")

            # 磁盘加密与 API 脱敏检查
            acc_json_path = DATA_DIR / "accounts.json"
            raw_disk = acc_json_path.read_text(encoding="utf-8")
            st_s, state_raw = http_json(base_url + "api/state", token=token)
            raw_api = json.dumps(state_raw, ensure_ascii=False)
            secret_leaked_disk = ("e2e_dummy_doubao_0123456789" in raw_disk) or ("e2e_dummy_wb_at_1234567890" in raw_disk)
            secret_leaked_api = ("e2e_dummy_doubao_0123456789" in raw_api) or ("e2e_dummy_wb_at_1234567890" in raw_api)
            check("frozen_dpapi_encryption_and_public_masking",
                  not secret_leaked_disk and not secret_leaked_api and "cred_enc" in raw_disk,
                  f"disk_plaintext={secret_leaked_disk}, api_plaintext={secret_leaked_api}, has_cred_enc={'cred_enc' in raw_disk}")
            page.screenshot(path=str(SHOT_DIR / "04_two_cards_dashboard_dark.png"))

            # 单账号只读体检（WorkBuddy 与 豆包）— 验证探针不写签到历史、豆包 Playwright 在 exe 内可用
            accs_now = state_raw.get("accounts") or []
            wb_acc = next(a for a in accs_now if a["platform"] == "workbuddy")
            db_acc = next(a for a in accs_now if a["platform"] == "doubao")

            page.locator(f'.acc-card[data-card="{wb_acc["id"]}"] button[data-act="probe"]').click()
            t_p1 = time.time()
            wb_probe_ok = False
            wb_probe_msg = ""
            while time.time() - t_p1 < 60:
                _, st_tmp = http_json(base_url + "api/state", token=token)
                a_now = next((x for x in (st_tmp.get("accounts") or []) if x["id"] == wb_acc["id"]), {})
                if not (st_tmp.get("run") or {}).get("running") and a_now.get("probe_time"):
                    wb_probe_ok = a_now.get("probe_status") == "fail" and bool(a_now.get("probe_message")) and not a_now.get("last_time")
                    wb_probe_msg = f"{a_now.get('probe_status')} | {a_now.get('probe_message')}"
                    break
                time.sleep(1)
            check("frozen_workbuddy_ui_probe_readonly", wb_probe_ok, wb_probe_msg)

            page.locator(f'.acc-card[data-card="{db_acc["id"]}"] button[data-act="probe"]').click()
            t_p2 = time.time()
            db_probe_ok = False
            db_probe_msg = ""
            while time.time() - t_p2 < 120:
                _, st_tmp = http_json(base_url + "api/state", token=token)
                a_now = next((x for x in (st_tmp.get("accounts") or []) if x["id"] == db_acc["id"]), {})
                if not (st_tmp.get("run") or {}).get("running") and a_now.get("probe_time"):
                    msg = str(a_now.get("probe_message") or "")
                    has_tb = ("Traceback" in msg) or ("FileNotFoundError" in msg) or ("playwright" in msg.lower() and "driver" in msg.lower() and "不存在" in msg)
                    db_probe_ok = a_now.get("probe_status") in ("fail", "wait") and bool(msg) and not has_tb and not a_now.get("last_time")
                    db_probe_msg = f"{a_now.get('probe_status')} ({round(time.time()-t_p2,1)}s) | {msg[:180]}"
                    break
                time.sleep(1.5)
            check("frozen_doubao_playwright_probe_pipeline", db_probe_ok, db_probe_msg)

            pill_txt = page.locator(f'.acc-card[data-card="{wb_acc["id"]}"] .status-pill').inner_text()
            check("probe_does_not_overwrite_signin_pill", "尚未签到" in pill_txt or "排队" not in pill_txt, f"WB 顶部签到 pill={pill_txt}")
            page.screenshot(path=str(SHOT_DIR / "05_after_readonly_probes.png"))

            # 历史页：只读体检不写签到历史
            page.click('.tabs .tab[data-tab="history"]')
            page.click("#btnHistoryRefresh")
            page.wait_for_timeout(500)
            hist_empty = page.is_visible("#historyEmpty")
            page.click("#btnClearHistory")
            page.wait_for_timeout(300)
            confirm_open = page.is_visible("#confirmModal")
            page.locator('#confirmModal [data-close-modal="confirmModal"]').last.click()
            page.wait_for_timeout(200)
            check("readonly_probe_no_history_and_custom_confirm_modal", hist_empty and confirm_open,
                  f"只读体检后历史为空={hist_empty}, 自定义确认弹窗正常={confirm_open}")
            page.screenshot(path=str(SHOT_DIR / "06_history_tab.png"))
            page.click('.tabs .tab[data-tab="accounts"]')
            page.wait_for_timeout(300)

            # 多分辨率 & DPI 矩阵测试（逻辑 CSS 尺寸 + devicePixelRatio 缩放因子）
            layout_cases = [
                (1920, 1080, 1.0, "1080p_100pct"),
                (1536, 864, 1.25, "1080p_125pct_logical1536x864"),
                (1280, 720, 1.5, "1080p_150pct_logical1280x720"),
                (1280, 800, 1.5, "1200p_150pct_logical1280x800"),
                (1366, 768, 1.0, "laptop768p_100pct"),
                (1024, 640, 1.33, "laptop768p_133pct"),
                (1920, 1200, 2.0, "hiDPI_dsf2_logical1920x1200"),
                (900, 600, 1.5, "min_window_logical900x600"),
            ]
            layout_results = []
            all_layout_ok = True
            for lw, lh, dsf, tag in layout_cases:
                cdp = ctx.new_cdp_session(page)
                cdp.send("Emulation.setDeviceMetricsOverride", {
                    "width": lw, "height": lh, "deviceScaleFactor": dsf, "mobile": False,
                })
                page.wait_for_timeout(250)
                # 主界面横向溢出检查
                m1 = page.evaluate("""() => {
                    const de = document.documentElement;
                    return {iw: window.innerWidth, ih: window.innerHeight, dpr: window.devicePixelRatio,
                            sw: de.scrollWidth, overflowX: de.scrollWidth > window.innerWidth + 1};
                }""")
                # 打开添加弹窗检查弹窗尺寸
                page.evaluate("document.getElementById('btnOpenAdd').click()")
                page.wait_for_timeout(200)
                mm = page.evaluate("""() => {
                    const el = document.querySelector('#accountModal .modal');
                    const b = el.getBoundingClientRect();
                    return {top: b.top, bottom: b.bottom, left: b.left, right: b.right, ih: window.innerHeight, iw: window.innerWidth};
                }""")
                page.evaluate("document.getElementById('accountModal').classList.add('hidden')")
                # 打开设置弹窗检查
                page.evaluate("document.getElementById('btnOpenSettings').click()")
                page.wait_for_timeout(200)
                ms = page.evaluate("""() => {
                    const el = document.querySelector('#settingsModal .modal');
                    const b = el.getBoundingClientRect();
                    return {top: b.top, bottom: b.bottom, ih: window.innerHeight};
                }""")
                page.evaluate("document.getElementById('settingsModal').classList.add('hidden')")
                ok_case = (not m1["overflowX"] and mm["top"] >= -2 and mm["bottom"] <= m1["ih"] + 2 and ms["top"] >= -2 and ms["bottom"] <= m1["ih"] + 2)
                all_layout_ok = all_layout_ok and ok_case
                layout_results.append({"tag": tag, "req": [lw, lh, dsf], "metrics": m1, "add_modal": mm, "set_modal": ms, "ok": ok_case})
                print(f"  layout {tag}: ok={ok_case}, sw={m1['sw']}/iw={m1['iw']}, addModal={round(mm['top'])}~{round(mm['bottom'])}, ih={m1['ih']}", flush=True)
                if tag in ("1080p_125pct_logical1536x864", "1080p_150pct_logical1280x720", "min_window_logical900x600"):
                    page.screenshot(path=str(SHOT_DIR / f"layout_{tag}.png"))
            (ART_DIR / "layout_matrix.json").write_text(json.dumps(layout_results, ensure_ascii=False, indent=2), encoding="utf-8")
            check("dpi_and_resolution_layout_matrix_8_cases", all_layout_ok,
                  "8 组分辨率/缩放组合下页面无横向溢出、添加/设置弹窗完整落在视口内")

            # 浅色主题切换与持久化截图
            cdp = ctx.new_cdp_session(page)
            cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1536, "height": 864, "deviceScaleFactor": 1.25, "mobile": False})
            page.click("#btnTheme")
            page.wait_for_timeout(500)
            theme_dom = page.evaluate("document.documentElement.dataset.theme")
            st_th, state_th = http_json(base_url + "api/state", token=token)
            theme_saved = (state_th.get("settings") or {}).get("theme")
            check("theme_toggle_light_and_persist", theme_dom == "light" and theme_saved == "light",
                  f"DOM theme={theme_dom}, saved theme={theme_saved}")
            page.screenshot(path=str(SHOT_DIR / "07_dashboard_light_1080p125pct.png"))
            page.click("#btnTheme")  # 切回深色
            page.wait_for_timeout(300)
            cdp.send("Emulation.clearDeviceMetricsOverride", {})
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_timeout(300)

            # 4.9 AgentHub 品牌、卡片主题下拉、A/C/D/E 热切换与持久化、微信悬停卡实测
            brand_info = page.evaluate(r"""() => ({
                title: document.title,
                h1: document.querySelector('.brand-text h1').childNodes[0].textContent.trim(),
                ver: (document.querySelector('#appVer') || {}).textContent || '',
                logoSrc: document.querySelector('.brand-logo-img') ? document.querySelector('.brand-logo-img').getAttribute('src') : '',
                logoLoaded: !!(document.querySelector('.brand-logo-img') && document.querySelector('.brand-logo-img').complete && document.querySelector('.brand-logo-img').naturalWidth > 0),
                hasLinkRepo: !!document.getElementById('linkRepo'),
                creditText: (document.querySelector('.author-credit') || {}).textContent || '',
                footCode: Array.from(document.querySelectorAll('.footer code')).map(e => e.textContent).join(' '),
                appName: null,
            })""")
            _, st_app_b = http_json(base_url + "api/state", token=token)
            app_name_b = (st_app_b.get("app") or {}).get("name")
            check("agenthub_brand_title_logo_footer_and_api",
                  brand_info["title"].startswith("AgentHub") and brand_info["h1"] == "AgentHub"
                  and brand_info["logoLoaded"] and brand_info["logoSrc"] == "/brand_logo.png"
                  and not brand_info["hasLinkRepo"] and brand_info["creditText"] == "山归时有雾（仅供学习交流，非商业使用）"
                  and "%LOCALAPPDATA%\\AgentHub" in brand_info["footCode"] and "SigninHub" not in brand_info["footCode"]
                  and app_name_b == "AgentHub",
                  f"h1={brand_info['h1']}, app_name={app_name_b}, logoLoaded={brand_info['logoLoaded']}, footCode={brand_info['footCode']}")

            opts_info = page.evaluate(r"""() => {
                const s = document.getElementById('selCardScheme');
                if (!s) return null;
                const sb = s.getBoundingClientRect(), tb = document.getElementById('btnTheme').getBoundingClientRect();
                return {
                    values: Array.from(s.options).map(o => o.value),
                    texts: Array.from(s.options).map(o => o.textContent),
                    value: s.value,
                    sameHeight: Math.abs(sb.height - tb.height) < 1.5,
                    rightOfTheme: sb.left >= tb.right - 1,
                };
            }""")
            check("card_scheme_dropdown_pure_names_no_prefix",
                  opts_info is not None and opts_info["values"] == ["A", "C", "D", "E"]
                  and opts_info["texts"] == ["三格宫格", "主副分层", "极简分栏", "整齐列表"]
                  and opts_info["sameHeight"] and opts_info["rightOfTheme"] and opts_info["value"] == "A",
                  str(opts_info))

            # 热切换 A/C/D/E：每次只换卡片结构，下拉框 DOM 节点本身不变（不丢焦点不闪烁），且后端落盘一致
            page.evaluate("() => { window.__selRef = document.getElementById('selCardScheme'); }")
            sel_expected = {"A": ".shx-grid-a", "C": ".shx-split-c", "D": ".shx-div-d", "E": ".shx-list-e"}
            hot_res = {}
            for k, scss in sel_expected.items():
                page.select_option("#selCardScheme", k)
                page.wait_for_timeout(400)
                rr_k = page.evaluate(r"""(scss) => {
                    const cards = Array.from(document.querySelectorAll('#accountsGrid .acc-card'));
                    return {
                        val: document.getElementById('selCardScheme').value,
                        sameSelNode: window.__selRef === document.getElementById('selCardScheme'),
                        cardCount: cards.length,
                        schemeOk: cards.every(c => !!c.querySelector(scss)),
                        probeRowCountOk: cards.every(c => c.querySelectorAll('.shx-off-status-row').length === 1),
                        noFootMeta: cards.every(c => !c.querySelector('.acc-foot-meta')),
                        noOverflowX: document.documentElement.scrollWidth <= window.innerWidth + 1,
                    };
                }""", scss)
                _, st_k = http_json(base_url + "api/state", token=token)
                rr_k["saved"] = (st_k.get("settings") or {}).get("card_layout")
                hot_res[k] = rr_k
            hot_ok = all(v["sameSelNode"] and v["schemeOk"] and v["probeRowCountOk"] and v["noFootMeta"]
                         and v["noOverflowX"] and v["val"] == k and v["saved"] == k
                         for k, v in hot_res.items())
            check("card_scheme_hot_switch_all_4_persist_and_dom_stable", hot_ok,
                  "; ".join(f"{k}:{v['val']}/{v['saved']}" for k, v in hot_res.items()))

            # 凭据摘要 cred_summary 绝不渲染到卡片可见文本中（后端 API 字段仍保留兼容）
            cred_vals = [str(a.get("cred_summary") or "") for a in (st_k.get("accounts") or []) if a.get("cred_summary")]
            grid_txt_now = page.locator("#accountsGrid").inner_text()
            cred_leaked = [cv for cv in cred_vals if len(cv) >= 4 and cv in grid_txt_now]
            check("card_cred_summary_not_rendered_on_cards", len(cred_leaked) == 0,
                  f"accounts_with_cred_summary={len(cred_vals)}, leaked={len(cred_leaked)}")

            # 账号卡片左上角全部使用官方 LOGO <img>，无 WB/豆 等字母色块文字
            acc_logo_info = page.evaluate(r"""() => {
                const cards = Array.from(document.querySelectorAll('#accountsGrid .acc-card'));
                let ok = cards.length > 0;
                for (const c of cards) {
                    const av = c.querySelector('.plat-avatar.plat-logo-avatar');
                    const img = av && av.querySelector('img.plat-logo-img');
                    if (!av || !img || !img.complete || img.naturalWidth <= 0
                        || !img.getAttribute('src').startsWith('/logos/') || av.textContent.trim() !== '') ok = false;
                }
                return { cards: cards.length, ok };
            }""")
            check("account_cards_use_official_logo_images_no_letters",
                  acc_logo_info["ok"] and acc_logo_info["cards"] >= 2, str(acc_logo_info))

            # 体检后剩余额度实时刷新（真 exe + 隔离 accounts.json 驱动真实 /api/state 轮询 + 真实 DOM）
            _, st_for_pb = http_json(base_url + "api/state", token=token)
            pb_acc = next((a for a in (st_for_pb.get("accounts") or []) if a.get("platform") == "doubao"), None)
            pb_probe_res = {"skipped": True}
            if pb_acc is not None:
                pb_aid = pb_acc["id"]
                acc_json_fp = DATA_DIR / "accounts.json"

                def _patch_isolated_acc(fields):
                    doc_j = json.loads(acc_json_fp.read_text(encoding="utf-8"))
                    for a in doc_j.get("accounts", []):
                        if a.get("id") == pb_aid:
                            for k, v in fields.items():
                                if v is _REMOVE:
                                    a.pop(k, None)
                                else:
                                    a[k] = v
                    tmp_f = acc_json_fp.with_suffix(".json.e2etmp")
                    tmp_f.write_text(json.dumps(doc_j, ensure_ascii=False, indent=2), encoding="utf-8")
                    os.replace(tmp_f, acc_json_fp)

                def _wait_card_bal(expect_txt, expect_src_kw, rounds=30):
                    for _ in range(rounds):
                        page.wait_for_timeout(250)
                        got = page.evaluate(r"""(aid) => {
                            const c = document.querySelector(`#accountsGrid .acc-card[data-card="${aid}"]`);
                            if (!c) return null;
                            const n = c.querySelector('.shx-num');
                            const box = c.querySelector('[title^="余额/额度"]');
                            return { num: n ? n.textContent.trim() : '', tip: box ? box.getAttribute('title') || '' : '' };
                        }""", pb_aid)
                        if got and got["num"] == expect_txt and expect_src_kw in got["tip"]:
                            return got
                    return got

                class _RemoveSentinel:
                    pass
                _REMOVE = _RemoveSentinel()
                now_s = int(time.time())
                now_ms = int(time.time() * 1000)
                # 步骤 A：模拟刚签到成功，last_status=success，余额 1,200
                _patch_isolated_acc({
                    "last_status": "success", "last_balance": 1200, "last_time": now_s,
                    "balance": 1200, "balance_time": now_ms, "balance_source": "signin",
                    "probe_status": "", "probe_message": "", "probe_time": 0,
                })
                page.select_option("#selCardScheme", "A")
                b_step_a = _wait_card_bal("1,200", "来源：签到")
                # 步骤 B：同一秒内紧接着体检，返回数值余额 3456.5（消息用旧正则抓不到的「累计」格式），last_status 仍为 success
                _patch_isolated_acc({
                    "balance": 3456.5, "balance_time": now_ms + 500, "balance_source": "probe",
                    "probe_status": "success", "probe_message": "登录正常，累计 3456.5 积分", "probe_time": now_s,
                })
                b_step_b = _wait_card_bal("3,456.5", "来源：体检")
                # 步骤 C：旧版数据无 balance 字段时，probe_message 为「当前可用」也能回退解析并覆盖同日签到
                _patch_isolated_acc({
                    "balance": None, "balance_time": 0, "balance_source": "",
                    "last_status": "success", "last_balance": 1200, "last_time": now_s,
                    "probe_status": "success", "probe_message": "当前可用 888.5 积分", "probe_time": now_s,
                })
                b_step_c = _wait_card_bal("888.5", "来源：体检")
                pb_probe_res = {
                    "stepA_signin_1200": b_step_a is not None and b_step_a["num"] == "1,200",
                    "stepB_probe_after_success_same_sec_3456_5": b_step_b is not None and b_step_b["num"] == "3,456.5" and "来源：体检" in b_step_b["tip"],
                    "stepC_legacy_probe_msg_888_5": b_step_c is not None and b_step_c["num"] == "888.5",
                    "last_got": b_step_c,
                }
            check("probe_balance_refreshes_card_balance_after_success_signin",
                  all(pb_probe_res.get(k) for k in ("stepA_signin_1200", "stepB_probe_after_success_same_sec_3456_5", "stepC_legacy_probe_msg_888_5")),
                  json.dumps(pb_probe_res, ensure_ascii=False)[:280])

            # 卡片备注（remark）真 exe 全链路
            _, st_rmk0 = http_json(base_url + "api/state", token=token)
            rmk_db_acc = next(a for a in (st_rmk0.get("accounts") or []) if a.get("platform") == "doubao")
            rmk_wb_acc = next(a for a in (st_rmk0.get("accounts") or []) if a.get("platform") == "workbuddy")
            rmk_db_id, rmk_wb_id = rmk_db_acc["id"], rmk_wb_acc["id"]
            rmk_orig_name = rmk_db_acc["name"]
            rmk_wb_name = rmk_wb_acc["name"]

            _, r_set20 = http_json(base_url + "api/accounts/update", "POST", {"id": rmk_db_id, "remark": "  我的主号工作备注\n第一行   与第二行  "}, token=token)
            _, st_rmk1 = http_json(base_url + "api/state", token=token)
            a_rmk1 = next(a for a in st_rmk1["accounts"] if a["id"] == rmk_db_id)
            _, r_set21 = http_json(base_url + "api/accounts/update", "POST", {"id": rmk_db_id, "remark": "超" * 21}, token=token)
            _, st_rmk2 = http_json(base_url + "api/state", token=token)
            a_rmk2 = next(a for a in st_rmk2["accounts"] if a["id"] == rmk_db_id)
            exp_r20 = "我的主号工作备注 第一行 与第二行"
            check("remark_exe_api_20limit_normalize_reject21_keep_name",
                  r_set20.get("ok") is True and r_set20.get("remark") == exp_r20
                  and a_rmk1.get("remark") == exp_r20 and a_rmk1.get("name") == rmk_orig_name
                  and r_set21.get("ok") is False and "20" in str(r_set21.get("error"))
                  and a_rmk2.get("remark") == exp_r20,
                  f"r20={r_set20.get('ok')}, r21={r_set21.get('ok')}, remark={a_rmk1.get('remark')!r}")

            orig_vp_rmk = page.viewport_size
            pure20 = ("超长备注测试" * 4)[:20]
            http_json(base_url + "api/accounts/update", "POST", {"id": rmk_db_id, "remark": pure20}, token=token)
            page.set_viewport_size({"width": 1080, "height": 760})
            rmk_4_ok = {}
            for _k in ("A", "C", "D", "E"):
                page.select_option("#selCardScheme", _k)
                page.wait_for_timeout(380)
                got_m = None
                for _ in range(20):
                    page.wait_for_timeout(150)
                    got_m = page.evaluate(r"""(args) => {
                        const [id1, id2, expR] = args;
                        const c1 = document.querySelector(`#accountsGrid .acc-card[data-card="${id1}"]`);
                        const c2 = document.querySelector(`#accountsGrid .acc-card[data-card="${id2}"]`);
                        if (!c1 || !c2) return null;
                        const n1 = c1.querySelector('.acc-name'), n2 = c2.querySelector('.acc-name');
                        if (n1.textContent !== expR) return null;
                        const p1 = c1.querySelector('.status-pill');
                        const r1 = c1.querySelector('.acc-name-row').getBoundingClientRect();
                        const rp1 = p1.getBoundingClientRect();
                        const b1 = c1.getBoundingClientRect(), b2 = c2.getBoundingClientRect();
                        return {
                            txt1: n1.textContent, txt2: n2.textContent,
                            nowrap: getComputedStyle(n1).whiteSpace === 'nowrap',
                            ellipsed: n1.scrollWidth > n1.clientWidth,
                            rowBeforePill: r1.right <= rp1.left + 1,
                            pillInCard: rp1.right <= b1.right - 2,
                            hSpread: Math.abs(b1.height - b2.height),
                            tipBoth: n1.title.includes(expR),
                        };
                    }""", [rmk_db_id, rmk_wb_id, pure20])
                    if got_m is not None:
                        break
                rmk_4_ok[_k] = bool(got_m and got_m["txt1"] == pure20 and got_m["txt2"] == rmk_wb_name
                                    and got_m["nowrap"] and got_m["rowBeforePill"] and got_m["pillInCard"]
                                    and got_m["hSpread"] <= 1 and got_m["tipBoth"])
                if _k == "A":
                    rmk_4_ok["A_ellipsed"] = bool(got_m and got_m["ellipsed"])
                    rmk_4_ok["A_detail"] = got_m
            page.screenshot(path=str(SHOT_DIR / "remark_long20_ellipsis_narrow_A.png"))
            page.set_viewport_size(orig_vp_rmk)
            page.select_option("#selCardScheme", "A")
            page.wait_for_timeout(300)
            check("remark_exe_4_schemes_long_ellipsis_no_pill_collision_equal_h",
                  all(rmk_4_ok.get(k) for k in ("A", "C", "D", "E")) and rmk_4_ok.get("A_ellipsed"),
                  json.dumps(rmk_4_ok, ensure_ascii=False)[:360])

            page.click(f'#accountsGrid [data-remark-edit="{rmk_db_id}"]')
            page.wait_for_selector("#remarkPopover:not(.hidden)", timeout=5000)
            page.wait_for_timeout(80)
            pop_pos_ok = page.evaluate(r"""() => {
                const b = document.getElementById('remarkPopover').getBoundingClientRect();
                return b.left >= 0 && b.top >= 0 && b.right <= window.innerWidth + 1 && b.bottom <= window.innerHeight + 1;
            }""")
            page.fill("#remarkPopoverInput", "抗轮询测试")
            doc_r_e2 = json.loads((DATA_DIR / "accounts.json").read_text(encoding="utf-8"))
            for _a in doc_r_e2.get("accounts", []):
                if _a.get("id") == rmk_wb_id:
                    _a["last_message"] = "备注抗轮询模拟后台刷新 " + str(time.time())
                    _a["updated_at"] = int(time.time())
            tmp_r_e2 = (DATA_DIR / "accounts.json").with_suffix(".json.rme2e")
            tmp_r_e2.write_text(json.dumps(doc_r_e2, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_r_e2, DATA_DIR / "accounts.json")
            page.wait_for_timeout(2600)
            poll_st = page.evaluate(r"""() => {
                const pop = document.getElementById('remarkPopover');
                const inp = document.getElementById('remarkPopoverInput');
                return { open: !pop.classList.contains('hidden'), val: inp.value, focused: document.activeElement === inp };
            }""")
            page.screenshot(path=str(SHOT_DIR / "remark_popover_after_poll_still_typing.png"))
            page.fill("#remarkPopoverInput", "键盘Enter保存备注")
            page.press("#remarkPopoverInput", "Enter")
            page.wait_for_selector("#remarkPopover.hidden", state="attached", timeout=5000)
            page.wait_for_timeout(350)
            after_enter_txt = page.inner_text(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"] .acc-name')
            page.dblclick(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"] .acc-name')
            page.wait_for_selector("#remarkPopover:not(.hidden)", timeout=5000)
            dbl_prefill = page.input_value("#remarkPopoverInput")
            page.fill("#remarkPopoverInput", "一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未")
            clamp_len = page.evaluate("() => Array.from(document.getElementById('remarkPopoverInput').value).length")
            clamp_cnt = page.inner_text("#remarkPopoverCount")
            page.press("#remarkPopoverInput", "Escape")
            page.wait_for_timeout(200)
            after_esc_txt = page.inner_text(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"] .acc-name')
            check("remark_exe_popover_poll_safe_enter_dblclick_clamp_esc",
                  pop_pos_ok and poll_st["open"] and poll_st["val"] == "抗轮询测试" and poll_st["focused"]
                  and after_enter_txt == "键盘Enter保存备注" and dbl_prefill == "键盘Enter保存备注"
                  and clamp_len == 20 and clamp_cnt.strip() == "20/20" and after_esc_txt == "键盘Enter保存备注",
                  f"poll={poll_st}, enter={after_enter_txt!r}, clamp=({clamp_len},{clamp_cnt.strip()}), esc={after_esc_txt!r}")

            page.click(f'#accountsGrid [data-act="edit"][data-id="{rmk_db_id}"]')
            page.wait_for_selector("#accountModal:not(.hidden)", timeout=5000)
            em_init = page.input_value("#editNameInput")
            em_orig = page.inner_text("#editOrigName")
            page.fill("#editNameInput", "弹窗改的备注")
            em_cnt = page.inner_text("#editRemarkCount")
            page.click("#btnSaveEdit")
            page.wait_for_selector("#accountModal.hidden", state="attached", timeout=8000)
            page.wait_for_timeout(350)
            after_em_txt = page.inner_text(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"] .acc-name')
            page.click(f'#accountsGrid [data-remark-edit="{rmk_db_id}"]')
            page.wait_for_selector("#remarkPopover:not(.hidden)", timeout=5000)
            page.fill("#remarkPopoverInput", "")
            page.click("#remarkPopoverSave")
            page.wait_for_selector("#remarkPopover.hidden", state="attached", timeout=5000)
            page.wait_for_timeout(350)
            after_clear_txt = page.inner_text(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"] .acc-name')
            http_json(base_url + "api/accounts/update", "POST", {"id": rmk_db_id, "remark": "刷新持久化备注"}, token=token)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"]', timeout=15000)
            page.wait_for_timeout(1500)
            after_reload_txt = page.inner_text(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"] .acc-name')
            http_json(base_url + "api/accounts/update", "POST", {"id": rmk_db_id, "remark": ""}, token=token)
            # 直接改后端 API 需等前端下一轮 state 轮询渲染，按条件等待而非固定 700ms
            try:
                page.wait_for_function(
                    """([cid, orig]) => {
                        const el = document.querySelector(`#accountsGrid .acc-card[data-card="${cid}"] .acc-name`);
                        return !!el && el.textContent.trim() === orig;
                    }""",
                    arg=[rmk_db_id, rmk_orig_name],
                    timeout=6000,
                )
            except Exception:
                pass
            after_clean_txt = page.inner_text(f'#accountsGrid .acc-card[data-card="{rmk_db_id}"] .acc-name')
            check("remark_exe_edit_modal_shared_clear_reload_persist_cleanup",
                  em_init == "键盘Enter保存备注" and em_orig == rmk_orig_name and em_cnt.strip() == "6/20"
                  and after_em_txt == "弹窗改的备注" and after_clear_txt == rmk_orig_name
                  and after_reload_txt == "刷新持久化备注" and after_clean_txt == rmk_orig_name,
                  f"em_init={em_init!r}, em_cnt={em_cnt.strip()!r}, after_em={after_em_txt!r}, clear={after_clear_txt!r}, reload={after_reload_txt!r}, clean={after_clean_txt!r}")

            # 刷新页面验证记忆：持久化 E（整齐列表）在 reload 后仍被选中并渲染
            page.select_option("#selCardScheme", "E")
            page.wait_for_timeout(600)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#accountsGrid .acc-card", timeout=15000)
            page.wait_for_timeout(1800)
            persist_e = page.evaluate(r"""() => ({
                val: document.getElementById('selCardScheme').value,
                allE: document.querySelectorAll('#accountsGrid .acc-card .shx-list-e').length === document.querySelectorAll('#accountsGrid .acc-card').length && document.querySelectorAll('#accountsGrid .acc-card').length > 0,
                theme: document.documentElement.dataset.theme,
            })""")
            check("card_scheme_remembered_after_page_reload",
                  persist_e["val"] == "E" and persist_e["allE"] and persist_e["theme"] == "dark",
                  str(persist_e))

            # 切浅色 + E 截图 & 切深色 + A 截图，肉眼可核验
            page.click("#btnTheme")
            page.wait_for_timeout(500)
            page.screenshot(path=str(SHOT_DIR / "agenthub_light_E_dashboard.png"))
            page.click("#btnTheme")
            page.select_option("#selCardScheme", "A")
            page.wait_for_timeout(600)
            page.screenshot(path=str(SHOT_DIR / "agenthub_dark_A_dashboard.png"))

            # 微信悬停小卡片：默认隐藏，hover 后可见且二维码加载完整、完全落在视口内
            wx_hidden = page.evaluate(r"""() => getComputedStyle(document.querySelector('.wechat-card')).visibility === 'hidden'""")
            page.hover(".author-credit")
            page.wait_for_timeout(350)
            wx_shown = page.evaluate(r"""() => {
                const c = document.querySelector('.wechat-card');
                const img = document.querySelector('.wechat-qr-box img');
                const b = c.getBoundingClientRect();
                const cs = getComputedStyle(c);
                return {
                    visible: cs.visibility === 'visible' && parseFloat(cs.opacity) > 0.95,
                    imgOk: !!(img && img.complete && img.naturalWidth > 0),
                    textOk: (c.querySelector('.wechat-card-title') && c.querySelector('.wechat-card-title').textContent.trim() === '欢迎学习交流' && c.textContent.indexOf('联系方式，') < 0),
                    inViewport: b.left >= 0 && b.top >= 0 && b.right <= window.innerWidth && b.bottom <= window.innerHeight,
                    whiteBg: getComputedStyle(document.querySelector('.wechat-qr-box')).backgroundColor === 'rgb(255, 255, 255)',
                };
            }""")
            page.screenshot(path=str(SHOT_DIR / "agenthub_wechat_hover_card.png"))
            # 鼠标移入小卡片内部不消失（桥接区有效）
            page.hover(".wechat-card")
            page.wait_for_timeout(250)
            wx_still = page.evaluate(r"""() => getComputedStyle(document.querySelector('.wechat-card')).visibility === 'visible'""")
            page.mouse.move(10, 10)
            page.wait_for_timeout(300)
            wx_leave = page.evaluate(r"""() => getComputedStyle(document.querySelector('.wechat-card')).visibility === 'hidden'""")
            check("wechat_hover_card_show_qr_bridge_and_leave",
                  wx_hidden and wx_shown["visible"] and wx_shown["imgOk"] and wx_shown["textOk"]
                  and wx_shown["inViewport"] and wx_shown["whiteBg"] and wx_still and wx_leave,
                  f"hidden={wx_hidden}, shown={wx_shown}, stay={wx_still}, leave={wx_leave}")

            # 脏值接口测试：POST 非法 card_layout 自动回退 A，随后恢复正常 A 继续后续测试
            _, r_dirty = http_json(base_url + "api/settings", "POST", {"card_layout": "INVALID"}, token=token)
            dirty_ok = (r_dirty.get("settings") or {}).get("card_layout") == "A"
            page.evaluate(r"""() => { document.getElementById('selCardScheme').value = 'A'; }""")
            page.select_option("#selCardScheme", "A")
            page.wait_for_timeout(400)
            check("card_scheme_dirty_api_value_falls_back_A", dirty_ok, f"saved={r_dirty.get('settings', {}).get('card_layout')}")

            # 5. 三种登录引擎在打包 exe 内真实拉起 + 悬浮坞交互 + 取消清理
            def run_login_job_test(pf_key, label, variant="", timeout_open=60):
                t_l = time.time()
                st_l, r_l = http_json(base_url + "api/login/start", "POST",
                                      {"platform": pf_key, "variant": variant}, token=token)
                if not r_l.get("ok"):
                    check(f"login_start_{pf_key}", False, f"API 返回：{r_l}")
                    return
                jid = r_l.get("job_id")
                opened_ok = False
                msg_seen = ""
                while time.time() - t_l < timeout_open:
                    _, st_tmp = http_json(base_url + "api/state", token=token)
                    job = next((j for j in (st_tmp.get("jobs") or []) if j["id"] == jid), None)
                    if job:
                        msg_seen = f"{job['status']} | {job.get('message')}"
                        if job["status"] == "error":
                            break
                        m_now = str(job.get("message") or "")
                        if job["status"] == "running" and (job.get("url") or m_now.startswith(("已打开", "请在", "等待你"))):
                            opened_ok = True
                            break
                    time.sleep(1)
                try:
                    page.wait_for_selector(f'#loginDock [data-job-cancel="{jid}"]', timeout=10000)
                except Exception:
                    pass
                dock_cards = page.locator("#loginDock .job-card").count()
                has_cancel_btn = page.locator(f'#loginDock [data-job-cancel="{jid}"]').count() > 0
                has_force_btn = page.locator(f'#loginDock [data-job-force="{jid}"]').count() > 0
                is_oauth = pf_key in ("workbuddy", "qoder")
                dock_ok = dock_cards >= 1 and has_cancel_btn and (not has_force_btn if is_oauth else True)
                page.screenshot(path=str(SHOT_DIR / f"08_login_dock_{pf_key}.png"))
                check(f"login_engine_{pf_key}_launches_and_dock_ui", opened_ok and dock_ok,
                      f"{round(time.time()-t_l,1)}s | {msg_seen} | 悬浮坞可见且按钮匹配( OAuth无手动抓取 )={dock_ok}")

                # WorkBuddy 专项：真 exe 弹出的真实 Edge 窗口二维码像素级黑盒验证（根治此前只测拉起不测二维码是否显示的盲区）
                if pf_key == "workbuddy":
                    sys.path.insert(0, str(Path(__file__).resolve().parent))
                    from qr_image_detector import find_qr_in_image

                    # a) 浏览器进程启动参数断言：含 --disable-quic，不含 --no-sandbox（无黄条），使用隔离测试 profile
                    procs_info = []
                    args_ok = False
                    args_detail = ""
                    t_a = time.time()
                    while time.time() - t_a < 20:
                        try:
                            procs_info, root_pids, hwnds = _find_edge_windows_for_job(jid)
                            root_cmds = [p["cmd"] for p in procs_info if p["pid"] in root_pids] or [p["cmd"] for p in procs_info]
                            if root_cmds:
                                c0 = root_cmds[0]
                                has_no_quic = "--disable-quic" in c0
                                has_no_sandbox = "--no-sandbox" in c0
                                has_win_size = "--window-size=" in c0
                                in_test_prof = (f"login_{jid}" in c0) and (str(DATA_DIR) in c0 or str(DATA_DIR).replace("\\", "/") in c0.replace("\\", "/"))
                                args_ok = has_no_quic and (not has_no_sandbox) and has_win_size and in_test_prof
                                args_detail = f"--disable-quic={has_no_quic}, 无--no-sandbox={not has_no_sandbox}, --window-size={has_win_size}, 隔离测试profile={in_test_prof}"
                                if args_ok:
                                    break
                        except Exception as e_a:
                            args_detail = f"query err: {e_a}"
                        time.sleep(1.0)
                    check("wb_exe_browser_args_quic_no_sandbox_isolated_profile", args_ok, args_detail)

                    # b) 抓取 exe 弹出的真实浏览器窗口桌面像素图，识别完整二维码（三角定位象限），并核对 exe 内守护任务消息
                    qr_found = False
                    qr_metric_info = {}
                    last_im = None
                    qr_msg_seen = ""
                    t_q = time.time()
                    while time.time() - t_q < 50:
                        _, st_q = http_json(base_url + "api/state", token=token)
                        job_q = next((j for j in (st_q.get("jobs") or []) if j["id"] == jid), None)
                        if job_q:
                            m_q = str(job_q.get("message") or "")
                            if "二维码已加载完成" in m_q:
                                qr_msg_seen = m_q
                        try:
                            _, _, hwnds_now = _find_edge_windows_for_job(jid)
                            for hwnd_c in hwnds_now:
                                im_c = _capture_window_pixels(hwnd_c)
                                if im_c is None:
                                    continue
                                last_im = im_c
                                r_det = find_qr_in_image(im_c)
                                if r_det.get("found"):
                                    qr_found = True
                                    qr_metric_info = r_det.get("metrics") or {}
                                    qr_metric_info["orig_box"] = r_det.get("orig_box")
                                    qr_metric_info["window_px"] = list(im_c.size)
                                    break
                        except Exception as e_c:
                            qr_metric_info = {"capture_err": str(e_c)[:120]}
                        if qr_found and qr_msg_seen:
                            break
                        time.sleep(1.5)

                    if last_im is not None:
                        full_p = SHOT_DIR / "workbuddy_qr_real_exe_window.png"
                        last_im.save(str(full_p))
                        if qr_found and qr_metric_info.get("orig_box"):
                            bx = qr_metric_info["orig_box"]
                            mg = int((bx[2] - bx[0]) * 0.25)
                            crop_im = last_im.crop((max(0, bx[0] - mg), max(0, bx[1] - mg), min(last_im.width, bx[2] + mg), min(last_im.height, bx[3] + mg)))
                            crop_im.save(str(SHOT_DIR / "workbuddy_qr_real_exe_crop.png"))

                    (ART_DIR / "wb_qr_real_window_result.json").write_text(json.dumps({
                        "jid": jid, "qr_found_in_real_window_pixels": qr_found, "guard_qr_message": qr_msg_seen,
                        "metrics": qr_metric_info, "args_ok": args_ok, "args_detail": args_detail,
                        "elapsed_sec": round(time.time() - t_q, 2),
                    }, ensure_ascii=False, indent=2), encoding="utf-8")
                    check("wb_exe_real_window_qr_pixels_and_guard_message",
                          qr_found and bool(qr_msg_seen) and args_ok,
                          f"真实窗口截图识别出完整二维码={qr_found}, 应用守护消息已提示二维码已加载={bool(qr_msg_seen)}, metrics={json.dumps(qr_metric_info, ensure_ascii=False)[:320]}")

                # 豆包网页登录：在真 exe 上验证「Cookie 到位 -> 自动识别 -> DPAPI 加密落盘 -> 自动关浏览器与清理目录」完整闭环
                # （彻底替代旧版只测 force HTTP 200 的假验证——旧版正因此漏掉了裸域名 cookies 报错与 doubao 未进保存分支两处缺陷）
                if pf_key == "doubao":
                    try:
                        _, _, hwnds_db = _find_edge_windows_for_job(jid)
                        if hwnds_db:
                            im_db = _capture_window_pixels(hwnds_db[0])
                            if im_db is not None:
                                im_db.save(str(SHOT_DIR / "doubao_real_login_window_desktop.png"))
                    except Exception:
                        pass
                    sid_exe = "EXEDBSESS" + os.urandom(7).hex().upper()
                    inj = _cdp_inject_cookies_to_job(jid, sid_exe, "data:text/html,<title>login-ok</title><body>doubao-login-simulated</body>", shot_page=SHOT_DIR / "doubao_login_page_viewport.png")
                    st_d, j_done, acc_saved = _poll_job_done_and_account(jid, "doubao", timeout_s=25)
                    cleaned_b, edge_gone_b = _wait_job_browser_cleaned(jid, timeout_s=20)
                    acc_file = DATA_DIR / "accounts.json"
                    raw_acc = acc_file.read_text(encoding="utf-8") if acc_file.is_file() else ""
                    no_plain = bool(sid_exe not in raw_acc)
                    aid_new = (j_done or {}).get("created_account_id") or ""
                    in_accounts = bool(acc_saved) and acc_saved.get("platform") == "doubao"
                    msg_done = str((j_done or {}).get("message") or "")
                    # UI 卡片可见性校验（账号页已在前序步骤切到 accounts tab）
                    ui_card_seen = False
                    try:
                        if aid_new:
                            page.wait_for_timeout(2200)
                            ui_card_seen = page.locator(f'.acc-card[data-card="{aid_new}"]').count() > 0
                            if ui_card_seen:
                                page.screenshot(path=str(SHOT_DIR / "db_account_card_after_real_login_flow.png"))
                    except Exception:
                        pass
                    ok_db_auto = (
                        inj.get("ok") and st_d == "done" and bool(aid_new)
                        and "Cookie 已加密保存" in msg_done and in_accounts
                        and cleaned_b and edge_gone_b and no_plain
                    )
                    check("db_exe_real_login_auto_detects_saves_dpapi_and_cleans", ok_db_auto,
                          f"注入Cookie成功={inj.get('ok')}, status={st_d}, msg={msg_done}, 账号入列={in_accounts}, UI卡片出现={ui_card_seen}, 浏览器进程全退={edge_gone_b}, profile清理={cleaned_b}, 无明文落盘={no_plain}")
                    if aid_new:
                        http_json(base_url + "api/accounts/delete", "POST", {"id": aid_new}, token=token)
                    return

                st_x, r_x = http_json(base_url + "api/login/cancel", "POST", {"job_id": jid}, token=token)
                cancel_ok = bool(r_x.get("ok"))
                lp_root = DATA_DIR / "login_profiles"
                cleaned = False
                for _ in range(30):
                    rem = [p for p in lp_root.iterdir() if p.is_dir()] if lp_root.is_dir() else []
                    if not rem:
                        cleaned = True
                        break
                    time.sleep(0.5)
                check(f"login_cancel_{pf_key}_cleans_browser_and_profile", cancel_ok and cleaned,
                      f"cancel_ok={cancel_ok}, temp login_profiles 清理完成={cleaned}")

            def _cdp_inject_cookies_to_job(jid, sid_val, nav_url=None, shot_page=None):
                """在独立线程里通过 CDP 挂载本测试 job 的浏览器写入模拟登录 Cookie（不点 force，测程序自动识别）。"""
                import threading as _thr
                from playwright.sync_api import sync_playwright as _sp

                dap = DATA_DIR / "login_profiles" / f"login_{jid}" / "DevToolsActivePort"
                port_c = None
                t_p = time.time()
                while time.time() - t_p < 20:
                    if dap.is_file():
                        try:
                            lines = [ln.strip() for ln in dap.read_text(encoding="utf-8").splitlines() if ln.strip()]
                            if lines and lines[0].isdigit():
                                port_c = int(lines[0])
                                break
                        except Exception:
                            pass
                    time.sleep(0.25)
                box = {"ok": False, "err": "", "port": port_c}
                if not port_c:
                    box["err"] = "DevToolsActivePort 未生成"
                    return box

                def _run():
                    try:
                        with _sp() as pw_c:
                            b_c = pw_c.chromium.connect_over_cdp(f"http://127.0.0.1:{port_c}")
                            c0 = b_c.contexts[0]
                            p0 = c0.pages[0] if c0.pages else c0.new_page()
                            if shot_page:
                                try:
                                    p0.screenshot(path=str(shot_page))
                                except Exception:
                                    pass
                            c0.add_cookies([
                                {"name": "sessionid", "value": sid_val, "domain": ".doubao.com", "path": "/", "secure": True, "httpOnly": True},
                                {"name": "sessionid_ss", "value": sid_val, "domain": ".doubao.com", "path": "/", "secure": True, "httpOnly": True},
                                {"name": "sid_tt", "value": "sid_" + sid_val, "domain": ".doubao.com", "path": "/", "secure": True},
                                {"name": "sid_guard", "value": "sg_" + sid_val, "domain": ".doubao.com", "path": "/", "secure": True},
                                {"name": "uid_tt", "value": "66889900", "domain": ".doubao.com", "path": "/", "secure": True},
                            ])
                            box["cookies_written"] = True
                            if nav_url:
                                try:
                                    p0.goto(nav_url, wait_until="domcontentloaded", timeout=25000)
                                except Exception as _en:
                                    box["nav_err"] = str(_en)[:80]
                            time.sleep(0.3)
                            try:
                                have = {c["name"] for c in c0.cookies() if "doubao.com" in (c.get("domain") or "")}
                                box["ok"] = ("sessionid" in have and "sid_tt" in have)
                            except Exception as _ec:
                                # 程序自动识别 Cookie 后秒存卡片并关闭浏览器时，这里读回会 TargetClosed，恰证明自动闭环生效
                                box["closed_by_app_before_readback"] = type(_ec).__name__
                                box["ok"] = bool(box.get("cookies_written"))
                            try:
                                box["final_url"] = p0.url
                            except Exception:
                                pass
                            try:
                                b_c.close()
                            except Exception:
                                pass
                    except Exception as _e:
                        box["err"] = f"{type(_e).__name__}: {_e}"

                th = _thr.Thread(target=_run, daemon=True)
                th.start()
                th.join(timeout=45)
                return box

            def _poll_job_done_and_account(jid, pf_key, timeout_s=25):
                st_last, j_last, acc_hit = "", None, None
                t0 = time.time()
                while time.time() - t0 < timeout_s:
                    _, st_data = http_json(base_url + "api/state", token=token)
                    jobs = st_data.get("jobs") or []
                    j_last = next((j for j in jobs if j.get("id") == jid), None)
                    if j_last and j_last.get("status") in ("done", "error", "cancelled"):
                        st_last = j_last.get("status")
                        if st_last == "done":
                            aid_l = j_last.get("created_account_id") or ""
                            acc_hit = next((a for a in (st_data.get("accounts") or []) if a.get("id") == aid_l), None)
                        break
                    time.sleep(0.4)
                return st_last, j_last, acc_hit

            def _wait_job_browser_cleaned(jid, timeout_s=20):
                t0 = time.time()
                cleaned, edge_gone = False, False
                while time.time() - t0 < timeout_s:
                    try:
                        procs, _, _ = _find_edge_windows_for_job(jid)
                        edge_gone = (len(procs) == 0)
                    except Exception:
                        edge_gone = False
                    lp_root = DATA_DIR / "login_profiles"
                    rem = [p for p in lp_root.iterdir() if p.is_dir()] if lp_root.is_dir() else []
                    cleaned = (len(rem) == 0)
                    if cleaned and edge_gone:
                        return True, True
                    time.sleep(0.6)
                return cleaned, edge_gone

            def run_doubao_force_capture_job_test():
                """场景 B：停留在 doubao.com/chat/ 页面注入 Cookie（页面仍显示登录入口残留文案时），点强制抓取可保存。"""
                st_l, r_l = http_json(base_url + "api/login/start", "POST", {"platform": "doubao", "variant": ""}, token=token)
                jid = r_l.get("job_id") if r_l.get("ok") else None
                if not jid:
                    check("db_exe_doubao_page_stay_force_capture_saves", False, f"启动失败：{r_l}")
                    return
                t_w = time.time()
                opened = False
                while time.time() - t_w < 40:
                    _, st_tmp = http_json(base_url + "api/state", token=token)
                    job = next((j for j in (st_tmp.get("jobs") or []) if j.get("id") == jid), None)
                    if job and job.get("status") == "error":
                        break
                    if job and job.get("status") == "running" and (job.get("url") or str(job.get("message") or "").startswith(("已打开", "请在", "等待"))):
                        opened = True
                        break
                    time.sleep(0.8)
                time.sleep(2.5)  # 确保真实豆包页面加载稳定
                sid_f = "EXEDBFORCE" + os.urandom(7).hex().upper()
                inj_f = _cdp_inject_cookies_to_job(jid, sid_f, nav_url=None)
                time.sleep(4.5)
                _, st_m = http_json(base_url + "api/state", token=token)
                j_mid = next((j for j in (st_m.get("jobs") or []) if j.get("id") == jid), None) or {}
                mid_status = j_mid.get("status")
                mid_msg = str(j_mid.get("message") or "")
                forced_called, force_api_ok = False, False
                if mid_status == "running":
                    st_ff, r_ff = http_json(base_url + "api/login/force", "POST", {"job_id": jid}, token=token)
                    forced_called, force_api_ok = True, bool(r_ff.get("ok"))
                st_d, j_done, acc_saved = _poll_job_done_and_account(jid, "doubao", timeout_s=25)
                cleaned_b, edge_gone_b = _wait_job_browser_cleaned(jid, timeout_s=20)
                aid_f = (j_done or {}).get("created_account_id") or ""
                if aid_f:
                    http_json(base_url + "api/accounts/delete", "POST", {"id": aid_f}, token=token)
                ok_all = (opened and inj_f.get("ok") and st_d == "done" and bool(aid_f) and bool(acc_saved)
                          and cleaned_b and edge_gone_b
                          and ((forced_called and force_api_ok) or mid_status == "done"))
                check("db_exe_doubao_page_stay_force_capture_saves", ok_all,
                      f"opened={opened}, inj_ok={inj_f.get('ok')}, 抓取前status={mid_status}, 抓取前msg={mid_msg[:55]}, 调用了force={forced_called}, force_ok={force_api_ok}, 最终status={st_d}, 浏览器退={edge_gone_b}, 目录清理={cleaned_b}")

            run_login_job_test("workbuddy", "WorkBuddy 国内版 OAuth", "cn")
            run_login_job_test("qoder", "Qoder 官方 PKCE", "")
            run_login_job_test("doubao", "豆包网页登录采集", "")
            run_doubao_force_capture_job_test()
            run_login_job_test("minimax", "MiniMax 网页登录采集", "")

            # 校验测试全程未污染 %LOCALAPPDATA%\AgentHub 与旧 %LOCALAPPDATA%\SigninHub
            la_dir_after = localappdata_dir()
            la_now_mtime = (la_dir_after / "accounts.json").stat().st_mtime if (la_dir_after / "accounts.json").exists() else None
            legacy_now_mtime = (legacy_la_dir / "accounts.json").stat().st_mtime if (legacy_la_dir / "accounts.json").exists() else None
            check("formal_user_localappdata_untouched",
                  (la_dir.exists() == la_pre_existed) and (la_now_mtime == la_accounts_mtime)
                  and (legacy_la_dir.exists() == legacy_pre_existed) and (legacy_now_mtime == legacy_accounts_mtime),
                  f"AgentHub 目录 {la_dir_after} 与旧 SigninHub 目录均未因测试产生写入变化")

            # 前端 JS 运行期零 pageerror
            check("ui_zero_js_pageerror", len(page_errors) == 0, f"page_errors={page_errors[:3]}")
            browser.close()

        # 6. 单实例实测：二次启动快速退出且不覆盖 port_file / 不另起 HTTP（浏览器关闭后做进程级测试）
        def pid_alive(pid):
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            code = wintypes.DWORD()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok and code.value == 259)  # 259 = STILL_ACTIVE

        app_pid = int((port_info or {}).get("pid") or proc.pid)
        env2 = dict(env)
        env2["SIGNINHUB_PORT_FILE"] = str(PORT_FILE2)
        t2 = time.time()
        p2 = subprocess.Popen([str(RUN_EXE)], env=env2, cwd=str(RUN_EXE.parent))
        try:
            p2.wait(timeout=20)
            p2_code = p2.returncode
        except subprocess.TimeoutExpired:
            p2.kill()
            p2_code = "timeout_still_running"
        second_sec = round(time.time() - t2, 2)
        time.sleep(1.0)
        hwnds_after_p2 = find_main_hwnd(app_pid)
        check("single_instance_second_exits_first_alive",
              p2_code == 0 and not PORT_FILE2.exists() and pid_alive(app_pid) and len(hwnds_after_p2) >= 1,
              f"第二实例退出码={p2_code}（耗时 {second_sec}s），未另写 port_file={not PORT_FILE2.exists()}，原业务进程(pid={app_pid})存活且窗口存在={pid_alive(app_pid) and len(hwnds_after_p2)>=1}")

        # 7. 关窗最小化到托盘 + 修改 close_to_tray 后干净退出
        hwnds = find_main_hwnd(app_pid)
        user32 = ctypes.windll.user32
        hwnd = hwnds[0][0] if hwnds else 0
        if hwnd:
            if not user32.IsWindowVisible(hwnd):
                user32.ShowWindow(hwnd, 5)
                time.sleep(0.5)
            WM_CLOSE = 0x0010
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            time.sleep(2.5)
            alive_after_close = pid_alive(app_pid)
            still_visible = bool(user32.IsWindowVisible(hwnd))
            check("close_window_minimizes_to_tray_alive", alive_after_close and not still_visible,
                  f"点关闭后进程存活={alive_after_close}, 窗口已隐藏={not still_visible}")

            # 通过 API 将 close_to_tray 设为 False 后再次 WM_CLOSE 应完整退出
            http_json(base_url + "api/settings", "POST", {"close_to_tray": False}, token=token)
            time.sleep(0.3)
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            t_exit = time.time()
            while time.time() - t_exit < 18:
                if not pid_alive(app_pid):
                    break
                time.sleep(0.5)
            exit_ok = not pid_alive(app_pid)
            # HTTP 端口应随之关闭
            http_closed = False
            try:
                http_json(base_url + "api/state", token=token, timeout=3)
            except Exception:
                http_closed = True
            check("clean_exit_when_close_to_tray_false",
                  exit_ok and http_closed,
                  f"业务进程退出={exit_ok}, 耗时={round(time.time()-t_exit,2)}s, 本地HTTP服务已关闭={http_closed}")
        else:
            check("close_window_minimizes_to_tray_alive", False, f"未找到 pid={app_pid} 的主窗口句柄")
            check("clean_exit_when_close_to_tray_false", False, "未找到主窗口句柄")
    except Exception as ex:
        import traceback
        check("process_lifecycle_no_unexpected_exception", False, f"{type(ex).__name__}: {ex}\n{traceback.format_exc()[-500:]}")
    finally:
        if proc.poll() is None:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass
        # 清理测试数据目录（避免留存测试假凭据）
        time.sleep(1)
        shutil.rmtree(DATA_DIR, ignore_errors=True)

    summary = {
        "total": len(RESULTS),
        "passed": sum(1 for r in RESULTS if r["ok"]),
        "failed": [r["name"] for r in RESULTS if not r["ok"]],
        "elapsed_sec": round(time.time() - t_all, 1),
        "exe_size_mb": size_mb if "size_mb" in locals() else None,
        "exe_sha256": sha256 if "sha256" in locals() else None,
        "exe_path": str(RUN_EXE) if "RUN_EXE" in locals() else str(RELEASE_EXE),
        "results": RESULTS,
    }
    (ART_DIR / "exe_e2e_results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nE2E SUMMARY: {summary['passed']}/{summary['total']} passed; failed={summary['failed']}", flush=True)
    sys.exit(1 if summary["failed"] else 0)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        trace_str = traceback.format_exc()
        check("unhandled_test_exception", False, f"{type(e).__name__}: {e}\n{trace_str[-1200:]}")
        summary = {
            "total": len(RESULTS),
            "passed": sum(1 for r in RESULTS if r["ok"]),
            "failed": [r["name"] for r in RESULTS if not r["ok"]],
            "results": RESULTS,
        }
        (ART_DIR / "exe_e2e_results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"FATAL CAUGHT; partial summary {summary['passed']}/{summary['total']}", flush=True)
        sys.exit(1)
