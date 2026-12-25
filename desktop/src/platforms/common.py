# -*- coding: utf-8 -*-
"""平台共用工具：安全 HTTP（域名白名单 + 防跨域泄露跳转 + 代理）、Cookie/JWT/数值解析、结果模型。"""
import base64
import hashlib
import json
import time
import urllib.parse

import requests

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class NetError(Exception):
    pass


class UnsafeUrl(Exception):
    pass


def _host_allowed(url: str, allowed_suffixes) -> bool:
    if not allowed_suffixes:
        return True
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    for suf in allowed_suffixes:
        s = suf.lower().lstrip(".")
        if host == s or host.endswith("." + s):
            return True
    return False


def http_call(method: str, url: str, headers: dict | None = None, body=None,
              timeout: int = 25, proxy: str = "", allowed_suffixes=(), max_redirects: int = 5,
              trust_env: bool = True):
    """带域名白名单校验的 HTTP 请求。手动处理重定向，防止把 Cookie/Token 带到外部域。
    返回 (status, text, resp_headers_dict)。网络层失败抛 NetError。
    """
    if not url.startswith("https://") and not url.startswith("http://"):
        raise UnsafeUrl(f"非法请求地址：{url[:60]}")
    if not _host_allowed(url, allowed_suffixes):
        raise UnsafeUrl(f"目标域名不在安全白名单内：{url[:80]}")

    h = {k: v for k, v in (headers or {}).items() if v is not None}
    data = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            has_ct = any(k.lower() == "content-type" for k in h)
            if not has_ct:
                h["Content-Type"] = "application/json"
        elif isinstance(body, str):
            data = body.encode("utf-8")
        elif isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = str(body).encode("utf-8")

    sess = requests.Session()
    sess.trust_env = bool(trust_env) or bool(proxy)
    if proxy:
        sess.proxies = {"http": proxy, "https": proxy}

    try:
        cur_url = url
        cur_method = (method or "GET").upper()
        cur_data = data
        for hop in range(max_redirects + 1):
            r = sess.request(
                cur_method, cur_url, headers=h, data=cur_data,
                timeout=timeout, allow_redirects=False,
            )
            if r.status_code in (301, 302, 303, 307, 308) and "Location" in r.headers and hop < max_redirects:
                loc = urllib.parse.urljoin(cur_url, r.headers["Location"])
                if not _host_allowed(loc, allowed_suffixes):
                    # 跳到非白名单域（例如外部登录 SSO）：不跟随携带敏感头的请求，返回 3xx 状态供上层按失效处理
                    return r.status_code, r.text[:2000], dict(r.headers)
                if r.status_code == 303 or (r.status_code in (301, 302) and cur_method == "POST"):
                    cur_method = "GET"
                    cur_data = None
                    h = {k: v for k, v in h.items() if k.lower() not in ("content-type", "content-length")}
                cur_url = loc
                continue
            text = r.text or ""
            return r.status_code, text, dict(r.headers)
        raise NetError("重定向次数过多")
    except UnsafeUrl:
        raise
    except requests.RequestException as e:
        msg = str(e)
        if len(msg) > 200:
            msg = msg[:200]
        raise NetError(f"网络请求失败：{msg}")
    finally:
        try:
            sess.close()
        except Exception:
            pass


def to_json(text: str):
    try:
        return json.loads(text)
    except Exception:
        return None


def is_json_dict(text: str):
    d = to_json(text)
    return d if isinstance(d, dict) else None


def num(v, default=None):
    """严格数值转换：bool 不当数字（防 True 被当成 1 积分）。"""
    if isinstance(v, bool) or v is None:
        return default
    if isinstance(v, (int, float)):
        return int(v) if float(v).is_integer() else float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return default
        try:
            f = float(s)
            return int(f) if f.is_integer() else f
        except Exception:
            return default
    return default


def truthy(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes")
    return False


def parse_cookie(s: str) -> dict:
    out = {}
    for part in (s or "").split(";"):
        seg = part.strip()
        if not seg or "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        k = k.strip()
        if k and k.lower() not in ("path", "domain", "expires", "max-age", "samesite", "secure", "httponly"):
            out[k] = v.strip()
    return out


def merge_cookie(cookie_str: str, updates: dict) -> str:
    parts = []
    seen = set()
    for part in (cookie_str or "").split(";"):
        seg = part.strip()
        if not seg or "=" not in seg:
            continue
        k = seg.split("=", 1)[0].strip()
        if k in updates:
            v = updates.pop(k)
            if v is not None and str(v) != "":
                parts.append(f"{k}={v}")
                seen.add(k)
        else:
            parts.append(seg)
            seen.add(k)
    for k, v in updates.items():
        if v is not None and str(v) != "" and k not in seen:
            parts.append(f"{k}={v}")
    return "; ".join(parts)


def cookie_dict_to_str(cookies) -> str:
    out = []
    seen = set()
    # 优先域越具体的先放，重复键名后追加
    for c in cookies or []:
        n = c.get("name")
        v = c.get("value")
        if n is None or v is None:
            continue
        key = (n, c.get("domain", ""))
        if n not in seen:
            out.append(f"{n}={v}")
            seen.add(n)
    return "; ".join(out)


def jwt_payload(token: str) -> dict:
    try:
        parts = (token or "").strip().split(".")
        if len(parts) < 2:
            return {}
        seg = parts[1].replace("-", "+").replace("_", "/")
        seg += "=" * ((4 - len(seg) % 4) % 4)
        raw = base64.b64decode(seg.encode("ascii"))
        obj = json.loads(raw.decode("utf-8", "replace"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def sha256_short(s: str, n: int = 20) -> str:
    return hashlib.sha256((s or "").encode("utf-8", "ignore")).hexdigest()[:n]


def result(status: str, message: str, points: int = 0, balance=None,
           auth_failed: bool = False, **extra) -> dict:
    if status not in ("success", "already", "fail", "wait"):
        status = "fail"
    out = {
        "status": status,
        "message": str(message or ""),
        "points": int(num(points, 0) or 0),
        "balance": (float(balance) if isinstance(balance, (int, float)) and not isinstance(balance, bool) else None),
        "auth_failed": bool(auth_failed),
        "ts": int(time.time()),
    }
    out.update(extra)
    return out


def credential_identity(platform: str, cred: dict) -> str:
    cred = cred or {}
    if platform == "workbuddy":
        u = str(cred.get("uid") or "").strip()
        if u:
            return "wb:" + u + ":" + str(cred.get("variant") or "")
        return "wb:" + sha256_short(cred.get("access_token") or "") + ":" + str(cred.get("variant") or "")
    if platform == "doubao":
        m = parse_cookie(cred.get("cookie") or "")
        u = m.get("uid_tt") or m.get("user_id") or ""
        if u:
            return "db:" + u
        return "db:" + sha256_short(m.get("sessionid") or cred.get("cookie") or "")
    if platform == "trae":
        u = str(cred.get("uid") or "").strip()
        if u:
            return "tr:" + u
        return "tr:" + sha256_short(cred.get("session") or cred.get("token") or "")
    if platform == "qoder":
        u = str(cred.get("uid") or "").strip()
        if u:
            return "qd:" + u
        return "qd:" + sha256_short(cred.get("refresh") or cred.get("token") or "")
    if platform == "minimax":
        u = str(cred.get("userId") or "").strip()
        if u:
            return "mm:" + u
        return "mm:" + sha256_short(cred.get("token") or "")
    if platform == "zhipu":
        ck = cred.get("cookie") or ""
        m = parse_cookie(ck)
        p = jwt_payload(m.get("chatglm_token") or m.get("chatglm_refresh_token") or "")
        u = str(p.get("uid") or p.get("sub") or p.get("user_id") or "").strip()
        if u:
            return "zp:" + u
        return "zp:" + sha256_short(m.get("chatglm_refresh_token") or ck)
    if platform == "dumate":
        m = parse_cookie(cred.get("cookie") or "")
        bi = (m.get("bce-user-info") or "").strip('"')
        return "dm:" + sha256_short(bi or m.get("BDUSS") or cred.get("cookie") or "")
    if platform == "huawei":
        m = parse_cookie(cred.get("cookie") or "")
        sid = m.get("devclouddevuibjJ_SESSION_ID") or m.get("J_SESSION_ID") or ""
        return "hw:" + sha256_short(sid or cred.get("cookie") or "")
    if platform == "teleagent":
        t = cred.get("token") or ""
        p = jwt_payload(t)
        u = str(p.get("uid") or p.get("sub") or p.get("user_id") or p.get("userId") or "").strip()
        return "ta:" + (u if u else sha256_short(t))
    if platform == "raccoon":
        t = cred.get("token") or ""
        p = jwt_payload(t)
        u = str(cred.get("uid") or p.get("sub") or p.get("uid") or p.get("user_id") or p.get("userId") or "").strip()
        return "rac:" + (u if u else sha256_short(t or cred.get("cookie") or ""))
    if platform == "loomy":
        m = parse_cookie(cred.get("cookie") or "")
        sess = m.get("loomy_web_session") or m.get("loomy_session") or m.get("session") or ""
        return "lm:" + sha256_short(sess or cred.get("token") or cred.get("cookie") or "")
    if platform == "astudio":
        m = parse_cookie(cred.get("cookie") or "")
        acc = m.get("account_id") or m.get("accountId") or ""
        return "ast:" + (acc if acc else sha256_short(cred.get("cookie") or ""))
    return platform + ":" + sha256_short(json.dumps(cred, sort_keys=True, ensure_ascii=False))


def today_date_str() -> str:
    """北京时间今日 YYYY-MM-DD（与豆包/DuMate 服务端日期口径一致）。"""
    try:
        import datetime
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    except Exception:
        import datetime
        return datetime.datetime.now().strftime("%Y-%m-%d")


def date_key_of(value) -> str:
    """把 'YYYY-MM-DD...' / epoch 秒或毫秒 归一为北京时间 YYYY-MM-DD；无法识别返回空串。"""
    import datetime
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return ""
        if ts > 1e11:
            ts = ts / 1000.0
        try:
            from zoneinfo import ZoneInfo
            return datetime.datetime.fromtimestamp(ts, ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
        except Exception:
            return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    s = str(value).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    try:
        ts = float(s)
        return date_key_of(ts)
    except Exception:
        return ""


def streak_from_dates(dates, today: str = "") -> int:
    """从签到日期集合计算连续天数：今天已签则算到今天，未签则算到昨天为止的既有连续天数。"""
    import datetime
    s = {d for d in (str(x)[:10] for x in (dates or [])) if len(d) == 10 and d[4] == "-"}
    if not s:
        return 0
    t = today or today_date_str()
    try:
        cur = datetime.date.fromisoformat(t)
    except Exception:
        return 0
    if cur.isoformat() not in s:
        cur -= datetime.timedelta(days=1)
        if cur.isoformat() not in s:
            return 0
    n = 0
    while cur.isoformat() in s:
        n += 1
        cur -= datetime.timedelta(days=1)
    return n
