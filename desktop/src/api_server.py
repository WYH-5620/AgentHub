# -*- coding: utf-8 -*-
"""内嵌本地 HTTP 服务：
  - 只绑定 127.0.0.1 随机端口
  - Host 白名单防 DNS rebinding + Origin 同源校验防跨站请求伪造
  - 所有 /api/* 必须带随机 X-Auth-Token（仅通过注入首页 <meta> 交给内嵌窗口）
  - 不读取前端传入的任何路径去拼文件，静态资源严格限定在 static 目录内
"""
import json
import mimetypes
import re
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from config import (APP_NAME, APP_TITLE, APP_VERSION, DEFAULT_SETTINGS, data_dir, load_runtime_state,
                    load_settings, mark_external_initialized, save_settings, state_file_path, static_dir)
from platforms import PUBLIC_PLATFORM_META, PLATFORMS
import storage
import runner
import browser_mgr
import local_import
import scheduler

TOKEN = secrets.token_urlsafe(32)
_TOKEN_RE = re.compile(r'^(GET|POST)$')


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "AgentHubLocal/3.2.4"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # 不打印到控制台（windowed 模式无 stdout），也避免日志泄露 token
        pass

    def _send_json(self, obj: dict, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _security_check(self, require_token: bool = True) -> bool:
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._send_json({"ok": False, "error": "非法 Host"}, status=403)
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            self._send_json({"ok": False, "error": "跨域来源被拒绝"}, status=403)
            return False
        if require_token:
            tok = self.headers.get("X-Auth-Token") or ""
            if not secrets.compare_digest(tok, TOKEN):
                self._send_json({"ok": False, "error": "未授权请求（缺少有效令牌）"}, status=401)
                return False
        return True

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return {}
        if n > 2 * 1024 * 1024:
            raise ValueError("请求体过大")
        raw = self.rfile.read(n)
        doc = json.loads(raw.decode("utf-8"))
        return doc if isinstance(doc, dict) else {}

    def _serve_static(self, path: str):
        if path in ("/", "/index.html"):
            fp = static_dir() / "index.html"
            if not fp.is_file():
                self._send_json({"ok": False, "error": "前端资源缺失 index.html"}, status=500)
                return
            html = fp.read_text(encoding="utf-8")
            meta = f'<meta name="sh-token" content="{TOKEN}">'
            if '<meta name="sh-token"' in html:
                html = re.sub(r'<meta name="sh-token"[^>]*>', meta, html)
            else:
                html = html.replace("<head>", "<head>" + meta, 1)
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'")
            self.end_headers()
            try:
                self.wfile.write(data)
            except Exception:
                pass
            return

        rel = path.lstrip("/")
        if ".." in rel or "\\" in rel or rel.startswith("/"):
            self.send_error(404)
            return
        base = static_dir().resolve()
        fp = (base / rel).resolve()
        if not str(fp).startswith(str(base)) or not fp.is_file():
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        data = fp.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        if not self._security_check(require_token=True):
            return

        try:
            qs = urllib.parse.parse_qs(parsed.query)
            if path == "/api/state":
                conn = browser_mgr.connectivity_check(force=False)
                self._send_json({
                    "ok": True,
                    "app": {
                        "name": APP_NAME, "title": APP_TITLE, "version": APP_VERSION,
                        "edge_installed": bool(browser_mgr.find_edge_exe()),
                    },
                    "platforms": PUBLIC_PLATFORM_META,
                    "accounts": storage.list_accounts_public(),
                    "summary": storage.today_summary(),
                    "run": runner.run_status(),
                    "jobs": browser_mgr.list_jobs(),
                    "settings": load_settings(),
                    "autostart": scheduler.get_autostart(),
                    "connectivity": conn,
                    "runtime": {"auto_run_date": load_runtime_state().get("auto_run_date", "")},
                })
            elif path == "/api/history":
                limit = int((qs.get("limit") or ["300"])[0])
                date_filter = (qs.get("date") or [""])[0]
                self._send_json({"ok": True, "items": storage.list_history(limit, date_filter)})
            else:
                self._send_json({"ok": False, "error": "接口不存在"}, status=404)
        except Exception as e:
            self._send_json({"ok": False, "error": f"服务端异常：{type(e).__name__}: {str(e)[:120]}"}, status=500)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/"):
            self._send_json({"ok": False, "error": "路径无效"}, status=404)
            return
        if not self._security_check(require_token=True):
            return

        try:
            body = self._read_json()
        except Exception as e:
            self._send_json({"ok": False, "error": f"请求体解析失败：{e}"}, status=400)
            return

        try:
            self._dispatch_post(path, body)
        except Exception as e:
            self._send_json({"ok": False, "error": f"处理异常：{type(e).__name__}: {str(e)[:150]}"}, status=500)

    def do_OPTIONS(self):
        # 不支持跨域预检，避免外部网页调用本机接口
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch_post(self, path: str, body: dict):
        if path == "/api/accounts/paste":
            platform = str(body.get("platform") or "").strip()
            text = str(body.get("text") or "")
            variant = str(body.get("variant") or "")
            name = str(body.get("name") or "").strip()
            meta_p = next((p for p in PLATFORMS if p["key"] == platform), None)
            if not meta_p:
                self._send_json({"ok": False, "error": "不支持的平台"}, status=400)
                return
            if meta_p.get("variants"):
                variant = variant or meta_p["variants"][0]["value"]
            cred, err = local_import.parse_paste(platform, text, variant)
            if err or not cred:
                self._send_json({"ok": False, "error": err or "凭据解析失败"})
                return
            if variant:
                cred["variant"] = variant if platform == "workbuddy" else cred.get("variant", "")
                if platform == "trae":
                    cred["region"] = "global" if variant == "global" else "cn"
            meta, created = storage.upsert_account(platform, name, cred, variant)
            self._send_json({"ok": True, "account": meta, "created": created,
                             "message": ("已添加" if created else "已更新已有同身份账号") + f"「{meta.get('name')}」，可点「体检」或「签到」验证"})
            return

        if path == "/api/accounts/import_local":
            platform = str(body.get("platform") or "").strip()
            variant = str(body.get("variant") or "")
            creds, note = local_import.import_local_client_multi(platform, variant)
            if not creds:
                self._send_json({"ok": False, "error": note})
                return
            added = 0
            updated = 0
            for c in creds:
                m, created = storage.upsert_account(platform, "", c, variant)
                added += 1 if created else 0
                updated += 0 if created else 1
            self._send_json({"ok": True, "message": f"{note}：新增 {added} 个、更新 {updated} 个账号"})
            return

        if path == "/api/accounts/update":
            aid = str(body.get("id") or "")
            acc = storage.get_account(aid)
            if not acc:
                self._send_json({"ok": False, "error": "账号不存在"})
                return
            patch = {}
            if "name" in body:
                patch["name"] = str(body["name"] or "").strip()[:60]
            if "remark" in body:
                rmk = storage.normalize_remark(body.get("remark"))
                if len(rmk) > storage.MAX_REMARK_LEN:
                    self._send_json({"ok": False, "error": f"备注最长 {storage.MAX_REMARK_LEN} 个字符（当前 {len(rmk)} 个），请精简后再保存"})
                    return
                patch["remark"] = rmk
            if "enabled" in body:
                patch["enabled"] = bool(body["enabled"])
            if "variant" in body and body["variant"] in ("cn", "ai", "global", ""):
                patch["variant"] = str(body["variant"])
            storage.update_account_meta(aid, patch)

            text = str(body.get("text") or "").strip()
            if text:
                v = patch.get("variant", acc.get("variant") or "")
                cred, err = local_import.parse_paste(acc["platform"], text, v)
                if err or not cred:
                    self._send_json({"ok": False, "error": err or "凭据解析失败"})
                    return
                if acc["platform"] == "trae" and v:
                    cred["region"] = "global" if v == "global" else "cn"
                storage.update_account_cred(aid, cred)
                storage.update_account_meta(aid, {"last_message": "凭据已更新，点「体检」或「签到」验证", "auth_failed": False})
            resp_body = {"ok": True, "message": "账号信息已保存"}
            if "remark" in patch:
                resp_body["remark"] = patch["remark"]
            self._send_json(resp_body)
            return

        if path == "/api/accounts/delete":
            aid = str(body.get("id") or "")
            ok = storage.delete_account(aid)
            self._send_json({"ok": ok, "message": "已删除账号" if ok else "账号不存在"})
            return

        if path == "/api/signin/run":
            mode = "probe" if body.get("mode") == "probe" else "signin"
            ids = body.get("account_ids")
            if ids is not None and not isinstance(ids, list):
                ids = None
            ok, msg = runner.start_run(mode, ids, "manual")
            self._send_json({"ok": ok, "message": msg}, status=(200 if ok else 409))
            return

        if path == "/api/signin/cancel":
            ok, msg = runner.cancel_run()
            self._send_json({"ok": ok, "message": msg})
            return

        if path == "/api/login/start":
            platform = str(body.get("platform") or "").strip()
            variant = str(body.get("variant") or "")
            account_id = str(body.get("account_id") or "")
            display_name = str(body.get("display_name") or "")
            meta_p = next((p for p in PLATFORMS if p["key"] == platform), None)
            if not meta_p:
                self._send_json({"ok": False, "error": "未知平台"})
                return
            if not browser_mgr.find_edge_exe():
                self._send_json({"ok": False, "error": "未找到本机 Microsoft Edge 浏览器，请改用「粘贴凭据」"})
                return
            if meta_p.get("variants"):
                variant = variant or meta_p["variants"][0]["value"]
            job_id, err = browser_mgr.start_login_job(platform, variant, account_id, display_name)
            if err:
                self._send_json({"ok": False, "error": err})
            else:
                self._send_json({"ok": True, "job_id": job_id, "message": "登录窗口已启动"})
            return

        if path == "/api/login/force":
            ok, msg = browser_mgr.force_login_job(str(body.get("job_id") or ""))
            self._send_json({"ok": ok, "message": msg})
            return

        if path == "/api/login/cancel":
            ok, msg = browser_mgr.cancel_login_job(str(body.get("job_id") or ""))
            self._send_json({"ok": ok, "message": msg})
            return

        if path == "/api/settings":
            patch = dict(body)
            if "auto_start" in patch:
                en = bool(patch.pop("auto_start"))
                ok, msg = scheduler.set_autostart(en)
                if not ok:
                    self._send_json({"ok": False, "error": msg})
                    return
            st = save_settings(patch)
            self._send_json({"ok": True, "settings": st, "autostart": scheduler.get_autostart(), "message": "设置已保存"})
            return

        if path == "/api/connectivity":
            conn = browser_mgr.connectivity_check(force=True)
            ok_count = sum(1 for v in conn.values() if isinstance(v, dict) and v.get("reachable"))
            self._send_json({"ok": True, "connectivity": conn, "message": f"12 平台匿名连通性自检完成：{ok_count}/12 可达"})
            return

        if path == "/api/history/clear":
            storage.clear_history()
            self._send_json({"ok": True, "message": "历史记录已清空"})
            return

        if path == "/api/data/clear":
            if runner.is_running():
                self._send_json({"ok": False, "error": "签到或体检任务正在运行，请先完成或取消任务后再清空本地数据"}, status=409)
                return
            running_logins = [j for j in browser_mgr.list_jobs() if j.get("status") == "running"]
            if running_logins:
                self._send_json({"ok": False, "error": "有正在进行的网页登录窗口，请先关闭或取消登录后再清空本地数据"}, status=409)
                return
            import shutil
            warnings = []
            core_ok = True
            base = data_dir()
            cur_st = load_settings()
            try:
                storage.clear_accounts()
            except Exception as e:
                core_ok = False
                warnings.append(f"accounts: {type(e).__name__}: {e}")
            try:
                storage.clear_history()
            except Exception as e:
                core_ok = False
                warnings.append(f"history: {type(e).__name__}: {e}")
            try:
                sp = state_file_path()
                if sp.is_file():
                    sp.unlink()
            except Exception as e:
                warnings.append(f"state: {type(e).__name__}: {e}")
            try:
                # 签到相关设置恢复默认，但保留用户当前选择的深浅主题与卡片布局，避免清数据后视觉突变
                reset_st = dict(DEFAULT_SETTINGS)
                reset_st["theme"] = cur_st.get("theme", "dark")
                reset_st["card_layout"] = cur_st.get("card_layout", "A")
                save_settings(reset_st)
            except Exception as e:
                core_ok = False
                warnings.append(f"settings: {type(e).__name__}: {e}")
            for sub_name in ("login_profiles", "browser_profiles"):
                try:
                    sub_dir = base / sub_name
                    if sub_dir.is_dir():
                        base_res = sub_dir.resolve()
                        for child in list(sub_dir.iterdir()):
                            try:
                                if child.resolve().parent != base_res:
                                    continue
                                if child.is_dir():
                                    shutil.rmtree(child, ignore_errors=True)
                                elif child.is_file():
                                    child.unlink()
                            except Exception as e:
                                warnings.append(f"{sub_name}/{child.name}: {type(e).__name__}: {e}")
                except Exception as e:
                    warnings.append(f"{sub_name}: {type(e).__name__}: {e}")
            runner.reset_idle_state()
            mark_external_initialized(migrated=False)
            msg = "已清空本地账号、签到记录与登录缓存" if core_ok else "部分核心数据清理未完成，请重试"
            if warnings and core_ok:
                msg += "（外观偏好已保留；少量占用中的缓存重启后会继续清理）"
            self._send_json({"ok": core_ok, "message": msg, "warnings": warnings[:10]})
            return

        self._send_json({"ok": False, "error": "接口不存在"}, status=404)


class LocalServer:
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), ApiHandler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.25},
                                       daemon=True, name="sh-http")
        self.thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
