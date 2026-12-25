# -*- coding: utf-8 -*-
"""AStudio（讯飞星辰智能体平台 agent.xfyun.cn）每日弹窗签到。
协议提取自官方 V3.2.3 APK（g / f）并做匿名实测：
  base = https://agent.xfyun.cn/xingchen-studio/
  - GET points/balance 查余额（code=80000 表示未登录）
  - init-app 会话初始化（tenant-app/v2/init-app -> init-web -> v2/init-app）
  - GET client-popups/pending 筛 type/componentType 为 DAILY_REWARD_DIALOG / NEW_USER_DIALOG
  - POST client-popups/complete（clientType=21 头口径，与 APK 完全一致）
"""
import json
import time

from .common import NetError, UnsafeUrl, date_key_of, http_call, is_json_dict, num, parse_cookie, result, streak_from_dates, today_date_str, truthy

BASE = "https://agent.xfyun.cn/xingchen-studio/"
ALLOWED_HOSTS = ("xfyun.cn",)
DIALOG_TYPES = ("DAILY_REWARD_DIALOG", "NEW_USER_DIALOG")
DAILY_DIALOG_TYPES = ("DAILY_REWARD_DIALOG",)
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def normalize_cookie(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if s.startswith("{"):
        try:
            obj = json.loads(s)
        except Exception:
            return s
        nodes = [obj]
        if isinstance(obj, dict):
            for k in ("data", "session", "account", "user", "result"):
                v = obj.get(k)
                if isinstance(v, dict):
                    nodes.append(v)
        sso = acc = tok = ""
        for n in nodes:
            if not isinstance(n, dict):
                continue
            for k in ("ssoSessionId", "ssoSessionID", "sso_sessionid", "ssoSession"):
                if not sso and n.get(k):
                    sso = str(n[k]).strip()
            for k in ("accountID", "accountId", "account_id"):
                if not acc and n.get(k) is not None:
                    acc = str(n[k]).strip()
            for k in ("token", "accessToken", "access_token"):
                if not tok and n.get(k):
                    tok = str(n[k]).strip()
        parts = []
        if sso:
            parts.append(f"ssoSessionId={sso}")
            parts.append(f"sso_sessionid={sso}")
        if acc:
            parts.append(f"account_id={acc}")
        if tok:
            parts.append(f"token={tok}")
        return "; ".join(parts) if parts else s
    return s


def _map_of(cookie_str: str) -> dict:
    m = {k.lower(): v for k, v in parse_cookie(cookie_str).items()}
    out = dict(m)
    for k, v in parse_cookie(cookie_str).items():
        out[k] = v
    return out


def valid_session(cookie_str: str) -> bool:
    m = _map_of(cookie_str)
    sso = m.get("ssosessionid") or m.get("sso_sessionid")
    tok = m.get("token")
    acc = m.get("account_id") or m.get("accountid")
    return bool(sso and (tok or acc))


def _headers(cookie_str: str, auth_flag: bool) -> dict:
    m = _map_of(cookie_str)
    sso = m.get("ssosessionid") or m.get("sso_sessionid") or m.get("ssoSessionId") or ""
    acc = m.get("account_id") or m.get("accountId") or ""
    tok = m.get("token") or ""
    if auth_flag:
        # 官方 Web SPA 真实请求口径（2026-12-25 抓包实锤）：
        # Chrome UA（不能带 AStudio/x 否则弹窗池切到桌面客户端下载奖励池！）、clientType=23、X-Client-Type: web。
        h = {
            "Accept": "application/json, text/plain, */*",
            "User-Agent": WEB_UA,
            "clientType": "23",
            "X-Client-Type": "web",
            "X-Requested-With": "XMLHttpRequest",
            "Lang-Code": "zh",
            "Referer": "https://agent.xfyun.cn/studio/",
            "Cookie": cookie_str,
        }
        if sso:
            h["Authorization"] = f"ssoSessionId={sso}" + (f"; account_id={acc}" if acc else "")
        return h
    has_tok_acc = bool(tok and acc)
    flag = bool(has_tok_acc)
    h = {
        "Accept": "application/json",
        "User-Agent": "AStudio/3.6.4",
        "clientType": "23" if flag else "21",
        "studioVersion": "3.6.4",
        "Cookie": cookie_str,
    }
    if flag and sso and acc:
        h["Authorization"] = f"ssoSessionId={sso}; account_id={acc}"
    return h


def _req(method: str, path: str, cookie_str: str, body=None, auth_flag: bool = True, proxy: str = ""):
    url = path if path.startswith("http") else (BASE + path)
    h = _headers(cookie_str, auth_flag=auth_flag)
    if method == "POST":
        h["Content-Type"] = "application/json"
    st, text, _ = http_call(method, url, headers=h, body=body, timeout=25,
                            proxy=proxy, allowed_suffixes=ALLOWED_HOSTS)
    return st, is_json_dict(text), text


def _code_of(j) -> int | None:
    if not isinstance(j, dict):
        return None
    return num(j.get("code"), None)


def _desc_of(j) -> str:
    if not isinstance(j, dict):
        return ""
    return str(j.get("desc") or j.get("message") or j.get("msg") or "")


def _is_auth_fail(st: int, j) -> bool:
    if st in (401, 403):
        return True
    code = _code_of(j)
    desc = _desc_of(j)
    if code == 80000 or str((j or {}).get("code")) == "80000":
        return True
    if "登录" in desc and ("重新登录" in desc or "异常" in desc or "过期" in desc or "失效" in desc):
        return True
    return False


def _bal_a(j) -> int:
    d = (j or {}).get("data") if isinstance((j or {}).get("data"), dict) else {}
    v = num(d.get("totalAmount"), num(d.get("totalBalance"), None))
    return int(v) if v is not None else -1


def _bal_b(j) -> int:
    d = (j or {}).get("data") if isinstance((j or {}).get("data"), dict) else {}
    for k in ("remaining", "totalBalance", "available"):
        v = num(d.get(k), None)
        if v is not None:
            return int(v)
    v = num(d.get("totalAmount"), None)
    return int(v) if v is not None else -1


def _popups_list(j):
    if not isinstance(j, dict):
        return []
    d = j.get("data")
    for cand in (
        d if isinstance(d, list) else None,
        (d.get("popups") if isinstance(d, dict) else None),
        (d.get("list") if isinstance(d, dict) else None),
        j.get("popups"), j.get("list"),
    ):
        if isinstance(cand, list):
            return cand
    return []


def _filter_dialogs(popups) -> list:
    out = []
    seen = set()
    for it in popups or []:
        if not isinstance(it, dict):
            continue
        tp = str(it.get("type") or it.get("componentType") or it.get("popupType") or "")
        if tp not in DIALOG_TYPES:
            continue
        pid = num(it.get("popupId"), None)
        if pid is None:
            pid = num(it.get("id"), None)
        ikey = str(it.get("instanceKey") or it.get("instance_key") or "").strip()
        if pid is None or int(pid) < 0 or not ikey:
            continue
        key = (int(pid), ikey)
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
        if len(out) >= 10:
            break
    return out


def _filter_daily_dialogs(popups) -> list:
    out = []
    seen = set()
    for it in popups or []:
        if not isinstance(it, dict):
            continue
        tp = str(it.get("type") or it.get("componentType") or it.get("popupType") or "")
        if tp not in DAILY_DIALOG_TYPES:
            continue
        pid = num(it.get("popupId"), num(it.get("id"), None))
        ikey = str(it.get("instanceKey") or it.get("instance_key") or "").strip()
        if pid is None or int(pid) < 0 or not ikey:
            continue
        key = (int(pid), ikey)
        if key not in seen:
            seen.add(key)
            out.append(key)
            if len(out) >= 10:
                break
    return out


def _point_details(cookie_str: str, proxy: str = "", page_num: int = 1, page_size: int = 50):
    st, j, _ = _req("GET", f"points/details?pageNo={int(page_num)}&pageNum={int(page_num)}&pageSize={int(page_size)}",
                    cookie_str, None, auth_flag=True, proxy=proxy)
    items = []
    if isinstance(j, dict) and isinstance(j.get("data"), dict) and isinstance(j["data"].get("items"), list):
        items = j["data"]["items"]
    return st, j, items


def _daily_gift_stats(cookie_str: str, proxy: str = "") -> dict:
    """从官方 points/details 积分流水中统计「每日登录赠送 / 每日签到」今日实发积分与连续天数。"""
    dates = set()
    today = today_date_str()
    today_pts = 0
    today_cnt = 0
    gift_amounts = []
    for page in (1, 2):
        try:
            st, j, items = _point_details(cookie_str, proxy, page_num=page, page_size=50)
        except Exception:
            break
        if st != 200 or not items:
            break
        for it in items:
            if not isinstance(it, dict):
                continue
            direction = str(it.get("direction") or "").upper()
            op = str(it.get("operation") or "").upper()
            reason = str(it.get("reason") or it.get("remark") or it.get("sourceDesc") or "")
            if direction and direction != "CREDIT":
                continue
            if op and op != "GRANT":
                continue
            if not any(k in reason for k in ("每日登录", "登录赠送", "每日签到", "签到赠送", "签到")):
                continue
            # createTime 形如 2026-12-25T04:28:53（北京时间无时区后缀），直接取日期段
            raw_t = str(it.get("createTime") or it.get("createdAt") or "")
            dk = raw_t[:10] if (len(raw_t) >= 10 and raw_t[4] == "-") else date_key_of(raw_t)
            if not dk:
                continue
            dates.add(dk)
            amt = num(it.get("amount"), num(it.get("points"), 0)) or 0
            gift_amounts.append(float(amt))
            if dk == today:
                today_pts += int(amt)
                today_cnt += 1
        if len(items) < 50:
            break
    est_gift = int(max(set(gift_amounts), key=gift_amounts.count)) if gift_amounts else 0
    return {
        "today_pts": today_pts,
        "today_cnt": today_cnt,
        "streak": streak_from_dates(dates, today),
        "est_gift": est_gift,
        "dates": dates,
    }


def _extract_points(obj, depth=0):
    if depth > 6:
        return 0
    if isinstance(obj, dict):
        for k in ("points", "credit", "rewardPoints", "reward_points"):
            if k in obj:
                v = num(obj[k], None)
                if v is not None and v > 0:
                    return int(v)
        for k in ("data", "payload", "result", "reward"):
            v = obj.get(k)
            if isinstance(v, (dict, str)):
                got = _extract_points(v, depth + 1)
                if got > 0:
                    return got
    elif isinstance(obj, str):
        s = obj.strip()
        if s.startswith("{") or s.startswith("["):
            try:
                return _extract_points(json.loads(s), depth + 1)
            except Exception:
                return 0
    return 0


def run(cred: dict, ctx: dict) -> dict:
    raw = (cred.get("raw") or cred.get("cookie") or cred.get("token") or "")
    cookie = normalize_cookie(raw)
    proxy = ctx.get("proxy") or ""
    if not valid_session(cookie):
        return result("fail", "AStudio 凭据不完整：需含 ssoSessionId 以及 token 或 account_id（可粘贴 astron-session.json 或点网页登录）",
                      auth_failed=True)
    cookie_for_req = cookie

    try:
        st0, j0, _ = _req("GET", "points/balance", cookie_for_req, None, auth_flag=True, proxy=proxy)
        if _is_auth_fail(st0, j0):
            return result("fail", f"AStudio 登录态失效（{_desc_of(j0) or st0}）：请重新登录或重新粘贴 astron-session.json",
                          auth_failed=True)
        bal0 = _bal_b(j0)
        if bal0 < 0:
            bal0 = _bal_a(j0)
        code0 = _code_of(j0)
        if st0 != 200 or (bal0 < 0 and code0 != 0):
            sts, js, _ = _req("GET", "points/summary", cookie_for_req, None, auth_flag=True, proxy=proxy)
            if sts == 200 and _code_of(js) == 0:
                bal0 = _bal_b(js) if _bal_b(js) >= 0 else _bal_a(js)
            elif bal0 < 0 and code0 != 0:
                return result("fail", f"查询余额失败（HTTP {st0}，code={code0} {_desc_of(j0)[:100]}）")

        # 1) 官方现行机制：每日登录自动赠送积分，先查积分流水 points/details
        gift0 = _daily_gift_stats(cookie_for_req, proxy)
        if gift0["today_pts"] > 0:
            stb, jb, _ = _req("GET", "points/balance", cookie_for_req, None, auth_flag=True, proxy=proxy)
            b = _bal_b(jb) if _bal_b(jb) >= 0 else _bal_a(jb)
            bal_disp = b if b >= 0 else (bal0 if bal0 >= 0 else None)
            msg = f"今日已签（{gift0['today_pts']} 分）" + (f" · 已连续 {gift0['streak']} 天" if gift0["streak"] > 0 else "")
            if bal_disp is not None:
                msg += f" · 剩余额度 {bal_disp}"
            return result("already", msg, points=gift0["today_pts"], balance=bal_disp)

        # 2) 今日流水尚无记录：调用官方 Web 会话初始化（与 SPA 打开工作台时一致，可能触发登录赠送发放）
        try:
            sti, ji, _ = _req("POST", "tenant-app/init-web", cookie_for_req, body="{}", auth_flag=True, proxy=proxy)
            if sti in (401, 403) or _is_auth_fail(sti, ji):
                return result("fail", "初始化会话时登录态失效，请重新登录 AStudio", auth_failed=True)
            if sti == 200 and isinstance(ji, dict) and _code_of(ji) == 0:
                time.sleep(1.2)
                gift1 = _daily_gift_stats(cookie_for_req, proxy)
                if gift1["today_pts"] > 0:
                    stb, jb, _ = _req("GET", "points/balance", cookie_for_req, None, auth_flag=True, proxy=proxy)
                    b = _bal_b(jb) if _bal_b(jb) >= 0 else _bal_a(jb)
                    bal_disp = b if b >= 0 else (bal0 if bal0 >= 0 else None)
                    msg = f"签到成功 +{gift1['today_pts']} 积分（每日登录赠送）" + (f" · 已连续 {gift1['streak']} 天" if gift1["streak"] > 0 else "")
                    if bal_disp is not None:
                        msg += f" · 剩余额度 {bal_disp}"
                    return result("success", msg, points=gift1["today_pts"], balance=bal_disp)
        except Exception:
            pass

        # 3) 兼容旧版每日签到弹窗（只处理 DAILY_REWARD_DIALOG，不把下载客户端一次性奖励算入签到）
        popups = []
        stp, jp, _ = _req("GET", "client-popups/pending", cookie_for_req, None, auth_flag=True, proxy=proxy)
        if _is_auth_fail(stp, jp):
            return result("fail", "查询弹窗时登录态失效，请重新登录 AStudio", auth_failed=True)
        if stp == 200:
            popups = _popups_list(jp)
        targets = _filter_daily_dialogs(popups)
        claimed_cnt = 0
        total_reward = 0
        errs = []
        saw_already = False

        for pid, ikey in targets:
            body_obj = {"popupId": int(pid), "instanceKey": ikey}
            done_this = False
            last_err = ""
            for auth_f in (True, False):
                if done_this:
                    break
                for path in ("client-popups/complete", "api/astron-client-popups/complete"):
                    stc, jc, _ = _req("POST", path, cookie_for_req, body=body_obj, auth_flag=auth_f, proxy=proxy)
                    if stc in (401, 403) or _is_auth_fail(stc, jc):
                        if auth_f:
                            break
                        continue
                    code_c = _code_of(jc)
                    desc_c = _desc_of(jc)
                    if stc == 200 and jc is not None and code_c in (0, 200) and jc.get("flag") is not False:
                        total_reward += _extract_points(jc)
                        claimed_cnt += 1
                        done_this = True
                        break
                    low = desc_c.lower()
                    if any(k in low for k in ("已领取", "已领", "已签到", "already", "重复")):
                        saw_already = True
                        done_this = True
                        break
                    last_err = f"{path} HTTP {stc} code={code_c} {desc_c[:80]}".strip()
            if last_err and not done_this:
                errs.append(last_err)

        stb2, jb2, _ = _req("GET", "points/balance", cookie_for_req, None, auth_flag=True, proxy=proxy)
        bal_after = _bal_b(jb2) if _bal_b(jb2) >= 0 else _bal_a(jb2)
        bal_disp = bal_after if bal_after >= 0 else (bal0 if bal0 >= 0 else None)
        gift_end = _daily_gift_stats(cookie_for_req, proxy)
        streak_s = f" · 已连续 {gift_end['streak']} 天" if gift_end["streak"] > 0 else ""
        bal_s = f" · 剩余额度 {bal_disp}" if bal_disp is not None else ""

        if gift_end["today_pts"] > 0 and claimed_cnt == 0 and not errs:
            st_name = "already" if saw_already else "success"
            verb = "今日已签" if saw_already else "签到成功"
            body_txt = f"{verb}（{gift_end['today_pts']} 分）" if saw_already else f"签到成功 +{gift_end['today_pts']} 积分"
            return result(st_name, body_txt + streak_s + bal_s, points=gift_end["today_pts"], balance=bal_disp)

        if claimed_cnt > 0:
            pts = gift_end["today_pts"] if gift_end["today_pts"] > 0 else (
                total_reward if total_reward > 0 else max(0, int((bal_disp or 0) - (bal0 or 0))))
            return result("success", f"签到成功 +{pts} 积分{streak_s}{bal_s}".replace("签到成功 +", "签到成功 +") if pts > 0 else f"签到成功（积分已领取）{streak_s}{bal_s}",
                          points=pts, balance=bal_disp)

        if errs and not saw_already:
            return result("fail", "发现签到弹窗但领取失败：" + "；".join(errs[:3]), balance=bal_disp)

        # 今日既无每日登录赠送流水、也无每日签到弹窗：如实报「暂无可领」，绝不谎报「今日已领取」
        return result("wait", "凭据有效 · 今日暂无可领（平台未发放今日登录赠送，也无待领签到弹窗）" + bal_s, balance=bal_disp)
    except (NetError, UnsafeUrl) as e:
        return result("fail", f"网络错误：{e}")
    except Exception as e:
        return result("fail", f"执行异常：{type(e).__name__}: {str(e)[:140]}")


def probe(cred: dict, ctx: dict) -> dict:
    """只读查余额、积分流水（points/details）与待领弹窗；绝不 init 或 complete。"""
    raw = (cred.get("raw") or cred.get("cookie") or cred.get("token") or "")
    cookie = normalize_cookie(raw)
    proxy = ctx.get("proxy") or ""
    if not valid_session(cookie):
        return result("fail", "凭据格式不完整（需 ssoSessionId + token 或 account_id）", auth_failed=True)
    try:
        st, j, _ = _req("GET", "points/balance", cookie, None, auth_flag=True, proxy=proxy)
        if _is_auth_fail(st, j):
            return result("fail", f"登录态无效：{_desc_of(j) or st}", auth_failed=True)
        bal = _bal_b(j) if _bal_b(j) >= 0 else _bal_a(j)
        gift = _daily_gift_stats(cookie, proxy)
        stp, jp, _ = _req("GET", "client-popups/pending", cookie, None, auth_flag=True, proxy=proxy)
        n_daily = len(_filter_daily_dialogs(_popups_list(jp))) if stp == 200 else 0
        bal_disp = bal if bal >= 0 else None
        if bal_disp is None and gift["today_pts"] <= 0 and st != 200:
            return result("fail", f"接口未返回有效会话数据（code={_code_of(j)} {_desc_of(j)[:80]}）", auth_failed=True)
        bal_s = f" · 剩余额度 {bal_disp}" if bal_disp is not None else ""
        if gift["today_pts"] > 0:
            st_s = f" · 已连续 {gift['streak']} 天" if gift["streak"] > 0 else ""
            msg = f"凭据有效 · 今日已签（{gift['today_pts']} 分）{st_s}{bal_s}"
            return result("already", msg, points=gift["today_pts"], balance=bal_disp)
        st_s = f" · 已连续 {gift['streak']} 天" if gift["streak"] > 0 else ""
        if n_daily > 0:
            est = gift["est_gift"]
            return result("success", f"凭据有效 · 今日待签到（有待领签到奖励）" + (f" · 今日额度 {est}" if est else "") + st_s + bal_s,
                          balance=bal_disp)
        return result("wait", "凭据有效 · 今日暂无可领（平台未发放今日登录赠送，当前也无签到弹窗）" + st_s + bal_s,
                      balance=bal_disp)
    except Exception as e:
        return result("fail", f"网络/接口异常：{e}")
