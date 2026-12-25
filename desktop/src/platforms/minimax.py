# -*- coding: utf-8 -*-
"""MiniMax（agent.minimax.cn）每日签到 —— 严格对齐仓库 backend/signbot/minimax.py：
  yy         = md5(quote(full_url_path_with_query, safe="") + "_" + (body or "{}") + md5(str(now_ms)) + "ooui")
  x-signature= md5(str(now_s) + SIGNATURE_SALT + body)
  x-timestamp= str(now_s)
  双认证头：token 恒带；若 token 以 mmoat_ 开头（桌面客户端）再带 Authorization: Bearer。
  接口：GET /minimax-cloud/api/v1/signin/status（无 body）
        POST /minimax-cloud/api/v1/signin/claim（body "{}"）
        GET /minimax-cloud/api/v1/credit/details（查余额，不带 page 参数）
"""
import hashlib
import time
import urllib.parse
import uuid

from .common import http_call, is_json_dict, num, result

BASE = "https://agent.minimax.cn"
ALLOWED_HOSTS = ("minimax.cn",)
STATUS_PATH = "/minimax-cloud/api/v1/signin/status"
CLAIM_PATH = "/minimax-cloud/api/v1/signin/claim"
CREDIT_PATH = "/minimax-cloud/api/v1/credit/details"

SIGNATURE_SALT = "I*7Cf%WZ#S&%1RlZJ&C2"
YY_SUFFIX = "ooui"
DESKTOP_VERSION = "3.1.16"
APP_VERSION_CODE = "22201"
UA = ("MiniMaxAgent Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) MiniMax/3.1.16 Chrome/148.0.7778.280 Safari/537.36")


def _md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _seed(token: str, uid: str) -> str:
    if uid and uid != "0":
        return uid
    if token:
        return token[:32]
    return "minimax"


def _params(token: str, uid: str, did: str):
    now = int(time.time() * 1000)
    seed = _seed(token, uid)
    u5 = str(uuid.uuid5(uuid.NAMESPACE_DNS, "signhub-minimax:" + seed))
    dev = did or str(int(hashlib.sha256(("signhub-device:" + seed).encode("utf-8")).hexdigest()[:15], 16)).zfill(16)[:16]
    q = {
        "device_platform": "web",
        "biz_id": "3",
        "app_id": "3001",
        "version_code": APP_VERSION_CODE,
        "unix": str(now),
        "timezone_offset": "28800",
        "is_desktop": "1",
        "desktop_version": DESKTOP_VERSION,
        "sys_language": "zh",
        "lang": "zh",
        "uuid": u5,
        "device_id": dev,
        "os_name": "Windows",
        "browser_name": "Chrome",
        "device_memory": "16",
        "cpu_core_num": "20",
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "user_id": uid or "0",
        "screen_width": "1920",
        "screen_height": "1080",
        "client": "desktop",
    }
    return urllib.parse.urlencode(q), now


def _signed_request(path: str, token: str, user_id: str = "", device_id: str = "",
                    body: str = "", method: str = "GET", proxy: str = "") -> tuple:
    """返回 (http_status:int, raw_text:str)。body 必须是字符串（GET 用 ""，POST 用 "{}"）。"""
    if body is None:
        body = ""
    query, now_ms = _params(token, user_id, device_id)
    second = now_ms // 1000
    full = path + "?" + query
    yy = _md5(urllib.parse.quote(full, safe="") + "_" + (body or "{}") + _md5(str(now_ms)) + YY_SUFFIX)
    headers = {
        "User-Agent": UA,
        "Origin": BASE,
        "Referer": BASE + "/",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "yy": yy,
        "x-timestamp": str(second),
        "x-signature": _md5(str(second) + SIGNATURE_SALT + body),
        "token": token,
    }
    if token.startswith("mmoat_"):
        headers["Authorization"] = "Bearer " + token
    st, text, _ = http_call(method, BASE + full, headers=headers,
                            body=(body.encode("utf-8") if method == "POST" else None),
                            timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    return st, text


def _unwrap(status: int, raw: str) -> tuple:
    """返回 (doc, data, err, is_auth_err)。认证失败判据对齐原版 HTTP 401/403 与 error 字段。"""
    try:
        doc = is_json_dict(raw)
    except Exception:
        doc = None
    if status in (401, 403) and not isinstance(doc, dict):
        return None, None, f"token 无效或已过期（HTTP {status} invalid access token）：请重新登录 MiniMax 采集新凭据", True
    if not isinstance(doc, dict):
        return None, None, f"响应非 JSON（HTTP {status}）：{str(raw)[:140]}", status in (401, 403)
    br = doc.get("base_resp") or {}
    code = br.get("status_code")
    if code not in (0, None):
        return doc, None, f"接口返回错误 {code}：{br.get('status_msg') or ''}".strip(), (status in (401, 403) or int(num(code, 0)) in (401, 403, 1002, 1004))
    data = doc.get("data")
    if data is None:
        err_text = str(doc.get("error") or doc.get("message") or "").strip()
        if status in (401, 403):
            return doc, None, (f"token 无效或已过期（{err_text or 'invalid access token'}）：请重新登录 MiniMax 采集新凭据"), True
        if status and status >= 400:
            return doc, None, f"HTTP {status}：{err_text or str(raw)[:160]}", False
        return doc, None, "响应缺少 data" + (f"（{err_text}）" if err_text else ""), False
    return doc, data, "", False


def fetch_status(token: str, uid: str, did: str, proxy: str = ""):
    st, raw = _signed_request(STATUS_PATH, token, uid, did, "", "GET", proxy)
    doc, data, err, auth_err = _unwrap(st, raw)
    return data, err, auth_err


def _today(data: dict) -> dict:
    for d in (data.get("days") or []):
        if isinstance(d, dict) and d.get("is_today"):
            return d
    return {}


def held_credits(token: str, uid: str, did: str, proxy: str = ""):
    try:
        st, raw = _signed_request(CREDIT_PATH, token, uid, did, "", "GET", proxy)
        doc = is_json_dict(raw)
        if not isinstance(doc, dict) or st != 200:
            return None
        br = doc.get("base_resp") or {}
        if br.get("status_code") not in (0, None):
            return None
        details = doc.get("details")
        if not isinstance(details, list):
            return None
        rem = 0.0
        for d in details:
            if isinstance(d, dict):
                try:
                    rem += float(d.get("remaining_amount") or 0)
                except (TypeError, ValueError):
                    continue
        return int(rem)
    except Exception:
        return None


def _streak_days(panel: dict) -> int:
    days = sorted([d for d in (panel.get("days") or []) if isinstance(d, dict)], key=lambda d: d.get("day_no") or 0)
    idx = next((i for i, d in enumerate(days) if d.get("is_today")), -1)
    if idx < 0:
        return -1
    cur = days[idx].get("status")
    start = idx if cur == 3 else (idx - 1 if cur == 2 else -1)
    n = 0
    while start >= 0 and (days[start].get("status") or 0) == 3:
        n += 1
        start -= 1
    return n


def _streak_suffix(panel: dict) -> str:
    n = _streak_days(panel or {})
    return f" · 连签 {n} 天" if n > 0 else ""


def _token_of(cred: dict) -> str:
    return str(cred.get("token") or cred.get("access_token") or cred.get("accessToken") or "").strip()


def run(cred: dict, ctx: dict) -> dict:
    cred = dict(cred or {})
    token = _token_of(cred)
    proxy = ctx.get("proxy") or ""
    if not token:
        return result("fail", "缺少 MiniMax token：请点「网页授权采集」或「从本机客户端导入」", auth_failed=True)
    uid = str(cred.get("userId") or cred.get("uid") or "")
    did = str(cred.get("deviceId") or "")

    try:
        data, err, auth_err = fetch_status(token, uid, did, proxy)
        if data is None:
            return result("fail", err or "查询 MiniMax 签到状态失败", auth_failed=auth_err)
        today = _today(data)
        if int(num(today.get("status"), 0) or 0) == 3:
            bal = held_credits(token, uid, did, proxy)
            msg = f"今日已签到（第 {today.get('day_no')} 天，{today.get('points')} 分）" + _streak_suffix(data)
            if bal is not None:
                msg += f" · 当前剩余 {bal} 积分"
            return result("already", msg, points=int(num(today.get("points"), 0) or 0), balance=bal)

        st, raw = _signed_request(CLAIM_PATH, token, uid, did, "{}", "POST", proxy)
        _, cdata, cerr, cauth = _unwrap(st, raw)
        if cdata is None:
            return result("fail", cerr or f"签到领取失败（HTTP {st}）", auth_failed=cauth)

        cr = int(num(cdata.get("claim_result"), -1) or -1)
        pts = int(num(cdata.get("points"), 0) or 0)
        day_no = cdata.get("day_no")
        panel = cdata.get("panel") if isinstance(cdata.get("panel"), dict) else {}
        bal = held_credits(token, uid, did, proxy)
        if cr == 1:
            msg = f"签到成功 +{pts} 分（第 {day_no} 天）" + _streak_suffix(panel)
            if bal is not None:
                msg += f" · 当前剩余 {bal} 积分"
            return result("success", msg, points=pts, balance=bal)
        if cr == 2:
            msg = f"今日已签到（第 {day_no} 天，{pts} 分）" + _streak_suffix(panel)
            if bal is not None:
                msg += f" · 当前剩余 {bal} 积分"
            return result("already", msg, points=pts, balance=bal)
        return result("fail", f"签到未成功（claim_result={cr}）", balance=bal)
    except Exception as e:
        return result("fail", f"执行异常：{type(e).__name__}: {str(e)[:120]}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读状态与积分查询，绝不调用 claim。"""
    cred = dict(cred or {})
    token = _token_of(cred)
    proxy = ctx.get("proxy") or ""
    if not token:
        return result("fail", "缺少 token", auth_failed=True)
    uid = str(cred.get("userId") or cred.get("uid") or "")
    did = str(cred.get("deviceId") or "")
    try:
        data, err, auth_err = fetch_status(token, uid, did, proxy)
        if data is None:
            return result("fail", err or "查询失败", auth_failed=auth_err)
        bal = held_credits(token, uid, did, proxy)
        today = _today(data)
        already = int(num(today.get("status"), 0) or 0) == 3
        msg = "凭据有效 · 今日已签" if already else "凭据有效 · 今日待签到"
        if already and today.get("points"):
            msg += f"（{today.get('points')} 分）"
        elif not already and today.get("points"):
            msg += f"（今日额度 {today.get('points')} 分）"
        msg += _streak_suffix(data)
        if bal is not None:
            msg += f" · 剩余额度 {bal}"
        return result("already" if already else "success", msg,
                      points=(int(num(today.get("points"), 0) or 0) if already else 0), balance=bal)
    except Exception as e:
        return result("fail", f"网络/接口异常：{str(e)[:120]}")
