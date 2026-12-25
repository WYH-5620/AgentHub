# -*- coding: utf-8 -*-
"""TeleAgent（天翼AI超级智能体 agent.teleai.com.cn）每日签到。

协议要点（2026-12-25 结合官方 Web 工作台 bundle 与匿名接口实测确认）：
  - API 前缀：https://agent.teleai.com.cn/superCowork/sapi
  - 工作台请求头（Rj()）：X-Token + X-Timestamp（秒）+ X-Nonce（UUID）+ X-SuperAgent-Device-Id，
    Web 下 X-App-Version / X-OS-Type / X-Channel-Id / X-Runtime-Env 为空串，浏览器原生 UA。
  - 令牌来源优先级：工作台内存/网络请求 X-Token（采集时被动捕获）> Cookie operationToken >
    localStorage sso_token / console_token > operToken。同时保留安卓客户端 profile 回退兼容。
"""
import hashlib
import re
import time
import urllib.parse
import uuid

from .common import NetError, UnsafeUrl, http_call, is_json_dict, num, parse_cookie, result, truthy

BASE_API = "https://agent.teleai.com.cn/superCowork/sapi"
HOST_ORIGIN = "https://agent.teleai.com.cn"
ALLOWED_HOSTS = ("teleai.com.cn",)
ALLOWED_URL_HOSTS = ("agent.teleai.com.cn", "ta.teleai.com.cn")
AUTH_CODES = ("4001", "401", "403")
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def extract_token(cred: dict) -> str:
    cred = cred if isinstance(cred, dict) else {}
    for k in ("token", "access_token", "operationToken"):
        t = str(cred.get(k) or "").strip()
        if t and len(t) >= 12 and ";" not in t and "=" not in t:
            return t
    raw = str(cred.get("cookie") or "").strip()
    if raw.startswith("eyJ") and raw.count(".") >= 2:
        return raw
    m = {k.lower(): v.strip() for k, v in parse_cookie(raw).items()}
    for k in ("operationtoken", "x-token", "ssotoken" if "ssotoken" in m else "sso_token", "console_token", "opertoken"):
        v = m.get(k)
        if v and len(v) >= 12 and v.lower() not in ("null", "undefined", "none"):
            return v
    return raw if raw and ";" not in raw and "=" not in raw else ""


def derive_device_id(token: str = "") -> str:
    seed = (token or "teleagent-device")[:32]
    h = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return str(uuid.UUID(h[:32]))


def _full_url(path: str) -> str:
    if path.startswith("http://") or path.startswith("https://"):
        host = (urllib.parse.urlparse(path).hostname or "").lower()
        if host not in ALLOWED_URL_HOSTS:
            raise UnsafeUrl(f"TeleAgent 领取跳转地址域名不受信任：{host}")
        return path
    if path.startswith("/superCowork/"):
        return HOST_ORIGIN + path
    if path.startswith("/"):
        return BASE_API + path
    return BASE_API + "/" + path


def _headers(token: str, profile: str = "web", device_id: str = "") -> dict:
    dev = (device_id or "").strip() or derive_device_id(token)
    if profile == "android":
        return {
            "accept": "application/json",
            "content-type": "application/json",
            "X-Token": token,
            "origin": HOST_ORIGIN,
            "referer": HOST_ORIGIN + "/teleagent",
            "X-App-Version": "2.7.1",
            "X-OS-Type": "android",
            "X-Runtime-Env": "",
            "X-Channel-Id": "",
            "user-agent": "TeleAgent/2.7.1",
        }
    # 官方 Web 工作台口径
    return {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "X-Token": token,
        "X-Timestamp": str(int(time.time())),
        "X-Nonce": str(uuid.uuid4()),
        "X-SuperAgent-Device-Id": dev,
        "X-App-Version": "",
        "X-OS-Type": "",
        "X-Runtime-Env": "",
        "X-Channel-Id": "",
        "origin": HOST_ORIGIN,
        "referer": HOST_ORIGIN + "/teleagent",
        "user-agent": WEB_UA,
    }


def _req(method: str, path: str, token: str, proxy: str = "", profile: str = "web", device_id: str = ""):
    url = _full_url(path)
    st, text, _ = http_call(method, url, headers=_headers(token, profile, device_id), body=None,
                            timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    return st, is_json_dict(text) or {}, text


def _is_auth_err(st: int, j: dict) -> bool:
    if st in (401, 403):
        return True
    code = str((j or {}).get("code") or "")
    return code in AUTH_CODES or code == "40112"


def _get_balance(token: str, proxy: str = "", profile: str = "web", device_id: str = ""):
    try:
        st, j, _ = _req("GET", "/user/portal/companyStore/userCenter", token, proxy, profile, device_id)
        if st == 200 and isinstance(j.get("data"), dict):
            v = num(j["data"].get("current_points_balance"), None)
            if v is not None:
                return v
    except Exception:
        pass
    try:
        st, j, _ = _req("GET", "/user/portal/points/detail", token, proxy, profile, device_id)
        if st == 200 and isinstance(j.get("data"), dict):
            d = j["data"]
            # 只认真实余额字段：points/total_points 在部分活动配置里表示单笔额度/累计口径，混入会导致余额误显为 100
            for k in ("pointsBalance", "current_points_balance", "balance"):
                v = num(d.get(k), None)
                if v is not None:
                    return v
    except Exception:
        pass
    return None


def _days_seg(days) -> str:
    """TeleAgent 官方 total_claim_days / v3 副标题「已领 X 天」：口径为本期累计已领天数（官方未提供逐日连签流水）。"""
    if days is None or isinstance(days, bool):
        return ""
    try:
        d = int(days)
        return f" · 本期已领 {d} 天" if d >= 1 else ""
    except Exception:
        return ""


def _opt_int(v):
    n = num(v, None)
    return int(n) if n is not None else None


def _status(token: str, proxy: str = "", profile: str = "web", device_id: str = "") -> dict:
    """返回 {ok, auth_err, found, visible, claimed, points, days, total_pts, claim_url, err}。"""
    st, j, raw = _req("GET", "/user/portal/companyStore/v2/checkDayTask", token, proxy, profile, device_id)
    if _is_auth_err(st, j):
        return {"ok": False, "auth_err": True, "err": f"登录态未通过校验（HTTP {st}，code={j.get('code') or '-'}），请重新登录获取有效令牌"}
    v2_fallback = None
    if st == 200:
        d = j.get("data") if isinstance(j.get("data"), dict) else {}
        dt = d.get("daily_task") if isinstance(d.get("daily_task"), dict) else None
        if dt is not None:
            info = {
                "ok": True, "found": True, "mode": "v2",
                "visible": dt.get("visible") is not False,
                "claimed": truthy(dt.get("claimed_today")),
                "points": int(num(dt.get("daily_claimable_points"), 0) or 0),
                "days": _opt_int(dt.get("total_claim_days")),
                "total_pts": _opt_int(dt.get("total_claimed_points")),
                "claim_url": "/user/portal/companyStore/checkTask?type=daily_login",
            }
            if info["visible"]:
                return info
            v2_fallback = info

    # v3 活动数据
    st3, j3, _ = _req("GET", "/user/portal/companyStore/v3/checkDayTask?theme=light", token, proxy, profile, device_id)
    if _is_auth_err(st3, j3):
        return {"ok": False, "auth_err": True, "err": f"登录态未通过校验（HTTP {st3}，code={j3.get('code') or '-'}），请重新登录"}
    if st3 == 200 and isinstance(j3.get("data"), dict):
        acts = j3["data"].get("activity_data") or []
        if isinstance(acts, list):
            for a in acts:
                if not isinstance(a, dict):
                    continue
                jump = str(a.get("jump_url") or "")
                title = re.sub(r"<[^>]*>", "", str(a.get("activity_title") or ""))
                if "daily_login" not in jump and "每日" not in title:
                    continue
                subtitle = re.sub(r"<[^>]*>", " ", str(a.get("activity_subtitle") or ""))
                m = re.search(r"(\d+)\s*积分", title)
                claimed = str(a.get("action_status") or "") == "completed"
                md = re.search(r"已领\s*(\d+)\s*天", subtitle)
                mtp = re.search(r"累计\s*(\d+)\s*积分", subtitle)
                days_v3 = int(md.group(1)) if md else None
                tp_v3 = int(mtp.group(1)) if mtp else None
                # 今日积分口径：优先 v2 daily_claimable_points（当日额度）；其次标题自带积分；
                # 副标题「累计 X 积分」是本期累计总额，只能按已领天数折算日均，绝不可直接当作今日积分。
                pts = int(v2_fallback.get("points") or 0) if v2_fallback else 0
                if pts <= 0 and m:
                    pts = int(m.group(1))
                if pts <= 0 and tp_v3 and days_v3 and days_v3 > 0:
                    pts = int(round(float(tp_v3) / float(days_v3)))
                if claimed and days_v3 is not None and days_v3 <= 0:
                    days_v3 = 1
                return {
                    "ok": True, "found": True, "mode": "v3", "visible": True,
                    "claimed": claimed, "points": pts, "days": days_v3, "total_pts": tp_v3,
                    "claim_url": jump or "/user/portal/companyStore/checkTask?type=daily_login",
                }

    if v2_fallback:
        return v2_fallback
    msg = str(j.get("message") or j.get("msg") or j3.get("message") or "")[:120]
    return {"ok": st in (200, 404), "auth_err": False, "found": False, "claimed": False,
            "points": 0, "days": None, "total_pts": None, "claim_url": "", "err": msg or "服务端未下发 daily_task"}


def _ordered_profiles(cred: dict) -> tuple:
    p = str(cred.get("auth_profile") or "").lower()
    if p == "android":
        return ("android", "web")
    return ("web", "android")


def run(cred: dict, ctx: dict) -> dict:
    cred = dict(cred or {})
    token = extract_token(cred)
    proxy = ctx.get("proxy") or ""
    device_id = str(cred.get("device_id") or cred.get("deviceId") or "").strip()
    if not token or len(token) < 16:
        return result("fail", "缺少有效令牌（X-Token / operationToken）：请点「网页登录添加」或粘贴令牌", auth_failed=True)
    try:
        s = None
        prof_used = "web"
        last_err = ""
        for prof in _ordered_profiles(cred):
            st_try = _status(token, proxy, prof, device_id)
            if not st_try.get("auth_err"):
                s = st_try
                prof_used = prof
                break
            last_err = st_try.get("err") or "登录态失效"
        if s is None:
            return result("fail", last_err or "登录态已失效，请重新登录 TeleAgent", auth_failed=True)

        bal0 = _get_balance(token, proxy, prof_used, device_id)
        rem0_s = f" · 剩余额度 {int(bal0)}" if bal0 is not None else ""
        days0_s = _days_seg(s.get("days"))
        if not s.get("found"):
            return result("wait", f"凭据有效 · 今日暂无可领（{s.get('err') or '服务端未下发 daily_task'}）" + days0_s + rem0_s, balance=bal0)

        pts_s = int(s.get("points") or 0)
        if s.get("claimed"):
            msg = (f"今日已签（{pts_s} 分）" if pts_s > 0 else "今日已签（每日登录积分已发放）") + days0_s + rem0_s
            return result("already", msg, points=pts_s, balance=bal0)

        cst, cj, craw = _req("GET", s["claim_url"], token, proxy, prof_used, device_id)
        if _is_auth_err(cst, cj):
            return result("fail", "领取时鉴权被拒绝（401/4001），请重新登录", auth_failed=True)
        cmsg = str(cj.get("message") or cj.get("msg") or "")

        confirmed = False
        last_s = s
        for wait_s in (1.5, 2.0, 2.5):
            time.sleep(wait_s)
            last_s = _status(token, proxy, prof_used, device_id)
            if last_s.get("auth_err"):
                return result("fail", "领取后回查时登录态失效，请重新登录确认积分是否到账", auth_failed=True)
            if last_s.get("found") and last_s.get("claimed"):
                confirmed = True
                break

        bal1 = _get_balance(token, proxy, prof_used, device_id)
        if bal1 is None:
            bal1 = bal0
        rem1_s = f" · 剩余额度 {int(bal1)}" if bal1 is not None else ""
        pts = int(s.get("points") or last_s.get("points") or 0)
        days1_s = _days_seg(last_s.get("days")) or days0_s
        if confirmed:
            msg = (f"签到成功 +{pts} 积分" if pts > 0 else "签到成功（积分已到账）") + days1_s + rem1_s
            return result("success", msg, points=pts, balance=bal1)

        low = cmsg.lower()
        if any(k in low for k in ("已领取", "已签到", "重复", "already")):
            msg = (f"今日已签（{pts} 分）" if pts > 0 else "今日已签") + days1_s + rem1_s
            return result("already", msg, points=pts, balance=bal1)
        if bal0 is not None and bal1 is not None and bal1 > bal0:
            dlt = int(bal1 - bal0)
            msg = (f"签到成功 +{dlt} 积分" if dlt > 0 else "签到成功（积分已到账）") + days1_s + rem1_s
            return result("success", msg, points=dlt, balance=bal1)
        return result("fail", f"领取请求已发送但状态未翻转为已领（code={cj.get('code')} {cmsg[:80]}），请稍后重试或到官网确认")
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{type(e).__name__}: {str(e)[:120]}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读探测签到状态与余额，绝不调用领取接口。状态口径与 run 一致（未找到活动也报 wait）。"""
    cred = dict(cred or {})
    token = extract_token(cred)
    proxy = ctx.get("proxy") or ""
    device_id = str(cred.get("device_id") or cred.get("deviceId") or "").strip()
    if not token:
        return result("fail", "缺少令牌", auth_failed=True)
    try:
        s = None
        prof_used = "web"
        last_err = ""
        for prof in _ordered_profiles(cred):
            st_try = _status(token, proxy, prof, device_id)
            if not st_try.get("auth_err"):
                s = st_try
                prof_used = prof
                break
            last_err = st_try.get("err") or "登录态失效"
        if s is None:
            return result("fail", last_err, auth_failed=True)
        bal = _get_balance(token, proxy, prof_used, device_id)
        rem_s = f" · 剩余额度 {int(bal)}" if bal is not None else ""
        days_s = _days_seg(s.get("days"))
        pts = int(s.get("points") or 0)
        if s.get("found"):
            if s.get("claimed"):
                msg = f"凭据有效 · 今日已签" + (f"（{pts} 分）" if pts > 0 else "") + days_s + rem_s
                return result("already", msg, points=pts, balance=bal)
            msg = "凭据有效 · 今日待签到" + (f"（今日额度 {pts}）" if pts > 0 else "（今日可领取）") + days_s + rem_s
            return result("success", msg, balance=bal)
        msg = f"凭据有效 · 今日暂无可领（{s.get('err') or '未下发签到活动'}）" + days_s + rem_s
        return result("wait", msg, balance=bal)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络异常：{e}")
    except Exception as e:
        return result("fail", f"网络/接口异常：{str(e)[:120]}")
