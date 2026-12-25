# -*- coding: utf-8 -*-
"""WorkBuddy 每日签到（国内 codebuddy.cn / 国际 workbuddy.ai）。
协议对齐仓库 backend/signbot/workbuddy.py、wb_assets.py 与 Android WbMulti.kt。
"""
import math
import time

from .common import NetError, UnsafeUrl, http_call, is_json_dict, num, result, truthy

ALLOWED_HOSTS = ("codebuddy.cn", "workbuddy.ai", "workbuddy.cn", "copilot.tencent.com")
CN_CHAT_BASE = "https://copilot.tencent.com"
CN_BILLING_BASE = "https://www.codebuddy.cn"
GLOBAL_BASE = "https://www.workbuddy.ai"
CLIENT_UA = "CLI/2.63.2 CodeBuddy/2.63.2"

STATUS_PATH = "/v2/billing/meter/checkin-activity-status"
CLAIM_PATH = "/v2/billing/meter/daily-checkin"
REFRESH_PATH = "/v2/plugin/auth/token/refresh"
BALANCE_PATH = "/v2/billing/meter/get-user-resource"

AUTH_CODES = (401, 403, -401, 40101, 40102, 40103)


def is_global(cred: dict) -> bool:
    if str(cred.get("variant") or "").lower() == "ai":
        return True
    return "workbuddy.ai" in (cred.get("domain") or "").lower()


def billing_base(cred: dict) -> str:
    return GLOBAL_BASE if is_global(cred) else CN_BILLING_BASE


def chat_base(cred: dict) -> str:
    return GLOBAL_BASE if is_global(cred) else CN_CHAT_BASE


def _common_headers(cred: dict) -> dict:
    ref = billing_base(cred)
    return {
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": ref,
        "Referer": ref + "/",
        "User-Agent": CLIENT_UA,
    }


def billing_headers(cred: dict) -> dict:
    h = _common_headers(cred)
    h.update({
        "Authorization": "Bearer " + (cred.get("access_token") or ""),
        "Accept": "application/json",
        "Content-Type": "application/json",
    })
    if cred.get("uid"):
        h["X-User-Id"] = str(cred["uid"])
    if cred.get("enterprise_id"):
        h["X-Enterprise-Id"] = str(cred["enterprise_id"])
        h["X-Tenant-Id"] = str(cred["enterprise_id"])
    if cred.get("domain"):
        h["X-Domain"] = str(cred["domain"])
    return h


def _post(url: str, headers: dict, body=None, proxy: str = ""):
    st, text, _ = http_call("POST", url, headers=headers, body=body if body is not None else {},
                            timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    if st in (401, 403):
        raise PermissionError(f"凭据被拒绝（HTTP {st}）")
    doc = is_json_dict(text)
    if doc is None:
        raise NetError(f"HTTP {st} 返回非 JSON：{text[:120] or '(空响应)'}")
    return st, doc


def fetch_status(cred: dict, proxy: str = "") -> dict:
    st, env = _post(billing_base(cred) + STATUS_PATH, billing_headers(cred), {}, proxy)
    if st in (401, 403):
        raise PermissionError(f"凭据被拒绝（HTTP {st}）")
    code = num(env.get("code"), -1)
    data = env.get("data") if isinstance(env.get("data"), dict) else {}
    if code != 0 and not data:
        raise PermissionError(f"状态接口返回 code={code} {env.get('msg') or ''}") if code in AUTH_CODES else RuntimeError(f"状态接口异常 code={code} {env.get('msg') or env.get('message') or ''}")
    return {
        "today_checked_in": truthy(data.get("today_checked_in")) or truthy(data.get("todayCheckedIn")),
        "streak_days": int(num(data.get("streak_days"), 0) or 0),
        "daily_credit": int(num(data.get("daily_credit"), 0) or 0),
        "today_credit": int(num(data.get("today_credit"), 0) or 0),
        "active": data.get("active") is not False,
        "active_raw": data.get("active"),
        "msg": str(env.get("msg") or ""),
    }


def claim_daily(cred: dict, proxy: str = "") -> dict:
    st, env = _post(billing_base(cred) + CLAIM_PATH, billing_headers(cred), {}, proxy)
    if st in (401, 403):
        raise PermissionError(f"凭据被拒绝（HTTP {st}）")
    code = num(env.get("code"), -1)
    msg = str(env.get("msg") or env.get("message") or "")
    if code != 0:
        low = msg.lower()
        if any(k in low for k in ("已签", "已经签到", "今日已", "already", "重复领取")):
            data = env.get("data") or {}
            return {"already": True, "credit": int(num(data.get("credit"), 0) or 0), "streak_days": int(num(data.get("streak_days"), 0) or 0), "msg": msg}
        # 10001 风控层拒绝等按「当前没有可领取活动」如实说明，不伪报签到成功入账
        if code == 10001 or "活动" in msg or "风控" in msg or "频繁" in msg:
            return {"no_activity": True, "reason": msg or f"code={code}"}
        raise RuntimeError(f"签到接口返回 code={code} {msg}".strip())
    data = env.get("data") if isinstance(env.get("data"), dict) else {}
    return {
        "credit": int(num(data.get("credit"), 0) or 0),
        "streak_days": int(num(data.get("streak_days"), 0) or 0),
    }


def held_credits(cred: dict, proxy: str = "") -> float | None:
    try:
        st, env = _post(billing_base(cred) + BALANCE_PATH, billing_headers(cred), {}, proxy)
        if st != 200 or num(env.get("code"), 0) != 0:
            return None
        data = env.get("data") or {}
        accounts = ((data.get("Response") or {}).get("Data") or {}).get("Accounts") or data.get("Accounts") or []
        total = 0.0
        found = False
        for a in accounts:
            if not isinstance(a, dict):
                continue
            rem_v = a.get("CapacityRemainPrecise")
            try:
                rem = float(rem_v) if rem_v is not None else 0.0
            except Exception:
                continue
            cyc = a.get("CycleCapacityRemainPrecise")
            cyc_size = a.get("CycleCapacitySizePrecise")
            try:
                cs = float(cyc_size) if cyc_size is not None else 0.0
            except Exception:
                cs = 0.0
            if cyc is not None and cs > 0:
                try:
                    rem = min(rem, float(cyc))
                except Exception:
                    pass
            total += rem
            found = True
        # 向下取整与官网积分明细一致
        return math.floor(total) if found else None
    except Exception:
        return None


def refresh(cred: dict, proxy: str = "") -> dict:
    rt = (cred.get("refresh_token") or "").strip()
    if not rt:
        raise RuntimeError("没有 refreshToken，无法自动续期")
    h = _common_headers(cred)
    h.update({"Accept": "application/json", "Content-Type": "application/json",
              "X-Refresh-Token": rt, "X-Auth-Refresh-Source": "workbuddy"})
    last_err = None
    for base, src in ((chat_base(cred), "workbuddy"), (billing_base(cred), "plugin")):
        hh = dict(h)
        hh["X-Auth-Refresh-Source"] = src
        try:
            st, env = _post(base + REFRESH_PATH, hh, {}, proxy)
            if st in (401, 403):
                last_err = RuntimeError("refresh token 被拒绝，请重新登录 WorkBuddy")
                continue
            if num(env.get("code"), -1) == 0:
                d = env.get("data") or {}
                tok = d.get("accessToken") or d.get("access_token")
                if tok:
                    nc = dict(cred)
                    nc["access_token"] = tok
                    nc["refresh_token"] = d.get("refreshToken") or d.get("refresh_token") or rt
                    exp = num(d.get("expiresAt"), 0) or 0
                    nc["expires_at"] = exp
                    nc["last_refresh"] = int(time.time())
                    return nc
            last_err = RuntimeError(f"刷新失败 code={env.get('code')} {env.get('msg') or ''}")
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("自动续期失败")


def _oauth_poll_refresh(cred: dict) -> dict:
    """OAuth 刚拿到的 token 也支持走 plugin 端点刷新（X-Domain 等头保持一致）。"""
    return refresh(cred)


def _save_ctx(cred: dict, ctx: dict) -> None:
    fn = ctx.get("save_cred")
    if callable(fn):
        try:
            fn(cred)
        except Exception:
            pass


def run(cred: dict, ctx: dict) -> dict:
    proxy = ctx.get("proxy") or ""
    cred = dict(cred or {})
    if not (cred.get("access_token") or "").strip():
        return result("fail", "缺少 WorkBuddy accessToken：请点「网页登录添加」或粘贴凭据", auth_failed=True)

    refreshed_note = ""
    try:
        st = fetch_status(cred, proxy)
    except PermissionError as pe:
        try:
            cred = refresh(cred, proxy)
            _save_ctx(cred, ctx)
            refreshed_note = "（已自动续期）"
            st = fetch_status(cred, proxy)
        except Exception as e2:
            return result("fail", f"{pe}；自动续期也失败：{e2}。请重新登录 WorkBuddy。", auth_failed=True)
    except (NetError, UnsafeUrl, RuntimeError) as e:
        return result("fail", str(e))

    try:
        held = held_credits(cred, proxy)
        if st["today_checked_in"]:
            msg = f"{refreshed_note}今日已签到 · 连续 {st['streak_days']} 天"
            if st["today_credit"]:
                msg += f" · 今日 {st['today_credit']} 积分"
            return result("already", msg, points=st["today_credit"] if st["today_credit"] else 0, balance=held)
        if not st["active"] and st.get("active_raw") is False:
            return result("wait", f"{refreshed_note}该账号当前未开启签到活动（active=false）" + (f" · 当前积分 {int(held)}" if held is not None else ""), balance=held)

        res = claim_daily(cred, proxy)
        if res.get("no_activity"):
            return result("wait", f"{refreshed_note}该账号当前没有可领取的签到活动（{res.get('reason') or '未命中活动/风控限制'}）"
                                   + (f" · 当前积分 {int(held)}" if held is not None else ""), balance=held)
        if res.get("already"):
            held2 = held_credits(cred, proxy)
            return result("already", f"{refreshed_note}今日已签到" + (f" · 连续 {res.get('streak_days')} 天" if res.get("streak_days") else "")
                          + (f" · 当前积分 {int(held2)}" if held2 is not None else ""),
                          points=res.get("credit") or 0, balance=held2)
        held2 = held_credits(cred, proxy)
        msg = f"{refreshed_note}签到成功"
        if res.get("credit"):
            msg += f" · +{res['credit']} 积分"
        if res.get("streak_days"):
            msg += f" · 连续 {res['streak_days']} 天"
        if held2 is not None:
            msg += f" · 当前积分 {int(held2)}"
        return result("success", msg, points=res.get("credit") or 0, balance=held2)
    except PermissionError as e:
        return result("fail", f"{e}：请重新登录 WorkBuddy", auth_failed=True)
    except Exception as e:
        return result("fail", f"签到异常：{e}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读验证凭据并查余额/签到状态，不执行领取。"""
    proxy = ctx.get("proxy") or ""
    cred = dict(cred or {})
    if not cred.get("access_token"):
        return result("fail", "未配置 accessToken", auth_failed=True)
    refreshed = False
    try:
        st = fetch_status(cred, proxy)
    except PermissionError:
        try:
            cred = refresh(cred, proxy)
            _save_ctx(cred, ctx)
            refreshed = True
            st = fetch_status(cred, proxy)
        except Exception as e:
            return result("fail", f"登录态无效且自动续期失败：{e}", auth_failed=True)
    except Exception as e:
        return result("fail", f"网络/接口异常：{e}")
    held = held_credits(cred, proxy)
    tc = int(st["today_credit"]) if st.get("today_credit") else 0
    sd = int(st["streak_days"]) if st.get("streak_days") else 0
    pre = "已自动续期 · " if refreshed else ""
    if st["today_checked_in"]:
        msg = f"凭据有效 · 今日已签" + (f"（{tc} 分）" if tc else "") + (f" · 已连续 {sd} 天" if sd else "")
        if held is not None:
            msg += f" · 剩余额度 {int(held)}"
        return result("already", pre + msg, points=tc, balance=held)
    msg = "凭据有效 · 今日待签到" + (f"（今日额度 {tc}）" if tc else "") + (f" · 已连续 {sd} 天" if sd else "")
    if held is not None:
        msg += f" · 剩余额度 {int(held)}"
    return result("success", pre + msg, balance=held)
