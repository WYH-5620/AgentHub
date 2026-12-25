# -*- coding: utf-8 -*-
"""Trae Solo（国内 trae.cn / 国际 trae.ai）每日签到。
协议对齐仓库 backend/signbot/trae.py v2.19 实测通过口径（12 请求头 + Cloud-IDE-JWT）。
多账号并发统一加平台级串行锁，防止并发打 claim 互相挤进 9074。
"""
import hashlib
import json
import os
import re
import threading

from .common import NetError, UnsafeUrl, date_key_of, http_call, is_json_dict, num, result, streak_from_dates, today_date_str

ALLOWED_HOSTS = ("trae.cn", "trae.ai")
BASE_CN = "https://api.trae.cn"
BASE_INTL = "https://api.trae.ai"
STATUS_PATH = "/trae/api/v2/ug/checkin_credits/status"
CLAIM_PATH = "/trae/api/v2/ug/checkin_credits/claim"
TOKEN_PATH = "/cloudide/api/v3/common/GetUserToken"
USAGE_PATH = "/trae/api/v2/pay/ide_user_ent_usage"

IDE_VERSION = "1.107.1"
OS_NAME = "windows"
# 固定协议上报值（原表达式含 or True 恒为该值）。不调用 platform.version()，避免其内部拉起 cmd.exe /c ver 黑窗探测子进程。
OS_VERSION = "Windows 10 Pro for Workstations"
DEVICE_MODEL = "82RF"
ALREADY_CODES = (9004, 9095)
DEVICE_CODES = (9074,)
AUTH_HARD_CODES = (20405, 20101, 10101, 20403)

_TRAE_LOCK = threading.Lock()
DEVICE_RE = re.compile(r"iCubeAuthInfo://icube-dc:(\d{8,})")


def _base(cred: dict) -> str:
    return BASE_INTL if str(cred.get("region") or "cn").lower() == "global" else BASE_CN


def _region(cred: dict) -> str:
    return "global" if str(cred.get("region") or "cn").lower() == "global" else "cn"


def derive_device_id(seed: str) -> str:
    dig = hashlib.sha256(("signhub-tre-dev:" + (seed or "default")).encode("utf-8")).digest()[:8]
    n = int.from_bytes(dig, "big") % 10_000_000_000_000_000
    return f"{n:016d}"


def local_aha_device_id() -> str:
    appdata = os.environ.get("APPDATA") or ""
    for name in ("TRAE SOLO CN", "TRAE CN", "TRAE", "Trae CN", "TRAE SOLO", "Trae"):
        p = os.path.join(appdata, name, "User", "globalStorage", "storage.json")
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8-sig", errors="ignore") as f:
                    m = DEVICE_RE.search(f.read())
                if m:
                    return m.group(1)
            except Exception:
                pass
    return ""


def _checkin_headers(token: str, device_id: str, region: str = "cn") -> dict:
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Cloud-IDE-JWT {token}",
        "X-User-Region": region,
        "x-device-id": device_id,
        "x-device-type": OS_NAME,
        "x-os-version": OS_VERSION,
        "x-app-version": IDE_VERSION,
        "x-device-brand": DEVICE_MODEL,
        "User-Agent": f"Trae/{IDE_VERSION}",
        "Origin": "https://work.trae.cn",
        "Referer": "https://work.trae.cn/",
    }


def _session_headers(token: str, device_id: str, region: str = "cn") -> dict:
    h = _checkin_headers(token, device_id, region)
    h["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    return h


def _post(url: str, headers: dict, body=None, proxy: str = ""):
    st, text, _ = http_call("POST", url, headers=headers, body=body if body is not None else {},
                            timeout=30, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    doc = is_json_dict(text) or {"code": -1, "message": text[:200] or f"HTTP {st} 空响应"}
    return st, doc


def _checkin_call(base: str, path: str, token: str, device_id: str, region: str, proxy: str):
    st, doc = _post(base + path, _checkin_headers(token, device_id, region), '{"req_source":1}', proxy)
    if doc.get("code") in DEVICE_CODES:
        st2, doc2 = _post(base + path, _checkin_headers(token, device_id, region), '{"req_source":2}', proxy)
        if doc2.get("code") not in DEVICE_CODES:
            return st2, doc2
    return st, doc


def exchange_session(session: str, base: str = BASE_CN, proxy: str = "") -> str:
    headers = {
        "Cookie": f"X-Cloudide-Session={session}",
        "Referer": "https://www.trae.cn/",
        "Origin": "https://www.trae.cn",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    st, doc = _post(base + TOKEN_PATH, headers, "{}", proxy)
    r = doc.get("Result") or doc.get("result") or {}
    tok = r.get("Token") or r.get("token")
    if isinstance(tok, str) and len(tok) > 40:
        return tok
    # 有些形态 data.Token
    d = doc.get("data") or {}
    tok2 = (d.get("Token") or d.get("token")) if isinstance(d, dict) else None
    if isinstance(tok2, str) and len(tok2) > 40:
        return tok2
    return ""


def _pack_limit(p: dict) -> float:
    eb = p.get("entitlement_base_info") if isinstance(p.get("entitlement_base_info"), dict) else {}
    pe_p = (p.get("product_extra") or {}).get("package_extra") if isinstance(p.get("product_extra"), dict) else {}
    pe_e = (eb.get("product_extra") or {}).get("package_extra") if isinstance(eb.get("product_extra"), dict) else {}
    for q in ((eb.get("quota") or {}), (p.get("quota") or {}),
              ((pe_e or {}).get("quota") or {}), ((pe_p or {}).get("quota") or {})):
        v = num((q or {}).get("credits_limit"), None)
        if v is not None and float(v) > 0:
            return float(v)
    return 0.0


def _is_checkin_pack(p: dict) -> bool:
    if not isinstance(p, dict):
        return False
    eb = p.get("entitlement_base_info") if isinstance(p.get("entitlement_base_info"), dict) else {}
    pe_p = (p.get("product_extra") or {}).get("package_extra") if isinstance(p.get("product_extra"), dict) else {}
    pe_e = (eb.get("product_extra") or {}).get("package_extra") if isinstance(eb.get("product_extra"), dict) else {}
    names = " ".join(str(x or "") for x in (
        p.get("group_name"), p.get("display_desc"), p.get("package_name"),
        (pe_e or {}).get("package_name"), (pe_p or {}).get("package_name"),
    ))
    eid = str(eb.get("entitlement_id") or p.get("entitlement_id") or "").lower()
    return ("每日签到" in names) or eid.startswith("checkin_") or ("签到" in names and "每月" not in names and "新手" not in names)


def _usage_info(token: str, device_id: str, base: str = BASE_CN, region: str = "cn", proxy: str = ""):
    """一次请求同时返回剩余额度、已用额度、今日签到积分（按签到积分包 limit 计）与连续天数（按签到包日期计）。"""
    st, doc = _post(base + USAGE_PATH, _session_headers(token, device_id, region),
                    {"require_usage": True, "req_source": 2}, proxy)
    if st != 200 or doc.get("code") not in (0, None):
        return None
    packs = doc.get("user_entitlement_pack_list") or []
    if not isinstance(packs, list):
        packs = []
    rem = 0.0
    used_sum = 0.0
    seen = 0
    for p in packs:
        if not isinstance(p, dict):
            continue
        limit = _pack_limit(p)
        if limit <= 0:
            continue
        used = num((p.get("usage") or {}).get("credits_amount"), 0.0) or 0.0
        rem += max(limit - float(used), 0.0)
        used_sum += float(used)
        seen += 1
    total_bal = num(doc.get("total_balance"), None)
    if total_bal is not None and total_bal >= 0:
        held = total_bal
    elif seen:
        held = int(rem)
    else:
        held = None

    today = today_date_str()
    ck_dates = set()
    today_pts = 0
    for p in packs:
        if not _is_checkin_pack(p):
            continue
        limit = _pack_limit(p)
        if limit <= 0:
            continue
        eb = p.get("entitlement_base_info") if isinstance(p.get("entitlement_base_info"), dict) else {}
        dk = date_key_of(eb.get("start_time") or p.get("start_time") or p.get("create_time"))
        if dk:
            ck_dates.add(dk)
            if dk == today:
                today_pts += int(limit)
    streak = streak_from_dates(ck_dates, today)
    return {"held": held, "used": int(used_sum) if seen else None, "today_pts": today_pts, "streak": streak}


def usage_sums(token: str, device_id: str, base: str = BASE_CN, region: str = "cn", proxy: str = ""):
    info = _usage_info(token, device_id, base, region, proxy)
    if not info or info.get("held") is None or info.get("used") is None:
        return None
    return int(info["held"]), int(info["used"])


def _save(cred: dict, ctx: dict) -> None:
    fn = ctx.get("save_cred")
    if callable(fn):
        try:
            fn(cred)
        except Exception:
            pass


def _ensure_device(cred: dict) -> str:
    did = str(cred.get("deviceId") or "").strip()
    if did.isdigit() and len(did) >= 8:
        return did
    did = local_aha_device_id()
    if not did:
        seed = cred.get("uid") or cred.get("session") or cred.get("token") or "trae"
        did = derive_device_id(seed)
    cred["deviceId"] = did
    return did


def _auth_hint(code) -> str:
    c = num(code, 0)
    if c == 9074:
        return ("（9074 设备风控拦截：建议先在本机浏览器/Trae 官网正常登录使用一会儿后再签；"
                "保持设备号不变，不要频繁重试）")
    if c in (20405, 20101, 10101, 20403):
        return "（登录凭据失效或与设备不匹配，请重新登录 Trae）"
    return ""


def _fetch_status(base, token, did, region, proxy):
    return _checkin_call(base, STATUS_PATH, token, did, region, proxy)


def run(cred: dict, ctx: dict) -> dict:
    with _TRAE_LOCK:
        return _run_locked(dict(cred or {}), ctx)


def _run_locked(cred: dict, ctx: dict) -> dict:
    proxy = ctx.get("proxy") or ""
    base = _base(cred)
    region = _region(cred)
    token = (cred.get("token") or "").strip()
    session = (cred.get("session") or "").strip()
    did = _ensure_device(cred)
    cred_dirty = False

    if not token and session:
        try:
            token = exchange_session(session, base, proxy)
            if token:
                cred["token"] = token
                cred_dirty = True
        except Exception as e:
            return result("fail", f"网络错误：用 X-Cloudide-Session 换 token 失败（{e}）")
    if not token:
        return result("fail", "缺少 Token：请点「网页登录添加」自动获取，或粘贴 X-Cloudide-Session / Cloud-IDE-Token", auth_failed=True)

    try:
        st, doc = _fetch_status(base, token, did, region, proxy)
        # 部分网关把业务码放在 HTTP 401/403 或 code=1001/401
        code = num(doc.get("code"), None)
        if (st in (401, 403) or code in (1001, 401, 40101, -401)) and session:
            fresh = exchange_session(session, base, proxy)
            if fresh:
                token = fresh
                cred["token"] = token
                cred_dirty = True
                st, doc = _fetch_status(base, token, did, region, proxy)
                code = num(doc.get("code"), None)
        if st in (401, 403) or code in (1001, 401):
            return result("fail", f"凭据被拒绝（code={doc.get('code')}）：请重新登录 Trae", auth_failed=True)
        if cred_dirty:
            _save(cred, ctx)

        if code not in (0, None) and code not in ALREADY_CODES:
            msg = str(doc.get("message") or doc.get("msg") or "")[:160]
            return result("fail", f"状态查询失败 code={code} {msg}{_auth_hint(code)}".strip(), auth_failed=code in AUTH_HARD_CODES)

        u0 = _usage_info(token, did, base, region, proxy)
        held = (u0 or {}).get("held")
        if held is None:
            held = (usage_sums(token, did, base, region, proxy) or (None,))[0]
        if doc.get("checked_in") is True or code in ALREADY_CODES:
            tpts = (u0 or {}).get("today_pts") or int(num(doc.get("credits"), 0) or 0)
            sdays = (u0 or {}).get("streak") or 0
            msg = "今日已签" + (f"（{tpts} 分）" if tpts > 0 else "") + (f" · 已连续 {sdays} 天" if sdays > 0 else "")
            if held is not None:
                msg += f" · 剩余额度 {held} Credits"
            return result("already", msg, points=tpts, balance=held)
        if doc.get("enable") is False:
            return result("wait", "该账号签到活动未开启（enable=false）" + (f" · 剩余额度 {held} Credits" if held is not None else ""), balance=held)

        st2, doc2 = _checkin_call(base, CLAIM_PATH, token, did, region, proxy)
        code2 = num(doc2.get("code"), None)
        if (st2 in (401, 403) or code2 in (1001, 401)) and session:
            fresh = exchange_session(session, base, proxy)
            if fresh:
                token = fresh
                cred["token"] = token
                _save(cred, ctx)
                st2, doc2 = _checkin_call(base, CLAIM_PATH, token, did, region, proxy)
                code2 = num(doc2.get("code"), None)
        if st2 in (401, 403) or code2 in (1001, 401):
            return result("fail", f"领取时凭据被拒绝（code={doc2.get('code')}）：请重新登录", auth_failed=True)

        u1 = _usage_info(token, did, base, region, proxy)
        held2 = (u1 or {}).get("held")
        if held2 is None:
            held2 = held
        tpts1 = (u1 or {}).get("today_pts") or 0
        sdays1 = (u1 or {}).get("streak") or 0

        if code2 not in (0, None) and code2 not in ALREADY_CODES and doc2.get("checked_in") is not True:
            msg = str(doc2.get("message") or doc2.get("msg") or "")[:160]
            low = (msg or "").lower()
            if any(k in low for k in ("已签", "今日已", "already")):
                tpts = tpts1 or int(num(doc2.get("credits"), 0) or 0)
                m2 = "今日已签" + (f"（{tpts} 分）" if tpts > 0 else "") + (f" · 已连续 {sdays1} 天" if sdays1 > 0 else "")
                if held2 is not None:
                    m2 += f" · 剩余额度 {held2} Credits"
                return result("already", m2, points=tpts, balance=held2)
            return result("fail", f"领取失败 code={code2} {msg}{_auth_hint(code2)}".strip(),
                          auth_failed=code2 in AUTH_HARD_CODES)

        credits = int(num(doc2.get("credits"), 0) or 0)
        extra = int(num(doc2.get("extra_credits"), 0) or 0)
        gained = tpts1 or credits or max(0, (held2 or 0) - (held or 0)) or extra
        tpts = tpts1 or gained
        if code2 in ALREADY_CODES or doc.get("checked_in") is True:
            msg = "今日已签" + (f"（{tpts} 分）" if tpts > 0 else "") + (f" · 已连续 {sdays1} 天" if sdays1 > 0 else "")
            if held2 is not None:
                msg += f" · 剩余额度 {held2} Credits"
            return result("already", msg, points=tpts, balance=held2)
        msg = "签到成功" + (f" +{gained} 积分" if gained > 0 else "") + (f" · 已连续 {sdays1} 天" if sdays1 > 0 else "")
        if held2 is not None:
            msg += f" · 剩余额度 {held2} Credits"
        return result("success", msg, points=tpts, balance=held2)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{e}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读查询状态与额度，不调用 claim。"""
    proxy = ctx.get("proxy") or ""
    cred = dict(cred or {})
    base = _base(cred)
    region = _region(cred)
    token = (cred.get("token") or "").strip()
    session = (cred.get("session") or "").strip()
    did = _ensure_device(cred)
    if not token and session:
        try:
            token = exchange_session(session, base, proxy)
            if token:
                cred["token"] = token
                _save(cred, ctx)
        except Exception as e:
            return result("fail", f"Session 换 Token 网络失败：{e}", auth_failed=True)
    if not token:
        return result("fail", "缺少 Token", auth_failed=True)
    try:
        st, doc = _fetch_status(base, token, did, region, proxy)
        code = num(doc.get("code"), None)
        if (st in (401, 403) or code in (1001, 401)) and session:
            fresh = exchange_session(session, base, proxy)
            if fresh:
                token = fresh
                cred["token"] = token
                _save(cred, ctx)
                st, doc = _fetch_status(base, token, did, region, proxy)
                code = num(doc.get("code"), None)
        if st in (401, 403) or code in (1001, 401):
            return result("fail", "Token/Session 已过期，请重新登录", auth_failed=True)
        if code not in (0, None) and code not in ALREADY_CODES:
            return result("fail", f"接口返回 code={code} {str(doc.get('message') or '')[:120]}{_auth_hint(code)}")
        u = _usage_info(token, did, base, region, proxy)
        held = (u or {}).get("held")
        if held is None:
            held = (usage_sums(token, did, base, region, proxy) or (None,))[0]
        used = (u or {}).get("used")
        already = doc.get("checked_in") is True or code in ALREADY_CODES
        if already:
            tpts = (u or {}).get("today_pts") or int(num(doc.get("credits"), 0) or 0)
            sdays = (u or {}).get("streak") or 0
            msg = "凭据有效 · 今日已签" + (f"（{tpts} 分）" if tpts > 0 else "") + (f" · 已连续 {sdays} 天" if sdays > 0 else "")
            if held is not None:
                msg += f" · 剩余额度 {held} Credits"
            return result("already", msg, points=tpts, balance=held)
        sdays = (u or {}).get("streak") or 0
        cred_pts = int(num(doc.get("credits"), 0) or 0)
        msg = "凭据有效 · 今日待签到" + (f"（今日额度 {cred_pts}）" if cred_pts > 0 else "")
        if sdays > 0:
            msg += f" · 已连续 {sdays} 天"
        if held is not None:
            msg += f" · 剩余额度 {held} Credits"
        if used is not None:
            msg += f"（已用 {used}）"
        return result("success", msg, balance=held)
    except Exception as e:
        return result("fail", f"网络/接口异常：{e}")
