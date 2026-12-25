# -*- coding: utf-8 -*-
"""账号存储（凭据 DPAPI 加密落盘）与签到历史（SQLite）。"""
import datetime
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

try:
    from . import dpapi
    from .config import data_dir
except ImportError:
    import dpapi
    from config import data_dir

_ACC_LOCK = threading.RLock()


def _now() -> int:
    return int(time.time())


def today_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d")


def accounts_path() -> Path:
    return data_dir() / "accounts.json"


# 旧版网页登录自动生成的 name_hint（"UID " + 6 位十六进制字符），一次性迁移为统一平台默认名；用户自定义名称一律不动
_AUTO_NAME_RE = re.compile(r"^UID\s+[0-9a-fA-F]{6}$")


def _read_accounts_doc() -> dict:
    fp = accounts_path()
    if fp.is_file():
        try:
            doc = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("accounts"), list):
                if not doc.get("name_norm_v1"):
                    try:
                        for a in doc["accounts"]:
                            if isinstance(a, dict) and _AUTO_NAME_RE.match(str(a.get("name") or "")):
                                a["name"] = default_name(str(a.get("platform") or ""), {}, str(a.get("variant") or ""))
                        doc["name_norm_v1"] = True
                        _write_accounts_doc(doc)
                    except Exception:
                        doc["name_norm_v1"] = True
                return doc
        except Exception:
            pass
    return {"version": 1, "accounts": [], "name_norm_v1": True}


def _write_accounts_doc(doc: dict) -> None:
    fp = accounts_path()
    tmp = fp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(fp)


def list_accounts_raw() -> list:
    with _ACC_LOCK:
        doc = _read_accounts_doc()
        out = []
        for a in doc["accounts"]:
            item = {k: v for k, v in a.items() if k != "cred_enc"}
            cred = {}
            enc = a.get("cred_enc") or ""
            if enc:
                try:
                    cred = json.loads(dpapi.decrypt_text(enc))
                except Exception:
                    cred = {}
            item["cred"] = cred
            out.append(item)
        return out


def list_accounts_public() -> list:
    """返回给前端的安全视图（不含明文凭据，只给脱敏摘要）。"""
    pub = []
    for a in list_accounts_raw():
        item = {k: v for k, v in a.items() if k != "cred"}
        cred = a.get("cred") or {}
        item["cred_summary"] = summarize_cred(a.get("platform", ""), cred)
        pub.append(item)
    return pub


def summarize_cred(platform: str, cred: dict) -> str:
    def mask(v, head=6, tail=4):
        s = str(v or "")
        if not s:
            return ""
        if len(s) <= head + tail + 2:
            return s[:2] + "***"
        return f"{s[:head]}…{s[-tail:]}"

    if platform == "workbuddy":
        dom = cred.get("domain") or ("workbuddy.ai（国际）" if cred.get("variant") == "ai" else "codebuddy.cn")
        u = cred.get("uid") or ""
        t = cred.get("access_token") or ""
        return f"{dom}" + (f" · UID {u[:6]}…" if len(u) > 6 else (f" · UID {u}" if u else "")) + f" · {mask(t)}"
    if platform == "doubao":
        ck = cred.get("cookie") or ""
        has_s = "sessionid" in ck
        return f"Cookie {len(ck)} 字符 · {'含 sessionid' if has_s else '缺少 sessionid'}"
    if platform == "trae":
        t = cred.get("token") or cred.get("session") or ""
        uid = cred.get("uid") or ""
        return (f"UID {uid} · " if uid else "") + mask(t)
    if platform == "qoder":
        return f"dt/drt {mask(cred.get('token') or cred.get('refresh') or '')}"
    if platform == "minimax":
        uid = cred.get("userId") or ""
        return (f"用户 {uid} · " if uid else "") + mask(cred.get("token") or "")
    if platform == "huawei":
        ck = cred.get("cookie") or ""
        return f"Cookie {ck.count(';') + 1 if ck else 0} 项 · 华为码道会话"
    if platform == "zhipu":
        ck = cred.get("cookie") or ""
        uid = ""
        try:
            from platforms.common import jwt_payload, parse_cookie
            m = parse_cookie(ck)
            p = jwt_payload(m.get("chatglm_token") or m.get("chatglm_refresh_token") or "")
            uid = str(p.get("uid") or p.get("sub") or "")
        except Exception:
            pass
        return (f"UID {uid} · " if uid else "") + "chatglm 非游客会话"
    if platform == "dumate":
        return "百度智能云会话（含 BDUSS）"
    if platform == "teleagent":
        return "x-token " + mask(cred.get("token") or cred.get("cookie") or "")
    if platform == "raccoon":
        return "raccoon_token " + mask(cred.get("token") or cred.get("cookie") or "")
    if platform == "loomy":
        ck = cred.get("cookie") or ""
        return f"Loomy 会话 Cookie（{ck.count(';') + 1 if ck else 0} 项）"
    if platform == "astudio":
        return "AStudio 会话（ssoSessionId）"
    return "已保存凭据"


def get_account(account_id: str) -> dict | None:
    for a in list_accounts_raw():
        if a.get("id") == account_id:
            return a
    return None


def _identity_of(platform: str, cred: dict) -> str:
    try:
        from platforms.common import credential_identity
        return credential_identity(platform, cred)
    except Exception:
        return str(sorted((k, str(v)) for k, v in (cred or {}).items()))


MAX_REMARK_LEN = 20


def normalize_remark(value) -> str:
    """备注清洗：折叠换行/制表/连续空白为单个空格并去首尾空白（按 Unicode 字符计长，保留 emoji）。"""
    if value is None:
        return ""
    return " ".join(str(value).split())


def upsert_account(platform: str, name: str, cred: dict, variant: str = "", account_id: str | None = None) -> tuple:
    """返回 (account_meta, created_bool)。同平台同身份自动更新已有账号。"""
    with _ACC_LOCK:
        doc = _read_accounts_doc()
        now = _now()
        target_idx = None
        if account_id:
            for i, a in enumerate(doc["accounts"]):
                if a["id"] == account_id:
                    target_idx = i
                    break
        if target_idx is None:
            ident = _identity_of(platform, cred)
            for i, a in enumerate(doc["accounts"]):
                if a.get("platform") != platform:
                    continue
                enc = a.get("cred_enc") or ""
                try:
                    old_cred = json.loads(dpapi.decrypt_text(enc)) if enc else {}
                except Exception:
                    old_cred = {}
                if _identity_of(platform, old_cred) and _identity_of(platform, old_cred) == ident:
                    target_idx = i
                    break

        clean_name = (name or "").strip()
        if target_idx is not None:
            a = doc["accounts"][target_idx]
            a["cred_enc"] = dpapi.encrypt_text(json.dumps(cred, ensure_ascii=False))
            if clean_name:
                a["name"] = clean_name
            elif not a.get("name") or a.get("name") == platform or _AUTO_NAME_RE.match(str(a.get("name") or "")):
                a["name"] = default_name(platform, cred, variant)
            if variant:
                a["variant"] = variant
            a["updated_at"] = now
            _write_accounts_doc(doc)
            out = {k: v for k, v in a.items() if k != "cred_enc"}
            out["cred_summary"] = summarize_cred(platform, cred)
            return out, False

        aid = uuid.uuid4().hex[:16]
        disp_name = clean_name or default_name(platform, cred, variant)
        a = {
            "id": aid,
            "platform": platform,
            "name": disp_name,
            "remark": "",
            "variant": variant or "",
            "enabled": True,
            "created_at": now,
            "updated_at": now,
            "last_status": "",
            "last_message": "尚未签到",
            "last_time": 0,
            "last_points": 0,
            "last_balance": None,
            "balance": None,
            "balance_time": 0,
            "balance_source": "",
            "auth_failed": False,
            "cred_enc": dpapi.encrypt_text(json.dumps(cred, ensure_ascii=False)),
        }
        doc["accounts"].append(a)
        _write_accounts_doc(doc)
        out = {k: v for k, v in a.items() if k != "cred_enc"}
        out["cred_summary"] = summarize_cred(platform, cred)
        return out, True


def default_name(platform: str, cred: dict, variant: str = "") -> str:
    """统一默认名称：纯平台名（与其他卡片一致），不把 UID/userId 后缀拼进名称。variant 区分国际版。"""
    labels = {
        "workbuddy": "WorkBuddy（国际）" if variant == "ai" else "WorkBuddy",
        "doubao": "豆包",
        "teleagent": "TeleAgent",
        "raccoon": "小浣熊",
        "loomy": "Loomy",
        "astudio": "AStudio",
        "trae": "Trae Solo（国际）" if variant == "global" else "Trae Solo",
        "qoder": "Qoder",
        "minimax": "MiniMax",
        "huawei": "华为码道",
        "zhipu": "智谱清言",
        "dumate": "百度搭子",
    }
    return labels.get(platform, platform)


def update_account_meta(account_id: str, patch: dict) -> dict | None:
    allowed = ("name", "remark", "enabled", "variant")
    last_keys = ("last_status", "last_message", "last_time", "last_points", "last_balance", "auth_failed",
                 "probe_status", "probe_message", "probe_time",
                 "balance", "balance_time", "balance_source")
    with _ACC_LOCK:
        doc = _read_accounts_doc()
        for a in doc["accounts"]:
            if a["id"] == account_id:
                for k in allowed:
                    if k in patch:
                        a[k] = patch[k]
                for k in last_keys:
                    if k in patch:
                        a[k] = patch[k]
                a["updated_at"] = _now()
                _write_accounts_doc(doc)
                out = {k: v for k, v in a.items() if k != "cred_enc"}
                return out
    return None


def update_account_cred(account_id: str, cred: dict) -> None:
    with _ACC_LOCK:
        doc = _read_accounts_doc()
        for a in doc["accounts"]:
            if a["id"] == account_id:
                a["cred_enc"] = dpapi.encrypt_text(json.dumps(cred, ensure_ascii=False))
                a["updated_at"] = _now()
                _write_accounts_doc(doc)
                return


def delete_account(account_id: str) -> bool:
    with _ACC_LOCK:
        doc = _read_accounts_doc()
        before = len(doc["accounts"])
        doc["accounts"] = [a for a in doc["accounts"] if a["id"] != account_id]
        if len(doc["accounts"]) != before:
            _write_accounts_doc(doc)
            return True
        return False


# ---------------- SQLite 历史记录 ----------------

_HIST_LOCK = threading.Lock()


def _db_path() -> Path:
    return data_dir() / "history.db"


def _conn():
    c = sqlite3.connect(str(_db_path()), timeout=15)
    c.execute(
        """CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL,
            date TEXT NOT NULL,
            account_id TEXT NOT NULL,
            platform TEXT NOT NULL,
            account_name TEXT NOT NULL,
            trigger_type TEXT NOT NULL,
            status TEXT NOT NULL,
            message TEXT,
            points INTEGER DEFAULT 0,
            balance REAL,
            auth_failed INTEGER DEFAULT 0
        )"""
    )
    return c


def add_history(account_id: str, platform: str, account_name: str, trigger_type: str, result: dict) -> None:
    ts = _now()
    d = today_str()
    with _HIST_LOCK:
        c = _conn()
        try:
            c.execute(
                "INSERT INTO history(ts,date,account_id,platform,account_name,trigger_type,status,message,points,balance,auth_failed)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ts, d, account_id or "", platform or "", account_name or "", trigger_type or "manual",
                    result.get("status") or "fail", result.get("message") or "",
                    int(result.get("points") or 0),
                    result.get("balance") if isinstance(result.get("balance"), (int, float)) else None,
                    1 if result.get("auth_failed") else 0,
                ),
            )
            # 只保留最近 10000 条，防止无限增长
            c.execute("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT 10000)")
            c.commit()
        finally:
            c.close()


def list_history(limit: int = 300, date_filter: str = "") -> list:
    with _HIST_LOCK:
        c = _conn()
        try:
            if date_filter:
                rows = c.execute(
                    "SELECT id,ts,date,account_id,platform,account_name,trigger_type,status,message,points,balance,auth_failed"
                    " FROM history WHERE date=? ORDER BY id DESC LIMIT ?",
                    (date_filter, max(1, min(2000, int(limit)))),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT id,ts,date,account_id,platform,account_name,trigger_type,status,message,points,balance,auth_failed"
                    " FROM history ORDER BY id DESC LIMIT ?",
                    (max(1, min(2000, int(limit))),),
                ).fetchall()
        finally:
            c.close()
    keys = ("id", "ts", "date", "account_id", "platform", "account_name", "trigger_type", "status", "message", "points", "balance", "auth_failed")
    return [dict(zip(keys, r)) for r in rows]


def today_summary() -> dict:
    rows = list_history(limit=1000, date_filter=today_str())
    # 按账号去重，以每个账号今天最新一次记录为准
    latest = {}
    for r in rows:
        key = r["account_id"] or (r["platform"] + ":" + r["account_name"])
        if key not in latest:
            latest[key] = r
    s = {"success": 0, "already": 0, "fail": 0, "wait": 0, "other": 0}
    for r in latest.values():
        st = r["status"]
        if st in s:
            s[st] += 1
        else:
            s["other"] += 1
    return s


def clear_history() -> None:
    with _HIST_LOCK:
        c = _conn()
        try:
            c.execute("DELETE FROM history")
            c.commit()
        finally:
            c.close()


def clear_accounts() -> None:
    """清空全部账号及其加密凭据（不影响外部备份目录）。"""
    with _ACC_LOCK:
        _write_accounts_doc({"version": 1, "accounts": [], "name_norm_v1": True})
