# -*- coding: utf-8 -*-
"""源码级集成冒烟测试（数据、缓存、临时目录全部隔离在 desktop/build 下，不碰用户真实目录）。"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = ROOT
DATA = DESKTOP / "build" / "test_data"
TMP = DESKTOP / "build" / "tmp"
CACHE = DESKTOP / "build" / "pip-cache"

for p in (DATA, TMP, CACHE):
    p.mkdir(parents=True, exist_ok=True)

os.environ["SIGNINHUB_DATA"] = str(DATA)
os.environ["TEMP"] = str(TMP)
os.environ["TMP"] = str(TMP)
os.environ["PIP_CACHE_DIR"] = str(CACHE)
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "0"

sys.path.insert(0, str(DESKTOP / "src"))

report = {"checks": {}, "errors": []}


def check(name, cond, detail=""):
    report["checks"][name] = {"ok": bool(cond), "detail": str(detail)[:300]}
    print(f"[{'PASS' if cond else 'FAIL'}] {name}: {str(detail)[:160]}")
    if not cond:
        report["errors"].append(name)


import local_import
import storage
import config
import api_server
import browser_mgr
import runner
from platforms import PLATFORMS, get_adapter

# 1. 注册表与导入
check("platforms_count_12", len(PLATFORMS) == 12 and len({p['key'] for p in PLATFORMS}) == 12)
for p in PLATFORMS:
    ad = get_adapter(p["key"])
    check(f"adapter_callable_{p['key']}", callable(getattr(ad, "run", None)) and callable(getattr(ad, "probe", None)))

# 2. 12 平台粘贴解析 + DPAPI 加密落盘验证
SAMPLES = {
    "workbuddy": ('{"accessToken":"tok_wb_test_1234567890abcdef","refreshToken":"rt_wb_123","uid":"u12345","enterpriseId":"ent1"}', "cn"),
    "doubao": ("sessionid=abc123sessionidval; sid_tt=def456sidttval; uid_tt=uid99", ""),
    "teleagent": ("x-token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0MTIzIn0.signaturepart123456", ""),
    "raccoon": ("raccoon_token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJyYWNjb29uMSJ9.sig123456789; raccoon_refresh_token=rt_racc_abc", ""),
    "loomy": ('{"session":{"token":"loomy_tok_12345678901234567890","cookies":{"access_token":"loomy_tok_12345678901234567890"}}}', ""),
    "astudio": ("ssoSessionId=sso123456; account_id=acc789; token=tok_ast_123456", ""),
    "trae": ("X-Cloudide-Session=sess_abc123%3D%3Dxyz; other=1", "cn"),
    "qoder": ('{"token":"dt-abcdef1234567890","refresh_token":"drt-1234567890abcdef"}', ""),
    "minimax": ('{"token":"minimax_tok_abcdefghijklmnop123456","userId":"10245678","deviceId":"dev-123"}', ""),
    "huawei": ("devclouddevuibjJ_SESSION_ID=sess123; devclouddevuibjtcftk=cftkval123", ""),
    "zhipu": ("chatglm_refresh_token=eyJhbGciOiJIUzI1NiJ9.eyJ1aWQiOjEwMSwiaXNfZ3Vlc3QiOmZhbHNlfQ.sig123456; other=1", ""),
    "dumate": ("BDUSS=bdussval123456789; bce-user-info=SomeBceUserInfoValue", ""),
}

saved_ids = []
for key, (txt, variant) in SAMPLES.items():
    cred, err = local_import.parse_paste(key, txt, variant)
    check(f"parse_paste_ok_{key}", cred is not None and not err, err or list(cred.keys()))
    if cred:
        meta, created = storage.upsert_account(key, f"测试_{key}", cred, variant)
        saved_ids.append(meta["id"])
        loaded = storage.get_account(meta["id"])
        check(f"dpapi_roundtrip_{key}", loaded is not None and loaded.get("cred") == cred)

raw_json_text = (DATA / "accounts.json").read_text(encoding="utf-8")
check("no_plaintext_secret_in_accounts_json",
      "tok_wb_test_1234567890abcdef" not in raw_json_text and "abc123sessionidval" not in raw_json_text
      and "cred_enc" in raw_json_text and '"cred":' not in raw_json_text)

pub = storage.list_accounts_public()
check("public_view_has_no_cred", all("cred" not in x and "cred_enc" not in x and x.get("cred_summary") for x in pub))

# 3. 无效凭据的只读 probe（真实请求，不触发签到写操作）：验证适配器健壮性（不崩溃、格式合法）
proxy_empty = ""
for key in ("workbuddy", "teleagent", "raccoon", "loomy", "astudio", "trae", "qoder", "minimax", "huawei", "zhipu", "dumate"):
    ad = get_adapter(key)
    cred = {}
    # 构造语法合法但服务端无效的假凭据
    dummy = {
        "workbuddy": {"access_token": "invalid_wb_tok_0000000000000000", "variant": "cn"},
        "teleagent": {"token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlYWJjZGVmIn0.invalid_sig_aaaaaaaaaaaa"},
        "raccoon": {"token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlMTIzNDU2In0.invalid_sig_bbbbbbbbbbbb"},
        "loomy": {"token": "invalid_loomy_token_123456"},
        "astudio": {"cookie": "ssoSessionId=fakesso123; account_id=fakeacc1; token=faketok1"},
        "trae": {"token": "eyJhbGciOiJIUzI1NiJ9.eyJ1aWQiOiJmYWtlMTIzIn0.invalidsig_cccccccccc", "region": "cn"},
        "qoder": {"token": "dt-invalid_probe_123456789"},
        "minimax": {"token": "invalid_minimax_token_123456", "userId": "12345"},
        "huawei": {"cookie": "devclouddevuibjJ_SESSION_ID=invalid_sess; devclouddevuibjtcftk=invalid_cftk"},
        "zhipu": {"cookie": "chatglm_refresh_token=invalid_zhipu_rt"},
        "dumate": {"cookie": "BDUSS=invalid_bduss_123456; bce-user-info=invalidbce"},
    }[key]
    ctx = {
        "proxy": "", "account_id": "", "doubao_show_browser": False,
        "save_cred": lambda nc: None,
        "open_doubao_session": browser_mgr.open_doubao_session,
    }
    try:
        r = ad.probe(dummy, ctx)
        ok = isinstance(r, dict) and r.get("status") in ("success", "already", "fail", "wait") and isinstance(r.get("message"), str)
        # 铁律：无效假凭据绝不能报签到成功或今日已签！
        not_false_success = r.get("status") not in ("success", "already")
        check(f"live_probe_shape_{key}", ok and not_false_success,
              f"status={r.get('status')} auth_failed={r.get('auth_failed')} msg={r.get('message', '')[:80]}")
    except Exception as e:
        check(f"live_probe_shape_{key}", False, f"exception {type(e).__name__}: {e}")

# 4. 本地 HTTP 服务安全与接口测试
srv = api_server.LocalServer().start()
try:
    # 4.1 无 token 访问 /api/state 必须 401
    try:
        with urllib.request.urlopen(srv.url + "api/state", timeout=5) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    check("api_no_token_rejected_401", code == 401, f"HTTP {code}")

    # 4.2 非法 Host 头必须 403（DNS rebinding 防护）
    req = urllib.request.Request(srv.url + "api/state", headers={"X-Auth-Token": api_server.TOKEN, "Host": "evil.example.com"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    check("api_bad_host_rejected_403", code == 403, f"HTTP {code}")

    # 4.3 恶意 Origin 头必须 403
    req = urllib.request.Request(srv.url + "api/state", headers={"X-Auth-Token": api_server.TOKEN, "Origin": "https://evil.example"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    check("api_bad_origin_rejected_403", code == 403, f"HTTP {code}")

    # 4.4 正确 token 取 /api/state
    def auth_get(path):
        req = urllib.request.Request(srv.url.rstrip("/") + path, headers={"X-Auth-Token": api_server.TOKEN})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GET {path} -> HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:300]}") from e

    def auth_post(path, body):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(srv.url.rstrip("/") + path, data=data, method="POST",
                                     headers={"X-Auth-Token": api_server.TOKEN, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"POST {path} -> HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:300]}") from e

    st = auth_get("/api/state")
    check("api_state_ok_12_platforms", st.get("ok") and len(st.get("platforms", [])) == 12, f"platforms={len(st.get('platforms', []))}")
    check("api_state_accounts_public_safe", all("cred" not in a for a in st.get("accounts", [])))

    # 4.5 首页 HTML 自动注入 token，且 meta 读取正确
    with urllib.request.urlopen(srv.url, timeout=5) as r:
        html = r.read().decode("utf-8")
    check("index_injects_token", api_server.TOKEN in html and 'name="sh-token"' in html)

    # 4.6 静态资源 MIME
    with urllib.request.urlopen(srv.url + "app.js", timeout=5) as r:
        js_body = r.read()
    check("static_appjs_served", len(js_body) > 10000, f"{len(js_body)} bytes")

    # 4.7 目录穿越与敏感文件防护（用原始 socket 请求行避免客户端规范化 ..）
    import http.client
    u = urllib.parse.urlparse(srv.url)
    for raw_path, hdrs, label in (
        (f"/api/../../accounts.json", {}, "traversal_no_token"),
        (f"/api/../../accounts.json", {"X-Auth-Token": api_server.TOKEN}, "traversal_with_token_api"),
        (f"/accounts.json", {}, "direct_accounts_json"),
        (f"/{urllib.parse.quote('../accounts.json')}", {}, "urlenc_traversal"),
    ):
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
        c.request("GET", raw_path, headers=hdrs)
        resp = c.getresponse()
        body = resp.read().decode("utf-8", "ignore")
        c.close()
        leak = "cred_enc" in body or "tok_wb_test" in body
        check(f"no_leak_{label}", not leak and resp.status in (401, 403, 404),
              f"HTTP {resp.status}, leak={leak}")

    # 4.8 匿名连通性自检（12 平台）：确定性覆盖「后台自检正在跑 + 立即手动强制自检」并发竞态
    with browser_mgr._CONNECTIVITY_LOCK:
        browser_mgr._CONNECTIVITY_CACHE["ts"] = 0
        browser_mgr._CONNECTIVITY_CACHE["data"] = {}
    _ = auth_get("/api/state")  # 触发后台单飞自检（_CONNECTIVITY_RUNNING 置 True）
    cres = auth_post("/api/connectivity", {})  # 紧接着手动强制自检（必须复用等待而非 500）
    conn = cres.get("connectivity", {})
    expected_keys = {p["key"] for p in PLATFORMS}
    ok_conn = sum(1 for v in conn.values() if isinstance(v, dict) and v.get("reachable"))
    check("connectivity_12_checked", len(conn) == 12 and set(conn.keys()) == expected_keys,
          f"{ok_conn}/12 reachable (含并发强制自检复用验证); " + ", ".join(f"{k}:{'OK' if v['reachable'] else 'X'}" for k, v in sorted(conn.items())))

    # 4.9 取消运行中的 probe 流程（避免多账号全跑慢接口）
    rrun = auth_post("/api/signin/run", {"mode": "probe", "account_ids": [saved_ids[0]]})
    check("api_signin_run_started", rrun.get("ok") is True, rrun.get("message"))
    for _ in range(40):
        st = auth_get("/api/state")
        if not st["run"]["running"]:
            break
        time.sleep(0.5)
    check("single_account_probe_completed", not st["run"]["running"], json.dumps(st["run"].get("items", {}), ensure_ascii=False)[:200])
except Exception as e:
    import traceback
    check("smoke_unexpected_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-600:]}")
finally:
    srv.stop()

# 4.10 WorkBuddy 二维码显示修复回归（纯本地 mock/进程隔离，不开浏览器、不碰用户默认互斥锁）
try:
    # 启动参数：默认禁用 QUIC；可见窗口携带窗口尺寸
    a_def, _ = browser_mgr._launch_args("")
    a_vis, _ = browser_mgr._launch_args("", 1080, 880)
    check("wb_qr_launch_args_quic_and_window_size",
          "--disable-quic" in a_def and "--disable-quic" in a_vis and "--window-size=1080,880" in a_vis,
          f"default_quic={'--disable-quic' in a_def}, vis_window_arg={[x for x in a_vis if x.startswith('--window-size')]}")

    # _open_visible_ctx 必须使用 no_viewport=True + ignore --no-sandbox，严禁固定 viewport 仿真
    captured_kw = {}
    init_scripts = []

    class _FakeChromium:
        def launch_persistent_context(self, **kw):
            captured_kw.update(kw)
            return type("FakeCtx", (), {"add_init_script": lambda self, s: init_scripts.append(s)})()

    fake_pw = type("FakePW", (), {"chromium": _FakeChromium()})()
    prof_dir = DATA / "mock_prof_qr_unit"
    browser_mgr._open_visible_ctx(fake_pw, prof_dir)
    shutil.rmtree(prof_dir, ignore_errors=True)
    check("wb_qr_open_visible_ctx_no_viewport_no_sandbox",
          captured_kw.get("no_viewport") is True and "viewport" not in captured_kw
          and captured_kw.get("ignore_default_args") == ["--no-sandbox"]
          and "--disable-quic" in captured_kw.get("args", [])
          and "user_agent" not in captured_kw
          and len(init_scripts) == 0
          and len([a for a in captured_kw.get("args", []) if a.startswith("--disable-features=")]) == 1
          and "ThirdPartyStoragePartitioning" in " ".join(captured_kw.get("args", [])),
          f"no_viewport={captured_kw.get('no_viewport')}, has_viewport={'viewport' in captured_kw}, ignore={captured_kw.get('ignore_default_args')}, clean_ua={'user_agent' not in captured_kw}, init_scripts={len(init_scripts)}")

    # _wb_qr_dom_state 状态判定（兼容 OOPIF 其它 frame 异常、未加载完成、已加载、页面已关闭）
    class _Fr:
        def __init__(self, val=None, raise_exc=False):
            self.val, self.raise_exc = val, raise_exc
        def evaluate(self, _js):
            if self.raise_exc:
                raise RuntimeError("detached frame")
            return self.val

    class _Pg:
        def __init__(self, frames, closed=False):
            self.frames, self._closed = frames, closed
        def is_closed(self):
            return self._closed

    js_wechat_loading = {"count": 5, "shownCount": 1, "best": {"complete": False, "nw": 0, "w": 200}}
    js_wechat_ready = {"count": 5, "shownCount": 1, "best": {"complete": True, "nw": 470, "w": 200}}
    s_loading = browser_mgr._wb_qr_dom_state(_Pg([_Fr(raise_exc=True), _Fr(None), _Fr(js_wechat_loading)]))
    s_ready = browser_mgr._wb_qr_dom_state(_Pg([_Fr(None), _Fr(js_wechat_ready)]))
    s_closed = browser_mgr._wb_qr_dom_state(_Pg([], closed=True))
    check("wb_qr_dom_state_oopif_safe_and_accurate",
          s_loading["ready"] is False and s_loading["shown"] == 1 and s_ready["ready"] is True and s_closed["closed"] is True,
          f"loading={s_loading}, ready={s_ready}, closed={s_closed.get('closed')}")

    # _wb_oauth_flow 自愈状态机：二维码卡住自动刷新(最多2次)；出码后提示扫码；切手机号 tab 绝不刷新
    import types as _types
    def _simulate_wb_flow(wechat_state_getter, duration_sec=60):
        fake_clock = {"t": 1000.0}
        reload_calls = []
        seen_messages = []

        class _FakeCancel:
            def is_set(self):
                return (fake_clock["t"] - 1000.0) >= duration_sec
            def wait(self, s):
                fake_clock["t"] += float(s)

        class _FakePage:
            is_closed = staticmethod(lambda: False)
            def goto(self, *_a, **_k):
                return None
            def reload(self, *_a, **_k):
                reload_calls.append(fake_clock["t"])
            @property
            def frames(self):
                st = wechat_state_getter(fake_clock["t"] - 1000.0)
                if st is None:
                    return [_Fr(None)]
                return [_Fr(st)]

        fake_ctx = object()

        class _PWCM:
            def __enter__(self):
                return object()
            def __exit__(self, *a):
                return None

        orig_pw = browser_mgr.sync_playwright
        orig_open = browser_mgr._open_visible_ctx
        orig_first = browser_mgr._first_alive_page
        orig_http = browser_mgr.http_call
        orig_cleanup = browser_mgr._cleanup_profile
        orig_time_mod = browser_mgr.time
        orig_set_job = browser_mgr._set_job
        import uuid as _uuid
        jid_sim = _uuid.uuid4().hex[:12]
        browser_mgr._JOBS[jid_sim] = {"id": jid_sim, "status": "running", "message": "", "platform": "workbuddy", "variant": "cn"}
        try:
            browser_mgr.sync_playwright = lambda: _PWCM()
            browser_mgr._open_visible_ctx = lambda pw, prof, proxy="": fake_ctx
            browser_mgr._first_alive_page = lambda ctx: _FakePage()
            def _mock_http(method, url, *a, **k):
                if "/v2/plugin/auth/state" in str(url):
                    return (200, '{"code":0,"data":{"state":"sim-state-abc123","authUrl":"https://www.codebuddy.cn/login/?platform=workbuddy&state=sim-state-abc123"}}', {})
                return (200, '{"code":11217,"msg":"waiting"}', {})
            browser_mgr.http_call = _mock_http
            browser_mgr._cleanup_profile = lambda *a, **k: None
            browser_mgr.time = _types.SimpleNamespace(time=lambda: fake_clock["t"], sleep=lambda s: None)

            def _wrap_set_job(job_id, **patch):
                if patch.get("message"):
                    seen_messages.append(str(patch["message"]))
                return orig_set_job(job_id, **patch)
            browser_mgr._set_job = _wrap_set_job

            cancel_ev = _FakeCancel()
            job = browser_mgr._JOBS[jid_sim]
            job["_cancel"] = cancel_ev
            browser_mgr._wb_oauth_flow(job, "cn", "", cancel_ev, None, Path("dummy_prof"))
        finally:
            browser_mgr.sync_playwright = orig_pw
            browser_mgr._open_visible_ctx = orig_open
            browser_mgr._first_alive_page = orig_first
            browser_mgr.http_call = orig_http
            browser_mgr._cleanup_profile = orig_cleanup
            browser_mgr.time = orig_time_mod
            browser_mgr._set_job = orig_set_job
            browser_mgr._JOBS.pop(jid_sim, None)
        qr_ready_msg = next((m for m in seen_messages if "二维码已加载完成" in m), "")
        return len(reload_calls), qr_ready_msg

    # 场景1：前 20 秒二维码图片一直卡住(complete=False)，20 秒后恢复加载成功 -> 至少自动刷新 1 次，过程消息出现 ready 提示扫码
    rc_stuck, msg_stuck = _simulate_wb_flow(
        lambda t: js_wechat_ready if t >= 20 else js_wechat_loading, duration_sec=45)
    # 场景2：用户立即切到手机号登录面板(二维码 img 不显示 shownCount=0)，跑满 120 秒 -> 绝不可刷新页面
    rc_phone, msg_phone = _simulate_wb_flow(
        lambda t: {"count": 5, "shownCount": 0, "best": None}, duration_sec=120)
    check("wb_qr_oauth_self_heal_and_phone_tab_no_disturb",
          rc_stuck >= 1 and "二维码已加载完成" in msg_stuck and rc_phone == 0,
          f"stuck_reload_count={rc_stuck}, msg_stuck='{msg_stuck}'; phone_tab_reload_count={rc_phone}")

    # 互斥锁隔离：测试进程持有测试默认锁时，_acquire_single_instance 默认名返回 False，自定义 SIGNINHUB_MUTEX_NAME 返回 True
    import app as _app_mod
    import time as _time_real
    _test_mutex_name = f"Local\\SigninHubSmokeTest_{os.getpid()}_Default"
    _child_code = (
        "import ctypes,time,sys; "
        "h=ctypes.windll.kernel32.CreateMutexW(None,False,sys.argv[1]); "
        "print('locked',flush=True); time.sleep(30)"
    )
    _p_child = subprocess.Popen([sys.executable, "-c", _child_code, _test_mutex_name],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(DESKTOP / "build"))
    _env_saved = os.environ.get("SIGNINHUB_MUTEX_NAME")
    _orig_mname = _app_mod.MUTEX_NAME
    try:
        line = _p_child.stdout.readline().strip() if _p_child.stdout else ""
        _time_real.sleep(0.2)
        _app_mod.MUTEX_NAME = _test_mutex_name
        os.environ.pop("SIGNINHUB_MUTEX_NAME", None)
        acq_default = _app_mod._acquire_single_instance()
        if _app_mod._MUTEX_HANDLE:
            ctypes.windll.kernel32.CloseHandle(_app_mod._MUTEX_HANDLE)
            _app_mod._MUTEX_HANDLE = None
        os.environ["SIGNINHUB_MUTEX_NAME"] = f"Local\\SigninHubSmokeTest_{os.getpid()}_Custom"
        acq_custom = _app_mod._acquire_single_instance()
        if _app_mod._MUTEX_HANDLE:
            ctypes.windll.kernel32.CloseHandle(_app_mod._MUTEX_HANDLE)
            _app_mod._MUTEX_HANDLE = None
        check("app_custom_mutex_coexist_with_existing_default",
              line == "locked" and acq_default is False and acq_custom is True,
              f"child_locked={line}, default_acq={acq_default}, custom_acq={acq_custom}")
    finally:
        _app_mod.MUTEX_NAME = _orig_mname
        _app_mod._MUTEX_HANDLE = None
        if _env_saved is None:
            os.environ.pop("SIGNINHUB_MUTEX_NAME", None)
        else:
            os.environ["SIGNINHUB_MUTEX_NAME"] = _env_saved
        _p_child.terminate()
        try:
            _p_child.wait(timeout=5)
        except Exception:
            pass
except Exception as e:
    import traceback
    check("wb_qr_unit_regression_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-500:]}")

# 4.5 豆包及 7 家 Cookie 平台网页登录抓取回归（修复裸域名 ctx.cookies(['doubao.com']) 抛 Invalid URL 与 doubao 未进保存分支缺陷）
try:
    import base64 as _b64
    import threading
    import uuid as _uuid
    import dpapi as _dpapi

    def _b64u(obj):
        return _b64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode().rstrip("=")

    class _StrictCookieCtx:
        """严格模拟 Playwright BrowserContext.cookies：urls 里出现无协议头的裸域名直接抛 Invalid URL。"""
        def __init__(self, raw_cookies, page):
            self._raw = raw_cookies
            self.pages = [page]
            self.cookie_calls = []

        def cookies(self, urls=None):
            self.cookie_calls.append(urls)
            if urls:
                for u in urls:
                    if "://" not in u:
                        raise RuntimeError("BrowserContext.cookies: Invalid URL")
            return list(self._raw)

        def close(self):
            pass

    class _FakeLoginPage:
        def __init__(self, url="https://www.doubao.com/chat/", is_login=False):
            self.url = url
            self._is_login = is_login

        def is_closed(self):
            return False

        def evaluate(self, script, *a):
            s = str(script)
            if "localStorage" in s:
                return {}
            if "使用豆包或飞书账号登录" in s:
                return self._is_login
            return False

    def _ck_list(cookie_pairs, domain):
        return [{"name": k, "value": v, "domain": domain, "path": "/", "expires": -1,
                 "httpOnly": False, "secure": True, "sameSite": "Lax"} for k, v in cookie_pairs]

    # Check A：_all_cookies_str 不再把裸域名传给 ctx.cookies，且域名边界精确（防 evil-doubao.com 混入）
    _raw_ck = (
        _ck_list([("sessionid", "SESS_MAIN_123456"), ("ttwid", "TTWID_1")], ".doubao.com")
        + _ck_list([("sid_tt", "SID_SUB_123456")], "www.doubao.com")
        + _ck_list([("passport_only", "PPO_999")], "accounts.doubao.com")
        + _ck_list([("evil_cookie", "EVIL1")], ".evil-doubao.com")
        + _ck_list([("not_domain_cookie", "EVIL2")], ".notdoubao.com")
        + _ck_list([("byte_cookie", "BDEVIL")], ".bytedance.com")
    )
    _pg_blank = _FakeLoginPage("https://www.doubao.com/chat/", is_login=False)
    _fctx = _StrictCookieCtx(_raw_ck, _pg_blank)
    _s_db = browser_mgr._all_cookies_str(_fctx, ("doubao.com",))
    _s_url = browser_mgr._all_cookies_str(_fctx, ("https://www.doubao.com/chat/",))
    _m_db = browser_mgr.parse_cookie(_s_db)
    _m_url = browser_mgr.parse_cookie(_s_url)
    check(
        "cookie_all_str_no_bare_url_and_boundary_safe",
        all(c is None for c in _fctx.cookie_calls)
        and _m_db.get("sessionid") == "SESS_MAIN_123456"
        and _m_db.get("sid_tt") == "SID_SUB_123456"
        and _m_db.get("passport_only") == "PPO_999"
        and "evil_cookie" not in _m_db and "not_domain_cookie" not in _m_db and "byte_cookie" not in _m_db
        and _m_url.get("sessionid") == "SESS_MAIN_123456"
        and "passport_only" not in _m_url,
        f"cookies()调用参数全为None={all(c is None for c in _fctx.cookie_calls)}, doubao域名keys={sorted(_m_db.keys())}",
    )

    # Check B：8 个曾受 _all_cookies_str 影响的平台全部能通过 _try_extract_one 抓到非空凭据
    _raccoon_jwt = "eyJhbGciOiJIUzI1NiJ9." + _b64u({"sub": "u88888", "owner_type": "user"}) + ".sigpart1234567890"
    _zhipu_jwt = "eyJhbGciOiJIUzI1NiJ9." + _b64u({"uid": 101, "is_guest": False}) + ".sigpart1234567890"
    _plat_cases = [
        ("doubao", "doubao.com", ".doubao.com", [("sessionid", "sess_db_abcdef123456"), ("uid_tt", "778899")], ["cookie"]),
        ("teleagent", "ta.teleai.com.cn", ".teleai.com.cn", [("x-token", "xtok_teleagent_1234567890abcdef")], ["token"]),
        ("raccoon", "xiaohuanxiong.com", ".xiaohuanxiong.com", [("raccoon_token", _raccoon_jwt)], ["token", "cookie"]),
        ("loomy", "loomy.xunfei.cn", ".xunfei.cn", [("access_token", "loomy_at_1234567890abcdef")], ["token", "cookie"]),
        ("astudio", "agent.xfyun.cn", ".xfyun.cn", [("ssoSessionId", "sso_123456789"), ("account_id", "acc_777")], ["cookie"]),
        ("huawei", "devcloud.cn-north-4.huaweicloud.com", ".huaweicloud.com", [("devclouddevuibjJ_SESSION_ID", "hwsess123456"), ("devclouddevuibjtcftk", "cftk123456")], ["cookie"]),
        ("zhipu", "chatglm.cn", ".chatglm.cn", [("chatglm_refresh_token", _zhipu_jwt)], ["cookie"]),
        ("dumate", "console.bce.baidu.com", ".baidu.com", [("BDUSS", "BDUSS_VAL_1234567890"), ("bce-user-info", "BCEINFO_123")], ["cookie"]),
    ]
    _plat_results = {}
    for _pf, _url, _dom, _pairs, _reqs in _plat_cases:
        _fctx_p = _StrictCookieCtx(_ck_list(_pairs, _dom), _FakeLoginPage("https://" + _url + "/", is_login=False))
        try:
            _cred_p, _nh, _note = browser_mgr._try_extract_one(_pf, _fctx_p, _fctx_p.pages[0], "", force=False)
            _ok_p = bool(_cred_p) and all(_cred_p.get(k) for k in _reqs)
            _plat_results[_pf] = _ok_p
        except Exception as _ep:
            _plat_results[_pf] = f"{type(_ep).__name__}:{_ep}"
    check("cookie_8_affected_platforms_all_extract_credentials",
          all(v is True for v in _plat_results.values()),
          json.dumps(_plat_results, ensure_ascii=False))

    def _run_capture_direct(tag, is_login, force_after=None, cancel_after=None, sid_val=None):
        _sid = sid_val or ("DBSID_" + _uuid.uuid4().hex)
        _j_id = "smoke_" + _uuid.uuid4().hex[:10]
        _cev = threading.Event()
        _fev = threading.Event()
        _job = {
            "id": _j_id, "platform": "doubao", "variant": "", "account_id": "", "display_name": "",
            "status": "running", "message": "running", "started_at": int(time.time()), "finished_at": 0,
            "created_account_id": "", "_cancel": _cev, "_force": _fev,
        }
        with browser_mgr._JOBS_LOCK:
            browser_mgr._JOBS[_j_id] = _job
        _ck_c = _ck_list([("sessionid", _sid), ("sid_tt", "sid_" + _sid), ("uid_tt", "778899")], ".doubao.com")
        _ctx_c = _StrictCookieCtx(_ck_c, _FakeLoginPage("https://www.doubao.com/chat/", is_login=is_login))
        timers = []
        if force_after is not None:
            timers.append(threading.Timer(force_after, _fev.set))
        if cancel_after is not None:
            timers.append(threading.Timer(cancel_after, _cev.set))
        for _t in timers:
            _t.start()
        try:
            browser_mgr._browser_capture_flow(_job, _ctx_c, "doubao", "", "", _cev, _fev)
            with browser_mgr._JOBS_LOCK:
                _snap = {k: v for k, v in browser_mgr._JOBS.get(_j_id, _job).items() if not k.startswith("_")}
        finally:
            for _t in timers:
                _t.cancel()
            with browser_mgr._JOBS_LOCK:
                browser_mgr._JOBS.pop(_j_id, None)
        return _snap, _sid

    # Check C：未在 verify_platforms 名单里的豆包抓到 Cookie 后必须自动保存、status=done、DPAPI 加密落盘
    _snap_c, _sid_c = _run_capture_direct("auto", is_login=False)
    _aid_c = _snap_c.get("created_account_id") or ""
    _raw_acc_file = (DATA / "accounts.json").read_text(encoding="utf-8") if (DATA / "accounts.json").exists() else ""
    _dec_ok_c = False
    try:
        _doc = json.loads((DATA / "accounts.json").read_text(encoding="utf-8"))
        for _a in _doc.get("accounts", []):
            if _a.get("id") == _aid_c:
                _plain = json.loads(_dpapi.decrypt_text(_a.get("cred_enc") or ""))
                _dec_ok_c = (_sid_c in (_plain.get("cookie") or ""))
    except Exception:
        _dec_ok_c = False
    check("doubao_capture_saves_non_verify_platform_and_dpapi_encrypts",
          _snap_c.get("status") == "done" and bool(_aid_c)
          and "Cookie 已加密保存" in str(_snap_c.get("message") or "")
          and _dec_ok_c and (_sid_c not in _raw_acc_file),
          f"status={_snap_c.get('status')}, aid={_aid_c}, msg={_snap_c.get('message')}, 解密回读匹配={_dec_ok_c}, 明文未落盘={_sid_c not in _raw_acc_file}")
    if _aid_c:
        storage.delete_account(_aid_c)

    # Check D：页面残留登录文案误判时普通轮询不硬存；用户点「立即抓取」(force) 后能强制保存并结束
    _snap_d1, _ = _run_capture_direct("no_force_islogin", is_login=True, cancel_after=2.2)
    _snap_d2, _ = _run_capture_direct("force_islogin", is_login=True, force_after=1.2)
    _aid_d2 = _snap_d2.get("created_account_id") or ""
    check("doubao_capture_force_overrides_login_text_false_positive",
          _snap_d1.get("status") == "cancelled" and not _snap_d1.get("created_account_id")
          and _snap_d2.get("status") == "done" and bool(_aid_d2)
          and "已按你的确认抓取保存" in str(_snap_d2.get("message") or ""),
          f"未强制时状态={_snap_d1.get('status')}（不硬存）, 强制后状态={_snap_d2.get('status')}, msg={_snap_d2.get('message')}")
    if _aid_d2:
        storage.delete_account(_aid_d2)

    # Check E：CDP 调试端口只在显式设置环境变量时开启（默认零调试端口暴露）
    class _DummyCtx:
        def add_init_script(self, s):
            pass

    class _FakeChromium:
        def __init__(self):
            self.kwargs = None

        def launch_persistent_context(self, **kw):
            self.kwargs = kw
            return _DummyCtx()

    class _FakePW:
        def __init__(self):
            self.chromium = _FakeChromium()

    _env_saved_cdp = os.environ.get("SIGNINHUB_CDP_PORT")
    _pw_m = _FakePW()
    _prof_tmp = TMP / "fake_prof_cdp_smoke"
    try:
        os.environ.pop("SIGNINHUB_CDP_PORT", None)
        browser_mgr._open_visible_ctx(_pw_m, _prof_tmp)
        _args_default = list(_pw_m.chromium.kwargs.get("args") or [])
        os.environ["SIGNINHUB_CDP_PORT"] = "auto"
        browser_mgr._open_visible_ctx(_pw_m, _prof_tmp)
        _args_auto = list(_pw_m.chromium.kwargs.get("args") or [])
        os.environ["SIGNINHUB_CDP_PORT"] = "99999"
        browser_mgr._open_visible_ctx(_pw_m, _prof_tmp)
        _args_invalid = list(_pw_m.chromium.kwargs.get("args") or [])
        check(
            "open_visible_ctx_cdp_port_opt_in_only",
            not any("--remote-debugging-port" in a for a in _args_default)
            and "--remote-debugging-port=0" in _args_auto
            and not any("--remote-debugging-port" in a for a in _args_invalid)
            and _pw_m.chromium.kwargs.get("no_viewport") is True
            and _pw_m.chromium.kwargs.get("ignore_default_args") == ["--no-sandbox"],
            f"默认无端口={not any('--remote-debugging-port' in a for a in _args_default)}, auto含port=0={'--remote-debugging-port=0' in _args_auto}",
        )
    finally:
        if _env_saved_cdp is None:
            os.environ.pop("SIGNINHUB_CDP_PORT", None)
        else:
            os.environ["SIGNINHUB_CDP_PORT"] = _env_saved_cdp
except Exception as e:
    import traceback
    check("doubao_cookie_login_unit_regression_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-500:]}")

# 4.Z AgentHub 改名、数据目录迁移、开机自启迁移、卡片主题白名单与微信悬停卡测试
try:
    import config as _cfg
    import scheduler as _sch
    from unittest import mock as _mock

    real_la = Path(os.environ.get("LOCALAPPDATA") or str(Path.home()))
    real_legacy_acc = real_la / "SigninHub" / "accounts.json"
    real_legacy_mtime_before = real_legacy_acc.stat().st_mtime if real_legacy_acc.exists() else None
    real_agenthub_existed_before = (real_la / "AgentHub").exists()

    # A. 品牌常量与路径默认目录名
    check("agenthub_brand_constants",
          _cfg.APP_NAME == "AgentHub" and _cfg.APP_TITLE == "AgentHub · 每日签到中心"
          and getattr(_cfg, "LEGACY_APP_NAME", "") == "SigninHub"
          and "agenthub" in _cfg.APP_VERSION.lower(),
          f"APP_NAME={_cfg.APP_NAME}, APP_TITLE={_cfg.APP_TITLE}, APP_VERSION={_cfg.APP_VERSION}")
    check("agenthub_card_layout_default_A", _cfg.DEFAULT_SETTINGS.get("card_layout") == "A",
          f"default card_layout={_cfg.DEFAULT_SETTINGS.get('card_layout')}")

    # B. card_layout 白名单、持久化、脏值回退（当前隔离 DATA 目录）
    _cfg.save_settings({"card_layout": "E"})
    s_e1 = _cfg.save_settings({"parallel": 3})  # 局部保存其他设置不应丢失 card_layout
    ok_persist = s_e1.get("card_layout") == "E" and _cfg.load_settings().get("card_layout") == "E"
    for _lv in ("A", "C", "D", "E"):
        _cfg.save_settings({"card_layout": _lv})
        if _cfg.load_settings().get("card_layout") != _lv:
            ok_persist = False
    _cfg.save_settings({"card_layout": "Z"})
    bad_post_ret = _cfg.load_settings().get("card_layout") == "A"
    # 直接篡改磁盘 JSON 为 B（Demo 有 B 但正式仅 A/C/D/E）
    _sp = _cfg.settings_path()
    _raw = json.loads(_sp.read_text(encoding="utf-8"))
    _raw["card_layout"] = "B"
    _sp.write_text(json.dumps(_raw, ensure_ascii=False), encoding="utf-8")
    bad_disk_fallback = _cfg.load_settings().get("card_layout") == "A"
    _cfg.save_settings({"card_layout": "A"})
    check("agenthub_card_layout_whitelist_and_persist", ok_persist and bad_post_ret and bad_disk_fallback,
          f"persist4={ok_persist}, post_Z->A={bad_post_ret}, disk_B->A={bad_disk_fallback}")

    # C. 假 LOCALAPPDATA 子进程端到端迁移与防复活测试（绝不触碰真实用户目录与真实注册表）
    import winreg as _winreg

    def _reg_snapshot():
        try:
            with _winreg.OpenKey(_winreg.HKEY_CURRENT_USER, r"Software\AgentHub", 0, _winreg.KEY_READ) as k:
                out = {}
                i = 0
                while True:
                    try:
                        out[i] = _winreg.EnumValue(k, i)
                        i += 1
                    except OSError:
                        break
                return out
        except OSError:
            return None

    real_reg_before = _reg_snapshot()
    real_agent_dir_before = sorted(
        str(p.relative_to(real_la / "AgentHub")) for p in (real_la / "AgentHub").rglob("*")
    ) if (real_la / "AgentHub").exists() else None

    def _make_hist_db(db_path, rows):
        import sqlite3 as _sq
        conn = _sq.connect(str(db_path))
        try:
            conn.execute("CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT, status TEXT)")
            for i in range(rows):
                conn.execute("INSERT INTO history(account_id, status) VALUES (?, ?)", (f"acc_{i}", "success"))
            conn.commit()
        finally:
            conn.close()

    child_code = (
        "import sys, json, sqlite3; sys.path.insert(0, sys.argv[1]); import config as c; "
        "d = c.data_dir(); fp = d / 'accounts.json'; "
        "accs = json.loads(fp.read_text(encoding='utf-8')).get('accounts', []) if fp.is_file() else []; "
        "conn = sqlite3.connect(str(d / 'history.db')); "
        "hc = conn.execute('SELECT COUNT(*) FROM history').fetchone()[0] if conn.execute(\"SELECT name FROM sqlite_master WHERE type='table' AND name='history'\").fetchone() else 0; "
        "conn.close(); "
        "print(json.dumps({'dir': str(d), 'layout': c.load_settings().get('card_layout'), 'acc_count': len(accs), 'hist_count': hc}, ensure_ascii=False))"
    )

    def _run_child_data_dir(la_dir):
        la_dir = Path(la_dir)
        env_c = dict(os.environ)
        env_c["LOCALAPPDATA"] = str(la_dir)
        env_c["APPDATA"] = str(la_dir / "Roaming")
        env_c.pop("SIGNINHUB_DATA", None)
        env_c.pop("AGENTHUB_DATA", None)
        env_c.pop("SIGNINHUB_DISABLE_MIGRATION", None)
        env_c["PYTHONUTF8"] = "1"
        env_c["PYTHONDONTWRITEBYTECODE"] = "1"
        p_c = subprocess.run([sys.executable, "-c", child_code, str(DESKTOP / "src")],
                             capture_output=True, text=True, timeout=30, env=env_c)
        if p_c.returncode != 0:
            raise RuntimeError(f"child rc={p_c.returncode}: {p_c.stderr[-300:]}")
        return json.loads(p_c.stdout.strip().splitlines()[-1])

    _EXT_FN = _cfg._EXTERNAL_STATE_FILENAME

    # C1: 全新机器无旧目录 → 干净初始化、外部标记落在 AgentHub 之外；之后再出现旧目录也不会半路偷灌
    sb1 = DESKTOP / "build" / "test_mig_fake_la_c1"
    shutil.rmtree(sb1, ignore_errors=True)
    (sb1 / "Roaming").mkdir(parents=True, exist_ok=True)
    r_c1 = _run_child_data_dir(sb1)
    ag1 = sb1 / "AgentHub"
    ext1_fp = sb1 / _EXT_FN
    ext1 = json.loads(ext1_fp.read_text(encoding="utf-8")) if ext1_fp.is_file() else {}
    c1_first_ok = (
        r_c1["dir"] == str(ag1) and r_c1["acc_count"] == 0 and r_c1["hist_count"] == 0
        and not (ag1 / "accounts.json").exists()
        and ext1.get("initialized") is True and ext1_fp.parent == sb1
        and not (ag1 / _cfg.MIGRATION_MARKER).exists()
    )
    (sb1 / "SigninHub").mkdir(parents=True, exist_ok=True)
    (sb1 / "SigninHub" / "accounts.json").write_text('{"accounts":[{"id":"late1"}]}', encoding="utf-8")
    r_c1_late = _run_child_data_dir(sb1)
    c1_ok = c1_first_ok and r_c1_late["acc_count"] == 0 and not (ag1 / "accounts.json").exists()

    # C2: 从未运行过 AgentHub 的老用户机器首次升级到 .7（AgentHub 目录尚不存在）→ 一次性继承账号/设置/历史，且不复制缓存、不产生 .migrating
    sb2 = DESKTOP / "build" / "test_mig_fake_la_c2"
    shutil.rmtree(sb2, ignore_errors=True)
    legacy_fake = sb2 / "SigninHub"
    (sb2 / "Roaming").mkdir(parents=True, exist_ok=True)
    (legacy_fake / "browser_profiles" / "doubao_u1").mkdir(parents=True, exist_ok=True)
    (legacy_fake / "login_profiles" / "login_tmp").mkdir(parents=True, exist_ok=True)
    acc_payload = json.dumps({"accounts": [{"id": "mig_acc_1", "platform": "workbuddy", "name": "迁移测试号"}]}, ensure_ascii=False)
    (legacy_fake / "accounts.json").write_text(acc_payload, encoding="utf-8")
    (legacy_fake / "settings.json").write_text(json.dumps({"theme": "light", "card_layout": "E"}), encoding="utf-8")
    _make_hist_db(legacy_fake / "history.db", 2)
    (legacy_fake / "browser_profiles" / "doubao_u1" / "Cookies").write_bytes(b"fake-cookie-cache")
    (legacy_fake / "login_profiles" / "login_tmp" / "tmp.txt").write_text("tmp", encoding="utf-8")

    r_c2 = _run_child_data_dir(sb2)
    agent_fake = sb2 / "AgentHub"
    ext2 = json.loads((sb2 / _EXT_FN).read_text(encoding="utf-8"))
    no_migrating_files = not any(p.name.endswith(".migrating") for p in agent_fake.rglob("*"))
    c2_ok = (
        r_c2["dir"] == str(agent_fake)
        and r_c2["acc_count"] == 1 and r_c2["hist_count"] == 2
        and (agent_fake / "accounts.json").read_text(encoding="utf-8") == acc_payload
        and r_c2["layout"] == "E"
        and not (agent_fake / "browser_profiles" / "doubao_u1" / "Cookies").exists()
        and not (agent_fake / "login_profiles" / "login_tmp").exists()
        and (agent_fake / _cfg.MIGRATION_MARKER).is_file()
        and ext2.get("initialized") is True and ext2.get("legacy_migration_done") is True
        and no_migrating_files
        and (legacy_fake / "accounts.json").read_text(encoding="utf-8") == acc_payload
    )

    # C3: 再次启动幂等，不覆盖用户在 AgentHub 中已修改的数据
    (agent_fake / "accounts.json").write_text('{"new_user_edit": true, "accounts": []}', encoding="utf-8")
    (agent_fake / "settings.json").write_text('{"card_layout": "D"}', encoding="utf-8")
    r_c3 = _run_child_data_dir(sb2)
    c3_ok = (
        json.loads((agent_fake / "accounts.json").read_text(encoding="utf-8"))["new_user_edit"] is True
        and r_c3["layout"] == "D"
    )

    # C4: 目标已有 accounts.json 时纯函数也不覆盖
    tgt_only = sb2 / "target_only"
    tgt_only.mkdir(parents=True, exist_ok=True)
    (tgt_only / "accounts.json").write_text('{"keep_me": 1}', encoding="utf-8")
    st_pure = _cfg.migrate_legacy_data_dir(legacy_dir=legacy_fake, target_dir=tgt_only)
    c4_ok = json.loads((tgt_only / "accounts.json").read_text(encoding="utf-8")) == {"keep_me": 1}

    # C5: 用户反馈核心场景——先正常从 SigninHub 迁入数据，之后用户彻底删除 %LOCALAPPDATA%\AgentHub（或清空其内容只留空目录），重开绝不复活
    sb5 = DESKTOP / "build" / "test_mig_fake_la_c5"
    shutil.rmtree(sb5, ignore_errors=True)
    lg5 = sb5 / "SigninHub"
    (sb5 / "Roaming").mkdir(parents=True, exist_ok=True)
    lg5.mkdir(parents=True, exist_ok=True)
    (lg5 / "accounts.json").write_text('{"accounts":[{"id":"real_old_1","platform":"doubao"}]}', encoding="utf-8")
    _make_hist_db(lg5 / "history.db", 3)
    r_c5_a = _run_child_data_dir(sb5)
    ag5 = sb5 / "AgentHub"
    # 情况 A：用户把整个 AgentHub 文件夹删掉
    shutil.rmtree(ag5)
    ext_after_del_exists = (sb5 / _EXT_FN).is_file()
    r_c5_b = _run_child_data_dir(sb5)
    # 情况 B：用户手动把 AgentHub 里的东西清空但保留空壳目录，或再次删掉重开
    (ag5 / "accounts.json").write_text('{"accounts":[{"id":"tmp_again"}]}', encoding="utf-8")
    for _item in list(ag5.iterdir()):
        if _item.is_dir():
            shutil.rmtree(_item, ignore_errors=True)
        else:
            _item.unlink(missing_ok=True)
    r_c5_c = _run_child_data_dir(sb5)
    c5_ok = (
        r_c5_a["acc_count"] == 1 and r_c5_a["hist_count"] == 3
        and ext_after_del_exists
        and r_c5_b["dir"] == str(ag5) and r_c5_b["acc_count"] == 0 and r_c5_b["hist_count"] == 0 and not (ag5 / "accounts.json").exists()
        and r_c5_c["acc_count"] == 0 and r_c5_c["hist_count"] == 0
        and (lg5 / "accounts.json").is_file()  # 旧目录原样保留未删
    )

    # C6: 从 .6 升级时本机 AgentHub 目录已存在（无外部标记，用户此前已清空过内容），首次启动 .7 也不得再从 SigninHub 偷灌一次
    sb6 = DESKTOP / "build" / "test_mig_fake_la_c6"
    shutil.rmtree(sb6, ignore_errors=True)
    (sb6 / "SigninHub").mkdir(parents=True, exist_ok=True)
    (sb6 / "Roaming").mkdir(parents=True, exist_ok=True)
    (sb6 / "AgentHub").mkdir(parents=True, exist_ok=True)
    (sb6 / "SigninHub" / "accounts.json").write_text('{"accounts":[{"id":"legacy_old"}]}', encoding="utf-8")
    _make_hist_db(sb6 / "AgentHub" / "history.db", 0)
    r_c6 = _run_child_data_dir(sb6)
    c6_ok = (
        r_c6["acc_count"] == 0 and r_c6["hist_count"] == 0 and not (sb6 / "AgentHub" / "accounts.json").exists()
        and (sb6 / _EXT_FN).is_file()
    )

    real_legacy_mtime_after = real_legacy_acc.stat().st_mtime if real_legacy_acc.exists() else None
    real_agent_dir_after = sorted(
        str(p.relative_to(real_la / "AgentHub")) for p in (real_la / "AgentHub").rglob("*")
    ) if (real_la / "AgentHub").exists() else None
    real_untouched = (
        (real_legacy_mtime_before == real_legacy_mtime_after)
        and real_agent_dir_before == real_agent_dir_after
        and real_reg_before == _reg_snapshot()
    )
    check("legacy_signinhub_to_agenthub_migration_isolated",
          c1_ok and c2_ok and c3_ok and c4_ok and c5_ok and c6_ok and real_untouched,
          f"fresh_no_late_import={c1_ok}, first_migrate_clean_no_cache={c2_ok}, idempotent={c3_ok}, no_overwrite={c4_ok}, delete_no_resurrect={c5_ok}, preexisting_dir_no_reimport={c6_ok}, real_untouched={real_untouched}")
    for _sbx in (sb1, sb2, sb5, sb6):
        shutil.rmtree(_sbx, ignore_errors=True)

    # D. 开机自启键改名 + 旧键迁移（FakeWinreg 内存模拟，绝不写真实注册表）
    class _FakeK:
        def __init__(self, store):
            self.store = store
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    class _FakeWinreg:
        HKEY_CURRENT_USER = 1
        KEY_READ = 1
        KEY_SET_VALUE = 2
        REG_SZ = 1
        def __init__(self):
            self.store = {}
        def OpenKey(self, root, path, reserved=0, access=0):
            return _FakeK(self.store)
        def CreateKeyEx(self, root, path, reserved=0, access=0):
            return _FakeK(self.store)
        def QueryValueEx(self, k, name):
            if name not in k.store:
                raise FileNotFoundError(name)
            return k.store[name], 1
        def SetValueEx(self, k, name, reserved, typ, val):
            k.store[name] = val
        def DeleteValue(self, k, name):
            if name not in k.store:
                raise FileNotFoundError(name)
            del k.store[name]

    fw = _FakeWinreg()
    sch_names_ok = _sch.RUN_VALUE_NAME == "AgentHubDesktop" and getattr(_sch, "LEGACY_RUN_VALUE_NAME", "") == "SigninHubDesktop"
    # D1: 隔离数据目录时迁移函数直接跳过，不碰注册表（直接 mock 判断函数，不改动进程级 os.environ，避免并发请求写真实 settings.json）
    fw.store[_sch.LEGACY_RUN_VALUE_NAME] = r'"C:\old\SigninHub.exe" --minimized'
    with _mock.patch.object(_sch, "winreg", fw), _mock.patch.object(_sch, "_autostart_isolated", return_value=True):
        iso_skip = (_sch.migrate_legacy_autostart() is False and _sch.LEGACY_RUN_VALUE_NAME in fw.store)
    # D2: 非隔离环境 → 旧键值迁到新键并删旧键；D3 set_autostart 内的 save_settings 仍落入隔离 SIGNINHUB_DATA 目录
    with _mock.patch.object(_sch, "winreg", fw), _mock.patch.object(_sch, "_autostart_isolated", return_value=False):
        mig_ok = (_sch.migrate_legacy_autostart() is True
                  and fw.store.get(_sch.RUN_VALUE_NAME)
                  and _sch.LEGACY_RUN_VALUE_NAME not in fw.store)
        has_both_check = False
        cleared = False
        try:
            _sch.set_autostart(True)
            has_both_check = _sch.RUN_VALUE_NAME in fw.store and _sch.LEGACY_RUN_VALUE_NAME not in fw.store
            _sch.set_autostart(False)
            cleared = _sch.RUN_VALUE_NAME not in fw.store and _sch.LEGACY_RUN_VALUE_NAME not in fw.store
        finally:
            _cfg.save_settings({"auto_start": False, "card_layout": "A"})
    check("autostart_agenthub_rename_and_migration_mock",
          sch_names_ok and iso_skip and mig_ok and has_both_check and cleared,
          f"names={sch_names_ok}, iso_skip={iso_skip}, migrate={mig_ok}, set_on_no_legacy={has_both_check}, clear_both={cleared}")

    # E. HTTP 静态资源、品牌页脚、无 open-repo 外部拉起接口
    srv_b = api_server.LocalServer().start()
    try:
        for rel, min_sz in (("brand_logo.png", 5000), ("wechat_qr.png", 50000)):
            with urllib.request.urlopen(srv_b.url + rel, timeout=10) as rr:
                body_png = rr.read()
                ctype = rr.headers.get_content_type()
            check(f"static_{rel}_png_served", ctype == "image/png" and body_png[:8] == b"\x89PNG\r\n\x1a\n" and len(body_png) >= min_sz,
                  f"ctype={ctype}, bytes={len(body_png)}")

        _logo_keys = ("workbuddy", "doubao", "teleagent", "raccoon", "loomy", "astudio",
                      "trae", "qoder", "minimax", "huawei", "zhipu", "dumate")
        _logo_ok_cnt = 0
        for _lk in _logo_keys:
            with urllib.request.urlopen(srv_b.url + f"logos/{_lk}.png", timeout=10) as _rl:
                _lbody = _rl.read()
                _lct = _rl.headers.get_content_type()
            if _lct == "image/png" and _lbody[:8] == b"\x89PNG\r\n\x1a\n" and len(_lbody) >= 300:
                _logo_ok_cnt += 1
        check("static_12_official_logos_served", _logo_ok_cnt == 12, f"{_logo_ok_cnt}/12 logos PNG 200 OK")

        with urllib.request.urlopen(srv_b.url, timeout=10) as rr:
            html_b = rr.read().decode("utf-8")
            srv_hdr = rr.headers.get("Server", "")
        req_st = urllib.request.Request(srv_b.url.rstrip("/") + "/api/state", headers={"X-Auth-Token": api_server.TOKEN})
        with urllib.request.urlopen(req_st, timeout=10) as rr:
            api_srv_hdr = rr.headers.get("Server", "")
            st_json = json.loads(rr.read().decode("utf-8"))

        opts_expect = ('<option value="A">三格宫格</option>', '<option value="C">主副分层</option>',
                       '<option value="D">极简分栏</option>', '<option value="E">整齐列表</option>')
        html_ok = (
            "AgentHub" in html_b and "<title>AgentHub · 每日签到中心</title>" in html_b
            and 'src="/brand_logo.png"' in html_b and 'id="selCardScheme"' in html_b
            and all(o in html_b for o in opts_expect)
            and "主题 A ·" not in html_b and "主题A·" not in html_b and "主题 E ·" not in html_b
            and 'id="linkRepo"' not in html_b and "Ayanguser/SigninHub" not in html_b
            and "山归时有雾（仅供学习交流，非商业使用）" in html_b
            and '<span class="wechat-card-title">欢迎学习交流</span>' in html_b and "联系方式，" not in html_b and "必保" not in html_b and 'src="/wechat_qr.png"' in html_b
            and "%LOCALAPPDATA%\\AgentHub" in html_b and "%LOCALAPPDATA%\\SigninHub" not in html_b
            and st_json.get("app", {}).get("name") == "AgentHub"
            and "AgentHubLocal" in api_srv_hdr
        )
        check("index_agenthub_brand_select_footer_wechat", html_ok and "AgentHubLocal" in srv_hdr,
              f"html_ok={html_ok}, Server={api_srv_hdr}")

        with urllib.request.urlopen(srv_b.url + "app.js", timeout=10) as rr:
            js_b = rr.read().decode("utf-8")
        ra_fn = js_b[js_b.index("  function renderAccounts("):js_b.index("\n  function renderPlatforms(")]
        js_ok = ("selCardScheme" in js_b and "applyCardLayout" in js_b and "card_layout" in js_b
                 and "linkRepo" not in js_b and "/api/open-repo" not in js_b
                 and "必保" not in js_b and "/logos/" in js_b and "platLogoHtml" in js_b
                 
                 and "cred_summary" not in ra_fn and "acc-foot-meta" not in ra_fn)
        check("appjs_clean_no_linkrepo_no_credsummary", js_ok, f"js_ok={js_ok}")

        # POST /api/open-repo 已移除，返回 404（不再弹外部 GitHub 浏览器）
        try:
            rq = urllib.request.Request(srv_b.url.rstrip("/") + "/api/open-repo", data=b"{}", method="POST",
                                        headers={"X-Auth-Token": api_server.TOKEN, "Content-Type": "application/json"})
            with urllib.request.urlopen(rq, timeout=5) as rr2:
                code_or = rr2.status
        except urllib.error.HTTPError as e:
            code_or = e.code
        check("open_repo_endpoint_removed_404", code_or == 404, f"HTTP {code_or}")

        # POST /api/settings card_layout 端到端保存与脏值回退
        req_s = urllib.request.Request(srv_b.url.rstrip("/") + "/api/settings",
                                       data=json.dumps({"card_layout": "E"}).encode("utf-8"), method="POST",
                                       headers={"X-Auth-Token": api_server.TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req_s, timeout=10) as rr3:
            res_s = json.loads(rr3.read().decode("utf-8"))
        req_s2 = urllib.request.Request(srv_b.url.rstrip("/") + "/api/settings",
                                        data=json.dumps({"card_layout": "NOPE"}).encode("utf-8"), method="POST",
                                        headers={"X-Auth-Token": api_server.TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req_s2, timeout=10) as rr4:
            res_s2 = json.loads(rr4.read().decode("utf-8"))
        _cfg.save_settings({"card_layout": "A"})
        check("api_settings_card_layout_save_and_sanitize",
              res_s.get("ok") and (res_s.get("settings") or {}).get("card_layout") == "E"
              and (res_s2.get("settings") or {}).get("card_layout") == "A",
              f"save_E={res_s.get('settings', {}).get('card_layout')}, bad->A={res_s2.get('settings', {}).get('card_layout')}")
    finally:
        srv_b.stop()
        _cfg.save_settings({"card_layout": "A"})

    # E2. 体检刷新剩余额度全链路验证（mock 适配器 + 真实 HTTP /api/signin/run + 真实落盘 + 真实 Edge 浏览器 DOM）
    import secrets as _secrets
    from playwright.sync_api import sync_playwright as _sync_pw

    _orig_get_adapter = runner.get_adapter
    _FAKE = {"run_bal": 1000, "probe_bal": 2345.75, "fail_probe": False}

    class _FakeBalAdapter:
        def __init__(self, pf):
            self.pf = pf
        def run(self, cred, ctx):
            b = _FAKE["run_bal"]
            msg = f"签到成功，累计 {b} 积分" if self.pf == "dumate" else f"签到成功，今日额度 138，剩余额度 {b}"
            return {"status": "success", "message": msg, "points": 138, "balance": b, "auth_failed": False}
        def probe(self, cred, ctx):
            if _FAKE["fail_probe"]:
                return {"status": "fail", "message": "网络请求超时（模拟失败）", "points": 0, "balance": None, "auth_failed": False}
            b = _FAKE["probe_bal"]
            if self.pf == "dumate":
                msg = f"登录正常，累计 {b} 积分"
            elif self.pf == "raccoon":
                msg = f"凭据正常，当前可用 {b} 积分"
            else:
                msg = f"今日已签到（第 5 天，138 分），剩余额度 {b}"
            return {"status": "success", "message": msg, "points": 0, "balance": b, "auth_failed": False}

    _salt = _secrets.token_hex(4)
    _acc_db, _ = storage.upsert_account("doubao", "PB测试豆包", {"cookie": f"sessionid=pbtest{_salt}abcdef0123456789", "uid": f"pbuid_{_salt}_1"})
    _acc_du, _ = storage.upsert_account("dumate", "PB测试百度搭子", {"cookie": f"BDUSS=pbtest{_salt}dumatecookieabcdef", "uid": f"pbdu_{_salt}"})
    _acc_rc, _ = storage.upsert_account("raccoon", "PB测试小浣熊", {"cookie": f"token=pbtest{_salt}raccooncookieabcdef", "uid": f"pbrc_{_salt}"})
    _ids_e2 = [_acc_db["id"], _acc_du["id"], _acc_rc["id"]]
    _aid_db = _acc_db["id"]

    srv2 = api_server.LocalServer().start()
    try:
        runner.get_adapter = lambda pf: _FakeBalAdapter(pf)

        def _post_j(path, obj):
            rq = urllib.request.Request(srv2.url.rstrip("/") + path, data=json.dumps(obj).encode("utf-8"), method="POST",
                                        headers={"X-Auth-Token": api_server.TOKEN, "Content-Type": "application/json"})
            with urllib.request.urlopen(rq, timeout=20) as rr:
                return rr.status, json.loads(rr.read().decode("utf-8"))

        def _state_j():
            rq = urllib.request.Request(srv2.url.rstrip("/") + "/api/state", headers={"X-Auth-Token": api_server.TOKEN})
            with urllib.request.urlopen(rq, timeout=20) as rr:
                return json.loads(rr.read().decode("utf-8"))

        def _run_and_wait(mode, aid):
            if _state_j().get("run", {}).get("running"):
                _post_j("/api/signin/cancel", {})
                time.sleep(0.5)
            st_code, r_j = _post_j("/api/signin/run", {"mode": mode, "account_ids": [aid]})
            assert st_code == 200 and r_j.get("ok"), f"run start failed: {st_code} {r_j}"
            dl = time.time() + 20
            while time.time() < dl:
                st_j = _state_j()
                it = (st_j.get("run", {}).get("items") or {}).get(aid) or {}
                if not st_j.get("run", {}).get("running") and it.get("status") in ("success", "already", "fail"):
                    acc = next((x for x in st_j.get("accounts", []) if x["id"] == aid), {})
                    return acc, it
                time.sleep(0.15)
            raise RuntimeError(f"run timeout mode={mode} aid={aid}")

        # 1) 先签到成功（last_status=success）
        _FAKE.update(run_bal=1000, probe_bal=2345.75, fail_probe=False)
        a1, it1 = _run_and_wait("signin", _aid_db)
        hist_after_signin = len(storage.list_history(limit=2000))
        check("probe_bal_step1_signin_sets_balance",
              a1.get("last_status") == "success" and a1.get("balance") == 1000
              and a1.get("balance_source") == "signin" and (a1.get("balance_time") or 0) > 0
              and a1.get("last_balance") == 1000,
              f"bal={a1.get('balance')}, src={a1.get('balance_source')}, bt={a1.get('balance_time')}")

        # 2) 同一秒内立刻体检（旧版此处必现不更新：last_status==success + 整秒相等 + 累计文案正则失配）
        _FAKE.update(probe_bal=2345.75)
        a2, it2 = _run_and_wait("probe", _aid_db)
        check("probe_bal_step2_probe_overrides_same_second_and_success_signin",
              a2.get("probe_status") == "success" and a2.get("balance") == 2345.75
              and a2.get("balance_source") == "probe"
              and a2.get("balance_time") > a1.get("balance_time")
              and a2.get("last_balance") == 1000 and a2.get("last_status") == "success"
              and len(storage.list_history(limit=2000)) == hist_after_signin,
              f"after probe bal={a2.get('balance')}, src={a2.get('balance_source')}, bt={a2.get('balance_time')}>{a1.get('balance_time')}, last_bal={a2.get('last_balance')}")

        # 3) 体检失败不能覆盖上一次有效余额
        _FAKE["fail_probe"] = True
        a3, _ = _run_and_wait("probe", _aid_db)
        _FAKE["fail_probe"] = False
        check("probe_bal_step3_failed_probe_keeps_last_valid_balance",
              a3.get("probe_status") == "fail" and a3.get("balance") == 2345.75
              and a3.get("balance_source") == "probe" and a3.get("balance_time") == a2.get("balance_time"),
              f"fail probe bal={a3.get('balance')}, probe_status={a3.get('probe_status')}")

        # 4) 其它平台特殊文案（累计 X 积分 / 当前可用 X 积分）也按数值 balance 落盘
        _FAKE["probe_bal"] = 4567.5
        adu, _ = _run_and_wait("probe", _acc_du["id"])
        _FAKE["probe_bal"] = 321.25
        arc, _ = _run_and_wait("probe", _acc_rc["id"])
        check("probe_bal_step4_dumate_raccoon_numeric_balance_saved",
              adu.get("balance") == 4567.5 and arc.get("balance") == 321.25
              and adu.get("balance_source") == "probe" and arc.get("balance_source") == "probe",
              f"dumate={adu.get('balance')}, raccoon={arc.get('balance')}")

        # 5) 真实 Edge 浏览器渲染卡片剩余额度（A/C/D/E 四套主题全查）+ 旧数据文本回退 + 12 官方 LOGO
        _dom_checks = {}
        _pw_err = ""
        try:
            with _sync_pw() as _pw:
                try:
                    _br = _pw.chromium.launch(channel="msedge", headless=True, args=["--no-first-run", "--disable-gpu"])
                except Exception:
                    _br = _pw.chromium.launch(executable_path=browser_mgr.find_edge_exe(), headless=True, args=["--no-first-run", "--disable-gpu"])
                try:
                    _pg = _br.new_page(viewport={"width": 1440, "height": 960})
                    _js_errs = []
                    _pg.on("pageerror", lambda e: _js_errs.append(str(e)))
                    _pg.goto(srv2.url, wait_until="domcontentloaded")
                    _pg.wait_for_selector(f'#accountsGrid .acc-card[data-card="{_aid_db}"]', timeout=15000)

                    def _read_bal_tips(aid):
                        return _pg.evaluate("""(aid) => {
                            const c = document.querySelector(`#accountsGrid .acc-card[data-card="${aid}"]`);
                            if (!c) return null;
                            const n = c.querySelector('.shx-num');
                            const box = c.querySelector('[title^="余额/额度"]') || c.querySelector('.shx-cell-a, .shx-hero-c, .shx-col-d, .shx-item-e');
                            const av = c.querySelector('.plat-avatar img.plat-logo-img');
                            return {
                                num: n ? n.textContent.trim() : null,
                                tip: box ? (box.getAttribute('title') || '') : '',
                                logoOk: !!(av && av.complete && av.naturalWidth > 0 && av.getAttribute('src').startsWith('/logos/')),
                                avTextEmpty: (c.querySelector('.plat-avatar') || {textContent:'x'}).textContent.trim() === '',
                            };
                        }""", aid)

                    for _k in ("A", "C", "D", "E"):
                        _pg.select_option("#selCardScheme", _k)
                        _pg.wait_for_timeout(280)
                        _r_db = _read_bal_tips(_aid_db)
                        _r_du = _read_bal_tips(_acc_du["id"])
                        _r_rc = _read_bal_tips(_acc_rc["id"])
                        _dom_checks[f"scheme_{_k}"] = (
                            _r_db and _r_db["num"] == "2,345.75" and "来源：体检" in _r_db["tip"] and _r_db["logoOk"] and _r_db["avTextEmpty"]
                            and _r_du and _r_du["num"] == "4,567.5" and "来源：体检" in _r_du["tip"] and _r_du["logoOk"]
                            and _r_rc and _r_rc["num"] == "321.25" and "来源：体检" in _r_rc["tip"] and _r_rc["logoOk"]
                        )

                    # 旧版本遗留数据兼容（无 balance 字段、last_status=success、probe_message 为旧 BAL_RE 不识别的“当前可用”）
                    _acc_fp = config.accounts_path() if hasattr(config, "accounts_path") else (Path(os.environ["SIGNINHUB_DATA"]) / "accounts.json")
                    _doc = json.loads(_acc_fp.read_text(encoding="utf-8"))
                    for _a in _doc["accounts"]:
                        if _a["id"] == _aid_db:
                            _a.pop("balance", None)
                            _a["balance_time"] = 0
                            _a["balance_source"] = ""
                            _a["last_status"] = "success"
                            _a["last_balance"] = 1200
                            _a["last_time"] = int(time.time())
                            _a["probe_message"] = "当前可用 888.5 积分"
                            _a["probe_time"] = int(time.time())
                    _acc_fp.write_text(json.dumps(_doc, ensure_ascii=False, indent=2), encoding="utf-8")
                    _pg.select_option("#selCardScheme", "A")
                    _legacy_ok = False
                    for _ in range(30):
                        _pg.wait_for_timeout(250)
                        _rl = _read_bal_tips(_aid_db)
                        if _rl and _rl["num"] == "888.5":
                            _legacy_ok = True
                            break
                    _dom_checks["legacy_text_fallback_current_avail"] = _legacy_ok

                    # 添加弹窗平台选择器 12 个官方小 LOGO
                    _pg.click("#btnOpenAdd")
                    _pg.wait_for_selector("#accountModal:not(.hidden)", timeout=5000)
                    _picker = _pg.evaluate("""() => {
                        const imgs = Array.from(document.querySelectorAll('#platPicker .plat-pick img.plat-pick-logo'));
                        return { cnt: document.querySelectorAll('#platPicker .plat-pick').length, imgCnt: imgs.length,
                                 allLoaded: imgs.length === 12 && imgs.every(i => i.complete && i.naturalWidth > 0) };
                    }""")
                    _pg.click('#accountModal [data-close-modal="accountModal"]')
                    _dom_checks["add_picker_12_official_logos"] = (_picker["cnt"] == 12 and _picker["imgCnt"] == 12 and _picker["allLoaded"])
                    _dom_checks["no_js_pageerror"] = (len(_js_errs) == 0)
                    if _js_errs:
                        _dom_checks["js_errs"] = _js_errs[:3]
                finally:
                    _br.close()
        except Exception as _pe:
            _pw_err = f"{type(_pe).__name__}: {_pe}"
            _dom_checks["exception"] = _pw_err

        check("probe_bal_step5_real_browser_dom_A_C_D_E_and_logos",
              all(_dom_checks.get(k) for k in ("scheme_A", "scheme_C", "scheme_D", "scheme_E",
                                               "legacy_text_fallback_current_avail",
                                               "add_picker_12_official_logos", "no_js_pageerror")),
              json.dumps(_dom_checks, ensure_ascii=False)[:280])
    finally:
        runner.get_adapter = _orig_get_adapter
        srv2.stop()
        for _aid_del in _ids_e2:
            try:
                storage.delete_account(_aid_del)
            except Exception:
                pass
        _cfg.save_settings({"card_layout": "A"})

    # E3. 卡片备注（remark）后端清洗/20字上限/编辑弹窗同步/气泡抗轮询与四主题对齐
    _rm_a1, _ = storage.upsert_account("doubao", "UID rm1234", {"cookie": f"sessionid=rmk_smoke_{_secrets.token_hex(6)}", "uid": f"rm_u_{_secrets.token_hex(4)}"})
    _rm_a2, _ = storage.upsert_account("workbuddy", "WB 默认名B", {"accessToken": f"rmk_at_{_secrets.token_hex(8)}", "refreshToken": "rt", "uid": "rmwb001"})
    _rm_id1, _rm_id2 = _rm_a1["id"], _rm_a2["id"]
    srv_r = api_server.LocalServer().start()
    try:
        def _rm_post(obj):
            rq = urllib.request.Request(srv_r.url.rstrip("/") + "/api/accounts/update",
                                        data=json.dumps(obj).encode("utf-8"), method="POST",
                                        headers={"X-Auth-Token": api_server.TOKEN, "Content-Type": "application/json"})
            with urllib.request.urlopen(rq, timeout=15) as rr:
                return json.loads(rr.read().decode("utf-8"))

        def _rm_state_acc(aid):
            rq = urllib.request.Request(srv_r.url.rstrip("/") + "/api/state", headers={"X-Auth-Token": api_server.TOKEN})
            with urllib.request.urlopen(rq, timeout=15) as rr:
                stj = json.loads(rr.read().decode("utf-8"))
            return next(x for x in stj["accounts"] if x["id"] == aid), stj

        check("remark_new_account_default_empty_and_public",
              _rm_a1.get("remark") == "" and storage.get_account(_rm_id1).get("remark") == "",
              f"default remark={_rm_a1.get('remark')!r}")

        raw_r = "  豆包大号\n\t（工作   用）  "
        r1 = _rm_post({"id": _rm_id1, "remark": raw_r})
        sa1, _ = _rm_state_acc(_rm_id1)
        exp_r = storage.normalize_remark(raw_r)
        check("remark_api_normalize_and_persist_keeps_orig_name",
              r1.get("ok") is True and r1.get("remark") == exp_r and sa1.get("remark") == exp_r
              and storage.get_account(_rm_id1).get("remark") == exp_r
              and sa1.get("name") == "UID rm1234" and "cred" not in sa1 and "cred_enc" not in sa1,
              f"remark={sa1.get('remark')!r}, name={sa1.get('name')!r}")

        r_em20 = _rm_post({"id": _rm_id1, "remark": "😊" * 20})
        r_em21 = _rm_post({"id": _rm_id1, "remark": "😊" * 21})
        r_zh21 = _rm_post({"id": _rm_id1, "remark": "汉" * 21})
        after_rej = storage.get_account(_rm_id1).get("remark")
        check("remark_limit_20_unicode_codepoints_reject_over_no_corrupt",
              r_em20.get("ok") is True and r_em20.get("remark") == "😊" * 20
              and r_em21.get("ok") is False and "20" in str(r_em21.get("error"))
              and r_zh21.get("ok") is False and after_rej == "😊" * 20,
              f"em20={r_em20.get('ok')}, em21={r_em21.get('ok')}, zh21={r_zh21.get('ok')}, kept_len={len(after_rej or '')}")

        storage.update_account_meta(_rm_id1, {"remark": "我的主号备注"})
        acc_fp_r = Path(os.environ["SIGNINHUB_DATA"]) / "accounts.json"
        doc_r = json.loads(acc_fp_r.read_text(encoding="utf-8"))
        for a in doc_r["accounts"]:
            if a["id"] == _rm_id1:
                a["name"] = "UID changed_by_relogin"
        tmp_r = acc_fp_r.with_suffix(".json.rmtmp")
        tmp_r.write_text(json.dumps(doc_r, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_r, acc_fp_r)
        rk_after = storage.get_account(_rm_id1)
        r_clear = _rm_post({"id": _rm_id1, "remark": "   \n\t "})
        rk_clear = storage.get_account(_rm_id1)
        check("remark_independent_from_name_and_clear_restores",
              rk_after.get("remark") == "我的主号备注" and rk_after.get("name") == "UID changed_by_relogin"
              and r_clear.get("ok") is True and r_clear.get("remark") == "" and rk_clear.get("remark") == "",
              f"after_name_change_remark={rk_after.get('remark')!r}, clear_remark={rk_clear.get('remark')!r}")

        long_rmk = ("豆包主号工作备注" * 3)[:20]
        _rm_post({"id": _rm_id1, "remark": long_rmk})
        dom_r_ok = {}
        try:
            with _sync_pw() as _pw2:
                try:
                    _br2 = _pw2.chromium.launch(channel="msedge", headless=True, args=["--no-first-run", "--disable-gpu"])
                except Exception:
                    _br2 = _pw2.chromium.launch(executable_path=browser_mgr.find_edge_exe(), headless=True, args=["--no-first-run", "--disable-gpu"])
                try:
                    _pg2 = _br2.new_page(viewport={"width": 1280, "height": 900})
                    _errs2 = []
                    _pg2.on("pageerror", lambda e: _errs2.append(str(e)))
                    _pg2.goto(srv_r.url, wait_until="domcontentloaded")
                    _pg2.wait_for_selector(f'#accountsGrid .acc-card[data-card="{_rm_id1}"]', timeout=15000)
                    _pg2.wait_for_timeout(400)

                    for _k in ("A", "C", "D", "E"):
                        _pg2.select_option("#selCardScheme", _k)
                        _pg2.wait_for_timeout(350)
                        _m = _pg2.evaluate(r'''(args) => {
                            const [id1, id2, expLong] = args;
                            const c1 = document.querySelector(`#accountsGrid .acc-card[data-card="${id1}"]`);
                            const c2 = document.querySelector(`#accountsGrid .acc-card[data-card="${id2}"]`);
                            if (!c1 || !c2) return { missing: true };
                            const n1 = c1.querySelector('.acc-name'), n2 = c2.querySelector('.acc-name');
                            const p1 = c1.querySelector('.status-pill');
                            const b1 = c1.getBoundingClientRect(), b2 = c2.getBoundingClientRect();
                            const r1 = c1.querySelector('.acc-name-row').getBoundingClientRect(), rp1 = p1.getBoundingClientRect();
                            const cs1 = getComputedStyle(n1), subCs = getComputedStyle(c1.querySelector('.acc-plat-sub'));
                            return {
                                txt1: n1.textContent, txt2: n2.textContent,
                                tipHasBoth: n1.title.includes(expLong) && n1.title.includes('UID changed_by_relogin'),
                                nowrap: cs1.whiteSpace === 'nowrap', subNowrap: subCs.whiteSpace === 'nowrap',
                                rowBeforePill: r1.right <= rp1.left + 1, pillInsideCard: rp1.right <= b1.right - 2,
                                ellipsed: n1.scrollWidth > n1.clientWidth, hSpread: Math.abs(b1.height - b2.height),
                                cardNoXOverflow: b1.width <= document.documentElement.clientWidth + 1,
                            };
                        }''', [_rm_id1, _rm_id2, long_rmk])
                        dom_r_ok[f"scheme_{_k}"] = (
                            _m.get("txt1") == long_rmk and _m.get("txt2") == "WB 默认名B"
                            and _m.get("tipHasBoth") and _m.get("nowrap") and _m.get("subNowrap")
                            and _m.get("rowBeforePill") and _m.get("pillInsideCard")
                            and _m.get("hSpread", 99) <= 1 and _m.get("cardNoXOverflow")
                        )
                        if _k == "A":
                            dom_r_ok["scheme_A_ellipsis_active"] = _m.get("ellipsed") is True
                            dom_r_ok["_last_metrics_A"] = _m

                    _pg2.click(f'#accountsGrid [data-remark-edit="{_rm_id1}"]')
                    _pg2.wait_for_selector("#remarkPopover:not(.hidden)", timeout=5000)
                    _focused0 = _pg2.evaluate("() => document.activeElement && document.activeElement.id === 'remarkPopoverInput'")
                    _pg2.fill("#remarkPopoverInput", "")
                    _pg2.type("#remarkPopoverInput", "前半段", delay=15)
                    storage.update_account_meta(_rm_id2, {"last_message": "后台模拟刷新触发重绘", "last_status": "already", "last_time": int(time.time())})
                    _pg2.wait_for_timeout(2600)
                    _mid_poll = _pg2.evaluate('''() => {
                        const pop = document.getElementById('remarkPopover');
                        const inp = document.getElementById('remarkPopoverInput');
                        return { open: !pop.classList.contains('hidden'), val: inp.value, focused: document.activeElement === inp };
                    }''')
                    dom_r_ok["popover_survives_2s_poll_keeps_text_and_focus"] = (
                        _focused0 and _mid_poll["open"] and _mid_poll["val"] == "前半段" and _mid_poll["focused"]
                    )
                    _pg2.type("#remarkPopoverInput", "后半段", delay=15)
                    _pg2.press("#remarkPopoverInput", "Enter")
                    _pg2.wait_for_selector("#remarkPopover.hidden", state="attached", timeout=5000)
                    _pg2.wait_for_timeout(300)
                    _saved_dom_txt = _pg2.inner_text(f'#accountsGrid .acc-card[data-card="{_rm_id1}"] .acc-name')
                    _saved_disk = storage.get_account(_rm_id1)
                    dom_r_ok["popover_enter_saves_normalized_and_disk"] = (
                        _saved_dom_txt == "前半段后半段" and _saved_disk.get("remark") == "前半段后半段"
                        and _saved_disk.get("name") == "UID changed_by_relogin"
                    )

                    _pg2.dblclick(f'#accountsGrid .acc-card[data-card="{_rm_id1}"] .acc-name')
                    _pg2.wait_for_selector("#remarkPopover:not(.hidden)", timeout=5000)
                    _dbl_val = _pg2.input_value("#remarkPopoverInput")
                    _pg2.fill("#remarkPopoverInput", "一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未")
                    _cnt_txt = _pg2.inner_text("#remarkPopoverCount")
                    _val_after_clamp = _pg2.input_value("#remarkPopoverInput")
                    _pg2.press("#remarkPopoverInput", "Escape")
                    _pg2.wait_for_timeout(150)
                    _esc_hidden = _pg2.evaluate("() => document.getElementById('remarkPopover').classList.contains('hidden')")
                    dom_r_ok["dblclick_clamp20_counter_and_esc_cancel"] = (
                        _dbl_val == "前半段后半段" and len(_val_after_clamp) == 20
                        and _cnt_txt.strip() == "20/20" and _esc_hidden
                        and storage.get_account(_rm_id1).get("remark") == "前半段后半段"
                    )

                    _pg2.click(f'#accountsGrid [data-act="edit"][data-id="{_rm_id1}"]')
                    _pg2.wait_for_selector("#accountModal:not(.hidden)", timeout=5000)
                    _edit_init = _pg2.input_value("#editNameInput")
                    _orig_init = _pg2.inner_text("#editOrigName")
                    _pop_closed_by_modal = _pg2.evaluate("() => document.getElementById('remarkPopover').classList.contains('hidden')")
                    _pg2.fill("#editNameInput", "弹窗新备注")
                    _ecnt = _pg2.inner_text("#editRemarkCount")
                    _pg2.click("#btnSaveEdit")
                    _pg2.wait_for_selector("#accountModal.hidden", state="attached", timeout=8000)
                    _pg2.wait_for_timeout(350)
                    _after_modal = _pg2.inner_text(f'#accountsGrid .acc-card[data-card="{_rm_id1}"] .acc-name')
                    _pg2.click(f'#accountsGrid [data-remark-edit="{_rm_id1}"]')
                    _pg2.wait_for_selector("#remarkPopover:not(.hidden)", timeout=5000)
                    _pg2.fill("#remarkPopoverInput", "")
                    _pg2.press("#remarkPopoverInput", "Enter")
                    _pg2.wait_for_selector("#remarkPopover.hidden", state="attached", timeout=5000)
                    _pg2.wait_for_timeout(350)
                    _after_empty = _pg2.inner_text(f'#accountsGrid .acc-card[data-card="{_rm_id1}"] .acc-name')
                    dom_r_ok["edit_modal_shared_and_empty_restores_default"] = (
                        _edit_init == "前半段后半段" and _orig_init == "UID changed_by_relogin"
                        and _pop_closed_by_modal and _ecnt.strip() == "5/20" and _after_modal == "弹窗新备注"
                        and _after_empty == "UID changed_by_relogin"
                    )
                    dom_r_ok["no_js_pageerror"] = (len(_errs2) == 0)
                    dom_r_ok["js_errs_sample"] = _errs2[:2]
                finally:
                    _br2.close()
        except Exception as _re:
            dom_r_ok["exception"] = f"{type(_re).__name__}: {_re}"

        check("remark_dom_4_schemes_ellipsis_pill_no_overlap_equal_height",
              all(dom_r_ok.get(f"scheme_{k}") for k in ("A", "C", "D", "E")) and dom_r_ok.get("scheme_A_ellipsis_active"),
              json.dumps({k: dom_r_ok.get(k) for k in ("scheme_A", "scheme_C", "scheme_D", "scheme_E", "scheme_A_ellipsis_active", "_last_metrics_A")}, ensure_ascii=False)[:360])
        check("remark_popover_survives_poll_and_enter_dblclick_esc",
              dom_r_ok.get("popover_survives_2s_poll_keeps_text_and_focus")
              and dom_r_ok.get("popover_enter_saves_normalized_and_disk")
              and dom_r_ok.get("dblclick_clamp20_counter_and_esc_cancel"),
              json.dumps({k: dom_r_ok.get(k) for k in ("popover_survives_2s_poll_keeps_text_and_focus", "popover_enter_saves_normalized_and_disk", "dblclick_clamp20_counter_and_esc_cancel", "exception")}, ensure_ascii=False)[:360])
        check("remark_edit_modal_shared_clear_restore_and_no_js_error",
              dom_r_ok.get("edit_modal_shared_and_empty_restores_default") and dom_r_ok.get("no_js_pageerror"),
              json.dumps({k: dom_r_ok.get(k) for k in ("edit_modal_shared_and_empty_restores_default", "no_js_pageerror", "js_errs_sample")}, ensure_ascii=False)[:360])
    finally:
        srv_r.stop()
        for _rid in (_rm_id1, _rm_id2):
            try:
                storage.delete_account(_rid)
            except Exception:
                pass
        _cfg.save_settings({"card_layout": "A"})

    # F. manifest / spec 仍保留 Win10/11 与 PerMonitorV2 并更新程序集名
    man_txt = (DESKTOP / "assets" / "manifest.xml").read_text(encoding="utf-8")
    spec_txt = (DESKTOP / "AgentHub.spec").read_text(encoding="utf-8")
    check("manifest_and_spec_agenthub_dpi_win11",
          'name="AgentHub.Desktop"' in man_txt and "PerMonitorV2" in man_txt
          and "8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a" in man_txt
          and 'name="AgentHub"' in spec_txt,
          "manifest name=AgentHub.Desktop, PerMonitorV2 + Win10/11 GUID 保留; AgentHub.spec OK")

except Exception as _e:
    import traceback
    check("agenthub_feature_tests_no_exception", False, f"{type(_e).__name__}: {_e}\n{traceback.format_exc()[-500:]}")

# 5. 用 Playwright 自带 node.exe 校验 JS 语法
import playwright
node_exe = Path(playwright.__file__).resolve().parent / "driver" / "node.exe"
if node_exe.is_file():
    p = subprocess.run([str(node_exe), "--check", str(DESKTOP / "src" / "static" / "app.js")],
                       capture_output=True, text=True, timeout=30)
    check("app_js_syntax_node_check", p.returncode == 0, p.stderr[:200] if p.returncode else "node --check OK")
else:
    check("app_js_syntax_node_check", False, "node.exe not found")

out_path = DESKTOP / "tests" / "smoke_src_results.json"
out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
fails = [k for k, v in report["checks"].items() if not v["ok"]]
print(f"\nSUMMARY: {len(report['checks']) - len(fails)}/{len(report['checks'])} passed; failed={fails}", flush=True)
sys.exit(1 if fails else 0)
