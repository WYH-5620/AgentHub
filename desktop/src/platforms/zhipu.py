# -*- coding: utf-8 -*-
"""智谱清言（chatglm.cn）每日签到 —— X-Sign 本地签名，纯 HTTP 无需浏览器。
协议对齐 ZhipuCheckin.kt（并用本机真实游客态实测验证签名通过）：
  X-Sign = md5("<校验后时间戳>-<32位hex nonce>-8a1317a7468aa3ad86e997d08f3f31cb")
  X-Device-Id 优先取 JWT payload 里的 device_id（实测必须匹配才能 refresh 通过）。
"""
import hashlib
import os
import time

from .common import NetError, UnsafeUrl, http_call, is_json_dict, jwt_payload, merge_cookie, num, parse_cookie, result, truthy

BASE = "https://chatglm.cn"
ALLOWED_HOSTS = ("chatglm.cn",)
P_CHECKIN = "/chatglm/member-api/member/daily_login_score"
P_MEMBER = "/chatglm/member-api/member/member_info"
P_REFRESH = "/chatglm/user-api/user/refresh"
APP_SECRET = "8a1317a7468aa3ad86e997d08f3f31cb"
APP_VERSION = "2.0.7"
ST_ALREADY = 10001


def signed_timestamp() -> str:
    raw = str(int(time.time() * 1000))
    digits = [int(ch) for ch in raw]
    s = sum(digits) - digits[-2]
    check = s % 10
    return raw[:-2] + str(check) + raw[-1:]


def sign_headers(device_id: str) -> dict:
    ts = signed_timestamp()
    nc = os.urandom(16).hex()
    sign = hashlib.md5(f"{ts}-{nc}-{APP_SECRET}".encode("utf-8")).hexdigest()
    return {
        "Content-Type": "application/json",
        "App-Name": "chatglm",
        "X-App-Platform": "pc",
        "X-App-Version": APP_VERSION,
        "X-Device-Id": device_id,
        "X-Timestamp": ts,
        "X-Nonce": nc,
        "X-Sign": sign,
        "Origin": BASE,
        "Referer": BASE + "/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    }


def device_id_of(cookie: str, explicit: str = "") -> str:
    m = parse_cookie(cookie)
    for tok in (m.get("chatglm_token"), m.get("chatglm_refresh_token")):
        if tok:
            v = str(jwt_payload(tok).get("device_id") or "").strip()
            if v:
                return v
    if explicit:
        return explicit
    return hashlib.md5(("chatglm-device-" + cookie[:64]).encode("utf-8")).hexdigest()


def is_guest_jwt(token: str) -> bool:
    p = jwt_payload(token)
    v = p.get("is_guest")
    return truthy(v) or num(v, 0) == 1


def has_session(cookie: str) -> bool:
    m = parse_cookie(cookie)
    rt = m.get("chatglm_refresh_token") or ""
    if not rt:
        return False
    p = jwt_payload(rt)
    if not p:
        return False
    return not is_guest_jwt(rt)


def _post(path: str, headers: dict, body: dict, proxy: str = ""):
    st, text, _ = http_call("POST", BASE + path, headers=headers, body=body,
                            timeout=30, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    return st, is_json_dict(text) or {"status": -1, "message": text[:200]}


def _get(path: str, headers: dict, proxy: str = ""):
    st, text, _ = http_call("GET", BASE + path, headers=headers, body=None,
                            timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    return st, is_json_dict(text) or {"status": -1, "message": text[:200]}


def do_refresh(rt: str, device_id: str, proxy: str = ""):
    h = sign_headers(device_id)
    h["Authorization"] = "Bearer " + rt
    st, doc = _post(P_REFRESH, h, {}, proxy)
    if st != 200 or num(doc.get("status"), -1) != 0:
        return None
    res = doc.get("result") or {}
    acc = res.get("access_token") or ""
    if not acc:
        return None
    new_rt = (res.get("refresh_token") or "").strip() or rt
    is_g = truthy(res.get("is_guest")) or is_guest_jwt(acc)
    return acc, new_rt, is_g


def member_score(access: str, device_id: str, proxy: str = ""):
    h = sign_headers(device_id)
    h["Authorization"] = "Bearer " + access
    st, doc = _get(P_MEMBER, h, proxy)
    if st != 200 or num(doc.get("status"), -1) != 0:
        return None
    res = doc.get("result") if isinstance(doc.get("result"), dict) else doc
    raw = num(res.get("left_score"), None)
    if raw is None or float(raw) < 0:
        return None
    return int(round(float(raw) / 100.0))


def _earned(doc: dict) -> int:
    res = doc.get("result") if isinstance(doc.get("result"), dict) else {}
    for k in ("score", "reward", "add_score", "gain", "points"):
        v = num(res.get(k), None)
        if v is not None and v > 0:
            return int(v)
    return 0


def _save_cookie(new_rt: str, cred: dict, ctx: dict) -> None:
    if new_rt:
        cookie = merge_cookie(cred.get("cookie") or "", {"chatglm_refresh_token": new_rt})
        cred["cookie"] = cookie
        fn = ctx.get("save_cred")
        if callable(fn):
            try:
                fn(cred)
            except Exception:
                pass


def run(cred: dict, ctx: dict) -> dict:
    cred = dict(cred or {})
    cookie = cred.get("cookie") or ""
    proxy = ctx.get("proxy") or ""
    if not cookie:
        return result("fail", "缺少智谱 Cookie：请点「网页登录添加」采集（需含 chatglm_refresh_token）", auth_failed=True)
    if not has_session(cookie):
        return result("fail", "这份 Cookie 是游客态或缺少 chatglm_refresh_token（JWT is_guest=true）：请先登录智谱清言再采集",
                      auth_failed=True)

    m = parse_cookie(cookie)
    rt = m.get("chatglm_refresh_token") or ""
    deid = device_id_of(cookie, cred.get("deviceId") or "")
    try:
        fresh = do_refresh(rt, deid, proxy)
        if fresh is None:
            return result("fail", "refresh token 已失效：请重新登录智谱清言采集 Cookie", auth_failed=True)
        access, new_rt, is_g = fresh
        if new_rt != rt:
            _save_cookie(new_rt, cred, ctx)
        if is_g:
            return result("fail", "登录态已退化为游客（refresh 后仍是游客）：请重新登录", auth_failed=True)

        h = sign_headers(deid)
        h["Authorization"] = "Bearer " + access
        st, doc = _post(P_CHECKIN, h, {}, proxy)
        code_st = num(doc.get("status"), -1)
        if st != 200 and code_st not in (0, 10000, ST_ALREADY):
            msg = doc.get("message") or f"HTTP {st}"
            hints = {40003: "缺 Authorization 头", 40102: "access token 无效", 40103: "token 为游客态", 40001: "签名头缺失"}
            return result("fail", f"签到失败：{hints.get(code_st, msg)}", auth_failed=code_st in (40102, 40103))

        if code_st == ST_ALREADY:
            sc = member_score(access, deid, proxy)
            return result("already", "今日已签" + (f" · 剩余额度 {sc}" if sc is not None else ""), balance=sc)
        if code_st in (0, 10000):
            pts = _earned(doc)
            sc = member_score(access, deid, proxy)
            msg = "签到成功" + (f" +{pts} 积分" if pts > 0 else "") + (f" · 当前 {sc} 积分" if sc is not None else "")
            return result("success", msg, points=pts, balance=sc)
        return result("fail", f"签到未成功（status={code_st} {str(doc.get('message') or '')[:120]}）")
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{e}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读 refresh + member_info 余额（不调用 daily_login_score）。"""
    cookie = cred.get("cookie") or ""
    proxy = ctx.get("proxy") or ""
    if not cookie:
        return result("fail", "未填写 Cookie", auth_failed=True)
    if not has_session(cookie):
        return result("fail", "游客态 Cookie（is_guest=true）或缺少 refresh token，请重新登录", auth_failed=True)
    deid = device_id_of(cookie, cred.get("deviceId") or "")
    try:
        rt = parse_cookie(cookie).get("chatglm_refresh_token") or ""
        fresh = do_refresh(rt, deid, proxy)
        if fresh is None:
            return result("fail", "refresh token 已失效，请重新登录", auth_failed=True)
        access, new_rt, is_g = fresh
        if new_rt != rt:
            _save_cookie(new_rt, dict(cred), ctx)
        if is_g:
            return result("fail", "refresh 后仍是游客态，请重新登录", auth_failed=True)
        sc = member_score(access, deid, proxy)
        return result("success", "凭据有效（非游客 · 仅校验凭据未执行签到）" + (f" · 剩余额度 {sc}" if sc is not None else " · 余额读取失败"), balance=sc)
    except Exception as e:
        return result("fail", f"网络/接口异常：{e}")
