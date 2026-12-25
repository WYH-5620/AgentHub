# -*- coding: utf-8 -*-
"""凭据粘贴智能解析 + 本机客户端凭据只读辅助导入。"""
import json
import os
import re
import urllib.parse
from pathlib import Path

from platforms.common import parse_cookie, cookie_dict_to_str, jwt_payload, merge_cookie
from platforms import astudio as astudio_mod


def _clean_cookie_str(text: str) -> str:
    s = (text or "").strip()
    if s.lower().startswith("cookie:"):
        s = s.split(":", 1)[1].strip()
    # 去掉首尾的换行/引号
    return s.strip().strip('"')


def _deep_find_key(obj, keys_lower, max_depth=6):
    """在嵌套 JSON 中深度优先找第一个非空匹配键。"""
    if max_depth < 0:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in keys_lower and v not in (None, "", {}):
                return v
        for v in obj.values():
            if isinstance(v, (dict, list)):
                got = _deep_find_key(v, keys_lower, max_depth - 1)
                if got not in (None, "", {}):
                    return got
    elif isinstance(obj, list):
        for it in obj[:20]:
            got = _deep_find_key(it, keys_lower, max_depth - 1)
            if got not in (None, "", {}):
                return got
    return None


def _to_cookie_from_cookies_field(val) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        return "; ".join(f"{k}={v}" for k, v in val.items() if v is not None)
    if isinstance(val, list):
        parts = []
        for c in val:
            if isinstance(c, dict) and c.get("name"):
                parts.append(f"{c['name']}={c.get('value', '')}")
        return "; ".join(parts)
    return ""


def parse_paste(platform: str, text: str, variant: str = "") -> tuple:
    """返回 (cred_dict, error_msg)。只做结构与字段检查，不发网络请求（保持秒回）。"""
    raw = (text or "").strip()
    if not raw:
        return None, "粘贴内容为空"

    obj = None
    if raw.startswith("{") or raw.startswith("["):
        try:
            obj = json.loads(raw)
        except Exception:
            # 可能粘贴了带说明文字的 JSON 片段，尝试提取第一个 {...}
            m = re.search(r"\{.*\}", raw, re.S)
            if m:
                try:
                    obj = json.loads(m.group(0))
                except Exception:
                    obj = None

    cookie_str = ""
    if obj is not None:
        ck_field = _deep_find_key(obj, {"cookie", "cookies", "raw_cookie", "header"})
        if ck_field is not None:
            cookie_str = _clean_cookie_str(_to_cookie_from_cookies_field(ck_field) if not isinstance(ck_field, str) else ck_field)
    if not cookie_str and "=" in raw and (";" in raw or not raw.startswith("http")):
        # 形如 key=value; key2=value2
        cookie_str = _clean_cookie_str(raw)
    elif not cookie_str and "=" not in raw:
        cookie_str = ""

    if platform == "workbuddy":
        cred = {"variant": "ai" if variant == "ai" else "cn"}
        if obj is not None:
            at = _deep_find_key(obj, {"accesstoken", "access_token", "token"})
            rt = _deep_find_key(obj, {"refreshtoken", "refresh_token"})
            uid = _deep_find_key(obj, {"uid", "userid", "user_id", "sub"})
            eid = _deep_find_key(obj, {"enterpriseid", "enterprise_id", "tenantid"})
            dom = _deep_find_key(obj, {"domain"})
            if at:
                cred["access_token"] = str(at).strip()
            if rt:
                cred["refresh_token"] = str(rt).strip()
            if uid:
                cred["uid"] = str(uid)
            if eid:
                cred["enterprise_id"] = str(eid)
            if dom:
                cred["domain"] = str(dom)
                if "workbuddy.ai" in str(dom):
                    cred["variant"] = "ai"
        if not cred.get("access_token") and cookie_str:
            m = {k.lower(): v for k, v in parse_cookie(cookie_str).items()}
            for k in ("accesstoken", "access_token", "token"):
                if m.get(k):
                    cred["access_token"] = m[k]
                    break
            if m.get("refreshtoken") or m.get("refresh_token"):
                cred["refresh_token"] = m.get("refreshtoken") or m.get("refresh_token")
        if not cred.get("access_token"):
            if re.fullmatch(r"[A-Za-z0-9\-_.~]{20,}", raw) and ";" not in raw:
                cred["access_token"] = raw
        if not cred.get("access_token"):
            return None, "未识别到 WorkBuddy accessToken：请粘贴 accessToken、含 accessToken 的 JSON，或使用网页授权登录"
        return cred, ""

    if platform == "doubao":
        s = cookie_str if cookie_str else raw
        if "=" not in s:
            return None, "请粘贴豆包完整 Cookie 字符串（形如 sessionid=...; sid_tt=...），或使用「网页登录豆包」"
        ck = _clean_cookie_str(s)
        low = ck.lower()
        if not any((k + "=") in low for k in ("sessionid", "sid_tt", "uid_tt", "sid_guard")):
            return None, "Cookie 中未找到 sessionid / sid_tt / uid_tt / sid_guard，请确认已登录豆包网页版后再复制 Cookie"
        return {"cookie": ck}, ""

    if platform == "teleagent":
        ck = _clean_cookie_str(raw) if "=" in raw else ""
        t = ""
        if obj is not None:
            v = _deep_find_key(obj, {"x-token", "xtoken", "token", "access_token"})
            if v:
                t = str(v).strip()
        if not t and ck:
            m = {k.lower(): v for k, v in parse_cookie(ck).items()}
            for k, v in m.items():
                if k.lower() == "x-token":
                    t = v
                    break
        if not t and len(raw) >= 16 and ";" not in raw and " " not in raw:
            t = raw
        if not t or len(t) < 16:
            return None, "未识别到有效的 x-token（需 ≥16 字符）"
        out_ck = ck if ck else f"x-token={t}"
        return {"token": t, "cookie": out_ck}, ""

    if platform == "raccoon":
        ck = _clean_cookie_str(raw) if "=" in raw else ""
        m = parse_cookie(ck)
        low_m = {k.lower(): v for k, v in m.items()}
        t = ""
        rt = ""
        if obj is not None:
            vt = _deep_find_key(obj, {"accesstoken", "access_token", "raccoon_token", "token"})
            vr = _deep_find_key(obj, {"refreshtoken", "refresh_token", "raccoon_refresh_token"})
            if vt:
                t = str(vt).strip()
            if vr:
                rt = str(vr).strip()
        if not t:
            for k in ("raccoon_token", "xhx_token", "access_token"):
                if low_m.get(k):
                    t = low_m[k]
                    break
        if not rt:
            for k in ("raccoon_refresh_token", "refresh_token"):
                if low_m.get(k):
                    rt = low_m[k]
                    break
        if not t and raw.startswith("eyJ") and raw.count(".") >= 2 and ";" not in raw:
            t = raw.strip()
        if not t:
            return None, "未识别到 raccoon_token：请粘贴完整 Cookie 或 JWT"
        new_ck = merge_cookie(ck, {"raccoon_token": t, "xhx_token": t, **({"raccoon_refresh_token": rt} if rt else {})})
        return {"token": t, "refresh_token": rt, "cookie": new_ck}, ""

    if platform == "loomy":
        ck = ""
        t = ""
        if obj is not None:
            # auth-session.json: session.token / token / access_token / cookies
            sess = obj.get("session") if isinstance(obj.get("session"), dict) else None
            v = _deep_find_key(obj, {"access_token", "accesstoken", "loomy_session", "token"})
            if isinstance(v, str):
                t = v.strip()
            ckf = None
            if sess and sess.get("cookies") is not None:
                ckf = _to_cookie_from_cookies_field(sess["cookies"])
            elif isinstance(obj.get("cookies"), (str, list, dict)):
                ckf = _to_cookie_from_cookies_field(obj["cookies"])
            if ckf:
                ck = ckf
        if not ck and (";" in raw or "=" in raw):
            ck = _clean_cookie_str(raw)
        if not t:
            m = {k.lower(): v for k, v in parse_cookie(ck).items()}
            for k in ("access_token", "loomy_session", "token"):
                if m.get(k):
                    t = m[k]
                    break
        if not t and not ck and ";" not in raw and len(raw) >= 16:
            t = raw.strip()
        if not t:
            return None, "未找到 Loomy Token：请粘贴含 access_token 或 loomy_session 的 Cookie / auth-session.json，或使用网页登录"
        final_ck = merge_cookie(ck, {"loomy_session": (parse_cookie(ck).get("loomy_session") or t)})
        return {"token": t, "cookie": final_ck}, ""

    if platform == "astudio":
        raw_str = raw if obj is not None else _clean_cookie_str(raw)
        cookie = astudio_mod.normalize_cookie(raw_str)
        if obj is not None and not cookie.startswith("sso"):
            # 尝试从深层找 sso
            sso = _deep_find_key(obj, {"ssosessionid", "sso_sessionid"})
            acc = _deep_find_key(obj, {"accountid", "account_id"})
            tok = _deep_find_key(obj, {"token", "accesstoken", "access_token"})
            parts = []
            if sso:
                parts += [f"ssoSessionId={sso}", f"sso_sessionid={sso}"]
            if acc:
                parts.append(f"account_id={acc}")
            if tok:
                parts.append(f"token={tok}")
            if parts:
                cookie = "; ".join(parts)
        if not astudio_mod.valid_session(cookie):
            return None, "AStudio 凭据不完整：需要 ssoSessionId，以及 token 或 account_id 其中之一（可粘贴完整 Cookie 或 astron-session.json）"
        return {"cookie": cookie, "raw": raw_str}, ""

    if platform == "trae":
        region = "global" if str(variant).lower() in ("global", "ai") else "cn"
        token = ""
        session = ""
        uid = ""
        device_id = ""
        if obj is not None:
            vt = _deep_find_key(obj, {"token", "access_token", "cloud_ide_token", "jwt"})
            vs = _deep_find_key(obj, {"session", "x-cloudide-session", "cloudidesession"})
            vu = _deep_find_key(obj, {"uid", "user_id", "userid"})
            vd = _deep_find_key(obj, {"deviceid", "device_id"})
            if vt and isinstance(vt, str):
                token = vt.strip()
            if vs and isinstance(vs, str):
                session = urllib.parse.unquote(vs.strip())
            if vu:
                uid = str(vu)
            if vd:
                device_id = str(vd)
        if not token and not session and cookie_str:
            for k, v in parse_cookie(cookie_str).items():
                if k.lower() == "x-cloudide-session":
                    session = urllib.parse.unquote(v)
                elif k.lower() in ("cloud-ide-token", "cloud_ide_token", "token"):
                    token = v
        if not token and not session and " " not in raw and ";" not in raw and len(raw) >= 24:
            if raw.startswith("eyJ") and raw.count(".") >= 2:
                token = raw
            else:
                session = urllib.parse.unquote(raw)
        # token 若形如 session 值也允许 exchange，由适配器探测
        if token and not session and not token.startswith("eyJ") and len(token) < 60:
            session = token
            token = ""
        if uid == "":
            for t in (token,):
                p = jwt_payload(t)
                u = p.get("uid") or p.get("user_id") or p.get("sub")
                if u:
                    uid = str(u)
                    break
        if not token and not session:
            return None, "未识别到 Trae 凭据：请粘贴 X-Cloudide-Session Cookie 值或 Cloud-IDE-JWT Token"
        cred = {"region": region, "token": token, "session": session}
        if uid:
            cred["uid"] = uid
        if device_id:
            cred["deviceId"] = device_id
        return cred, ""

    if platform == "qoder":
        token = ""
        refresh = ""
        machine = ""
        uid = ""
        if obj is not None:
            vt = _deep_find_key(obj, {"token", "access_token", "device_token", "devicetoken"})
            vr = _deep_find_key(obj, {"refresh_token", "refreshtoken", "refresh"})
            vm = _deep_find_key(obj, {"machineid", "machine_id", "cosy-machineid"})
            vu = _deep_find_key(obj, {"uid", "user_id", "userid"})
            if vt:
                token = str(vt).strip()
            if vr:
                refresh = str(vr).strip()
            if vm:
                machine = str(vm).strip()
            if vu:
                uid = str(vu)
        if not token and cookie_str:
            m = parse_cookie(cookie_str)
            token = m.get("access_token") or m.get("token") or m.get("device_token") or ""
            refresh = refresh or m.get("refresh_token") or ""
        if not token and not refresh and " " not in raw and ";" not in raw and len(raw) >= 16:
            token = raw
        if not token and not refresh:
            return None, "未识别到 Qoder Token：请粘贴 JSON（token/refresh_token），或使用网页授权登录（官方 PKCE 设备流）"
        import uuid
        cred = {"token": token, "refresh": refresh, "machineId": machine or str(uuid.uuid4()), "region": "cn"}
        if uid:
            cred["uid"] = uid
        return cred, ""

    if platform == "minimax":
        token = ""
        uid = ""
        did = ""
        nick = ""
        if obj is not None:
            vt = _deep_find_key(obj, {"token", "access_token", "accesstoken", "_token"})
            vu = _deep_find_key(obj, {"userid", "realuserid", "real_user_id", "uid", "user_id"})
            vd = _deep_find_key(obj, {"deviceid", "device_id", "tab_device_id"})
            vn = _deep_find_key(obj, {"nickname", "name", "username"})
            if vt:
                token = str(vt).strip()
            if vu:
                uid = str(vu).strip()
            if vd:
                did = str(vd).strip()
            if vn:
                nick = str(vn).strip()
        if not token and cookie_str:
            m = parse_cookie(cookie_str)
            token = m.get("_token") or m.get("token") or ""
        if not token and " " not in raw and ";" not in raw and len(raw) >= 20:
            token = raw
        if not token:
            return None, "未识别到 MiniMax Token：请粘贴 JSON（含 token 和 userId）或使用「网页授权采集」"
        cred = {"token": token}
        if uid:
            cred["userId"] = uid
        if did:
            cred["deviceId"] = did
        if nick:
            cred["nickname"] = nick
        return cred, ""

    if platform == "huawei":
        ck = _clean_cookie_str(raw)
        if not ck or "SESSION_ID" not in ck:
            return None, "Cookie 中缺少会话标识（devclouddevuibjJ_SESSION_ID）：请登录码道网页后复制完整 Cookie，或点网页登录采集"
        return {"cookie": ck}, ""

    if platform == "zhipu":
        ck = _clean_cookie_str(raw)
        m = parse_cookie(ck)
        rt = m.get("chatglm_refresh_token") or ""
        if not rt:
            return None, "Cookie 中缺少 chatglm_refresh_token：请确认在 chatglm.cn 已登录后再复制 Cookie"
        p = jwt_payload(rt)
        if p.get("is_guest") in (True, 1, "1"):
            return None, "检测到这是游客态 Cookie（is_guest=true），签到会返回 40103。请登录正式智谱账号后再采集"
        return {"cookie": ck}, ""

    if platform == "dumate":
        ck = _clean_cookie_str(raw)
        m = parse_cookie(ck)
        if not m.get("BDUSS") or not m.get("bce-user-info"):
            return None, "Cookie 必须同时包含 BDUSS 和 bce-user-info（建议用「网页登录采集」自动收齐跨域 Cookie）"
        return {"cookie": ck}, ""

    return {"cookie": _clean_cookie_str(raw)}, ""


def _dpapi_unprotect_bytes(blob: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(blob, len(blob))
    din = DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    dout = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(din), None, None, None, None, 0x1, ctypes.byref(dout))
    if not ok:
        raise OSError("CryptUnprotectData 失败（需用当前 Windows 用户运行）")
    try:
        return ctypes.string_at(dout.pbData, dout.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(dout.pbData)


def _is_enc_envelope(tok) -> bool:
    if isinstance(tok, dict):
        return True
    return isinstance(tok, str) and ("$wbEncrypted" in tok[:40])


def _wb_local_items(variant: str = "") -> tuple:
    """对齐 backend/signbot/workbuddy.py discover_credentials：读取 vault 与未加密桌面 .info。"""
    want_global = (str(variant).lower() == "ai")
    items = []
    notes = []
    home = Path.home()
    dirs = [
        (home / ".dsh" / "workbuddy-vault" / "cn", "cn", "vault:cn"),
        (home / ".dsh" / "workbuddy-vault" / "global", "ai", "vault:global"),
    ]
    for env_name in ("LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(env_name)
        if base:
            d = Path(base) / "CodeBuddyExtension" / "Data" / "Public" / "auth"
            dirs.append((d, "", "desktop"))

    for d, fixed_var, src in dirs:
        if not d.is_dir():
            continue
        for fp in sorted(d.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True):
            if fp.suffix not in (".json", ".info"):
                continue
            try:
                doc = json.loads(fp.read_text(encoding="utf-8-sig"))
                auth = doc.get("auth") or {}
                tok = auth.get("accessToken")
                if _is_enc_envelope(tok):
                    notes.append(f"{fp.name} 是新版桌面端加密信封（$wbEncrypted），改用网页授权登录")
                    continue
                if not isinstance(tok, str) or not tok:
                    continue
                acct = doc.get("account") or {}
                ident = doc.get("identity") or {}
                if _is_enc_envelope(acct) or not isinstance(acct, dict):
                    acct = {}
                if not isinstance(ident, dict):
                    ident = {}
                dom = str(auth.get("domain") or "")
                if fixed_var:
                    v = fixed_var
                else:
                    v = "ai" if ("workbuddy.ai" in dom.lower() or "global" in dom.lower()) else "cn"
                if want_global != (v == "ai"):
                    continue
                exp = int(auth.get("expiresAt") or 0)
                rt = auth.get("refreshToken") if isinstance(auth.get("refreshToken"), str) else ""
                cred = {"access_token": tok, "refresh_token": rt, "expires_at": exp,
                        "uid": str(ident.get("uid") or acct.get("uid") or ""),
                        "enterprise_id": str(ident.get("enterpriseId") or acct.get("enterpriseId") or ""),
                        "domain": dom, "variant": v}
                items.append((int(auth.get("lastRefreshTime") or fp.stat().st_mtime * 1000), cred, src))
            except Exception as e:
                notes.append(f"{fp.name} 读取失败：{str(e)[:50]}")

    # 同 uid 去重，保留最新签发
    best = {}
    for ts, cred, src in items:
        key = cred.get("uid") or cred.get("access_token")[:32]
        if key not in best or ts > best[key][0]:
            best[key] = (ts, cred, src)
    out_creds = [v[1] for v in sorted(best.values(), key=lambda x: x[0], reverse=True)]
    return out_creds, "；".join(notes[:3])


def _aes_gcm_decrypt_cng(key: bytes, nonce: bytes, ct: bytes, tag: bytes) -> bytes:
    """使用 Windows 原生 CNG（bcrypt.dll）执行 AES-GCM 认证解密。

    Win10/11 全版本系统自带，无需打包/释放第三方加密算法 .pyd（避免自解压释放 AES 引擎文件）。
    认证失败（tag 不匹配）抛 ValueError，与 pycryptodome decrypt_and_verify 语义一致。
    """
    import ctypes
    import ctypes.wintypes as wt
    import struct

    if len(key) not in (16, 24, 32):
        raise ValueError("invalid AES key length")

    class _AuthCipherInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("dwInfoVersion", wt.ULONG),
            ("pbNonce", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbNonce", wt.ULONG),
            ("pbAuthData", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbAuthData", wt.ULONG),
            ("pbTag", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbTag", wt.ULONG),
            ("pbMacContext", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbMacContext", wt.ULONG),
            ("cbAAD", wt.ULONG),
            ("cbData", ctypes.c_ulonglong),
            ("dwFlags", wt.ULONG),
        ]

    bcrypt = ctypes.WinDLL("bcrypt.dll", use_last_error=True)
    bcrypt.BCryptOpenAlgorithmProvider.argtypes = [ctypes.POINTER(wt.HANDLE), wt.LPCWSTR, wt.LPCWSTR, wt.ULONG]
    bcrypt.BCryptOpenAlgorithmProvider.restype = ctypes.c_long
    bcrypt.BCryptSetProperty.argtypes = [wt.HANDLE, wt.LPCWSTR, ctypes.POINTER(ctypes.c_ubyte), wt.ULONG, wt.ULONG]
    bcrypt.BCryptSetProperty.restype = ctypes.c_long
    bcrypt.BCryptGetProperty.argtypes = [wt.HANDLE, wt.LPCWSTR, ctypes.POINTER(ctypes.c_ubyte), wt.ULONG, ctypes.POINTER(wt.ULONG), wt.ULONG]
    bcrypt.BCryptGetProperty.restype = ctypes.c_long
    bcrypt.BCryptGenerateSymmetricKey.argtypes = [wt.HANDLE, ctypes.POINTER(wt.HANDLE), ctypes.POINTER(ctypes.c_ubyte), wt.ULONG, ctypes.POINTER(ctypes.c_ubyte), wt.ULONG, wt.ULONG]
    bcrypt.BCryptGenerateSymmetricKey.restype = ctypes.c_long
    bcrypt.BCryptDecrypt.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_ubyte), wt.ULONG, wt.LPVOID, ctypes.POINTER(ctypes.c_ubyte), wt.ULONG, ctypes.POINTER(ctypes.c_ubyte), wt.ULONG, ctypes.POINTER(wt.ULONG), wt.ULONG]
    bcrypt.BCryptDecrypt.restype = ctypes.c_long
    bcrypt.BCryptDestroyKey.argtypes = [wt.HANDLE]
    bcrypt.BCryptDestroyKey.restype = ctypes.c_long
    bcrypt.BCryptCloseAlgorithmProvider.argtypes = [wt.HANDLE, wt.ULONG]
    bcrypt.BCryptCloseAlgorithmProvider.restype = ctypes.c_long

    def _u8_arr(b: bytes):
        arr = (ctypes.c_ubyte * max(1, len(b)))()
        if b:
            ctypes.memmove(arr, b, len(b))
        return arr

    h_alg = wt.HANDLE()
    h_key = wt.HANDLE()
    try:
        st = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), "AES", None, 0)
        if st != 0:
            raise OSError(f"BCryptOpenAlgorithmProvider failed: 0x{st & 0xffffffff:08x}")
        mode_buf = _u8_arr("ChainingModeGCM".encode("utf-16-le") + b"\x00\x00")
        st = bcrypt.BCryptSetProperty(h_alg, "ChainingMode", mode_buf, ctypes.sizeof(mode_buf), 0)
        if st != 0:
            raise OSError(f"BCryptSetProperty GCM failed: 0x{st & 0xffffffff:08x}")
        obj_len_buf = (ctypes.c_ubyte * 4)()
        cb_ret = wt.ULONG(0)
        st = bcrypt.BCryptGetProperty(h_alg, "ObjectLength", obj_len_buf, 4, ctypes.byref(cb_ret), 0)
        if st != 0:
            raise OSError(f"BCryptGetProperty failed: 0x{st & 0xffffffff:08x}")
        olen = struct.unpack("<I", bytes(obj_len_buf[:4]))[0]
        kbuf = (ctypes.c_ubyte * max(1, olen))()
        kb_arr = _u8_arr(key)
        st = bcrypt.BCryptGenerateSymmetricKey(h_alg, ctypes.byref(h_key), kbuf, olen, kb_arr, len(key), 0)
        if st != 0:
            raise OSError(f"BCryptGenerateSymmetricKey failed: 0x{st & 0xffffffff:08x}")

        nonce_arr = _u8_arr(nonce)
        tag_arr = _u8_arr(tag)
        ct_arr = _u8_arr(ct)
        info = _AuthCipherInfo()
        info.cbSize = ctypes.sizeof(_AuthCipherInfo)
        info.dwInfoVersion = 1
        info.pbNonce = nonce_arr
        info.cbNonce = len(nonce)
        info.pbAuthData = None
        info.cbAuthData = 0
        info.pbTag = tag_arr
        info.cbTag = len(tag)
        out_buf = (ctypes.c_ubyte * max(1, len(ct)))()
        out_len = wt.ULONG(0)
        st = bcrypt.BCryptDecrypt(h_key, ct_arr, len(ct), ctypes.byref(info), None, 0, out_buf, len(ct), ctypes.byref(out_len), 0)
        if st != 0:
            raise ValueError("AES-GCM authentication failed")
        return bytes(bytearray(out_buf[:out_len.value]))
    finally:
        if h_key:
            bcrypt.BCryptDestroyKey(h_key)
        if h_alg:
            bcrypt.BCryptCloseAlgorithmProvider(h_alg, 0)


def import_local_client_multi(platform: str, variant: str = "") -> tuple:
    """只读本机桌面客户端凭据（仅用户主动点击触发）。返回 (cred_list, note)。"""
    if platform == "workbuddy":
        creds, note = _wb_local_items(variant)
        if creds:
            return creds, f"从本机 WorkBuddy vault/桌面凭据读取到 {len(creds)} 个账号" + (f"（{note}）" if note else "")
        return [], (note or "未在本机发现 WorkBuddy 明文 vault 或未加密桌面凭据（新版 .info 已加密属正常）。推荐点「网页授权登录」一键获取。")

    if platform == "qoder":
        appdata = os.environ.get("APPDATA") or ""
        dirs = ([Path(appdata) / "com.qodercn.app.stable", Path(appdata) / "Qoder CN"])
        errs = []
        for app_dir in dirs:
            auth_file = app_dir / "auth.v1.dat"
            if not auth_file.is_file():
                continue
            try:
                blob = auth_file.read_bytes()
                if blob[:3] != b"v10":
                    errs.append(f"{app_dir.name}: auth.v1.dat 不是 v10 格式")
                    continue
                st = json.loads((app_dir / "Local State").read_text(encoding="utf-8"))
                enc = (st.get("os_crypt") or {}).get("encrypted_key") or ""
                import base64
                raw_k = base64.b64decode(enc)
                if raw_k[:5] == b"DPAPI":
                    raw_k = raw_k[5:]
                key = _dpapi_unprotect_bytes(raw_k)
                nonce = blob[3:15]
                ct, tag = blob[15:-16], blob[-16:]
                plain = _aes_gcm_decrypt_cng(key, nonce, ct, tag)
                doc = json.loads(plain.decode("utf-8"))
                machine = ""
                mid_f = app_dir / "auth.machine-id"
                if mid_f.is_file():
                    machine = mid_f.read_text(encoding="utf-8").strip()
                tok = (doc.get("token") or "").strip()
                rt = (doc.get("refreshToken") or "").strip()
                if tok or rt:
                    cred = {"token": tok, "refresh": rt, "machineId": machine or "", "region": "cn"}
                    uid = (doc.get("user") or {}).get("id") or ""
                    name = (doc.get("user") or {}).get("name") or ""
                    if uid:
                        cred["uid"] = str(uid)
                    if name:
                        cred["nickname"] = str(name)
                    return [cred], f"已从本机 Qoder 客户端（{app_dir.name}）读取登录态"
            except Exception as e:
                errs.append(f"{app_dir.name}: {str(e)[:80]}")
        return [], ("未读到本机 Qoder 客户端登录态（" + "；".join(errs) if errs else "未安装或未在本机登录 Qoder 客户端") + "）。可点「网页授权登录」一键授权。"

    if platform == "trae":
        appdata = os.environ.get("APPDATA") or ""
        candidates = ["TRAE SOLO CN", "TRAE CN", "TRAE SOLO", "TRAE", "Trae CN", "Trae"]
        region = "global" if str(variant).lower() in ("global", "ai") else "cn"
        from platforms import trae as trae_mod
        did_local = trae_mod.local_aha_device_id()
        for folder in candidates:
            sj = Path(appdata) / folder / "User" / "globalStorage" / "storage.json"
            if not sj.is_file():
                continue
            try:
                txt = sj.read_text(encoding="utf-8-sig", errors="ignore")
            except Exception:
                continue
            jwts = re.findall(r"eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}", txt)
            tok = max(jwts, key=len) if jwts else ""
            sess_m = re.search(r"X-Cloudide-Session=([A-Za-z0-9%._\-]{20,})", txt)
            sess = urllib.parse.unquote(sess_m.group(1)) if sess_m else ""
            cred = {"region": region, "deviceId": did_local or trae_mod.derive_device_id(sess or tok or folder)}
            if tok:
                cred["token"] = tok
            if sess:
                cred["session"] = sess
            if tok or sess:
                return [cred], f"已从本机 {folder} storage.json 读取到凭据"
        return [], "未在本机 Trae storage.json 读到明文 Token/Session（新版客户端加密存储属正常），请改用「网页登录采集」。"

    if platform == "minimax":
        home = Path.home()
        auth_fp = home / ".minimax" / "auth" / "prod" / "cn" / "mcode-public" / "auth.json"
        if auth_fp.is_file():
            try:
                doc = json.loads(auth_fp.read_text(encoding="utf-8"))
                rec = doc
                records = doc.get("records")
                if isinstance(records, dict) and records:
                    cands = [v for v in records.values() if isinstance(v, dict) and v.get("accessToken")]
                    if cands:
                        rec = max(cands, key=lambda v: v.get("expiresAtMs") or 0)
                at = str(rec.get("accessToken") or "").strip()
                rt = str(rec.get("refreshToken") or "").strip()
                if at:
                    cred = {"token": at}
                    if rt:
                        cred["refresh_token"] = rt
                    cfg_fp = Path(os.environ.get("APPDATA") or "") / "MiniMax" / "minimax-agent-cn-config.json"
                    if cfg_fp.is_file():
                        try:
                            cfg = json.loads(cfg_fp.read_text(encoding="utf-8"))
                            su = cfg.get("sharedUser") or {}
                            uid = str(su.get("realUserID") or su.get("userID") or "").strip()
                            did = str(su.get("deviceID") or "").strip()
                            uname = str(su.get("userName") or "").strip()
                            if uid:
                                cred["userId"] = uid
                            if did:
                                cred["deviceId"] = did
                            if uname:
                                cred["nickname"] = uname
                        except Exception:
                            pass
                    return [cred], "已从本机 MiniMax Code 客户端 auth.json 读取登录态"
            except Exception as e:
                return [], f"读取 MiniMax 本机 auth.json 失败：{str(e)[:100]}。可点「网页授权采集」"
        return [], "未找到本机 MiniMax Code 登录态文件（~/.minimax/auth/.../auth.json）。可点「网页授权采集」登录获取。"

    return [], "该平台暂不支持本机客户端直读，请使用「网页登录采集」或粘贴凭据"


def import_local_client(platform: str, variant: str = "") -> tuple:
    creds, msg = import_local_client_multi(platform, variant)
    return (creds[0] if creds else None), msg


def clean_login_profile_dir(path: Path) -> None:
    import shutil
    import time
    for _ in range(5):
        try:
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
            return
        except Exception:
            time.sleep(0.5)
