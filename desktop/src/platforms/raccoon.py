# -*- coding: utf-8 -*-
"""小浣熊（xiaohuanxiong.com）每日积分领取（.5 新 IAM Web 协议重写）。

对齐官网 raccoon-website（IAM 登录）与 raccoon-lab/office（工作台）线上前端源码：
  - 新 IAM 登录主令牌存放在 Cookie `xhx_token`（JWT iss 以 `/iam` 结尾或 IAM `access_token`），
    官方 `setTokens` 写入 `xhx_token` 时会删除旧 `raccoon_token`/`raccoon_refresh_token`/`user_id` 等旧 Cookie，
    业务请求头使用 `X-Client-Platform: web` + `Authorization: Bearer <token>` + 完整 Cookie。
  - 业务接口若返回 HTTP 400 且 `code == 200901`（IAM 业务会话未确认）：
    调 `POST /api/web/auth/v1/iam/confirm`（成功判定 `code === 0`）后原请求自动重试一次，并吸收响应 `Set-Cookie`。
  - IAM token 官方标记 `isNonRenewable`，绝不能用游客 `raccoon_refresh_token` 去刷新成游客态；
    只有非 IAM 且 `refresh_token` 非游客时才走 `/auth/v1/refresh`。
  - 今日领取资格：`GET /api/web/office/v3/setting_info` -> `data.daily_point_claim`（`enabled === true && status === "claimable"` 可领），
    并交叉核对积分账单 `points/v2/bills`（或 `v1/bills`）里今日 `daily_grant` 记录。
  - `probe` 纯只读，绝不调用任何领取/发放接口。
  - `run` 先只读判已领，再尝试桌面登录领取与官方两步领取（prepare -> daily-claim），精确处理官方业务码：
    1000204=今日已领，1000205=处理中，1000203/1000207=claim_token 过期，1000201/1000202=滑块凭证无效/不可用。
"""
import datetime
import json
import math
import os
import random
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from .common import NetError, UnsafeUrl, http_call, is_json_dict, jwt_payload, num, result, truthy

ORIGIN = "https://xiaohuanxiong.com"
BASE = ORIGIN + "/api/web"
IAM_BASE = ORIGIN + "/api/iam/v1"
ALLOWED_HOSTS = ("xiaohuanxiong.com",)
UA_RAC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 官方 `setTokens`（模块 1587）写入 IAM 令牌时清理的旧会话 Cookie
_LEGACY_SESSION_KEYS = (
    "raccoon_token", "raccoon_refresh_token", "user_id", "user_name",
    "office_identity", "office_org_name", "office_org_role",
)


# ---------------- 基础工具 ----------------

def _cookie_dict(cookie_str: str) -> dict:
    """解析 Cookie 字符串为去重有序 dict（同名取最后一个非空值，保持键首次出现位置）。"""
    out = {}
    for seg in str(cookie_str or "").split(";"):
        seg = seg.strip()
        if not seg or "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k:
            out[k] = v
    return out


def _cookie_str(d: dict) -> str:
    return "; ".join(f"{k}={v}" for k, v in (d or {}).items() if k and v is not None and str(v) != "")


def is_iam_jwt(token: str) -> bool:
    if not token or "." not in token:
        return False
    p = jwt_payload(token)
    iss = str(p.get("iss") or "").strip().lower()
    return iss.endswith("/iam")


def is_guest(token: str) -> bool:
    p = jwt_payload(token)
    if not p:
        return False
    ot = str(p.get("owner_type") or "").strip().lower()
    sid = str(p.get("sid") or "").strip().lower()
    role = str(p.get("role") or "").strip().lower()
    ut = str(p.get("user_type") or p.get("account_type") or "").strip().lower()
    return (ot in ("visitors", "visitor") or "visitor" in sid or role in ("guest", "visitor", "visitors")
            or ut in ("visitors", "visitor") or p.get("is_guest") is True or p.get("guest") is True)


def _jwt_exp(token: str) -> float | None:
    p = jwt_payload(token) if token else {}
    exp = p.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    return float(exp) if exp > 1e8 else None


def _looks_iam_session(token: str, cred: dict) -> bool:
    if str(cred.get("token_kind") or "").lower() == "iam":
        return True
    if is_iam_jwt(token):
        return True
    d = _cookie_dict(cred.get("cookie") or "")
    xhx = (d.get("xhx_token") or "").strip()
    if xhx and xhx == token and not is_guest(xhx):
        return True
    return False


def extract_tokens(cred: dict) -> tuple:
    """提取正式 token 与 refresh_token：正式非游客 xhx_token 优先于游客 raccoon_token。"""
    cred = cred or {}
    raw_cookie = str(cred.get("cookie") or "")
    m = _cookie_dict(raw_cookie)
    low_m = {k.lower(): v for k, v in m.items()}
    ck_xhx = str(low_m.get("xhx_token") or "").strip()
    ck_rac = str(low_m.get("raccoon_token") or "").strip()
    cred_tok = str(cred.get("token") or cred.get("access_token") or "").strip()

    ordered = []
    for cand in (ck_xhx, cred_tok, ck_rac, str(low_m.get("access_token") or "").strip()):
        if cand and cand not in ordered:
            ordered.append(cand)
    # 裸 JWT 直接作为凭据粘贴的场景
    if not ordered and ";" not in raw_cookie and raw_cookie.strip().startswith("eyJ") and raw_cookie.strip().count(".") >= 2:
        ordered.append(raw_cookie.strip())

    token = ""
    for cand in ordered:
        if not is_guest(cand):
            token = cand
            break
    if not token and ordered:
        token = ordered[0]

    rt = str(cred.get("refresh_token") or cred.get("refresh") or "").strip()
    if not rt:
        for k in ("raccoon_refresh_token", "refresh_token"):
            if low_m.get(k):
                rt = low_m[k]
                break
    return token, rt


def _build_cookie(token: str, base_cookie: str, iam_preferred: bool) -> str:
    d = _cookie_dict(base_cookie)
    if iam_preferred:
        for k in _LEGACY_SESSION_KEYS:
            d.pop(k, None)
        if token:
            d["xhx_token"] = token
    else:
        d["raccoon_token"] = token
        # 避免 Cookie 里存在与当前 Bearer 不同的 xhx_token 导致服务端取错身份
        if d.get("xhx_token") and d.get("xhx_token") != token:
            d.pop("xhx_token", None)
    # 游客 refresh_token 不应随正式会话发送
    if d.get("raccoon_refresh_token") and is_guest(d["raccoon_refresh_token"]):
        d.pop("raccoon_refresh_token", None)
    return _cookie_str(d)


def _biz_ok(j) -> bool:
    if not isinstance(j, dict):
        return False
    c = j.get("code")
    if c is None:
        return True
    if isinstance(c, bool):
        return False
    if isinstance(c, (int, float)):
        return c in (0, 200)
    return str(c) in ("0", "200", "success", "OK")


def _unwrap(j):
    if _biz_ok(j):
        d = j.get("data")
        return d if isinstance(d, dict) else (j if isinstance(j, dict) else None)
    return None


def _code_str(j) -> str:
    if not isinstance(j, dict) or j.get("code") is None:
        return ""
    c = j.get("code")
    if isinstance(c, bool):
        return str(c).lower()
    if isinstance(c, float) and c.is_integer():
        return str(int(c))
    return str(c)


def _is_need_confirm(st: int, j) -> bool:
    return st == 400 and _code_str(j) == "200901"


def _is_visitor_deny(st: int, j) -> bool:
    if not isinstance(j, dict):
        return False
    if _code_str(j) == "200512":
        return True
    biz = str(j.get("biz_code") or "").upper()
    if "VISITOR_NO_PERMIT" in biz:
        return True
    txt = (str(j.get("message") or "") + " " + str(j.get("details") or "")).lower()
    return "visitor_no_permit" in txt or "no permission to access the resource" in txt and "visitor" in txt


def _auth_fail(st: int, j) -> bool:
    if st in (401, 403):
        return True
    if not isinstance(j, dict):
        return False
    cs = _code_str(j)
    if cs in ("100403", "100401", "200003", "200004", "200005", "403", "401") or cs.startswith("AUTH_ACCESS_TOKEN_"):
        return True
    txt = (str(j.get("message") or "") + " " + str(j.get("msg") or "")).lower()
    return any(k in txt for k in ("unauthorized", "未登录", "登录已过期", "登录已失效", "请先登录",
                                  "expired token", "token invalid", "token_expired", "token_invalid",
                                  "access token invalid", "authorization_verify_error"))


def _allowed_suffixes() -> tuple:
    hosts = list(ALLOWED_HOSTS)
    for u in (BASE, IAM_BASE, ORIGIN):
        h = (urllib.parse.urlparse(u).hostname or "").lower()
        if h and h not in hosts:
            hosts.append(h)
    return tuple(hosts)


# ---------------- 会话封装（Cookie 一致性 + 200901 confirm 重试 + Set-Cookie 持久化） ----------------

class _Session:
    def __init__(self, token: str, rt: str, cred: dict, ctx: dict):
        self.ctx = ctx if isinstance(ctx, dict) else {}
        self.proxy = str(self.ctx.get("proxy") or "")
        self.cred = cred if isinstance(cred, dict) else {}
        self.token = (token or "").strip()
        self.rt = (rt or "").strip()
        self.org_code = str(self.cred.get("org_code") or "").strip()
        self.is_iam = _looks_iam_session(self.token, self.cred)
        self.cookie = _build_cookie(self.token, self.cred.get("cookie") or "", self.is_iam)
        self.identity_uid = ""
        self._persisting = False
        self.last_confirm_ok = None

    def _sync_cred(self) -> None:
        self.cred["token"] = self.token
        self.cred["cookie"] = self.cookie
        if self.is_iam:
            self.cred["token_kind"] = "iam"
        if self.rt and not self.is_iam:
            self.cred["refresh_token"] = self.rt
        if self.identity_uid:
            self.cred["uid"] = self.identity_uid

    def _persist(self) -> None:
        self._sync_cred()
        if self._persisting:
            return
        fn = self.ctx.get("save_cred")
        if callable(fn):
            self._persisting = True
            try:
                fn(dict(self.cred))
            except Exception:
                pass
            finally:
                self._persisting = False

    def headers(self, iam: bool = False, with_auth: bool = True) -> dict:
        if iam:
            h = {
                "Accept": "application/json",
                "Accept-Language": "zh-Hans",
                "Content-Type": "application/json",
                "Origin": ORIGIN,
                "Referer": ORIGIN + "/login",
                "User-Agent": UA_RAC,
            }
        else:
            h = {
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "X-Client-Platform": "web",
                "X-Raccoon-Language": "zh",
                "Origin": ORIGIN,
                "Referer": ORIGIN + "/work/home",
                "User-Agent": UA_RAC,
            }
            if self.org_code:
                h["X-Org-Code"] = self.org_code
        if with_auth and self.token:
            h["Authorization"] = "Bearer " + self.token
        if self.cookie:
            h["Cookie"] = self.cookie
        return h

    def _absorb_headers(self, hdrs: dict, iam: bool = False) -> None:
        sc = ""
        for k, v in (hdrs or {}).items():
            if str(k).lower() == "set-cookie" and v:
                sc = str(v)
                break
        changed = False
        if sc:
            d = _cookie_dict(self.cookie)
            chunks = re.split(r",\s*(?=[A-Za-z0-9_!#$%&'*+\-.^`|~]+=)", sc)
            for ch in chunks:
                first = ch.split(";", 1)[0].strip()
                if "=" not in first:
                    continue
                k, v = first.split("=", 1)
                k = k.strip()
                if not k:
                    continue
                attrs = ch.lower()
                if "max-age=0" in attrs or v == "" and "max-age=" in attrs:
                    if k in d:
                        d.pop(k, None)
                        changed = True
                else:
                    if d.get(k) != v:
                        d[k] = v
                        changed = True
            if changed:
                # IAM 模式下若服务端只种了 raccoon_token 等非 xhx 会话 Cookie，保留之；xhx_token 始终与 Bearer 对齐
                if self.is_iam and self.token and d.get("xhx_token") != self.token:
                    if "xhx_token" not in (sc or "") and "xhx_token=" in self.cookie:
                        d["xhx_token"] = self.token
                    elif d.get("xhx_token") and d.get("xhx_token") != self.token and not is_guest(d.get("xhx_token")):
                        self.token = d["xhx_token"]
                        self.is_iam = True
                    elif not d.get("xhx_token"):
                        d["xhx_token"] = self.token
                self.cookie = _cookie_str(d)
        if changed:
            self._persist()

    def request(self, method: str, url: str, body=None, iam: bool = False,
                timeout: int = 25, allow_confirm: bool = True, with_auth: bool = True):
        full = url if str(url).startswith("http") else (BASE + str(url))
        st, txt, hdrs = http_call(method, full, headers=self.headers(iam=iam, with_auth=with_auth),
                                  body=body, timeout=timeout, proxy=self.proxy,
                                  allowed_suffixes=_allowed_suffixes())
        self._absorb_headers(hdrs, iam=iam)
        j = is_json_dict(txt) or {}
        if (not iam) and allow_confirm and with_auth and self.token and _is_need_confirm(st, j):
            ok_c, _ = self.confirm()
            if ok_c:
                return self.request(method, url, body=body, iam=iam, timeout=timeout,
                                    allow_confirm=False, with_auth=with_auth)
        return st, j, txt

    def confirm(self):
        """官方 IAM -> 业务会话确认：POST /api/web/auth/v1/iam/confirm，body 不含 invite_code。"""
        st, j, _ = self.request("POST", BASE + "/auth/v1/iam/confirm", body={},
                                timeout=12, allow_confirm=False, with_auth=True)
        code = j.get("code") if isinstance(j, dict) else None
        ok = (st in (200, 201)) and (code == 0 and not isinstance(code, bool) or str(code) == "0")
        self.last_confirm_ok = bool(ok)
        if ok:
            self._persist()
        return bool(ok), str((j or {}).get("message") or (j or {}).get("msg") or "")[:120]

    def try_refresh_legacy(self) -> bool:
        """仅非 IAM 且 refresh_token 非游客时才允许旧版刷新；绝不用游客 rt 把正式 token 刷成游客态。"""
        if self.is_iam or is_iam_jwt(self.token):
            return False
        if not self.rt or is_guest(self.rt):
            return False
        try:
            st, j, _ = self.request("POST", BASE + "/auth/v1/refresh",
                                    body={"refresh_token": self.rt},
                                    timeout=20, allow_confirm=False, with_auth=False)
        except (NetError, UnsafeUrl):
            return False
        if st != 200 or not isinstance(j, dict):
            return False
        d = _unwrap(j) or j
        acc = str(d.get("access_token") or d.get("token") or "").strip() if isinstance(d, dict) else ""
        nrt = str(d.get("refresh_token") or "").strip() or self.rt if isinstance(d, dict) else self.rt
        if not acc or is_guest(acc):
            return False
        self.token = acc
        self.rt = nrt
        self.is_iam = _looks_iam_session(acc, {"token": acc})
        self.cookie = _build_cookie(self.token, self.cookie, self.is_iam)
        self._persist()
        return True


# ---------------- 用户与指标接口（全部为模块级 seam，便于单测替换） ----------------

def _user_info_raw(sess: _Session):
    return sess.request("GET", BASE + "/auth/v1/user_info", timeout=25)


def _iam_account_raw(sess: _Session):
    return sess.request("GET", IAM_BASE + "/account", timeout=20, iam=True, allow_confirm=False)


def _extract_uid_from_info(d: dict) -> str:
    if not isinstance(d, dict):
        return ""
    for k in ("platform_user_id", "uid", "user_id", "id"):
        v = d.get(k)
        if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v).strip():
            return str(v).strip()
    inner = d.get("user") or d.get("user_info")
    if isinstance(inner, dict):
        return _extract_uid_from_info(inner)
    return ""


def _balance(sess: _Session):
    """读取个人积分余额：官方 balance 接口 data.available_points 优先。"""
    try:
        st, j, _ = sess.request("GET", BASE + "/points/v1/balance", timeout=20)
    except (NetError, UnsafeUrl):
        return None
    if st != 200 or not isinstance(j, dict):
        return None
    d = j.get("data")
    if not isinstance(d, dict):
        return None
    for k in ("available_points", "balance", "points_balance", "pointsBalance"):
        v = num(d.get(k), None)
        if v is not None and v >= 0:
            return v
    return None


def _today_cst_start_ts() -> float:
    try:
        from zoneinfo import ZoneInfo
        now = datetime.datetime.now(ZoneInfo("Asia/Shanghai"))
    except Exception:
        now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    return datetime.datetime(now.year, now.month, now.day, tzinfo=now.tzinfo).timestamp()


def _parse_ts(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
        if x > 1e11:
            x /= 1000.0
        return x if 1.4e9 < x < 4e9 else None
    s = str(v).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return _parse_ts(float(s))
    # ISO 带时区（如 2026-12-25T08:30:00+08:00 / Z）
    try:
        s2 = s.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(s2)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        return dt.timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.datetime.strptime(s[:19] if len(s) >= 19 else s, fmt)
            return dt.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=8))).timestamp()
        except Exception:
            continue
    return None


def _find_bills_list(j):
    if not isinstance(j, dict):
        return []
    for obj in (j.get("data"), j, (j.get("data") or {}).get("data") if isinstance(j.get("data"), dict) else None):
        if isinstance(obj, list):
            return obj
        if isinstance(obj, dict):
            for k in ("items", "list", "records", "bills"):
                if isinstance(obj.get(k), list):
                    return obj[k]
    return []


def _bill_amount(it: dict) -> int:
    for k in ("points", "amount", "change_points", "granted_points", "grant_amount", "value"):
        v = num(it.get(k), None)
        if v is not None and v > 0:
            return int(v)
    return 0


def _today_grant(sess: _Session):
    """查积分账单里今日的 daily_grant（只读）：返回 (found, amount)。接口请求失败时返回 (False, 0)。"""
    paths = (
        "/points/v2/bills?paging.limit=50&type=all",
        "/points/v1/bills?limit=50&offset=0",
        "/points/v1/bills?paging.limit=50&paging.offset=0",
    )
    day_start = _today_cst_start_ts()
    for p in paths:
        try:
            st, j, _ = sess.request("GET", p if p.startswith("http") else BASE + p, timeout=20)
        except (NetError, UnsafeUrl):
            continue
        except Exception:
            continue
        if st != 200 or not isinstance(j, dict) or not _biz_ok(j):
            continue
        bills = _find_bills_list(j)
        for it in bills:
            if not isinstance(it, dict):
                continue
            bt = str(it.get("biz_type") or it.get("bizType") or "")
            if bt != "daily_grant":
                continue
            amt = _bill_amount(it)
            created = None
            for k in ("created_at", "createdAt", "createTime", "gmtCreate", "create_time", "grant_at"):
                created = _parse_ts(it.get(k))
                if created:
                    break
            if created and created >= day_start - 60:
                return True, amt
            # 部分账单只给 grant_at / 无 created_at 时，若 expire_at 为 7 天后且 grant_at 是今日
            gat = _parse_ts(it.get("grant_at"))
            if gat and gat >= day_start - 60 and (not created or created >= day_start - 60):
                return True, amt
    return False, 0


def _qualification(sess: _Session) -> tuple:
    """读取个人每日积分领取资格（只读）：返回 (ok, enabled_or_None, status_str, points_or_None)。"""
    try:
        st, j, _ = sess.request("GET", BASE + "/office/v3/setting_info", timeout=20)
    except (NetError, UnsafeUrl):
        return False, None, "", None
    except Exception:
        return False, None, "", None
    if st != 200 or not isinstance(j, dict) or not _biz_ok(j):
        return False, None, "", None
    d = j.get("data")
    if not isinstance(d, dict) or "daily_point_claim" not in d:
        return False, None, "", None
    dpc = d.get("daily_point_claim")
    if not isinstance(dpc, dict):
        return False, None, "", None
    enabled = dpc.get("enabled") if isinstance(dpc.get("enabled"), bool) else None
    status = str(dpc.get("status") or "").strip().lower()
    pts = num(dpc.get("points"), num(dpc.get("amount"), None))
    return True, enabled, status, (int(pts) if pts is not None and pts > 0 else None)


def _read_claim_state(sess: _Session) -> dict:
    """汇总只读状态：state ∈ ('claimable', 'claimed', 'none', 'unknown')。"""
    bal = _balance(sess)
    qual_ok, enabled, qstatus, qpts = _qualification(sess)
    bill_today, bill_amt = _today_grant(sess)
    amt = int(bill_amt or qpts or 0)

    state = "unknown"
    if qual_ok:
        if enabled is True and qstatus == "claimable":
            state = "claimable"
        elif qstatus in ("claimed", "already", "already_claimed", "completed", "granted", "success"):
            state = "claimed"
        elif bill_today:
            state = "claimed"
        elif enabled is False or (qstatus and qstatus != "claimable"):
            state = "none"
        else:
            state = "none" if enabled is False else "unknown"
    elif bill_today:
        state = "claimed"
    elif bill_today is False and enabled is None:
        # 资格接口失败且账单没查到今日发放：不能武断说已领或没领
        state = "unknown"
    return {
        "state": state, "bal": bal, "amt": amt,
        "qual_ok": qual_ok, "enabled": enabled, "qstatus": qstatus,
        "bill_today": bill_today, "bill_amt": int(bill_amt or 0),
    }


# ---------------- 领取动作 seam ----------------

def _attempt_desktop_grant(sess: _Session):
    return sess.request("POST", BASE + "/desktop/v1/login/points/grant", body={}, timeout=20)


def _attempt_prepare(sess: _Session):
    return sess.request("POST", BASE + "/points/v2/daily-claim/prepare", body={}, timeout=20)


def _attempt_claim(sess: _Session, claim_token: str, captcha_param: str = ""):
    body = {"claim_token": claim_token}
    if captcha_param:
        body["captcha_param"] = captcha_param
    return sess.request("POST", BASE + "/points/v2/daily-claim", body=body, timeout=15)


# ---------------- 鉴权确保 ----------------

def _ensure_auth(sess: _Session):
    """返回 (ok, auth_failed, err_msg)。成功时 sess.identity_uid / sess.token 已刷新对齐。"""
    if not sess.token:
        return False, True, "缺少小浣熊登录令牌：请点「网页登录添加」用微信扫码或手机验证码正式登录（旧 raccoon_token 游客 Cookie 不可用）"
    if is_guest(sess.token):
        return False, True, "当前凭据是小浣熊游客态（owner_type=visitors）：游客没有每日积分，请用微信扫码或手机号正式登录后再抓取"

    exp = _jwt_exp(sess.token)
    if exp is not None and exp < time.time() - 10:
        if sess.try_refresh_legacy() and not is_guest(sess.token):
            pass
        else:
            return False, True, "小浣熊登录令牌已过期（IAM token 不支持离线续期），请点「网页登录」重新登录"

    try:
        # 1) 业务 user_info（内部已带 200901 -> iam/confirm -> 重试）
        st, j, _ = _user_info_raw(sess)
        if st == 200 and _biz_ok(j):
            d = _unwrap(j)
            if isinstance(d, dict) and d:
                uid = _extract_uid_from_info(d)
                if uid:
                    sess.identity_uid = uid
                sess._persist()
                return True, False, ""

        uinfo_auth_bad = _auth_fail(st, j) or _is_visitor_deny(st, j)

        # 2) IAM /account 兜底（新 IAM 账号在旧 user_info 接口未开通/口径不同也能确认正式身份）
        st_i, ji, _ = _iam_account_raw(sess)
        iam_code = str(ji.get("code") or "") if isinstance(ji, dict) else ""
        if st_i == 200 and iam_code == "OK" and isinstance(ji.get("data"), dict):
            u = ji["data"].get("user") or {}
            if isinstance(u, dict) and str(u.get("platform_user_id") or "").strip():
                ustatus = str(u.get("status") or "").lower()
                if ustatus in ("disabled", "frozen", "deleted"):
                    return False, True, f"小浣熊账号状态不可用（{ustatus}），请登录官网确认账号状态"
                sess.identity_uid = str(u.get("platform_user_id") or "").strip()
                # 主动确认一次业务会话，确保后续 points/setting_info 业务接口可用
                if not sess.last_confirm_ok:
                    try:
                        sess.confirm()
                    except (NetError, UnsafeUrl):
                        pass
                sess._persist()
                return True, False, ""

        # 3) 两边都失败：游客无权限 vs 真失效 vs 网络/服务端故障
        visitor_denied = _is_visitor_deny(st, j) or _is_visitor_deny(st_i, ji)
        token_rejected = (st_i in (401, 403) or _auth_fail(st_i, ji)) or (uinfo_auth_bad and not visitor_denied)
        if visitor_denied:
            return False, True, "当前会话仍是小浣熊游客权限（服务端返回 visitor_no_permit），请重新正式登录后再抓取"
        if token_rejected:
            if sess.try_refresh_legacy() and not is_guest(sess.token):
                # 刷新成功后只重试一次业务校验，防递归死循环
                st2, j2, _ = _user_info_raw(sess)
                if st2 == 200 and _biz_ok(j2) and isinstance(_unwrap(j2), dict):
                    sess.identity_uid = _extract_uid_from_info(_unwrap(j2))
                    sess._persist()
                    return True, False, ""
                st_i2, ji2, _ = _iam_account_raw(sess)
                if st_i2 == 200 and str(ji2.get("code") or "") == "OK":
                    u2 = ((ji2.get("data") or {}).get("user") or {}) if isinstance(ji2.get("data"), dict) else {}
                    sess.identity_uid = str(u2.get("platform_user_id") or "").strip()
                    sess._persist()
                    return True, False, ""
            return False, True, "小浣熊登录态无效或已过期（服务端拒绝访问令牌），请重新网页登录"

        net_like = (st == 0 or st >= 500 or st == 429 or st_i >= 500)
        code_txt = _code_str(j) or _code_str(ji) or "-"
        http_txt = st or st_i
        if net_like:
            return False, False, f"网络错误/服务端暂不可用（HTTP {http_txt} code={code_txt}），请稍后重试"
        return False, False, f"小浣熊会话暂未就绪（HTTP {http_txt} code={code_txt} {str(j.get('message') or '')[:40]}）"
    except (NetError, UnsafeUrl) as e:
        return False, False, f"网络错误：{e}"


# ---------------- 浏览器滑块领取闭环（官方 94931 / 48294 协议对齐） ----------------

_RAC_BROWSER_CLAIM_LOCK = threading.Lock()

_RAC_CLAIM_PAGE_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'><title>小浣熊每日积分领取</title></head>"
    "<body style='font-family:Microsoft YaHei,sans-serif;padding:28px;background:#f7f8fa;color:#1f2329'>"
    "<div style='max-width:460px;margin:30px auto;background:#fff;border-radius:14px;padding:26px;box-shadow:0 6px 24px rgba(0,0,0,.08)'>"
    "<h3 style='margin:0 0 10px'>小浣熊每日积分领取</h3>"
    "<p id='ahHint' style='font-size:14px;color:#555;line-height:1.6;margin:0 0 18px'>正在加载官方安全滑块，请稍候…</p>"
    "<div id='capbox' style='margin-bottom:14px'></div>"
    "<button id='capbtn' type='button' style='font-size:15px;padding:10px 22px;border:0;border-radius:8px;"
    "background:#5b5bd6;color:#fff;cursor:pointer'>点击弹出滑块领取</button>"
    "</div></body></html>"
)

_RAC_FIND_SLIDER_JS = """() => {
    const out = { handle: null, track: null };
    const w = document.getElementById('aliyunCaptcha-window-popup');
    if (!w) return out;
    const wr = w.getBoundingClientRect();
    const cs = getComputedStyle(w);
    if (!wr.width || cs.display === 'none' || cs.visibility === 'hidden') return out;
    const all = Array.from(w.querySelectorAll('*'));
    for (const el of all) {
        const r = el.getBoundingClientRect();
        const id = el.id || '';
        if ((id === 'aliyunCaptcha-sliding-block' || /sliding-block/.test(id)) && r.width > 0) {
            out.handle = { x: r.x, y: r.y, w: r.width, h: r.height };
        }
    }
    if (!out.handle) {
        for (const el of all) {
            const r = el.getBoundingClientRect();
            if (r.width >= 28 && r.width <= 62 && r.height >= 30 && r.height <= 62 && r.y > wr.y + wr.height * 0.4) {
                out.handle = { x: r.x, y: r.y, w: r.width, h: r.height };
                break;
            }
        }
    }
    if (out.handle) {
        for (const el of all) {
            const r = el.getBoundingClientRect();
            if (Math.abs((r.y + r.height / 2) - (out.handle.y + out.handle.h / 2)) < 20 && r.width > 150 && r.height < 80) {
                if (!out.track || r.width > out.track.w) out.track = { x: r.x, y: r.y, w: r.width, h: r.height };
            }
        }
    }
    return out;
}"""


def _rac_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _rac_kill_own_pid_tree(proc) -> None:
    """只结束本函数自己 Popen 拉起的 Edge 进程树，绝不动用户其它 Edge 窗口。"""
    if proc is None:
        return
    pid = getattr(proc, "pid", None)
    if pid:
        try:
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=12,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        pass


def _rac_drag_human(p, handle, track) -> None:
    hx = handle["x"] + handle["w"] * random.uniform(0.42, 0.56)
    hy = handle["y"] + handle["h"] * random.uniform(0.44, 0.56)
    end_x = track["x"] + track["w"] - handle["w"] * 0.52 - random.uniform(2, 8)
    dist = end_x - hx
    if dist < 50:
        dist = handle["w"] * 4
    sx, sy = hx - random.uniform(40, 90), hy + random.uniform(-18, 18)
    p.mouse.move(sx, sy)
    p.wait_for_timeout(random.randint(90, 180))
    p.mouse.move(hx - random.uniform(8, 18), hy + random.uniform(-2, 2), steps=random.randint(5, 9))
    p.wait_for_timeout(random.randint(80, 160))
    p.mouse.move(hx, hy, steps=random.randint(3, 5))
    p.wait_for_timeout(random.randint(120, 240))
    p.mouse.down()
    p.wait_for_timeout(random.randint(130, 260))
    steps = random.randint(28, 42)
    for i in range(1, steps + 1):
        t = i / steps
        ease = 1 - (1 - t) ** 2.6
        dx = dist * ease + (random.uniform(2, 5) if 0.6 < t < 0.95 else 0)
        dy = math.sin(t * math.pi * 2.2) * 0.9 + random.uniform(-0.6, 0.6)
        p.mouse.move(hx + dx, hy + dy)
        p.wait_for_timeout(random.randint(8, 22) if t < 0.8 else random.randint(16, 38))
    p.mouse.move(hx + dist + 3, hy + random.uniform(-0.5, 0.5), steps=3)
    p.wait_for_timeout(random.randint(90, 170))
    p.mouse.up()


def _attempt_browser_slider_claim(sess: _Session, cred: dict, ctx: dict, auto_window_s: int = 32, total_window_s: int = 95) -> dict | None:
    """在干净 Edge（Popen 独立临时 profile）中按官网弹窗模式跑阿里云滑块 -> prepare -> daily-claim。

    - 仅当纯协议领取遇到官方滑块要求（1000201/1000202/request_body_error）时由 run 调用。
    - 前 auto_window_s 秒尝试拟人自动拖动若干次；之后停手，把窗口留给用户手动拖（避免抢用户鼠标），
      全程最长 total_window_s 秒；用户关掉本窗口立即终止等待并回查真实后端状态。
    - 无论滑块/页面显示什么，最终都以 _read_claim_state(sess) 只读后端回查为准，绝不谎报领取成功。
    - 返回 None 表示当前机器无法启动该浏览器通道（交给调用方回退提示）。
    """
    if (ctx or {}).get("_disable_rac_browser_claim"):
        return None
    if not sess.token:
        return None

    acquired = _RAC_BROWSER_CLAIM_LOCK.acquire(timeout=150)
    if not acquired:
        bal_busy = _balance(sess)
        return result("wait", "另一个小浣熊账号正在滑块领取窗口中处理，请稍后再试" + _fmt_rem(bal_busy), balance=bal_busy)

    proc = None
    prof_dir = None
    done_flag = False
    already_flag = False
    proc_flag = False
    closed_by_user = False
    claim_data = None
    last_info = None
    try:
        try:
            import browser_mgr  # 延迟导入避免循环依赖
            from playwright.sync_api import sync_playwright
            edge_exe = browser_mgr.find_edge_exe()
        except Exception:
            return None
        if not edge_exe or not os.path.isfile(str(edge_exe)):
            return None

        bal0 = _balance(sess)
        prof_dir = tempfile.mkdtemp(prefix="ah_rac_claim_")
        port = _rac_free_port()
        dfeat = ",".join(getattr(browser_mgr, "DEFAULT_DISABLED_FEATURES", ())) + ",msEdgeWelcomePage,msEdgeOnboardingFRE,msEdgeSyncConfirmation,msEdgeSignin"
        args = [
            str(edge_exe), f"--user-data-dir={prof_dir}", f"--remote-debugging-port={port}",
            "--no-first-run", "--no-default-browser-check", "--disable-quic",
            "--disable-sync", "--disable-extensions", "--disable-default-apps",
            "--disable-component-extensions-with-background-pages",
            "--disable-blink-features=AutomationControlled", f"--disable-features={dfeat}",
            "--window-size=1000,820", "about:blank",
        ]
        if sess.proxy:
            args.insert(-1, f"--proxy-server={sess.proxy}")
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        ready = False
        t_wait = time.time()
        while time.time() - t_wait < 15:
            if proc.poll() is not None:
                break
            try:
                browser_mgr._zhipu_http_json_no_proxy(f"http://127.0.0.1:{port}/json/version", timeout=1.2)
                ready = True
                break
            except Exception:
                time.sleep(0.3)
        if not ready:
            return None

        cks_map = _cookie_dict(sess.cookie)
        pw_cookies = [
            {"name": k, "value": v, "domain": ".xiaohuanxiong.com", "path": "/"}
            for k, v in cks_map.items() if k and v
        ]
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Client-Platform": "web",
            "X-Raccoon-Language": "zh",
            "Authorization": "Bearer " + sess.token,
        }
        if sess.org_code:
            hdrs["X-Org-Code"] = sess.org_code

        with sync_playwright() as pw:
            b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=15000)
            c0 = b.contexts[0] if b.contexts else b.new_context()
            try:
                if pw_cookies:
                    c0.add_cookies(pw_cookies)
                p = c0.new_page()
                p.route("https://xiaohuanxiong.com/__ah_slider_claim.html",
                        lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_RAC_CLAIM_PAGE_HTML))
                p.goto("https://xiaohuanxiong.com/__ah_slider_claim.html", wait_until="domcontentloaded", timeout=30000)
                p.evaluate("""(arg) => {
                    window.__bearer = arg.bearer;
                    window.__hdrs = arg.hdrs;
                    window.AliyunCaptchaConfig = { region: 'cn', prefix: 'hk1r5l' };
                    const sEl = document.createElement('script');
                    sEl.src = 'https://o.alicdn.com/captcha-frontend/aliyunCaptcha/AliyunCaptcha.js';
                    sEl.async = true;
                    sEl.onload = () => {
                        try {
                            window.initAliyunCaptcha({
                                SceneId: '1pkmy0x3',
                                mode: 'popup',
                                element: '#capbox',
                                button: '#capbtn',
                                language: 'cn',
                                slideStyle: { width: 320, height: 40 },
                                getInstance() {},
                                async captchaVerifyCallback(param) {
                                    const ps = String(param || '');
                                    try {
                                        const pr = await fetch('/api/web/points/v2/daily-claim/prepare', { method: 'POST', credentials: 'include', headers: window.__hdrs, body: '{}' });
                                        const pj = await pr.json();
                                        const pCode = String(pj && pj.code !== undefined ? pj.code : '');
                                        if (pCode === '1000204') {
                                            window.__ahAlreadyFlag = true;
                                            return { captchaResult: true, bizResult: true };
                                        }
                                        if (pr.status === 401 || pr.status === 403) {
                                            window.__ahAuthBad = true;
                                            return { captchaResult: false, bizResult: false };
                                        }
                                        const ct = pj && pj.data && pj.data.claim_token;
                                        if (!ct) {
                                            window.__ahLastClaimInfo = { stage: 'prepare', http: pr.status, code: pCode };
                                            return { captchaResult: false, bizResult: false };
                                        }
                                        const cr = await fetch('/api/web/points/v2/daily-claim', {
                                            method: 'POST', credentials: 'include', headers: window.__hdrs,
                                            body: JSON.stringify({ claim_token: ct, captcha_param: ps }),
                                        });
                                        const cj = await cr.json();
                                        const cCode = String(cj && cj.code !== undefined ? cj.code : '');
                                        const cd = (cj && cj.data && typeof cj.data === 'object') ? cj.data : {};
                                        window.__ahLastClaimInfo = { stage: 'claim', http: cr.status, code: cCode, msg: String((cj && (cj.message || cj.details)) || '').slice(0, 80) };
                                        if (cCode === '1000204') {
                                            window.__ahAlreadyFlag = true;
                                            return { captchaResult: true, bizResult: true };
                                        }
                                        if (cCode === '1000205') {
                                            window.__ahProcFlag = true;
                                            return { captchaResult: true, bizResult: true };
                                        }
                                        const ok = cr.ok && (cCode === '0') && cd && cd.status === 'claimed';
                                        if (ok) {
                                            window.__ahClaimData = cd;
                                            window.__ahDoneSuccess = true;
                                            return { captchaResult: true, bizResult: true };
                                        }
                                        return { captchaResult: false, bizResult: false };
                                    } catch (e) {
                                        window.__ahLastClaimInfo = { stage: 'exception', msg: String(e).slice(0, 80) };
                                        return { captchaResult: false, bizResult: false };
                                    }
                                },
                                onBizResultCallback(br) { window.__ahBizResult = !!br; },
                                onError() {},
                                onClose() {},
                            });
                            window.__ahCapReady = true;
                            const h = document.getElementById('ahHint');
                            if (h) h.textContent = '安全滑块已就绪：程序将尝试自动完成滑块验证并领取积分，你也可以手动拖动滑块。';
                        } catch (e) {
                            window.__ahCapInitErr = String(e).slice(0, 120);
                        }
                    };
                    sEl.onerror = () => { window.__ahCapInitErr = 'aliyun_captcha_script_load_failed'; };
                    document.head.appendChild(sEl);
                }""", {"bearer": sess.token, "hdrs": hdrs})

                t0 = time.time()
                for _ in range(60):
                    p.wait_for_timeout(200)
                    if proc.poll() is not None or p.is_closed():
                        closed_by_user = True
                        break
                    if p.evaluate("() => !!window.__ahCapReady"):
                        break
                if not closed_by_user:
                    p.wait_for_timeout(800)
                    try:
                        p.locator("#capbtn").click(timeout=5000)
                    except Exception:
                        pass

                last_drag_at = 0.0
                drag_count = 0
                manual_notified = False
                deadline = time.time() + max(30, int(total_window_s))
                while time.time() < deadline:
                    p.wait_for_timeout(350)
                    if proc.poll() is not None:
                        closed_by_user = True
                        break
                    try:
                        if p.is_closed():
                            closed_by_user = True
                            break
                    except Exception:
                        closed_by_user = True
                        break
                    try:
                        st_now = p.evaluate("""() => ({
                            done: !!window.__ahDoneSuccess, already: !!window.__ahAlreadyFlag,
                            proc: !!window.__ahProcFlag, authBad: !!window.__ahAuthBad,
                            claimData: window.__ahClaimData || null, last: window.__ahLastClaimInfo || null,
                            capErr: window.__ahCapInitErr || null,
                        })""")
                    except Exception:
                        closed_by_user = True
                        break

                    if st_now.get("done"):
                        done_flag = True
                        claim_data = st_now.get("claimData")
                        last_info = st_now.get("last")
                        break
                    if st_now.get("already"):
                        already_flag = True
                        last_info = st_now.get("last")
                        break
                    if st_now.get("proc"):
                        proc_flag = True
                        last_info = st_now.get("last")
                        break
                    if st_now.get("authBad") or st_now.get("capErr"):
                        last_info = st_now.get("last") or {"stage": "init", "code": st_now.get("capErr")}
                        break

                    now_s = time.time()
                    if now_s - t0 < auto_window_s and drag_count < 4 and (now_s - last_drag_at) >= 3.6:
                        try:
                            box = p.evaluate(_RAC_FIND_SLIDER_JS) or {}
                        except Exception:
                            box = {}
                        h_b, t_b = box.get("handle"), box.get("track")
                        if h_b and t_b and h_b.get("w", 0) > 0:
                            try:
                                _rac_drag_human(p, h_b, t_b)
                                drag_count += 1
                                last_drag_at = time.time()
                            except Exception:
                                pass
                    elif now_s - t0 >= auto_window_s and not manual_notified:
                        manual_notified = True
                        try:
                            p.evaluate("""() => {
                                const h = document.getElementById('ahHint');
                                if (h) h.textContent = '自动尝试已暂停：请你手动按住滑块拖到最右边完成安全验证，领取成功后本窗口会自动关闭。';
                            }""")
                        except Exception:
                            pass

                if not done_flag and not closed_by_user:
                    try:
                        claim_data = p.evaluate("() => window.__ahClaimData || null")
                        last_info = last_info or p.evaluate("() => window.__ahLastClaimInfo || null")
                        already_flag = already_flag or bool(p.evaluate("() => !!window.__ahAlreadyFlag"))
                    except Exception:
                        pass
            finally:
                pass
    except Exception:
        # 浏览器连接异常按未完成处理，下方仍走后端只读核实
        pass
    finally:
        _rac_kill_own_pid_tree(proc)
        if prof_dir:
            for _ in range(8):
                shutil.rmtree(prof_dir, ignore_errors=True)
                if not os.path.exists(prof_dir):
                    break
                time.sleep(0.25)

    # 后端只读回查（权威判定）：窗口已关闭后再查，用户侧窗口立即关闭、结果最真实
    view_f = None
    for i in range(4):
        try:
            view_f = _read_claim_state(sess)
        except Exception:
            view_f = None
        if view_f and (view_f.get("state") == "claimed" or i >= 1 or (not done_flag and not proc_flag and not closed_by_user)):
            break
        time.sleep(0.8)
    if view_f is None:
        try:
            view_f = _read_claim_state(sess)
        except Exception:
            view_f = {}

    bal_c = num((claim_data or {}).get("available_points"), None) if isinstance(claim_data, dict) else None
    bal_f = view_f.get("bal")
    _cands = [b for b in (bal_c, bal_f, bal0) if isinstance(b, (int, float)) and not isinstance(b, bool)]
    bal_best = max(_cands) if _cands else None

    if isinstance(claim_data, dict) and str(claim_data.get("status") or "") == "claimed" and done_flag:
        granted = int(num(claim_data.get("granted_points"), 0) or 0)
        amt = granted or int(view_f.get("bill_amt") or view_f.get("amt") or 0)
        msg_s = "签到成功" + (f" +{amt} 积分（滑块验证通过）" if amt > 0 else "（滑块验证通过，积分已到账）") + _fmt_rem(bal_best)
        return result("success", msg_s, points=amt, balance=bal_best)

    if view_f.get("state") == "claimed":
        amt_a = int(view_f.get("amt") or view_f.get("bill_amt") or 0)
        msg_a = "今日已签" + (f"（{amt_a} 分）" if amt_a > 0 else "（每日积分已领取）") + _fmt_rem(bal_best)
        return result("already", msg_a, points=amt_a, balance=bal_best)

    if isinstance(last_info, dict) and last_info.get("code") and str(last_info.get("code")) not in ("1000201", "1000202"):
        extra = f"（code={str(last_info.get('code'))[:24]}）"
    else:
        extra = ""
    if closed_by_user:
        return result("wait", "小浣熊领取窗口已关闭，回查暂未确认今日到账（如你已在窗口手动领过，请点「体检」刷新余额）" + _fmt_rem(bal_f if bal_f is not None else bal0), points=0, balance=(bal_f if bal_f is not None else bal0))
    return result("fail", f"小浣熊官方滑块安全验证未完成，本次未确认领取{extra}。可再点一次「签到」在弹出窗口手动拖动滑块，或登录官网领取" + _fmt_rem(bal_f if bal_f is not None else bal0), balance=(bal_f if bal_f is not None else bal0))


# ---------------- 对外 run / probe ----------------

def _fmt_rem(bal) -> str:
    return f" · 剩余额度 {int(bal)}" if isinstance(bal, (int, float)) and not isinstance(bal, bool) else ""


def probe(cred: dict, ctx: dict) -> dict:
    """纯只读体检：绝不调用任何领取/发放接口；游客/失效返回 auth_failed=True；未签绝不报签到成功。"""
    if cred is None:
        cred = {}
    token, rt = extract_tokens(cred)
    sess = _Session(token, rt, cred, ctx)
    try:
        ok, auth_bad, msg = _ensure_auth(sess)
        if not ok:
            return result("fail", msg, auth_failed=auth_bad)

        view = _read_claim_state(sess)
        bal = view.get("bal")
        rem_s = _fmt_rem(bal)
        amt = int(view.get("amt") or 0)
        st = view.get("state")
        if st == "claimed":
            body = f"（{amt} 分）" if amt > 0 else "（每日积分已发放）"
            return result("already", "凭据有效 · 今日已签" + body + rem_s, points=amt, balance=bal)
        if st == "claimable":
            claim_s = f"（今日额度 {amt}）" if amt > 0 else "（每日积分待领取）"
            return result("success", "凭据有效 · 今日待签到" + claim_s + rem_s, points=0, balance=bal)
        if st == "none":
            qs = str(view.get("qstatus") or "未开放")
            return result("wait", f"凭据有效 · 今日暂无可领积分（官方状态 {qs}）" + rem_s, points=0, balance=bal)
        # unknown：凭据本身有效，签到资格接口暂未给出明确态
        return result("success", "凭据有效（正式身份已确认） · 签到资格状态暂未明确，可稍后重试体检" + rem_s, points=0, balance=bal)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"接口异常：{type(e).__name__}: {str(e)[:100]}")


def run(cred: dict, ctx: dict) -> dict:
    if cred is None:
        cred = {}
    token, rt = extract_tokens(cred)
    sess = _Session(token, rt, cred, ctx)
    try:
        ok, auth_bad, msg = _ensure_auth(sess)
        if not ok:
            return result("fail", msg, auth_failed=auth_bad)

        view0 = _read_claim_state(sess)
        bal0 = view0.get("bal")
        st0 = view0.get("state")
        if st0 == "claimed":
            amt0 = int(view0.get("amt") or 0)
            msg_a = "今日已签" + (f"（{amt0} 分）" if amt0 > 0 else "（每日积分已发放）") + _fmt_rem(bal0)
            return result("already", msg_a, points=amt0, balance=bal0)
        if st0 == "none":
            qs = str(view0.get("qstatus") or "未开放")
            return result("wait", f"今日暂无可领取积分（官方状态 {qs}）" + _fmt_rem(bal0), points=0, balance=bal0)

        # 1) 尝试桌面登录领取接口（旧客户端通道，若仍开放则无需滑块；以回查资格/余额确认为准）
        d_st, d_j, _ = _attempt_desktop_grant(sess)
        if d_st in (401, 403) or (_auth_fail(d_st, d_j) and st0 != "claimable"):
            # 仅在明确鉴权失效时直接报错；部分网关对未知路径返回 401 时仍允许下方官方两步领取再试
            if not (_auth_fail(d_st, d_j) and st0 == "claimable"):
                return result("fail", "领取时鉴权被拒绝（401/403），请重新登录小浣熊", auth_failed=True)
        d_msg = str(d_j.get("message") or d_j.get("msg") or "") if isinstance(d_j, dict) else ""
        low_d = d_msg.lower()
        if any(k in low_d for k in ("已领", "已签", "already")):
            view_a = _read_claim_state(sess)
            amt_a = int(view_a.get("amt") or view0.get("amt") or 0)
            bal_a = view_a.get("bal") if view_a.get("bal") is not None else bal0
            msg_a = "今日已签" + (f"（{amt_a} 分）" if amt_a > 0 else "（每日积分已发放）") + _fmt_rem(bal_a)
            return result("already", msg_a, points=amt_a, balance=bal_a)

        dd = _unwrap(d_j)
        d_granted = bool(isinstance(dd, dict) and d_st == 200 and truthy(dd.get("granted")))
        if d_granted:
            # 桌面接口明确 granted=True，短轮询回查确认到账
            last_v = view0
            for w in (0.6, 1.2):
                time.sleep(w)
                last_v = _read_claim_state(sess)
                if last_v.get("state") == "claimed" or (bal0 is not None and last_v.get("bal") is not None and last_v["bal"] > bal0):
                    break
            bal1 = last_v.get("bal")
            if last_v.get("state") == "claimed" or (bal0 is not None and bal1 is not None and bal1 > bal0):
                gain = int(bal1 - bal0) if (bal0 is not None and bal1 is not None and bal1 > bal0) else 0
                amt = int(last_v.get("bill_amt") or 0) or gain or int(num((dd or {}).get("points"), 0) or 0)
                msg_s = ("签到成功" + (f" +{amt} 积分" if amt > 0 else "（积分已发放）")) + _fmt_rem(bal1)
                return result("success", msg_s, points=amt, balance=bal1)

        # 2) 官方 Web 两步领取：prepare -> daily-claim（处理官方业务码表）
        last_err_s = ""
        for attempt in (1, 2):
            p_st, p_j, _ = _attempt_prepare(sess)
            p_code = _code_str(p_j)
            if p_st in (401, 403) or _auth_fail(p_st, p_j):
                return result("fail", "领取准备接口鉴权失败（401/403），请重新登录小浣熊", auth_failed=True)
            if p_code == "1000204":
                va = _read_claim_state(sess)
                amt_a = int(va.get("amt") or 0)
                bal_a = va.get("bal")
                msg_a = "今日已签" + (f"（{amt_a} 分）" if amt_a > 0 else "（每日积分已领取）") + _fmt_rem(bal_a)
                return result("already", msg_a, points=amt_a, balance=bal_a)

            pdata = p_j.get("data") if isinstance(p_j, dict) and isinstance(p_j.get("data"), dict) else {}
            claim_token = str(pdata.get("claim_token") or "").strip()
            prepare_pts = int(num(pdata.get("points"), 0) or 0)
            if p_st == 200 and _biz_ok(p_j) and claim_token:
                c_st, c_j, _ = _attempt_claim(sess, claim_token)
                c_code = _code_str(c_j)
                cdata = c_j.get("data") if isinstance(c_j, dict) and isinstance(c_j.get("data"), dict) else {}

                if c_st == 200 and _biz_ok(c_j) and str(cdata.get("status") or "") == "claimed":
                    granted = int(num(cdata.get("granted_points"), prepare_pts) or 0)
                    bal_c = num(cdata.get("available_points"), None)
                    v_chk = _read_claim_state(sess)
                    # 避免服务端回查短暂读延迟返回旧余额覆盖已到账新余额：取响应与回查的非空余额较大值
                    _bal_cands = [b for b in (bal_c, v_chk.get("bal")) if isinstance(b, (int, float)) and not isinstance(b, bool)]
                    bal1 = max(_bal_cands) if _bal_cands else _balance(sess)
                    amt = granted if granted > 0 else int(v_chk.get("bill_amt") or prepare_pts or 0)
                    msg_s = "签到成功" + (f" +{amt} 积分" if amt > 0 else "（积分已到账）") + _fmt_rem(bal1)
                    return result("success", msg_s, points=amt, balance=bal1)

                if c_code == "1000204":
                    va = _read_claim_state(sess)
                    amt_a = int(va.get("amt") or prepare_pts or 0)
                    bal_a = va.get("bal")
                    msg_a = "今日已签" + (f"（{amt_a} 分）" if amt_a > 0 else "（每日积分已领取）") + _fmt_rem(bal_a)
                    return result("already", msg_a, points=amt_a, balance=bal_a)

                if c_code == "1000205":
                    # processing：结果未确认，短轮询只读资格与余额，不谎报
                    v_proc = view0
                    for _ in range(3):
                        time.sleep(1.2)
                        v_proc = _read_claim_state(sess)
                        if v_proc.get("state") == "claimed" or (bal0 is not None and v_proc.get("bal") is not None and v_proc["bal"] > bal0):
                            break
                    if v_proc.get("state") == "claimed":
                        amt_p = int(v_proc.get("amt") or prepare_pts or 0)
                        msg_p = "签到成功" + (f" +{amt_p} 积分（异步处理已到账）" if amt_p > 0 else "（异步已到账）") + _fmt_rem(v_proc.get("bal"))
                        return result("success", msg_p, points=amt_p, balance=v_proc.get("bal"))
                    return result("wait", "领取处理中，结果暂未确认：请稍后点「体检」查看是否到账，勿重复提交" + _fmt_rem(v_proc.get("bal")), balance=v_proc.get("bal"))

                if c_code in ("1000203", "1000207") and attempt == 1:
                    # claim_token 过期：重新 prepare 一次
                    continue

                # 官方滑块安全校验拦截（含无 captcha_param 时的 HTTP 400 request_body_error）：
                # 自动拉起干净 Edge 走官网弹窗滑块 + prepare + daily-claim 闭环，并以后端只读回查确认
                m_txt = str(c_j.get("message") or c_j.get("msg") or "")[:100]
                _captcha_like = (
                    c_code in ("1000201", "1000202", "request_body_error")
                    or (c_st == 400 and (not c_code or c_code in ("400", "COMMON_INVALID_ARGUMENT")))
                    or "request_body_error" in m_txt.lower()
                    or "captcha" in m_txt.lower()
                    or "滑块" in m_txt
                )
                if _captcha_like:
                    _bal_fb = bal0
                    try:
                        v_fb = _read_claim_state(sess)
                        if v_fb.get("state") == "claimed":
                            _amt_fb = int(v_fb.get("amt") or 0)
                            _b_fb = v_fb.get("bal") if v_fb.get("bal") is not None else _bal_fb
                            return result("already", "今日已签" + (f"（{_amt_fb} 分）" if _amt_fb > 0 else "（每日积分已发放）") + _fmt_rem(_b_fb), points=_amt_fb, balance=_b_fb)
                        if v_fb.get("bal") is not None:
                            _bal_fb = v_fb["bal"]
                    except Exception:
                        pass
                    sl_res = None
                    try:
                        sl_res = _attempt_browser_slider_claim(sess, cred, ctx)
                    except Exception:
                        sl_res = None
                    if isinstance(sl_res, dict) and sl_res.get("status"):
                        return sl_res
                    return result("fail",
                                  f"小浣熊官方要求完成滑块安全验证后才能领取（code={c_code or 'request_body_error'}），当前自动滑块窗口未能启动：请检查本机 Edge 是否可用后重试「签到」，或登录官网手动领取"
                                  + _fmt_rem(_bal_fb), balance=_bal_fb)
                if c_code == "1000206":
                    _bal_f6 = _balance(sess) or bal0
                    return result("fail", f"小浣熊每日积分领取未通过（code=1000206 {m_txt}），可重试签到在滑块窗口手动完成验证" + _fmt_rem(_bal_f6), balance=_bal_f6)
                if c_code:
                    last_err_s = f"领取失败（code={c_code} {m_txt}）"
                    break
                return result("fail", f"领取未完成（HTTP {c_st} {m_txt}）" + _fmt_rem(bal0), balance=bal0)

            # prepare 非成功且非 1000204
            pm = str(p_j.get("message") or p_j.get("msg") or "")[:80] if isinstance(p_j, dict) else ""
            low_p = (pm or "").lower()
            if any(k in low_p for k in ("已领", "already")):
                return result("already", "今日已签（每日积分已领取）" + _fmt_rem(bal0), points=int(view0.get("amt") or 0), balance=bal0)
            if attempt == 2 or p_st != 200:
                # 桌面与官方接口都未成功发放
                if _is_auth_fail_msg(p_st, p_j):
                    return result("fail", "领取接口鉴权失败，请重新登录小浣熊" + _fmt_rem(bal0), auth_failed=True)
                last_err = f"官方领取接口返回 HTTP {p_st} code={p_code or '-'} {pm}".strip()
                return result("fail", f"领取未完成：{last_err}" + _fmt_rem(bal0), balance=bal0)

        return result("fail", f"领取未完成（{last_err_s}）：如持续出现可重试签到在滑块窗口完成验证" + _fmt_rem(bal0), balance=bal0)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{type(e).__name__}: {str(e)[:120]}")


def _is_auth_fail_msg(st: int, j) -> bool:
    return st in (401, 403) or _auth_fail(st, j)
