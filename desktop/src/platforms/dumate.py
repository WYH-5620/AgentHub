# -*- coding: utf-8 -*-
"""百度搭子 DuMate（百度智能云每日登录奖励，双端：网页端 200 + 客户端 300 = 500 分/天）。

实测协议要点（2026-12-25 验证）：
  1. 服务端按请求头 X-Dumate-Client-Type 区分 web / desktop 两端，hasIssued 仅代表「当前这一端」。
  2. 领取 POST /api/dumate/points/loginBonus 必须同时满足：
       - 请求头 dumate-version（官方客户端最低版本强校验，旧版/缺失回 410105「您当前版本无法参加此活动」）
       - 请求头 X-Dumate-Client-Type + csrftoken（取 cookie bce-user-info 去引号）
       - 请求体 {"riskContext": {}}（缺 riskContext 同样回 410105）
  3. 版本号默认 1.0.104，自动从百度官方更新动态页解析最高 v1.0.N，遇 410105 强制刷新版本重试 1 次；
     可用环境变量 DUMATE_APP_VERSION 固定锁定。
  4. 查询积分总览 quota_overview 必须带 ignoreLoginBonus=true，否则查询动作本身会触发签到！
"""
import os
import re
import time

from .common import (
    NetError,
    UnsafeUrl,
    http_call,
    is_json_dict,
    num,
    parse_cookie,
    result,
    streak_from_dates,
    today_date_str,
    truthy,
)

HOST = "https://console.bce.baidu.com"
ALLOWED_HOSTS = ("bce.baidu.com", "baidu.com")
P_INFO = "/api/dumate/points/loginBonusInfo"
P_CLAIM = "/api/dumate/points/loginBonus"
P_QUOTA = "/api/dumate/points/quota_overview?timezone=Asia%2FShanghai&clientType=desktop&ignoreLoginBonus=true"
CHANGELOG_URL = "https://cloud.baidu.com/doc/Dumate/s/cmmu7shvw"
CSRF_COOKIE = "bce-user-info"

DEFAULT_APP_VERSION = "1.0.104"
DUMATE_CHANNEL = "1064598n"
END_ORDER = (("web", "网页端", 200), ("desktop", "客户端", 300))

_VERSION_CACHE = {"ver": "", "ts": 0.0}
_LAST_RESOLVE_FAIL = {"ts": 0.0}


def csrf_of(cookie: str) -> str:
    v = parse_cookie(cookie).get(CSRF_COOKIE) or ""
    return v.strip().strip('"')


def has_session(cookie: str) -> bool:
    m = parse_cookie(cookie)
    return bool((m.get("BDUSS") or "").strip() and (m.get(CSRF_COOKIE) or "").strip())


def _vtuple(v: str) -> tuple:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", str(v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def parse_latest_version(html: str) -> str | None:
    nums = [int(x) for x in re.findall(r"v1\.0\.(\d+)\b", str(html or ""))]
    if not nums:
        nums = [int(x) for x in re.findall(r'"version"\s*:\s*"1\.0\.(\d+)"', str(html or ""))]
    return f"1.0.{max(nums)}" if nums else None


def resolve_app_version(proxy: str = "", force_refresh: bool = False) -> str:
    pinned = (os.environ.get("DUMATE_APP_VERSION") or "").strip()
    if pinned:
        return pinned
    now = time.time()
    if not force_refresh and _VERSION_CACHE["ver"] and now - _VERSION_CACHE["ts"] < 6 * 3600:
        return _VERSION_CACHE["ver"]
    # 失败冷却 10 分钟，避免批量签到时每个账号都卡一次官方页超时
    if not force_refresh and now - _LAST_RESOLVE_FAIL["ts"] < 600:
        return _VERSION_CACHE["ver"] or DEFAULT_APP_VERSION
    ver = DEFAULT_APP_VERSION
    try:
        st, html, _ = http_call(
            "GET", CHANGELOG_URL,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                     "Accept": "text/html"},
            timeout=8, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS,
        )
        if st == 200 and html:
            latest = parse_latest_version(html)
            if latest and _vtuple(latest) >= _vtuple(DEFAULT_APP_VERSION):
                ver = latest
    except Exception:
        pass
    if ver == DEFAULT_APP_VERSION and force_refresh:
        _LAST_RESOLVE_FAIL["ts"] = now
    _VERSION_CACHE["ver"] = ver
    _VERSION_CACHE["ts"] = now
    return ver


def _ua(version: str) -> str:
    return (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"DuMate/{version} Chrome/150.0.7871.114 Electron/43.1.1 Safari/537.36")


def headers(cookie: str, client_type: str = "desktop", version: str = DEFAULT_APP_VERSION, post: bool = False) -> dict:
    h = {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": HOST,
        "Referer": HOST + "/",
        "Cookie": cookie,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": _ua(version),
        "dumate-version": version,
        "X-Dumate-Client-Type": client_type,
        "X-Dumate-Channel": DUMATE_CHANNEL,
    }
    c = csrf_of(cookie)
    if c:
        h["csrftoken"] = c
    return h


def _fetch(method: str, url: str, cookie: str, body=None, proxy: str = "",
           client_type: str = "desktop", version: str = DEFAULT_APP_VERSION):
    st, text, hdrs = http_call(method, url, headers=headers(cookie, client_type, version, method == "POST"),
                               body=body, timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    t = (text or "").strip()
    if st in (301, 302, 303, 307, 308):
        return None, "登录态已失效（跳转登录页）：请重新登录百度智能云", True
    if t.startswith("<"):
        return None, ("登录态已失效（上游返回登录页）" if st == 200 else f"HTTP {st}：上游返回网页"), st == 200
    doc = is_json_dict(text)
    if doc is None:
        return None, f"HTTP {st}：响应非 JSON（{t[:100] or '空响应'}）", st in (401, 403)
    if st in (401, 403):
        return None, f"登录态已失效（HTTP {st}）：请重新登录百度智能云", True
    msg = doc.get("message")
    mtxt = msg if isinstance(msg, str) else (str(msg) if msg else "")
    if isinstance(msg, dict) and msg.get("redirect"):
        return None, "登录态已失效：请重新登录百度智能云", True
    if "登录凭证已过期" in mtxt or "重新登录" in mtxt or (isinstance(msg, str) and "login" in mtxt.lower() and "bce" in mtxt.lower()):
        # 注意：缺 csrftoken 也会报「登录凭证已过期」，但我们已保证携带 csrftoken；仍优先按鉴权/会话异常提示
        return doc, f"接口提示登录凭证失效：{mtxt[:80]}（如刚登录可点「重新登录」重采 Cookie）", True
    return doc, "", False


def _res_of(doc):
    if not isinstance(doc, dict):
        return {}
    r = doc.get("result")
    if isinstance(r, dict):
        return r
    d = doc.get("data")
    return d if isinstance(d, dict) else {}


def _info(cookie: str, proxy: str, client_type: str = "web", version: str = DEFAULT_APP_VERSION):
    doc, err, auth = _fetch("GET", HOST + P_INFO, cookie, None, proxy, client_type, version)
    if doc is not None and not err and (doc.get("code") not in (0, None) or doc.get("success") is False):
        m = doc.get("message")
        mtxt = m if isinstance(m, str) else str(m or "")
        return None, f"状态查询失败 code={doc.get('code')} {mtxt[:80]}".strip(), False
    return doc, err, auth


def _quota_balance(cookie: str, proxy: str, version: str) -> float | None:
    """只读查询剩余额度（必须带 ignoreLoginBonus=true 防触发签到）。"""
    try:
        doc, err, _ = _fetch("GET", HOST + P_QUOTA, cookie, None, proxy, "desktop", version)
        if not doc or err or doc.get("code") not in (0, None) or doc.get("success") is False:
            return None
        r = _res_of(doc)
        total = num(r.get("totalPoints"), None)
        used = num(r.get("usedPoints"), None)
        try:
            ft, fu = float(total or 0), float(used or 0)
        except (TypeError, ValueError):
            ft = fu = 0.0
        if ft > 0:
            rem = max(0.0, ft - fu)
            return int(rem) if rem.is_integer() else round(rem, 2)
        # totalPoints 为 0 时按有效积分包（subscription + incremental）剩余求和兜底
        pkg_rem = 0.0
        found = False
        for key in ("subscription", "incremental"):
            arr = r.get(key)
            if not isinstance(arr, list):
                continue
            for it in arr:
                if not isinstance(it, dict):
                    continue
                if it.get("status") not in (None, "active"):
                    continue
                try:
                    pt, pu = float(it.get("totalPoints") or 0), float(it.get("usedPoints") or 0)
                except (TypeError, ValueError):
                    continue
                if pt > 0:
                    found = True
                    pkg_rem += max(0.0, pt - pu)
        if found:
            return int(pkg_rem) if float(pkg_rem).is_integer() else round(pkg_rem, 2)
        return int(ft) if ft.is_integer() else round(ft, 2)
    except Exception:
        return None


def _days_set(res: dict) -> set:
    days = res.get("signInDays")
    out = set()
    if isinstance(days, list):
        for d in days:
            s = str(d or "")[:10]
            if len(s) == 10 and s[4] == "-":
                out.add(s)
    return out


def _end_today_pts(ct: str, res: dict, default_pts: int) -> int:
    toast = str(res.get("issuedToast") or "")
    m = re.search(r"已领取\s*(\d+)\s*积分", toast)
    if m:
        return int(m.group(1))
    return int(default_pts)


def _fmt_rem(bal) -> str:
    if bal is None:
        return ""
    if isinstance(bal, float) and bal.is_integer():
        bal = int(bal)
    return f" · 剩余额度 {bal}"


def _is_version_reject(doc) -> bool:
    if not isinstance(doc, dict):
        return False
    code = num(doc.get("code"), None)
    msg = doc.get("message")
    txt = msg if isinstance(msg, str) else str(msg or "")
    return code == 410105 or ("版本" in txt and ("无法参加" in txt or "更新" in txt))


def _claim_one(cookie: str, proxy: str, ct: str, version: str):
    """领取单端一次。返回 (ok, err_msg, auth_failed, version_rejected)。"""
    doc, err, auth = _fetch("POST", HOST + P_CLAIM, cookie, {"riskContext": {}}, proxy, ct, version)
    if doc is None:
        return False, err or "领取请求失败", auth, False
    if _is_version_reject(doc):
        return False, "客户端版本校验未通过（410105）", False, True
    code = doc.get("code")
    ok_flag = (code in (0, None, 200)) and (doc.get("success") is not False)
    if ok_flag:
        # 若 result 明确为 False 也视为未生效（交由回读 hasIssued 复核）
        return True, "", False, False
    msg = doc.get("message")
    txt = msg if isinstance(msg, str) else (str(msg.get("global") or msg) if isinstance(msg, dict) else str(msg or ""))[:120]
    low = txt.lower()
    if any(k in txt for k in ("已领取", "已签到", "已签", "重复")) or "already" in low:
        return True, "", False, False
    return False, (txt or f"code={code}"), False, False


def run(cred: dict, ctx: dict) -> dict:
    cookie = (cred.get("cookie") or "").strip()
    proxy = ctx.get("proxy") or ""
    if not cookie:
        return result("fail", "缺少百度智能云 Cookie：请点「网页登录添加」采集", auth_failed=True)
    if not has_session(cookie):
        return result("fail", "Cookie 里缺少 BDUSS / bce-user-info（当前是未登录态）：请登录后再采集", auth_failed=True)

    version = resolve_app_version(proxy)
    before = {}
    after = {}
    issued_before = set()
    newly_claimed = []
    end_errors = {}
    all_days = set()

    try:
        for ct, _label, _face in END_ORDER:
            info, ierr, iauth = _info(cookie, proxy, ct, version)
            if info is None:
                if iauth:
                    return result("fail", ierr, auth_failed=True)
                end_errors[ct] = ierr or "状态查询失败"
                continue
            res = _res_of(info)
            before[ct] = res
            all_days |= _days_set(res)
            if truthy(res.get("hasIssued")):
                issued_before.add(ct)

        # 对未签端依次领取（只领一次；仅版本拒绝允许刷新版本重试一次）
        for ct, _label, _face in END_ORDER:
            if ct in issued_before or ct not in before:
                continue
            ok_c, cerr, cauth, vrej = _claim_one(cookie, proxy, ct, version)
            if vrej:
                new_ver = resolve_app_version(proxy, force_refresh=True)
                # 若官方页拉到的版本没变，再尝试已知较新的基线版本兜底一次
                candidates = [new_ver] if new_ver != version else []
                if DEFAULT_APP_VERSION != version and DEFAULT_APP_VERSION not in candidates:
                    candidates.append(DEFAULT_APP_VERSION)
                for v2 in candidates[:2]:
                    version = v2
                    ok_c, cerr, cauth, vrej = _claim_one(cookie, proxy, ct, version)
                    if not vrej:
                        break
            if cauth:
                return result("fail", f"领取时登录态校验失败：{cerr}", auth_failed=True)
            # 无论返回体如何，都回读 loginBonusInfo 的 hasIssued 作为真实到账依据
            info2, _e2, _ = _info(cookie, proxy, ct, version)
            res2 = _res_of(info2) if info2 else {}
            all_days |= _days_set(res2)
            if truthy(res2.get("hasIssued")):
                after[ct] = res2
                if ct not in issued_before:
                    newly_claimed.append(ct)
            else:
                end_errors[ct] = cerr or "领取后状态未变为已签"

        # 汇总两端最新状态
        for ct, _label, _face in END_ORDER:
            if ct not in after:
                info3, _e3, _ = _info(cookie, proxy, ct, version)
                if info3:
                    after[ct] = _res_of(info3)
                    all_days |= _days_set(after[ct])
        bal = _quota_balance(cookie, proxy, version)
        issued_now = {ct for ct, _l, _f in END_ORDER if truthy((after.get(ct) or {}).get("hasIssued"))}
        today_pts = 0
        for ct, _l, face in END_ORDER:
            if ct in issued_now:
                today_pts += _end_today_pts(ct, after.get(ct) or {}, face)
        if bal is None:
            # 积分总览不可用时退回 loginBonusInfo 累计积分仅作余额兜底显示（不写死）
            tot = num((after.get("web") or after.get("desktop") or {}).get("totalPoints"), None)
            bal = int(tot) if tot is not None else None

        if today_pts > 0 or (all_days and issued_now):
            all_days.add(today_date_str()) if issued_now else None
        streak = streak_from_dates(all_days)
        st_s = f" · 已连续 {streak} 天" if streak > 0 else ""
        rem_s = _fmt_rem(bal) if bal is not None else ""
        if bal is None and rem_s == "":
            tp_all = num((after.get("web") or {}).get("totalPoints"), None)
            if tp_all is not None:
                rem_s = f" · 累计 {tp_all} 积分"

        if not issued_now:
            detail = "；".join(f"{lbl}：{end_errors.get(ct, '未领取')}" for ct, lbl, _f in END_ORDER if end_errors.get(ct))
            return result("fail", "领取失败：" + (detail or "两端均未能领取，请稍后重试"), balance=bal)

        if len(issued_now) == 2 and not newly_claimed and not end_errors:
            msg = f"今日已签（{today_pts} 积分）{st_s}{rem_s}（网页端+客户端均已领）"
            return result("already", msg, points=today_pts, balance=bal)

        if len(issued_now) == 2:
            msg = f"签到成功（今日已领 {today_pts} 积分）{st_s}{rem_s}"
            return result("success", msg, points=today_pts, balance=bal)

        # 部分端已签（1/2）
        signed_labels = "+".join(lbl for ct, lbl, _f in END_ORDER if ct in issued_now)
        err_txt = "；".join(f"{lbl}未领：{end_errors.get(ct, '')[:50]}" for ct, lbl, _f in END_ORDER if ct not in issued_now)
        if newly_claimed:
            msg = f"签到成功（{signed_labels} +{today_pts} 分，今日共 {today_pts} 分）"
        else:
            msg = f"今日已签（{signed_labels} {today_pts} 分，今日仅部分端已签）"
        if err_txt:
            msg += f" · {err_txt}"
        return result("success" if newly_claimed else "already", msg + st_s + rem_s,
                      points=today_pts, balance=bal)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{type(e).__name__}: {str(e)[:140]}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读查询网页端+客户端签到状态与剩余额度，绝不调用 loginBonus 领取接口。"""
    cookie = (cred.get("cookie") or "").strip()
    proxy = ctx.get("proxy") or ""
    if not has_session(cookie):
        return result("fail", "Cookie 缺少 BDUSS 或 bce-user-info", auth_failed=True)
    version = _VERSION_CACHE["ver"] or resolve_app_version(proxy)
    try:
        issued = set()
        all_days = set()
        today_pts = 0
        pending_pts = 0
        avail_errs = []
        for ct, lbl, face in END_ORDER:
            info, ierr, iauth = _info(cookie, proxy, ct, version)
            if info is None:
                if iauth:
                    return result("fail", ierr, auth_failed=True)
                avail_errs.append(f"{lbl}状态查询失败")
                continue
            res = _res_of(info)
            all_days |= _days_set(res)
            if truthy(res.get("hasIssued")):
                issued.add(ct)
                today_pts += _end_today_pts(ct, res, face)
            else:
                pending_pts += face
        bal = _quota_balance(cookie, proxy, version)
        if issued:
            all_days.add(today_date_str())
        streak = streak_from_dates(all_days)
        st_s = f" · 已连续 {streak} 天" if streak > 0 else ""
        rem_s = _fmt_rem(bal)
        if bal is None:
            tp = num(((info or {}).get("result") or {}).get("totalPoints"), None)
            if tp is not None:
                rem_s = f" · 累计 {tp} 积分"
        if len(issued) == 2:
            return result("already", f"凭据有效 · 今日已签（{today_pts} 分）{st_s}{rem_s}",
                          points=today_pts, balance=bal)
        if len(issued) == 1:
            return result("success",
                          f"凭据有效 · 今日待签（一端已领 {today_pts} 分，还可领 {pending_pts} 分）{st_s}{rem_s}",
                          balance=bal)
        if len(avail_errs) == 2:
            return result("fail", "两端签到状态查询均失败：" + avail_errs[0], balance=bal)
        return result("success",
                      f"凭据有效 · 今日待签到（双端可领 {pending_pts} 分）{st_s}{rem_s}" if pending_pts else
                      f"凭据有效 · 今日可领{st_s}{rem_s}",
                      balance=bal)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络异常：{e}")
    except Exception as e:
        return result("fail", f"网络/接口异常：{str(e)[:120]}")
