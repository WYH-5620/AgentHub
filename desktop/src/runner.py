# -*- coding: utf-8 -*-
"""批量签到与只读体检调度器（线程池并发 + 取消 + 历史/状态落盘 + 托盘通知回调）。"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import storage
from config import load_settings
from platforms import get_adapter, get_platform_meta
import browser_mgr

_RUN_LOCK = threading.RLock()
_CANCEL = threading.Event()
_NOTIFY_CB = None

_RUN = {
    "running": False,
    "mode": "signin",
    "trigger": "manual",
    "started_at": 0,
    "finished_at": 0,
    "total": 0,
    "done": 0,
    "current": "",
    "target_ids": [],
    "items": {},
    "cancelled": False,
    "summary": {},
}


def set_notify_callback(cb):
    global _NOTIFY_CB
    _NOTIFY_CB = cb


def run_status() -> dict:
    with _RUN_LOCK:
        s = dict(_RUN)
        s["items"] = dict(_RUN["items"])
        s["summary"] = dict(_RUN["summary"])
        return s


def reset_idle_state() -> bool:
    """空闲时清空内存中上一次批量结果视图（用于清空本地数据后界面立即归零）。运行中拒绝。"""
    with _RUN_LOCK:
        if _RUN["running"]:
            return False
        _RUN.update({
            "items": {},
            "summary": {},
            "done": 0,
            "total": 0,
            "current": "",
            "started_at": 0,
            "finished_at": 0,
            "cancelled": False,
        })
        return True


def is_running() -> bool:
    with _RUN_LOCK:
        return bool(_RUN["running"])


def cancel_run() -> tuple:
    with _RUN_LOCK:
        if not _RUN["running"]:
            return False, "当前没有正在运行的任务"
        _CANCEL.set()
        _RUN["cancelled"] = True
        return True, "已发送取消指令：未开始的账号将跳过，正在请求中的账号完成后停止"


def _build_cred_and_ctx(account: dict, settings: dict, cred_holder: dict):
    cred = dict(account.get("cred") or {})
    variant = str(account.get("variant") or "")
    if variant:
        cred["variant"] = variant
        if account.get("platform") == "trae":
            cred["region"] = "global" if variant == "global" else "cn"
    cred_holder["cred"] = cred
    aid = account["id"]

    def save_cred(new_cred):
        if isinstance(new_cred, dict) and new_cred:
            cred_holder["cred"] = dict(new_cred)
            storage.update_account_cred(aid, dict(new_cred))

    ctx = {
        "proxy": settings.get("proxy") or "",
        "account_id": aid,
        "save_cred": save_cred,
        "doubao_show_browser": bool(settings.get("doubao_show_browser")),
        "open_doubao_session": browser_mgr.open_doubao_session,
    }
    return cred, ctx


def _exec_one(account: dict, mode: str, trigger: str, settings: dict) -> dict:
    aid = account["id"]
    platform = account["platform"]
    name = account.get("name") or platform
    if _CANCEL.is_set():
        return {"status": "wait", "message": "已取消（未执行）", "points": 0, "balance": None,
                "auth_failed": False, "skipped": True, "ts": int(time.time())}

    cred_holder = {}
    cred, ctx = _build_cred_and_ctx(account, settings, cred_holder)
    adapter = get_adapter(platform)
    t0 = time.time()
    try:
        if mode == "probe":
            res = adapter.probe(cred, ctx)
        else:
            res = adapter.run(cred, ctx)
    except Exception as e:
        res = {"status": "fail", "message": f"执行异常：{type(e).__name__}: {str(e)[:160]}",
               "points": 0, "balance": None, "auth_failed": False}
    finally:
        # 若 run/probe 直接改写了原始 cred（比如 cookie 合并）且未走 save_cred，也做一次增量回写保护
        if isinstance(cred, dict) and cred != (account.get("cred") or {}):
            storage.update_account_cred(aid, cred)

    if not isinstance(res, dict):
        res = {"status": "fail", "message": "适配器返回格式异常", "points": 0, "balance": None, "auth_failed": False}
    res = dict(res)
    res.setdefault("status", "fail")
    res.setdefault("message", "")
    res["points"] = int(res.get("points") or 0) if not isinstance(res.get("points"), bool) else 0
    if isinstance(res.get("balance"), bool) or not isinstance(res.get("balance"), (int, float)):
        res["balance"] = None
    elif not (-1e18 < res["balance"] < 1e18):
        # 排除 NaN 与正负无穷
        res["balance"] = None
    res["auth_failed"] = bool(res.get("auth_failed"))
    res["ts"] = int(time.time())
    res["elapsed_ms"] = int((time.time() - t0) * 1000)

    now = int(time.time())
    now_ms = int(time.time() * 1000)
    # 仅当接口返回了真实数值余额且非失败/非凭据失效时，才刷新卡片统一展示的最新余额。
    # 签到与只读体检共用 balance/balance_time(毫秒)/balance_source，谁更新谁生效，杜绝“体检不刷新余额”。
    can_refresh_balance = (
        res.get("balance") is not None
        and res.get("status") in ("success", "already", "wait")
        and not res.get("auth_failed")
    )
    prev_bt = account.get("balance_time") or 0
    try:
        prev_bt_int = int(prev_bt)
        prev_bt_ms = prev_bt_int if prev_bt_int >= 10**11 else prev_bt_int * 1000
    except Exception:
        prev_bt_ms = 0
    next_bt_ms = max(now_ms, prev_bt_ms + 1)

    if res.get("skipped"):
        pass
    elif mode == "probe":
        patch = {
            "probe_status": res["status"], "probe_message": res["message"], "probe_time": now,
        }
        if can_refresh_balance:
            patch.update({
                "balance": res["balance"],
                "balance_time": next_bt_ms,
                "balance_source": "probe",
            })
        storage.update_account_meta(aid, patch)
    else:
        storage.add_history(aid, platform, name, trigger, res)
        patch = {
            "last_status": res["status"], "last_message": res["message"],
            "last_time": now, "last_points": res["points"],
            "last_balance": res.get("balance") if res.get("balance") is not None else account.get("last_balance"),
            "auth_failed": res["auth_failed"],
        }
        if can_refresh_balance:
            patch.update({
                "balance": res["balance"],
                "balance_time": next_bt_ms,
                "balance_source": "signin",
            })
        storage.update_account_meta(aid, patch)
    return res


def start_run(mode: str = "signin", account_ids=None, trigger: str = "manual") -> tuple:
    if mode not in ("signin", "probe"):
        mode = "signin"
    settings = load_settings()
    all_accounts = storage.list_accounts_raw()
    by_id = {a["id"]: a for a in all_accounts}

    if account_ids:
        targets = [by_id[i] for i in account_ids if i in by_id]
    else:
        targets = [a for a in all_accounts if a.get("enabled", True)]

    if not targets:
        return False, "还没有可运行的账号：请先添加账号（或勾选启用账号）"

    with _RUN_LOCK:
        if _RUN["running"]:
            return False, "已有签到/体检任务正在运行，请等待完成或先点取消"
        _CANCEL.clear()
        _RUN.clear()
        _RUN.update({
            "running": True, "mode": mode, "trigger": trigger,
            "started_at": int(time.time()), "finished_at": 0,
            "total": len(targets), "done": 0, "current": "准备中",
            "target_ids": [a["id"] for a in targets],
            "items": {}, "cancelled": False,
            "summary": {"success": 0, "already": 0, "fail": 0, "wait": 0, "cancelled": 0},
        })

    t = threading.Thread(target=_run_batch, args=(targets, mode, trigger, settings),
                         daemon=True, name=f"sh-run-{mode}")
    t.start()
    return True, f"已开始{'只读体检' if mode == 'probe' else '签到'}，共 {len(targets)} 个账号"


def _run_batch(targets: list, mode: str, trigger: str, settings: dict):
    parallel = max(1, min(5, int(settings.get("parallel") or 3)))
    try:
        with ThreadPoolExecutor(max_workers=parallel, thread_name_prefix="sh-acc") as pool:
            futs = {}
            for a in targets:
                if _CANCEL.is_set():
                    break
                futs[pool.submit(_exec_one, a, mode, trigger, settings)] = a

            skipped = [a for a in targets if a not in futs.values()]
            for a in skipped:
                with _RUN_LOCK:
                    _RUN["items"][a["id"]] = {"status": "wait", "message": "已取消（未执行）", "skipped": True}
                    _RUN["summary"]["cancelled"] += 1
                    _RUN["done"] += 1

            for f in as_completed(futs):
                a = futs[f]
                try:
                    res = f.result()
                except Exception as e:
                    res = {"status": "fail", "message": f"线程异常：{str(e)[:100]}"}
                with _RUN_LOCK:
                    _RUN["items"][a["id"]] = res
                    _RUN["done"] = min(_RUN["total"], int(_RUN.get("done", 0)) + 1)
                    st = "cancelled" if res.get("skipped") else (res.get("status") or "fail")
                    _RUN["summary"][st] = int(_RUN["summary"].get(st, 0)) + 1
                    _RUN["current"] = f"已完成 {_RUN['done']}/{_RUN['total']}"
    finally:
        with _RUN_LOCK:
            _RUN["running"] = False
            _RUN["finished_at"] = int(time.time())
            s = _RUN["summary"]

        if mode == "signin" and _NOTIFY_CB is not None:
            stt = load_settings()
            if stt.get("notify_toast"):
                try:
                    verb = "已取消" if _CANCEL.is_set() else "执行完成"
                    _NOTIFY_CB(
                        f"AgentHub 签到{verb}",
                        f"成功 {s.get('success', 0)} · 已签 {s.get('already', 0)} · 失败 {s.get('fail', 0)} · 暂无可领 {s.get('wait', 0)}",
                    )
                except Exception:
                    pass
