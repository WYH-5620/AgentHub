# -*- coding: utf-8 -*-
"""Qoder（国内 qoder.com.cn / 国际 qoder.sh）每日积分领取。

与官方 H5（growth-page/activity-iframe）口径对齐：
  - 活动来自 /sash/api/v1/me/campaigns，data.campaigns 或顶层 campaigns，字段 actionType 兼容
    CLAIM_BENEFIT / claimBenefit（官方 H5 同样做归一化）。
  - claimStatus=CLAIMABLE 才可领；有积分活动且全部已领 -> already（带本期面额积分）；
    只有推广活动（如 VIEW_DETAILS）而无可领积分活动 -> probe 与 run 统一返回 wait（暂无可领），
    不再出现「体检报凭据正常、签到却报待开窗/无入口」的口径打架。
  - /api/v1/me/usage 读取剩余 Credits（user_quota + add_on_quota）。
"""
from .common import NetError, UnsafeUrl, http_call, is_json_dict, num, result

ALLOWED_HOSTS = ("qoder.com.cn", "qoder.sh")
BASE_CN = "https://openapi.qoder.com.cn"
BASE_INTL = "https://openapi.qoder.sh"
CAMPAIGNS_PATH = "/sash/api/v1/me/campaigns?clientType=10"
CLAIM_PATH = "/sash/api/v1/me/campaigns/{cid}/claim"
REFRESH_PATH = "/api/v1/deviceToken/refresh"
USAGE_PATH = "/api/v1/me/usage"
UA = "qoder/0.3.12"


def _base(cred: dict) -> str:
    return BASE_INTL if str(cred.get("region") or "cn").lower() in ("sg", "global", "intl") else BASE_CN


def _headers(token: str, machine_id: str = "") -> dict:
    h = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": UA,
        "Cosy-ClientType": "10",
        "Cosy-Version": "0.3.12",
    }
    if machine_id:
        h["Cosy-MachineId"] = machine_id
    return h


def _req(method, url, headers, body=None, proxy=""):
    st, text, _ = http_call(method, url, headers=headers, body=body, timeout=25,
                            proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    return st, text


def refresh_access_token(refresh_token: str, base: str, proxy: str = "") -> tuple:
    rt = (refresh_token or "").strip()
    if not rt:
        return "", "", "缺少 refreshToken"
    h = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA}
    try:
        st, raw = _req("POST", base + REFRESH_PATH, h, {"refresh_token": rt}, proxy)
    except (NetError, UnsafeUrl) as e:
        return "", "", str(e)
    doc = is_json_dict(raw)
    if doc is None:
        return "", "", f"续期响应非 JSON（HTTP {st}）"
    tok = (doc.get("device_token") or doc.get("token") or "").strip()
    new_rt = (doc.get("refresh_token") or "").strip() or rt
    if not tok:
        return "", "", f"续期失败（HTTP {st}）：{raw[:160]}"
    return tok, new_rt, ""


def fetch_usage(token: str, machine_id: str, base: str, proxy: str = "") -> dict:
    try:
        st, raw = _req("GET", base + USAGE_PATH, _headers(token, machine_id), None, proxy)
        if st != 200:
            return {}
        doc = is_json_dict(raw) or {}
        d = doc.get("data") if isinstance(doc.get("data"), dict) else doc
        uq = d.get("user_quota") if isinstance(d.get("user_quota"), dict) else {}
        aq = d.get("add_on_quota") if isinstance(d.get("add_on_quota"), dict) else {}
        u_rem = num(uq.get("remaining"), None)
        a_rem = num(aq.get("remaining"), None)
        u_used = num(uq.get("used"), 0) or 0
        a_used = num(aq.get("used"), 0) or 0
        # remaining 为 0 也是真实值（不能用 or 判断丢 0）
        total = (int(u_rem or 0) + int(a_rem or 0)) if (u_rem is not None or a_rem is not None) else None
        return {"total": total, "user": u_rem, "addon": a_rem, "used": u_used + a_used}
    except Exception:
        return {}


def _fetch_campaigns(cred: dict, ctx: dict) -> tuple:
    proxy = ctx.get("proxy") or ""
    base = _base(cred)
    machine = cred.get("machineId") or ""
    token = (cred.get("token") or "").strip()
    rt = (cred.get("refresh") or cred.get("refreshToken") or "").strip()

    refreshed = False
    if not token and rt:
        token, new_rt, err = refresh_access_token(rt, base, proxy)
        if token:
            cred["token"] = token
            cred["refresh"] = new_rt
            refreshed = True
            _save(cred, ctx)
        else:
            return None, f"缺少 accessToken，refreshToken 续期也失败：{err}"

    st, raw = _req("GET", base + CAMPAIGNS_PATH, _headers(token, machine), None, proxy)
    doc = is_json_dict(raw)
    token_expired = st in (401, 403) or (doc is not None and str(doc.get("code") or "").upper() in ("TOKEN_EXPIRE", "TOKEN_INVALID", "401"))
    if token_expired and rt:
        new_tok, new_rt, err = refresh_access_token(rt, base, proxy)
        if new_tok:
            token = new_tok
            cred["token"] = new_tok
            cred["refresh"] = new_rt
            refreshed = True
            _save(cred, ctx)
            st, raw = _req("GET", base + CAMPAIGNS_PATH, _headers(token, machine), None, proxy)
            doc = is_json_dict(raw)

    if st in (401, 403) or (doc is not None and str(doc.get("code") or "").upper() in ("TOKEN_EXPIRE", "TOKEN_INVALID")):
        return None, f"鉴权失败（HTTP {st}）：token 已过期且自动续期未成功，请重新登录 Qoder"
    if st != 200:
        return None, f"活动列表接口异常（HTTP {st}）：{raw[:160]}"
    if doc is None:
        return None, f"活动列表返回非 JSON：{raw[:160]}"
    return (doc, refreshed), ""


def _is_claim_benefit(action_type) -> bool:
    return str(action_type or "").replace("_", "").replace("-", "").strip().lower() == "claimbenefit"


def _extract_credit_campaigns(doc: dict) -> list:
    if not isinstance(doc, dict):
        return []
    raw_camps = None
    if isinstance(doc.get("campaigns"), list):
        raw_camps = doc["campaigns"]
    else:
        d = doc.get("data")
        if isinstance(d, list):
            raw_camps = d
        elif isinstance(d, dict) and isinstance(d.get("campaigns"), list):
            raw_camps = d["campaigns"]
    if not isinstance(raw_camps, list):
        return []
    out = []
    for c in raw_camps:
        if not isinstance(c, dict):
            continue
        at = c.get("actionType") or c.get("action_type")
        if not at:
            act = c.get("action")
            if isinstance(act, dict):
                at = act.get("type") or act.get("actionType") or act.get("action_type")
            elif isinstance(act, str):
                at = act
        if _is_claim_benefit(at):
            out.append(c)
    return out


def _benefit_amount(c: dict) -> int:
    if not isinstance(c, dict):
        return 0
    b = c.get("benefit") if isinstance(c.get("benefit"), dict) else {}
    for v in (b.get("amount"), c.get("amount"), c.get("rewardAmount")):
        n = num(v, None)
        if n is not None and n > 0:
            return int(n)
    return 0


def _save(cred: dict, ctx: dict) -> None:
    fn = ctx.get("save_cred")
    if callable(fn):
        try:
            fn(cred)
        except Exception:
            pass


def run(cred: dict, ctx: dict) -> dict:
    cred = dict(cred or {})
    machine = cred.get("machineId") or ""
    proxy = ctx.get("proxy") or ""
    base = _base(cred)
    try:
        res_pack, err = _fetch_campaigns(cred, ctx)
        if res_pack is None:
            return result("fail", err, auth_failed=("鉴权失败" in err))
        doc, refreshed = res_pack
        token = (cred.get("token") or "").strip()
        credits = _extract_credit_campaigns(doc)
        claimable = [c for c in credits if str(c.get("claimStatus") or "").upper() == "CLAIMABLE"]
        amount = sum(_benefit_amount(c) for c in credits)

        u = fetch_usage(token, machine, base, proxy)
        rem = u.get("total")
        rem_s = f" · 剩余额度 {rem} Credits" if rem is not None else ""
        pre = "（已自动续期）" if refreshed else ""

        if not credits:
            return result("wait", pre + "凭据有效 · 今日暂无可领（平台未向该账号推送积分领取活动）" + rem_s, balance=rem)

        if not claimable:
            msg = f"今日已签（{amount} 分）· 今日已领 · 每日 10:00（UTC+8）刷新" if amount > 0 else (
                "今日已签（今日已领取本期积分）· 每日 10:00（UTC+8）刷新")
            return result("already", pre + msg + rem_s, points=amount, balance=rem)

        total = 0
        claimed_cnt = 0
        errors = []
        for c in claimable[:8]:
            cid = str(c.get("campaignId") or "").strip()
            if not cid:
                continue
            st, raw = _req("POST", base + CLAIM_PATH.format(cid=cid), _headers(token, machine), {}, proxy)
            body = is_json_dict(raw) or {}
            code = body.get("code")
            biz_ok = code in (0, None) and not body.get("error")
            if 200 <= st < 300 and biz_ok:
                bd = body.get("benefit") if isinstance(body.get("benefit"), dict) else {}
                a = num(bd.get("amount"), _benefit_amount(c))
                total += int(a or 0)
                claimed_cnt += 1
            else:
                msg = str(body.get("msg") or body.get("message") or "")[:100]
                if any(k in msg.lower() for k in ("already", "已领", "重复")):
                    continue
                errors.append(f"活动 {cid[:8]}：code={code} {msg} HTTP {st}".strip())

        u2 = fetch_usage(token, machine, base, proxy)
        rem2 = u2.get("total")
        rem_s2 = f" · 剩余额度 {rem2} Credits" if rem2 is not None else ""
        if claimed_cnt > 0:
            pts = total or amount
            msg = f"签到成功 +{pts} Credits" + (f"（今日共 {amount} Credits）" if amount > pts else "") + rem_s2
            return result("success", pre + msg, points=pts, balance=rem2)
        if not errors:
            # POST 返回幂等已领（状态恰好在查询后翻转）
            msg = f"今日已签（{amount} 分）" if amount > 0 else "今日已签（本期积分已领取）"
            return result("already", pre + msg + rem_s2, points=amount, balance=rem2)
        return result("fail", f"领取失败：{'；'.join(errors) or '未领取到活动奖励'}", balance=rem2)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{e}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读检查积分活动与剩余 Credits，绝不调用 claim。状态口径与 run 一致。"""
    cred = dict(cred or {})
    machine = cred.get("machineId") or ""
    try:
        res_pack, err = _fetch_campaigns(cred, ctx)
        if res_pack is None:
            return result("fail", err, auth_failed=("鉴权失败" in err))
        doc, refreshed = res_pack
        token = (cred.get("token") or "").strip()
        credits = _extract_credit_campaigns(doc)
        claimable_list = [c for c in credits if str(c.get("claimStatus") or "").upper() == "CLAIMABLE"]
        claimable_amt = sum(_benefit_amount(c) for c in claimable_list)
        all_amt = sum(_benefit_amount(c) for c in credits)
        u = fetch_usage(token, machine, _base(cred), ctx.get("proxy") or "")
        rem = u.get("total")
        rem_s = f" · 剩余额度 {rem} Credits" if rem is not None else ""
        pre = ("（本次已自动续期）" if refreshed else "")

        if not credits:
            return result("wait", f"凭据有效{pre} · 今日暂无可领（平台未推送积分领取活动）" + rem_s, balance=rem)
        if claimable_list:
            tail = f"今日可领 {claimable_amt} Credits" if claimable_amt > 0 else "有积分活动可领取"
            return result("success", f"凭据有效{pre} · 今日待签（{tail}）" + rem_s, balance=rem)
        msg = f"凭据有效{pre} · 今日已签" + (f"（{all_amt} 分）" if all_amt > 0 else "（本期已领）") + rem_s
        return result("already", msg, points=all_amt, balance=rem)
    except Exception as e:
        return result("fail", f"网络/接口异常：{e}")
