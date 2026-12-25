# -*- coding: utf-8 -*-
"""Loomy（讯飞 Loomy loomy.xunfei.cn）每日登录积分。

2026-12-25 实测确认：
  - 网页登录页 https://loomy.xunfei.cn/login 跳官方授权页，登录后下发 HttpOnly 会话 Cookie
    `loomy_web_session`（不是 access_token / loomy_session）。
  - Web 积分概览 GET https://loomy.xunfei.cn/api/workspace/auth/points-summary
    返回 {"success": true, "data": {"permanent": <长期积分>, "daily": <每日积分>}}（余额 = permanent + daily）。
  - 客户端积分接口 https://loomyad.xunfei.cn/api/v1/points/first-login（POST）与
    /api/v1/points/records（GET）：携带 Bearer token / token 头时附带 Cookie 一并发送，
    纯网页会话若不被客户端接口接受则如实降级提示，绝不把失败伪报成「签到成功」。
"""
import urllib.parse

from .common import (
    NetError,
    UnsafeUrl,
    date_key_of,
    http_call,
    is_json_dict,
    num,
    parse_cookie,
    result,
    truthy,
)

LOOMYAD = "https://loomyad.xunfei.cn"
LOOMY_WEB = "https://loomy.xunfei.cn"
ALLOWED_HOSTS = ("xunfei.cn", "xfyun.cn")
UA_WIN = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

AUTH_KEYWORDS = ("登录已失效", "重新登录", "登录已过期", "未登录", "请先登录", "会话已过期", "会话失效", "unauthenticated", "unauthorized")
ALREADY_KEYWORDS = ("已领取", "已签到", "已发放", "已打卡", "今日已", "已登录过", "重复")


def extract_session_cookie_value(cred: dict) -> str:
    m = {k.lower(): v for k, v in parse_cookie(cred.get("cookie") or "").items()}
    for k in ("loomy_web_session", "loomy_session", "session"):
        if m.get(k):
            return m[k]
    return ""


def has_web_session(cookie: str) -> bool:
    m = {k.lower(): v for k, v in parse_cookie(cookie or "").items()}
    return bool((m.get("loomy_web_session") or m.get("loomy_session") or "").strip())


def extract_token(cred: dict) -> str:
    t = str(cred.get("token") or "").strip()
    ck = cred.get("cookie") or ""
    if not t and ck:
        m = {k.lower(): v for k, v in parse_cookie(ck).items()}
        for k in ("access_token", "token"):
            if m.get(k):
                t = m[k]
                break
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    return t.strip()


def extract_cookie(cred: dict) -> str:
    ck = (cred.get("cookie") or "").strip()
    tok = extract_token(cred)
    if not ck and tok:
        ck = f"loomy_session={tok}"
    elif ck and tok and "loomy_session=" not in ck and "access_token=" not in ck and "loomy_web_session=" not in ck:
        ck = f"loomy_session={tok}; " + ck
    return ck


def _text_of(j) -> str:
    if not isinstance(j, dict):
        return ""
    err = j.get("error")
    err_s = err if isinstance(err, str) else ""
    return f"{j.get('desc') or ''} {j.get('message') or ''} {j.get('msg') or ''} {err_s}".strip()


def _is_auth_err(st: int, j) -> bool:
    if st in (401, 403):
        return True
    if not isinstance(j, dict):
        return False
    code_s = str(j.get("code") or j.get("errorCode") or "")
    if code_s in ("UNAUTHENTICATED", "401", "403", "80000"):
        return True
    low = _text_of(j).lower()
    return any(k.lower() in low for k in AUTH_KEYWORDS)


def _tok_headers(token: str = "", cookie: str = "") -> dict:
    h = {
        "accept": "application/json",
        "content-type": "application/json",
        "user-agent": UA_WIN,
        "origin": LOOMY_WEB,
        "referer": LOOMY_WEB + "/",
    }
    if token:
        h["token"] = token
        h["Authorization"] = f"Bearer {token}"
    if cookie:
        h["cookie"] = cookie
    return h


def _cookie_headers(cookie: str) -> dict:
    return {
        "accept": "application/json, */*",
        "accept-language": "zh-CN,zh;q=0.9",
        "cookie": cookie,
        "user-agent": UA_WIN,
        "referer": LOOMY_WEB + "/profile/usage",
    }


def _record_lists(j, depth=0):
    if depth > 5 or j is None:
        return []
    if isinstance(j, list):
        if j and isinstance(j[0], dict):
            return [j]
        out = []
        for x in j[:10]:
            out.extend(_record_lists(x, depth + 1))
        return out
    if isinstance(j, dict):
        out = []
        for k in ("records", "list", "items", "recordsList", "rows", "data", "result"):
            v = j.get(k)
            if isinstance(v, (list, dict)):
                out.extend(_record_lists(v, depth + 1))
        return out
    return []


def _record_time(item: dict):
    for k in ("createTime", "createdAt", "created_at", "time", "timestamp", "ts", "grantTime"):
        v = item.get(k)
        if v not in (None, ""):
            return v
    return None


def _record_amt(item: dict) -> float:
    for k in ("points", "amount", "point", "credit", "credits", "value", "changePoints", "change_points"):
        v = num(item.get(k), None)
        if v is not None:
            return float(v)
    return 0.0


def _today_login_grant(records_json: dict) -> tuple:
    """在流水记录列表中找今日「登录/签到」正向入账。返回 (found: bool, points: int)。"""
    from .common import today_date_str
    today = today_date_str()
    found = False
    total = 0.0
    for lst in _record_lists(records_json):
        for it in lst:
            if not isinstance(it, dict):
                continue
            raw_t = _record_time(it)
            dk = ""
            s_t = str(raw_t or "")
            if len(s_t) >= 10 and s_t[4] == "-" and s_t[7] == "-":
                dk = s_t[:10]
            elif raw_t is not None:
                dk = date_key_of(raw_t)
            if dk != today:
                continue
            desc = " ".join(str(it.get(k) or "") for k in ("type", "recordType", "bizType", "source", "scene", "title", "desc", "name", "remark", "pointsType"))
            is_login = any(k in desc.lower() for k in ("login", "签到", "登录", "first", "daily_grant", "每日"))
            amt = _record_amt(it)
            if is_login and amt > 0:
                found = True
                total += amt
    return found, int(total) if float(total).is_integer() else int(round(total))


def _get_records(token: str, proxy: str = "", cookie: str = ""):
    st, text, _ = http_call(
        "GET", LOOMYAD + "/api/v1/points/records?pageNo=1&pageSize=20&recordType=all",
        headers=_tok_headers(token, cookie), timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS,
    )
    j = is_json_dict(text) or {}
    bal = None
    daily_bal = None
    if str(j.get("code") or "") == "000000" and isinstance(j.get("data"), dict):
        d = j["data"]
        inner = d.get("data") if isinstance(d.get("data"), dict) else {}
        bal = num(d.get("balance"), num(inner.get("balance"), None))
        daily_bal = num(d.get("dailyBalance"), num(inner.get("dailyBalance"), None))
    return st, j, bal, daily_bal


def _get_points_summary(cookie: str, proxy: str = ""):
    if not cookie:
        return None, None, None
    try:
        st, text, _ = http_call("GET", LOOMY_WEB + "/api/workspace/auth/points-summary",
                                headers=_cookie_headers(cookie), timeout=25, proxy=proxy,
                                allowed_suffixes=ALLOWED_HOSTS)
        j = is_json_dict(text) or {}
        d = j.get("data") if isinstance(j.get("data"), dict) else {}
        b = num(d.get("balance"), num(d.get("points"), num(j.get("balance"), None)))
        if b is None and ("permanent" in d or "daily" in d):
            p_val = num(d.get("permanent"), 0) or 0
            d_val = num(d.get("daily"), 0) or 0
            tot = float(p_val) + float(d_val)
            b = int(tot) if tot.is_integer() else round(tot, 2)
        return st, j, b
    except Exception:
        return None, None, None


def _get_me(cookie: str, proxy: str = ""):
    if not cookie:
        return None, {}
    try:
        st, text, _ = http_call("GET", LOOMY_WEB + "/api/workspace/auth/me",
                                headers=_cookie_headers(cookie), timeout=25, proxy=proxy,
                                allowed_suffixes=ALLOWED_HOSTS)
        return st, is_json_dict(text) or {}
    except Exception:
        return None, {}


def _summary_session_ok(sst, sj, sbal) -> bool:
    """points-summary 会话有效判定：HTTP 200 且非鉴权拒绝，且显式 success 或解析出有效余额或业务 code 成功。"""
    if sst != 200 or not isinstance(sj, dict) or _is_auth_err(sst, sj):
        return False
    if truthy(sj.get("success")) or sbal is not None:
        return True
    code = sj.get("code")
    return code in (0, "0", "000000", 200, "200") and isinstance(sj.get("data"), (dict, list))


_DC_CLAIMED = {"claimed", "claimed_today", "already_claimed", "completed", "done", "received", "granted", "success", "checked_in"}
_DC_AVAILABLE = {"available", "claimable", "can_claim", "pending", "open"}


def _daily_checkin_view(sj) -> dict:
    """解析 points-summary.data.dailyCheckIn（Loomy Web 官方每日积分签到模型）。

    返回 {'present', 'kind': 'claimed'|'available'|'none'|'unknown', 'amount', 'status'}。
    """
    if not isinstance(sj, dict) or not isinstance(sj.get("data"), dict):
        return {"present": False, "kind": "unknown", "amount": None, "status": ""}
    dc = sj["data"].get("dailyCheckIn")
    if not isinstance(dc, dict):
        return {"present": False, "kind": "unknown", "amount": None, "status": ""}
    st_s = str(dc.get("status") or "").strip().lower()
    amt_n = num(dc.get("amount"), num(dc.get("points"), None))
    amt = int(amt_n) if amt_n is not None and amt_n > 0 else None
    claimed_flag = dc.get("claimed") if isinstance(dc.get("claimed"), bool) else (
        dc.get("isClaimed") if isinstance(dc.get("isClaimed"), bool) else None)
    if claimed_flag is True or st_s in _DC_CLAIMED:
        kind = "claimed"
    elif dc.get("canClaim") is True or st_s in _DC_AVAILABLE:
        kind = "available"
    elif not st_s and claimed_flag is False and (amt or 0) > 0:
        kind = "available"
    else:
        kind = "none"
    return {"present": True, "kind": kind, "amount": amt, "status": st_s or "-"}


def _dc_available_msg(amt, bal) -> str:
    seg = f"今日可领 {int(amt)} 积分" if (isinstance(amt, (int, float)) and amt > 0) else "今日有签到积分待领取"
    return (seg + "：需在 Loomy 客户端「每日积分签到」海报点击「立即领取」完成"
            "（官方网页领取需极验安全验证，程序不虚报已领） · 剩余额度 "
            + (str(int(bal)) if isinstance(bal, (int, float)) and not isinstance(bal, bool) else "读取中"))


def _me_ok(st, j) -> bool:
    if st != 200 or not isinstance(j, dict) or _is_auth_err(st, j):
        return False
    if j.get("success") is True:
        return True
    return bool(j.get("data") or j.get("user") or j.get("userId") or j.get("id") or j.get("uid"))


def run(cred: dict, ctx: dict) -> dict:
    cred = dict(cred or {})
    proxy = ctx.get("proxy") or ""
    token = extract_token(cred)
    cookie = extract_cookie(cred)
    has_sess = has_web_session(cookie)
    if not token and not has_sess and not cookie:
        return result("fail", "缺少 Loomy 凭据（loomy_web_session Cookie 或 access_token / auth-session.json）：请点「网页登录添加」采集", auth_failed=True)
    if not token and not has_sess:
        return result("fail", "Cookie 中未找到 loomy_web_session / access_token：请登录 Loomy 网页版后重新采集完整 Cookie", auth_failed=True)

    try:
        # 1. 只读预检（Web 会话 points-summary + 客户端 records）
        sst, sj, sbal = _get_points_summary(cookie, proxy) if cookie else (None, {}, None)
        rst, rj, rbal, rdaily = _get_records(token, proxy, cookie)
        ok_sum = _summary_session_ok(sst, sj, sbal)
        ok_rec = (str(rj.get("code") or "") == "000000")
        if not ok_sum and cookie and not ok_rec:
            mst, mj = _get_me(cookie, proxy)
            if _me_ok(mst, mj):
                ok_sum = True
                if sbal is None:
                    _, _, sbal = _get_points_summary(cookie, proxy)

        if not ok_sum and not ok_rec:
            if _is_auth_err(rst, rj) or _is_auth_err(sst, sj):
                return result("fail", f"登录态已失效（{_text_of(rj or sj)[:60] or rst or sst}）：请重新登录 Loomy 采集 Cookie",
                              auth_failed=True)
            if cookie and (rst is None or sst is None):
                return result("fail", f"网络查询失败（summary HTTP {sst}，records HTTP {rst}）：请检查网络后重试")

        bal_before = rbal if (ok_rec and rbal is not None) else (sbal if sbal is not None else rbal)
        dcv = _daily_checkin_view(sj)
        sess_only = bool(has_sess and (not token or token == extract_session_cookie_value(cred)))

        # 2. 先看只读状态是否今日已发（防重复写与防假成功）
        found_before, amt_before = _today_login_grant(rj) if ok_rec else (False, 0)
        if dcv["present"] and dcv["kind"] == "claimed":
            amt_c = dcv["amount"] or amt_before or 0
            msg_c = f"今日已签（{int(amt_c)} 分）" if amt_c > 0 else "今日已签（每日积分已发放）"
            return result("already", msg_c + (f" · 剩余额度 {bal_before}" if bal_before is not None else ""), points=int(amt_c), balance=bal_before)
        if found_before:
            msg = f"今日已签（{amt_before} 分）" if amt_before > 0 else "今日已签（登录积分已发放）"
            if bal_before is not None:
                msg += f" · 剩余额度 {bal_before}"
            return result("already", msg, points=amt_before, balance=bal_before)

        # 纯网页会话（loomy_web_session）在官方 Web dailyCheckIn 模型下不走客户端 loomyad 接口，如实给出状态与操作路径
        if sess_only and dcv["present"] and dcv["kind"] in ("available", "none"):
            if dcv["kind"] == "available":
                return result("wait", _dc_available_msg(dcv["amount"], bal_before) + ("（点「体检」可复查最新状态）"), points=0, balance=bal_before)
            return result("wait", f"今日暂无可领取积分（官方每日签到状态 {dcv['status']}）"
                          + (f" · 剩余额度 {bal_before}" if bal_before is not None else ""), points=0, balance=bal_before)

        # 3. 执行每日登录积分发放请求（幂等接口；token 与 cookie 都带上以兼容客户端和网页会话）
        st, text, _ = http_call("POST", LOOMYAD + "/api/v1/points/first-login",
                                headers=_tok_headers(token, cookie), body="{}",
                                timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
        j = is_json_dict(text) or {}
        if _is_auth_err(st, j):
            # 网页会话或查询接口确认凭据有效、但客户端发放接口拒权时，如实降级为 wait，绝不谎报签到成功或误报登录态失效
            if ok_sum or ok_rec:
                if dcv["present"] and dcv["kind"] == "available":
                    return result("wait", _dc_available_msg(dcv["amount"], sbal if sbal is not None else bal_before),
                                  points=0, balance=(sbal if sbal is not None else bal_before))
                return result("wait",
                              "凭据有效（会话已验证），但积分发放接口（loomyad）未接受当前会话鉴权，未执行成功；可在 Loomy 客户端内登录领取或从客户端导入凭据"
                              + (f" · 剩余额度 {sbal}" if sbal is not None else ""),
                              balance=(bal_before if bal_before is not None else sbal))
            return result("fail", f"积分发放接口鉴权未通过（{(_text_of(j) or str(st))[:80]}），请重新登录", auth_failed=True)

        code = str(j.get("code") or "")
        desc = _text_of(j)
        daily_pts = None
        if code == "000000" and isinstance(j.get("data"), dict):
            dd = j["data"]
            inner = dd.get("data") if isinstance(dd.get("data"), dict) else {}
            daily_pts = num(dd.get("dailyBalance"), num(inner.get("dailyBalance"),
                         num(dd.get("points"), num(inner.get("points"), num(dd.get("amount"), None)))))

        granted = code == "000000"
        already = (not granted) and (
            code == "020002"
            or (code == "100002" and any(k in desc for k in ALREADY_KEYWORDS))
            or any(k in desc for k in ALREADY_KEYWORDS)
        )

        rst2, rj2, rbal2, _ = _get_records(token, proxy, cookie)
        ok_rec2 = (str(rj2.get("code") or "") == "000000")
        bal_after = rbal2 if rbal2 is not None else bal_before
        if bal_after is None and cookie:
            _, _, sbal2 = _get_points_summary(cookie, proxy)
            if sbal2 is not None:
                bal_after = sbal2

        found_after, amt_after = _today_login_grant(rj2) if ok_rec2 else (False, 0)
        rem_s = f" · 剩余额度 {bal_after}" if bal_after is not None else ""

        if granted:
            if daily_pts is not None and daily_pts > 0:
                pts = int(daily_pts)
            elif amt_after > 0:
                pts = amt_after
            elif bal_after is not None and bal_before is not None and bal_after > bal_before:
                pts = int(bal_after - bal_before)
            else:
                pts = 0
            msg = f"签到成功 +{pts} 积分" if pts > 0 else "签到成功（积分已发放）"
            return result("success", msg + rem_s, points=pts, balance=bal_after)

        if already or found_after:
            pts = amt_after if amt_after > 0 else (int(daily_pts) if daily_pts else 0)
            msg = (f"今日已签（{pts} 分）" if pts > 0 else "今日已签（登录积分已发放）")
            return result("already", msg + rem_s, points=pts, balance=bal_after)

        return result("fail", f"Loomy 未确认发放（code={code or '-'}）：{desc[:120] or '服务端未返回说明'}", balance=bal_after)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{type(e).__name__}: {str(e)[:120]}")


def probe(cred: dict, ctx: dict) -> dict:
    """纯只读验证（points-summary + records），绝不调用 first-login 写接口。"""
    cred = dict(cred or {})
    proxy = ctx.get("proxy") or ""
    token = extract_token(cred)
    cookie = extract_cookie(cred)
    try:
        rbal = rdaily = None
        sst, sj, sbal = (None, {}, None)
        rst = None
        rj = {}
        if token or cookie:
            rst, rj, rbal, rdaily = _get_records(token, proxy, cookie)
        if cookie:
            sst, sj, sbal = _get_points_summary(cookie, proxy)

        ok_rec = str(rj.get("code") or "") == "000000"
        ok_sum = _summary_session_ok(sst, sj, sbal)
        me_ok = False
        if not ok_sum and not ok_rec and cookie:
            mst, mj = _get_me(cookie, proxy)
            me_ok = _me_ok(mst, mj)

        if ok_rec or ok_sum or me_ok:
            bal = (rbal if (ok_rec and rbal is not None) else (sbal if sbal is not None else rbal))
            rem_s = f" · 剩余额度 {bal}" if bal is not None else ""
            if ok_sum:
                dcv = _daily_checkin_view(sj)
                if dcv["present"]:
                    if dcv["kind"] == "claimed":
                        amt_c = dcv["amount"] or 0
                        body_c = f"（{amt_c} 分）" if amt_c > 0 else "（每日积分已发放）"
                        return result("already", "凭据有效 · 今日已签" + body_c + rem_s, points=amt_c, balance=bal)
                    if dcv["kind"] == "available":
                        amt_a = dcv["amount"] or 0
                        seg_a = (f"（今日额度 {amt_a}，需在 Loomy 客户端点「立即领取」）" if amt_a > 0
                                 else "（需在 Loomy 客户端点「立即领取」）")
                        return result("success", "凭据有效 · 今日可领" + (f" {amt_a} 积分" if amt_a > 0 else "") + seg_a + rem_s,
                                      points=0, balance=bal)
                    return result("wait", f"凭据有效 · 今日暂无可领取积分（官方每日签到状态 {dcv['status']}）" + rem_s,
                                  points=0, balance=bal)
            if ok_rec:
                found, amt = _today_login_grant(rj)
                if found:
                    msg = f"凭据有效 · 今日已签" + (f"（{amt} 分）" if amt > 0 else "")
                    return result("already", msg + rem_s, points=amt, balance=bal)
                msg = "凭据有效 · 今日待签到" + (f"（当前每日额度 {rdaily}）" if rdaily else "")
                return result("success", msg + rem_s, balance=bal)
            via = "积分概览接口" if ok_sum else "会话信息接口"
            return result("success", f"凭据有效（{via}验证通过，未执行签到）" + rem_s, balance=bal)
        if _is_auth_err(rst, rj) or _is_auth_err(sst, sj):
            return result("fail", f"登录态无效或已过期（{_text_of(rj or sj)[:80] or rst or sst}）", auth_failed=True)
        return result("fail", f"未通过只读校验（records code={rj.get('code') or rst}，summary HTTP {sst}）", auth_failed=True)
    except Exception as e:
        return result("fail", f"网络/接口异常：{e}")
