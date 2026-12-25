# -*- coding: utf-8 -*-
"""华为码道（DevCloud PromptCenter）每日签到。
协议对齐 backend/signbot/huawei.py（user.login / campaign.read 事件上报 +
tasks/conversation 任务进度合并 + claimActions 逐子项领取 + confirm + 按 ID 回读确认）。
多账号独立保存本地已签标记（存在各账号 cred 的 _marks 字段里，互不干扰）。
"""
import datetime
import json
import random
import time
import urllib.parse

from .common import NetError, UnsafeUrl, http_call, is_json_dict, num, result

HW_BASE = "https://devcloud.cn-north-4.huaweicloud.com/chat/PromptCenterService"
HW_HOME = "https://devcloud.cn-north-4.huaweicloud.com/chat/home"
HW_CHAT_BASE = "https://devcloud.cn-north-4.huaweicloud.com/chat"
ALLOWED_HOSTS = ("huaweicloud.com",)

DELIVERY_PATH = "/v1/ops/delivery?channel=WEB"
CLAIM_PATH = "/v1/ops/claim"
CONFIRM_PATH = "/v1/ops/confirm"
TASKS_PATH = "/v1/ops/tasks/conversation?channel=WEB"
EVENTS_PATH = "/v1/ops/events/trigger"
SNAP_STATS = "/snap-manager/v1/statistics/plugin"
SNAP_OVERVIEW = "/snap-manager/v1/package/overview"
CREDIT_METRIC = "usageTotalPackageCredit"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")

DONE_STATES = ("CLAIMED", "CONFIRMED", "CONSUMED", "CONFIRM", "CONSUME")
ENDED_STATES = ("SOLD_OUT", "WINDOW_ENDED")
TASK_MODES = ("CONTINUOUS", "NON_CONTINUOUS")
DAILY_TYPES = ("DAILY_CLAIM", "DAILY_CHECKIN", "DAILY_CHECK_IN", "DAILY_SIGN_IN",
               "USER_LOGIN", "USER_LOGIN_DAILY")
MAX_BENEFITS = 6
READBACK_RETRIES = 3
READBACK_GAP_SEC = 1.5

SESSION_COOKIE_NAMES = ("devclouddevuibjJ_SESSION_ID", "J_SESSION_ID")
CFTK_COOKIE_CANDIDATES = ("devclouddevuibjtcftk", "devclouddevuibtcftk", "cftk")


def _today() -> str:
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    except Exception:
        return datetime.datetime.now().strftime("%Y-%m-%d")


def _get_mark(cred: dict, key: str):
    m = (cred.get("_marks") or {}).get(key)
    if isinstance(m, dict) and m.get("date") == _today():
        return m
    return None


def _set_mark(cred: dict, key: str, val: dict, ctx: dict) -> None:
    marks = dict(cred.get("_marks") or {})
    marks[key] = dict(val, date=_today())
    # 只保留最近 3 天标记，避免 cred 膨胀
    for k in list(marks.keys()):
        if isinstance(marks[k], dict) and str(marks[k].get("date", "")) < (_today()[:8] + "01"):
            pass
    cred["_marks"] = marks
    fn = ctx.get("save_cred")
    if callable(fn):
        try:
            fn(cred)
        except Exception:
            pass


def has_session(cookie: str) -> bool:
    if not cookie:
        return False
    for name in SESSION_COOKIE_NAMES:
        if name + "=" in cookie:
            return True
    return False


def _cftk(cookie: str) -> str:
    pairs = {}
    for part in (cookie or "").split(";"):
        seg = part.strip()
        if "=" in seg:
            k, v = seg.split("=", 1)
            pairs[k.strip()] = v.strip()
    for k in CFTK_COOKIE_CANDIDATES:
        if pairs.get(k):
            return urllib.parse.unquote(pairs[k])
    return ""


def _headers(cookie: str, with_body: bool) -> dict:
    h = {
        "User-Agent": UA,
        "Agent-Type": "PromptCenter",
        "x-language": "zh-cn",
        "language": "zh-cn",
        "X-Language": "zh-cn",
        "x-requested-with": "XMLHttpRequest",
        "x-codearts-doer-scenario-type": "web",
        "accept": "application/json, text/plain, */*",
        "referer": HW_HOME,
        "Origin": "https://devcloud.cn-north-4.huaweicloud.com",
        "Cookie": cookie,
    }
    tk = _cftk(cookie)
    if tk:
        h["cftk"] = tk
    if with_body:
        h["Content-Type"] = "application/json"
    return h


def _snap_headers(cookie: str) -> dict:
    h = {
        "User-Agent": UA, "language": "zh-cn", "x-language": "zh-cn", "X-Language": "zh-cn",
        "x-requested-with": "XMLHttpRequest", "x-codearts-doer-scenario-type": "web",
        "accept": "application/json, text/plain, */*", "referer": HW_HOME, "Cookie": cookie,
    }
    tk = _cftk(cookie)
    if tk:
        h["cftk"] = tk
    return h


def _request(url: str, cookie: str, method: str = "GET", body=None, proxy: str = "", headers: dict = None):
    if method == "GET":
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}_={int(time.time() * 1000)}"
    st, text, _ = http_call(method, url, headers=headers or _headers(cookie, body is not None),
                            body=body, timeout=25, proxy=proxy, allowed_suffixes=ALLOWED_HOSTS,
                            trust_env=False)
    return st, text


def _api(path: str, cookie: str, method: str = "GET", body=None, proxy: str = "") -> tuple:
    st, raw = _request(HW_BASE + path, cookie, method, body, proxy)
    if st in (401, 403):
        return None, f"华为登录态已失效（HTTP {st}）：会话 Cookie 已过期，请重新登录华为码道采集"
    text = (raw or "").strip()
    if not text:
        return None, f"华为接口返回空响应（HTTP {st}）：多半是登录态不完整或缺少会话 Cookie"
    if text[0] not in "{[":
        return None, f"华为接口返回非 JSON（HTTP {st}）：{text[:60]}"
    doc = is_json_dict(text)
    if doc is None:
        return None, f"华为接口 JSON 解析失败：{text[:80]}"
    if "csrf" in str(doc.get("error") or doc.get("message") or "").lower():
        return None, "CSRF 校验失败（csrf validate fail.）：Cookie 中的 cftk 令牌失效或缺失，请重新采集 Cookie"
    return doc, ""


def _resp_ok(doc) -> bool:
    if not isinstance(doc, dict) or doc.get("success") is False:
        return False
    code = num(doc.get("code"), None)
    if code in (0, 200):
        return True
    if "code" not in doc:
        return doc.get("data") is not None
    return False


def _resp_err(doc) -> str:
    if not isinstance(doc, dict):
        return "响应不是对象"
    code = doc.get("code")
    msg = doc.get("message") or doc.get("msg") or ""
    if not msg:
        err = doc.get("error")
        msg = (err.get("message") or err.get("code")) if isinstance(err, dict) else (err if isinstance(err, str) else "")
    msg = str(msg or "")[:140]
    return f"code={code} {msg}".strip() if code is not None else (msg or "业务失败")


def _claimed(camp) -> bool:
    if not isinstance(camp, dict) or not camp:
        return False
    acts = camp.get("claimActions")
    if isinstance(acts, list) and acts:
        for a in acts:
            if isinstance(a, dict) and str(a.get("status") or "").upper() == "ELIGIBLE":
                return False
        return True
    mode = str(camp.get("taskMode") or "").upper()
    if mode in TASK_MODES:
        return str(camp.get("taskStatus") or "").upper() == "COMPLETED" and camp.get("claimable") is False
    state = str(camp.get("status") or "").upper()
    if not state:
        return False
    return state != "ELIGIBLE"


def _claimable(camp) -> bool:
    if not isinstance(camp, dict) or not camp or _claimed(camp):
        return False
    return str(camp.get("status") or "").upper() not in ENDED_STATES


def _find_daily(items) -> dict:
    if not isinstance(items, list):
        return {}
    dicts = [x for x in items if isinstance(x, dict)]

    def pick(pool):
        for x in pool:
            if _claimable(x):
                return x
        return pool[0] if pool else {}

    typed = [x for x in dicts if str(x.get("type") or "").upper() in DAILY_TYPES]
    hit = pick(typed)
    if hit:
        return hit
    alive = [x for x in dicts if _claimable(x)]
    if len(alive) == 1:
        return alive[0]
    for x in dicts:
        if x.get("campaignId") == 1:
            return x
    return {}


def _find_by_id(items, cid) -> dict:
    if not isinstance(items, list) or cid is None:
        return {}
    for x in items:
        if isinstance(x, dict) and str(x.get("campaignId")) == str(cid):
            return x
    return {}


def _fetch_tasks(cookie: str, proxy: str) -> dict:
    doc, _ = _api(TASKS_PATH, cookie, proxy=proxy)
    if not isinstance(doc, dict):
        return {}
    data = doc.get("data")
    if isinstance(data, dict):
        data = data.get("items") or data.get("list") or []
    if not isinstance(data, list):
        return {}
    return {str(t.get("campaignId")): t for t in data if isinstance(t, dict) and t.get("campaignId") is not None}


def _fetch_delivery(cookie: str, proxy: str):
    doc, err = _api(DELIVERY_PATH, cookie, proxy=proxy)
    if doc is None:
        return {}, [], err
    if not _resp_ok(doc):
        return {}, [], "华为活动查询失败 " + _resp_err(doc)
    d = doc.get("data") or {}
    items = d.get("items") if isinstance(d, dict) else []
    if not isinstance(items, list):
        items = doc.get("items") if isinstance(doc.get("items"), list) else []
    tasks = _fetch_tasks(cookie, proxy)
    for x in items:
        if not isinstance(x, dict):
            continue
        t = tasks.get(str(x.get("campaignId")))
        if isinstance(t, dict):
            for src, dst in (("current", "taskCurrent"), ("threshold", "taskThreshold"),
                             ("mode", "taskMode"), ("benefitStatus", "taskBenefitStatus"),
                             ("needRemindToday", "taskNeedRemindToday"), ("taskStatus", "taskStatus")):
                if src in t:
                    x[dst] = t.get(src)
    camp = _find_daily(items)
    if not camp:
        return {}, items, "未找到每日签到活动（活动可能已下线或换轮次）"
    return camp, items, ""


def _trigger_login(cookie: str, proxy: str) -> tuple:
    now = datetime.datetime.now()
    rnd = "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(6))
    key = f"login-{now.year}{now.month:02d}{now.day:02d}-{rnd}"
    body = {"triggerEvent": "user.login", "channel": "WEB", "idempotentKey": key}
    doc, err = _api(EVENTS_PATH, cookie, method="POST", body=body, proxy=proxy)
    if doc is None:
        return False, err
    if not _resp_ok(doc):
        return False, "事件上报 " + _resp_err(doc)
    return True, ""


def _trigger_read(cookie: str, cids, proxy: str) -> None:
    try:
        ids = sorted({int(x) for x in (cids or []) if x is not None and int(x) >= 0})
    except Exception:
        ids = []
    if not ids:
        return
    body = {"triggerEvent": "campaign.read", "readCampaignIds": ids,
            "idempotentKey": "read_" + "_".join(str(i) for i in ids), "channel": "WEB"}
    _api(EVENTS_PATH, cookie, method="POST", body=body, proxy=proxy)


def _held_credits(cookie: str, proxy: str):
    for path in (SNAP_STATS, SNAP_OVERVIEW):
        st, raw = _request(HW_CHAT_BASE + path, cookie, "GET", None, proxy, headers=_snap_headers(cookie))
        text = (raw or "").strip()
        if st in (401, 403) or not text or text[0] != "{":
            continue
        doc = is_json_dict(text) or {}
        metrics = doc.get("metrics")
        if isinstance(metrics, list):
            for m in metrics:
                if isinstance(m, dict) and (m.get("name") or "").strip() == CREDIT_METRIC:
                    r = num(m.get("package_credit_remain"), None)
                    if r is not None:
                        return r
    return None


def run(cred: dict, ctx: dict) -> dict:
    cred = dict(cred or {})
    cookie = (cred.get("cookie") or "").strip()
    proxy = (ctx.get("proxy") or "").strip()
    if not has_session(cookie):
        return result("fail", "缺少华为会话 Cookie（devclouddevuibjJ_SESSION_ID）：请点「网页登录添加」采集", auth_failed=True)

    # 本地今日已成功标记：避免反复 ping 已过期的会话把「今天早已签成功」报成过期
    done_mark = _get_mark(cred, "done")
    if done_mark:
        held = _held_credits(cookie, proxy)
        amt0 = num(done_mark.get("amount"), 0) or 0
        return result("already", f"今日已签（{int(amt0)} 积分）" if amt0 else (done_mark.get("message") or "今日已签"),
                      points=int(amt0), balance=held)

    try:
        camp, items, err = _fetch_delivery(cookie, proxy)
        if err:
            return result("fail", err, auth_failed=("失效" in err or "登录态" in err or "会话" in err))

        login_ok, _ = _trigger_login(cookie, proxy)
        if login_ok:
            _set_mark(cred, "login_event", {"ok": True}, ctx)
            camp2, _, err2 = _fetch_delivery(cookie, proxy)
            if not err2 and camp2:
                camp = camp2
        _trigger_read(cookie, [camp.get("campaignId")], proxy)

        cid = camp.get("campaignId")
        if cid is None:
            return result("fail", "每日签到活动缺少 campaignId，无法领取")

        amount = num(camp.get("benefitAmount"), None)
        unit = camp.get("benefitUnit") or "CREDIT"
        unit_cn = "积分" if unit == "CREDIT" else unit

        if _claimed(camp):
            held = _held_credits(cookie, proxy)
            msg = f"今日已签（{amount if amount is not None else '?'} {unit_cn}）"
            _set_mark(cred, "done", {"message": msg, "amount": amount}, ctx)
            return result("already", msg, points=int(amount) if amount is not None else 0, balance=held)

        if not _claimable(camp):
            mode = str(camp.get("taskMode") or "").upper()
            tstat = str(camp.get("taskStatus") or "").upper()
            if mode in TASK_MODES and tstat != "COMPLETED":
                return result("wait", f"码道签到任务未达成（taskStatus={tstat or '-'}，进度 {camp.get('taskCurrent')}/{camp.get('taskThreshold')}）："
                                       "已为你上报登录与阅读事件，请稍后或在码道客户端内完成任务后再签")
            return result("wait", f"签到活动当前不可领取（status={camp.get('status') or '?'} claimable={camp.get('claimable')}）")

        ts = int(time.time() * 1000)
        targets = []
        acts = camp.get("claimActions")
        if isinstance(acts, list):
            for a in acts:
                if isinstance(a, dict) and a.get("benefitId") is not None:
                    if str(a.get("status") or "").upper() == "ELIGIBLE":
                        targets.append(a.get("benefitId"))
                        if len(targets) >= MAX_BENEFITS:
                            break

        if targets:
            for bid in targets:
                body = {"campaignId": cid, "idempotentKey": f"claim_{cid}_{bid}_{ts}",
                        "channel": "WEB", "benefitId": bid}
                doc, err = _api(CLAIM_PATH, cookie, method="POST", body=body, proxy=proxy)
                if doc is None:
                    return result("fail", f"领取失败（benefitId={bid}）：{err}")
                if not _resp_ok(doc):
                    return result("fail", f"领取失败 {_resp_err(doc)}（benefitId={bid}）")
        else:
            body = {"campaignId": cid, "idempotentKey": f"claim_{cid}_{ts}", "channel": "WEB"}
            doc, err = _api(CLAIM_PATH, cookie, method="POST", body=body, proxy=proxy)
            if doc is None:
                return result("fail", "领取失败：" + err)
            if not _resp_ok(doc):
                return result("fail", "领取失败 " + _resp_err(doc))

        doc2, err2 = _api(CONFIRM_PATH, cookie, method="POST", body={"campaignId": cid}, proxy=proxy)
        if doc2 is None:
            return result("fail", "已领取但确认（confirm）失败，下次签到会自动补确认：" + err2)
        if not _resp_ok(doc2):
            # confirm 业务失败时仍先回读一次，有些服务端 claim 已生效
            same_chk, _, _ = _fetch_delivery(cookie, proxy)
            if _claimed(_find_by_id([same_chk], cid) or {}):
                pass
            else:
                return result("fail", "签到确认失败 " + _resp_err(doc2))

        state2 = ""
        same = {}
        err3 = ""
        for attempt in range(READBACK_RETRIES):
            _, items2, err3 = _fetch_delivery(cookie, proxy)
            same = _find_by_id(items2, cid)
            state2 = str((same.get("status") if same else "") or "").upper()
            if same and _claimed(same):
                break
            if attempt < READBACK_RETRIES - 1:
                time.sleep(READBACK_GAP_SEC)

        held = _held_credits(cookie, proxy)
        pts = int(amount) if amount is not None else 0
        if same and _claimed(same):
            msg = f"签到成功" + (f" +{pts} {unit_cn}" if amount is not None else "") + (f" · 当前积分 {held}" if held is not None else "")
            _set_mark(cred, "done", {"message": msg, "amount": amount}, ctx)
            return result("success", msg, points=pts, balance=held)
        if not same and state2 in DONE_STATES:
            _set_mark(cred, "done", {"message": "签到成功", "amount": amount}, ctx)
            return result("success", "签到成功" + (f" +{pts} {unit_cn}" if amount is not None else ""), points=pts, balance=held)
        if err3:
            return result("fail", f"领取与确认已发出，但回读失败无法证实：{err3[:80]}")
        return result("fail", f"领取接口已受理，但回读活动状态未翻转（status={state2 or '未知'}）。可稍后再试或在客户端确认")
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{e}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读检查会话与活动状态、积分余额，不上报事件、不领取。"""
    cookie = (cred.get("cookie") or "").strip()
    proxy = (ctx.get("proxy") or "").strip()
    if not has_session(cookie):
        return result("fail", "Cookie 中缺少 devclouddevuibjJ_SESSION_ID（会话标识）", auth_failed=True)
    try:
        held = _held_credits(cookie, proxy)
        doc, err = _api(DELIVERY_PATH, cookie, proxy=proxy)
        if doc is None or not _resp_ok(doc):
            if held is not None:
                return result("success", f"会话部分可用：已读到积分余额 {held}，但活动列表未返回 JSON（{err or _resp_err(doc)}）", balance=held)
            return result("fail", err or f"活动查询失败：{_resp_err(doc)}", auth_failed=True)
        items = (doc.get("data") or {}).get("items") or []
        merged_tasks = _fetch_tasks(cookie, proxy)
        for x in items:
            if isinstance(x, dict) and str(x.get("campaignId")) in merged_tasks:
                t = merged_tasks[str(x.get("campaignId"))]
                if "taskStatus" in t:
                    x["taskStatus"] = t["taskStatus"]
        camp = _find_daily(items)
        already = _claimed(camp) if camp else False
        rem_s = f" · 剩余额度 {int(held)}" if held is not None else ""
        amount = num((camp or {}).get("benefitAmount"), None) if camp else None
        unit_cn = "积分" if ((camp or {}).get("benefitUnit") or "CREDIT") == "CREDIT" else str((camp or {}).get("benefitUnit"))
        if not camp:
            return result("wait", "凭据有效 · 今日暂无可领（未下发每日签到活动）" + rem_s, balance=held)
        if already:
            msg = f"凭据有效 · 今日已签" + (f"（{amount} {unit_cn}）" if amount is not None else "") + rem_s
            return result("already", msg, points=int(amount) if amount is not None else 0, balance=held)
        if not _claimable(camp):
            return result("wait", "凭据有效 · 今日暂无可领（任务未达成或活动当前不可领）" + rem_s, balance=held)
        msg = f"凭据有效 · 今日可领" + (f"（今日额度 {amount}）" if amount is not None else "") + rem_s
        return result("success", msg, balance=held)
    except Exception as e:
        return result("fail", f"网络/接口异常：{e}")
