# -*- coding: utf-8 -*-
"""豆包每日签到 —— 严格对齐官方 V3.2.3 APK（m0 / l0 / c0 完整字节码还原）。

为什么必须在页面上下文执行：
  豆包网关会校验页面安全 SDK（Bdms/bdms-sdk）注入到 fetch URL 上的 a_bogus 参数；
  纯 Python requests 直接请求会返回 710012001。APK 原生也是通过 WebView evaluateJavascript
  在 www.doubao.com 页面上下文发 fetch。桌面端使用本机 Edge（Playwright）加载豆包页执行同样 JS，
  页面 SDK 会自动给 fetch URL 注入 a_bogus。

接口顺序（与 l0 完全一致）：
  1. 打开 https://www.doubao.com/chat/，注入 Cookie，等页面就绪 + 2.5s SDK 初始化；回读最新 Cookie 持久化
  2. m0.i 检查页面是否仍显示「登录」入口（判定死 Cookie）
  3. POST /alice/ug/campaign/v3/detail/  (campaign_group_code="pc_incentive_task_mvp_v3")
     - 找到 campaign_code=="daily_signin" 任务：
       - checked_in_today=true -> already
       - false -> 直接 POST /alice/ug/campaign/landing/checkin {"scene":"pc_incentive_task_mvp_v3"} -> m0.l 解析
     - 未找到任务 -> POST /alice/ug/campaign/landing/get "{}"：
       - chosen_type==2 -> already（complete_page_info.title/content）
       - 有 interaction_type==2 且 card_id 非空的卡片按钮 -> report（fire-and-forget）+ checkin -> m0.l（"签到"）
       - chosen_type==1 且 main_page_info.buttons 含 button_type==2 -> report（不带 card_event）+ checkin -> m0.l（"签到"）
       - 否则 msg 非空 -> fail "<msg>：电脑端若有签到窗口，请先在电脑版领取；本机稍后重试"，为空 -> wait 按账号推送提示
只读 probe：绝不调用 checkin 写接口，只读 detail + landing/get + subscription/overview（额度总览）。
2026-12-29 补充：detail 返回 code=2「campaign not found」= 账号当前不在签到活动组
（/alice/user/launch 的 ug_campaign_info.campaign_group_code 为空、额度总览正常可取），
按 wait「暂无可领」处理（probe 报「凭据有效 · 今日暂无可领」），不再误判 fail / 凭据失效。
"""
import json

from .common import is_json_dict, num, parse_cookie, result, truthy

CHAT_URL = "https://www.doubao.com/chat/"
COOKIE_KEYS = ("sessionid", "sid_tt", "uid_tt", "sid_guard")
SCENE = "pc_incentive_task_mvp_v3"

DB_Q_JS = r"""
function __dbQ(){
  try{
    var own=function(u){return /[?&]device_id=/.test(u)&&/[?&]aid=/.test(u)};
    var rs=performance.getEntriesByType('resource').map(function(e){return e.name||''});
    var found='';
    for(var i=rs.length-1;i>=0;i--){
      if(rs[i].indexOf('/alice/')>=0&&own(rs[i])){found=rs[i];break;}
    }
    if(!found){
      for(var j=rs.length-1;j>=0;j--){ if(own(rs[j])){found=rs[j];break;} }
    }
    if(found){
      var q=found.split('?')[1];
      if(q){
        var p=new URLSearchParams(q);
        p.delete('msToken'); p.delete('a_bogus');
        return p.toString();
      }
    }
  }catch(e){}
  return 'version_code=20800&language=zh&device_platform=pc&doubao_device_platform=pc&aid=497858&real_aid=497858&pkg_type=release_version&samantha_web=0&web_platform=pc&runtime=pc';
}
"""

# Playwright page.evaluate(fn, arg) 形式：返回 Promise<string>
JS_FETCH = r"""
async (arg) => {
  """ + DB_Q_JS + r"""
  const path = arg.path + '?' + __dbQ();
  try {
    const opts = {
      method: 'POST',
      credentials: 'include',
      headers: {'Content-Type':'application/json', 'Agw-Js-Conv':'str'},
      body: arg.body
    };
    if (arg.ref) opts.referrer = arg.ref;
    const r = await fetch(path, opts);
    const t = await r.text();
    if (!r.ok) return '__ERR__HTTP ' + r.status + ' ' + String(t).slice(0, 120);
    return t;
  } catch (e) {
    return '__ERR__' + String(e);
  }
}
"""

# fire-and-forget（对应 APK evaluateJavascript 无回调上报）
JS_FIRE = r"""
async (arg) => {
  """ + DB_Q_JS + r"""
  try {
    fetch(arg.path + '?' + __dbQ(), {
      method: 'POST',
      credentials: 'include',
      headers: {'Content-Type':'application/json', 'Agw-Js-Conv':'str'},
      body: arg.body
    }).catch(function(){});
  } catch (e) {}
  return 'ok';
}
"""

# 与 m0.i 完全一致的页面登录入口检测（直接返回布尔）
JS_IS_LOGIN = r"""
() => {
  var t = (document.body && document.body.innerText) || '';
  var keys = ['使用豆包或飞书账号登录', '飞书一键登录', '抖音一键登录', '请输入手机号'];
  for (var i = 0; i < keys.length; i++) { if (t.indexOf(keys[i]) >= 0) return true; }
  var els = document.querySelectorAll('button,a,div,span');
  for (var j = 0; j < els.length; j++) {
    var e = els[j];
    if (e.children && e.children.length > 0) continue;
    var s = (e.innerText || '').trim();
    if (s !== '登录' && s !== '登录/注册' && s !== '立即登录') continue;
    var r = e.getBoundingClientRect();
    if (r.width <= 2 || r.height <= 2) continue;
    if (r.top < 0 || r.top > 160) continue;
    if (r.left < window.innerWidth * 0.5) continue;
    return true;
  }
  return false;
}
"""


def has_cookie_session(cookie: str) -> bool:
    s = (cookie or "").strip()
    if not s or len(s) < 10:
        return False
    low = s.lower()
    return any((k + "=") in low for k in COOKIE_KEYS)


def _opt_int(d, key, default=0):
    if not isinstance(d, dict):
        return default
    v = d.get(key)
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        try:
            return int(v)
        except Exception:
            return default
    try:
        return int(str(v).strip())
    except Exception:
        return default


def _opt_str(d, key, default=""):
    if not isinstance(d, dict):
        return default
    v = d.get(key)
    if v is None:
        return default
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _msg_of(j):
    msg = _opt_str(j, "msg", "")
    if not msg.strip():
        msg = _opt_str(j, "message", "")
    return msg


def _is_campaign_not_found(j) -> bool:
    """账号当前不在签到活动组：detail 返回 code=2「campaign not found」。
    2026-12-29 实测：此时 /alice/user/launch 的 ug_campaign_info.campaign_group_code 为空、
    额度总览可正常返回（登录态有效）。这不是凭据失效，也不是程序错误，按「暂无可领」处理。"""
    if not isinstance(j, dict):
        return False
    if _opt_int(j, "code", -1) != 2:
        return False
    return "campaign not found" in _msg_of(j).strip().lower()


def _parse_json_obj(text: str):
    if not text or text.startswith("__ERR__"):
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _find_daily_task(j):
    d = j.get("data") if isinstance(j, dict) else None
    tasks = d.get("tasks") if isinstance(d, dict) else None
    if not isinstance(tasks, list):
        return None
    for t in tasks:
        if isinstance(t, dict) and t.get("campaign_code") == "daily_signin":
            return t
    return None


def _checkin_state(task: dict) -> tuple:
    """从 campaign/v3/detail 任务节点提取 (checked_in_today, continuous_days, reward_amount)。
    服务端真实结构把这些字段嵌在 task["daily_checkin"] 下（旧代码只读 task 顶层导致永远 False/0）。"""
    task = task if isinstance(task, dict) else {}
    dc = task.get("daily_checkin") if isinstance(task.get("daily_checkin"), dict) else {}
    today = ""
    try:
        from .common import today_date_str
        today = today_date_str()
    except Exception:
        import datetime
        today = datetime.datetime.now().strftime("%Y-%m-%d")
    last_date = str(dc.get("last_checkin_date") or task.get("last_checkin_date") or "")[:10]
    if "checked_in_today" in dc:
        checked = truthy(dc.get("checked_in_today"))
    else:
        checked = truthy(task.get("checked_in_today"))
    # last_checkin_date 交叉校验：防服务端字段滞后误报
    if last_date and today:
        if last_date == today:
            checked = True
        elif last_date < today:
            checked = False
    cont = _opt_int(dc, "continuous_days", -1)
    if cont < 0:
        cont = _opt_int(task, "continuous_days", -1)
    rw = dc.get("reward") if isinstance(dc.get("reward"), dict) else (
        task.get("reward") if isinstance(task.get("reward"), dict) else {})
    amount = _opt_int(rw, "reward_amount", -1)
    if amount < 0:
        amount = _opt_int(dc, "reward_amount", _opt_int(task, "reward_amount", -1))
    return checked, max(0, cont), max(0, amount)


def _complete_text(d):
    cp = d.get("complete_page_info") if isinstance(d, dict) else None
    if not isinstance(cp, dict):
        return ""
    parts = []
    for k in ("title", "content"):
        s = _opt_str(cp, k, "").strip()
        if s:
            parts.append(s)
    return "，".join(parts)


def _find_card_id(d):
    cards = d.get("landing_cards") if isinstance(d, dict) else None
    if not isinstance(cards, list):
        return None
    for c in cards:
        if not isinstance(c, dict):
            continue
        btns = c.get("buttons")
        if not isinstance(btns, list):
            continue
        for b in btns:
            if not isinstance(b, dict):
                continue
            if _opt_int(b, "interaction_type", -1) == 2:
                cid = _opt_str(b, "card_id", "").strip()
                if cid:
                    return cid
    return None


def _has_main_btn(d):
    mp = d.get("main_page_info") if isinstance(d, dict) else None
    btns = mp.get("buttons") if isinstance(mp, dict) else None
    if not isinstance(btns, list):
        return False
    for b in btns:
        if isinstance(b, dict) and _opt_int(b, "button_type", -1) == 2:
            return True
    return False


def _parse_checkin_result(text: str, label: str) -> dict:
    """与 m0.l(text, label) 逐字节码对齐。"""
    j = _parse_json_obj(text)
    if text.startswith("__ERR__"):
        return result("fail", f"{label}请求失败：{text[7:140]}", auth_failed=("401" in text[:40] or "403" in text[:40]))
    if j is None:
        return result("fail", f"{label}返回解析失败：{(text or '空响应')[:120]}")

    code = _opt_int(j, "code", -1)
    msg = _msg_of(j)
    if code == 710012001:
        return result("fail", "豆包登录态已失效（710012001）：请重新登录网页版豆包", auth_failed=True)

    if code != 0:
        short_msg = msg[:160]
        suffix = ""
        if code == 710010702:
            suffix = "：豆包没有认这次请求（系统错误）。电脑端若有签到窗口，请先在电脑版领取；本机可退出重进后再试"
        msg_part = f" {short_msg}" if short_msg else ""
        return result("fail", f"{label} 失败（码 {code}{msg_part}）{suffix}")

    data = j.get("data") if isinstance(j.get("data"), dict) else {}

    # 注意：APK 字节码 0x0176 if-eqz biz_error -> 0x0216，即 biz_error 存在时优先直接判失败（不查 checked_in）
    biz_err = data.get("biz_error") if isinstance(data.get("biz_error"), dict) else None
    if biz_err is not None:
        be_code = _opt_int(biz_err, "code", -1)
        be_msg = _opt_str(biz_err, "message", "") or _opt_str(biz_err, "msg", "")
        if not be_msg.strip():
            be_msg = f"biz_error={be_code}"
        if be_code == 3:
            return result("fail", f"{label} 确认中：{be_msg}（稍后重新查询状态）")
        return result("fail", f"{label} 被拒绝：{be_msg}")

    checked_in = truthy(data.get("checked_in"))
    if not checked_in:
        why = msg if msg.strip() else "服务端未回 checked_in"
        return result("fail", f"{label} 没有完成（{why}）")

    cont = _opt_int(data, "continuous_days", -1)
    amount = _opt_int(data, "reward_amount", -1)
    reward_status = _opt_int(data, "reward_status", 0)
    no_reward = (reward_status == 4)
    idempotent = truthy(data.get("idempotent"))

    parts = []
    if cont > 0:
        parts.append(f"已连续 {cont} 天")
    if amount > 0 and not no_reward:
        parts.append(f"今天领 {amount} 额度")
    detail_str = "，".join(parts)
    pts = int(amount) if (amount > 0 and not no_reward) else 0

    if no_reward and not idempotent:
        return result("success", "已签到，但豆包这次没有发放签到奖励", points=0)

    extra = f"（{detail_str}）" if detail_str else ""
    if idempotent:
        return result("already", f"今日已签到{extra}", points=pts)
    return result("success", f"签到成功{extra}", points=pts)


def _parse_quota_overview(text: str):
    """m0.k 只读额度总览解析（/alice/commerce/sale/subscription/overview/）。"""
    j = _parse_json_obj(text or "")
    if not j or _opt_int(j, "code", 0) != 0:
        return None, None
    d = j.get("data") if isinstance(j.get("data"), dict) else {}
    ov = d.get("quota_balance_overview") if isinstance(d.get("quota_balance_overview"), dict) else None
    if not ov:
        return None, None

    def m_num(val):
        if isinstance(val, bool):
            return None
        if isinstance(val, (int, float)):
            return val if abs(val) != float("inf") else None
        try:
            s = str(val).replace(",", "").replace("，", "").strip()
            return float(s)
        except Exception:
            return None

    remain = m_num(ov.get("total_remaining_amount"))
    if remain is None or remain == -1:
        sums = ov.get("summaries")
        total = 0.0
        found = False
        if isinstance(sums, list):
            for it in sums:
                if isinstance(it, dict):
                    v = m_num(it.get("remaining_amount"))
                    if v is not None:
                        total += v
                        found = True
        remain = int(total) if found else None

    # 速率窗口已用量（window_limit_section / incentive_quota_section -> window_limit_groups -> window_limits -> used_amount）
    used_sum = 0
    for sec_key in ("window_limit_section", "incentive_quota_section"):
        sec = ov.get(sec_key)
        if not isinstance(sec, dict):
            continue
        groups = sec.get("window_limit_groups")
        if not isinstance(groups, list):
            continue
        for g in groups:
            if not isinstance(g, dict):
                continue
            wl = g.get("window_limits")
            if not isinstance(wl, list):
                continue
            for w in wl:
                if isinstance(w, dict):
                    u = m_num(w.get("used_amount"))
                    if u is not None and u > 0:
                        used_sum += int(u)
    rem_int = int(remain) if remain is not None else None
    return rem_int, used_sum


def _post_json(page, path: str, body_str: str, with_referrer: bool = True) -> str:
    arg = {
        "path": path,
        "body": body_str,
        "ref": "https://www.doubao.com/pc/agent-explore" if with_referrer else "",
    }
    try:
        r = page.evaluate(JS_FETCH, arg)
        return str(r) if r is not None else ""
    except Exception as e:
        return f"__ERR__{e}"


def _report_fire(page, card_id):
    # m0.g(card_id)：card_id 非空才带 card_event，event_id 为随机 UUID
    import uuid
    ev = str(uuid.uuid4())
    cid = str(card_id or "").strip()
    if cid and cid.isdigit():
        body = ('{"event_type":"user_operate","biz_event_name":"check_in","card_event":{"card_id":'
                + cid + ',"event_id":' + json.dumps(ev) + '}}')
    elif cid:
        body = json.dumps({"event_type": "user_operate", "biz_event_name": "check_in",
                           "card_event": {"card_id": cid, "event_id": ev}}, ensure_ascii=False)
    else:
        body = '{"event_type":"user_operate","biz_event_name":"check_in"}'
    try:
        page.evaluate(JS_FIRE, {"path": "/alice/ug/campaign/landing/report", "body": body})
    except Exception:
        pass


def _fetch_quota_safe(page) -> int | None:
    body = json.dumps({"product_line": "membership"})
    txt = _post_json(page, "/alice/commerce/sale/subscription/overview/", body, with_referrer=False)
    rem, _used = _parse_quota_overview(txt)
    return rem


def _fetch_landing_get(page) -> tuple:
    """返回 (json_or_None, err_text)。"""
    txt = _post_json(page, "/alice/ug/campaign/landing/get", "{}", with_referrer=True)
    if not txt or txt.startswith("__ERR__"):
        return None, txt or "无返回"
    j = _parse_json_obj(txt)
    if j is None:
        return None, txt[:120]
    return j, ""


def _fetch_detail(page) -> tuple:
    body = json.dumps({"campaign_group_code": SCENE})
    txt = _post_json(page, "/alice/ug/campaign/v3/detail/", body, with_referrer=True)
    if not txt or txt.startswith("__ERR__"):
        return None, txt or "无返回"
    j = _parse_json_obj(txt)
    if j is None:
        return None, txt[:120]
    return j, ""


def run(cred: dict, ctx: dict) -> dict:
    cookie = (cred.get("cookie") or "").strip()
    if not has_cookie_session(cookie):
        return result("fail", "缺少豆包 Cookie：请点「登录豆包」走网页登录，或手动粘贴含 sessionid 的整串 Cookie", auth_failed=True)
    opener = ctx.get("open_doubao_session")
    if not callable(opener):
        return result("fail", "内部错误：未挂载豆包浏览器会话通道（open_doubao_session）")
    proxy = ctx.get("proxy") or ""
    headless = not bool(ctx.get("doubao_show_browser", False))

    # 保存页面刷新后的最新 Cookie（对应 APK CookieManager.getCookie 回调持久化）
    cred_snapshot = dict(cred)

    def on_cookie(new_cookie: str):
        if new_cookie and new_cookie != cred_snapshot.get("cookie"):
            cred_snapshot["cookie"] = new_cookie
            fn = ctx.get("save_cred")
            if callable(fn):
                try:
                    fn(cred_snapshot)
                except Exception:
                    pass

    try:
        with opener(cookie=cookie, proxy=proxy, headless=headless,
                    account_id=ctx.get("account_id") or "",
                    on_cookie=on_cookie) as page:
            try:
                page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=25000)
            except Exception as e:
                # 有些资源超时但页面已可用，只要不是彻底打不开就继续检查
                try:
                    if "about:blank" in (page.url or "") or "doubao.com" not in (page.url or ""):
                        return result("fail", f"打不开豆包对话页：{str(e)[:100]}")
                except Exception:
                    return result("fail", f"打不开豆包对话页（25 秒超时）：{str(e)[:100]}")
            page.wait_for_timeout(2600)
            on_cookie_safe(page, on_cookie)

            if page.evaluate(JS_IS_LOGIN):
                return result("fail", "豆包登录态已失效：页面还挂着「登录」入口（存下来的 Cookie 是上一次的死会话）。请点「登录豆包」重新登录一次",
                              auth_failed=True)

            dj, derr = _fetch_detail(page)
            if dj is None:
                return result("fail", "页面内请求没有返回（campaign/v3/detail）" + (f"：{derr[:80]}" if derr else ""))

            dcode = _opt_int(dj, "code", -1)
            if dcode == 710012001:
                return result("fail", "豆包登录态已失效（710012001）：请重新登录网页版豆包", auth_failed=True)
            if _is_campaign_not_found(dj):
                # 账号当前没有签到活动（活动未向该账号下发/已下线）：按「暂无可领」处理，不算失败
                quota = _fetch_quota_safe(page)
                return result("wait", "今日暂无可领：豆包当前没有给该账号下发签到活动（未向该账号开放或活动已下线）", balance=quota)
            if dcode != 0:
                m = _msg_of(dj)
                return result("fail", f"豆包没有认这次请求（码 {dcode}{(' ' + m[:160]) if m else ''}）")

            task = _find_daily_task(dj)
            if task is not None:
                checked, cont, amount = _checkin_state(task)
                if checked:
                    parts = []
                    if cont > 0:
                        parts.append(f"已连续 {cont} 天")
                    if amount > 0:
                        parts.append(f"今日已签 {amount} 额度")
                    extra = f"（{'，'.join(parts)}）" if parts else ""
                    quota = _fetch_quota_safe(page)
                    msg = "今日已签" + (f"（{amount} 额度）" if amount > 0 else "") + (f" · 已连续 {cont} 天" if cont > 0 else "")
                    r = result("already", msg, points=amount, balance=quota)
                    return r
                # 未签 -> 直接 landing/checkin（scene=pc_incentive_task_mvp_v3）
                cbody = json.dumps({"scene": SCENE})
                ctxt = _post_json(page, "/alice/ug/campaign/landing/checkin", cbody, with_referrer=True)
                if not ctxt or ctxt.startswith("__ERR__"):
                    return result("fail", "页面内请求没有返回（landing/checkin）" + (f"：{ctxt[:80]}" if ctxt else ""))
                r = _parse_checkin_result(ctxt, "每日签到")
                r["balance"] = _fetch_quota_safe(page)
                return r

            # detail 里没有 daily_signin 任务 -> landing/get 分支
            gj, gerr = _fetch_landing_get(page)
            if gj is None:
                return result("fail", "页面内请求没有返回（landing/get）" + (f"：{gerr[:80]}" if gerr else ""))
            gcode = _opt_int(gj, "code", -1)
            if gcode == 710012001:
                return result("fail", "豆包登录态已失效（710012001）：请重新登录网页版豆包", auth_failed=True)
            if gcode != 0:
                m = _msg_of(gj)
                base = f"读取豆包签到失败（码 {gcode}{(' ' + m[:120]) if m else ''}）"
                if gcode == 710010702:
                    base += "：豆包没有认这次请求（系统错误）。若电脑版还有签到窗口，请先在电脑版领取；本机可退出重进后再试"
                return result("fail", base)

            d = gj.get("data") if isinstance(gj.get("data"), dict) else {}
            chosen_type = _opt_int(d, "chosen_type", 0)
            if chosen_type == 2:
                t = _complete_text(d) or "今日已签"
                quota = _fetch_quota_safe(page)
                msg = t if "已签" in t else f"今日已签（{t}）"
                return result("already", msg, points=0, balance=quota)

            card_id = _find_card_id(d)
            main_btn = (chosen_type == 1 and _has_main_btn(d))
            msg = _msg_of(gj)
            quota = _fetch_quota_safe(page)

            if card_id is not None or main_btn:
                _report_fire(page, card_id)
                cbody = json.dumps({"scene": SCENE})
                ctxt = _post_json(page, "/alice/ug/campaign/landing/checkin", cbody, with_referrer=True)
                if not ctxt or ctxt.startswith("__ERR__"):
                    return result("fail", "页面内请求没有返回（landing/checkin）" + (f"：{ctxt[:80]}" if ctxt else ""))
                r = _parse_checkin_result(ctxt, "签到")
                r["balance"] = quota
                return r

            if msg and msg.strip():
                return result("fail", f"{msg.strip()}：电脑端若有签到窗口，请先在电脑版领取；本机稍后重试", balance=quota)
            return result("wait", "今日暂无可领：豆包未给该账号推送签到入口（签到由豆包按账号推送；电脑端若有窗口请在电脑端领取）", balance=quota)
    except Exception as e:
        return result("fail", f"浏览器会话异常：{type(e).__name__}: {str(e)[:200]}")


def on_cookie_safe(page, cb):
    try:
        cookies = page.context.cookies(["https://www.doubao.com/", "https://www.doubao.com/chat/"])
        merged = {}
        for c in cookies:
            nm = c.get("name")
            if nm and "doubao.com" in (c.get("domain") or ""):
                merged[nm] = c.get("value", "")
        s = "; ".join(f"{k}={v}" for k, v in merged.items())
        if has_cookie_session(s):
            cb(s)
    except Exception:
        pass


def probe(cred: dict, ctx: dict) -> dict:
    """只读检查登录态、今日是否已签、剩余额度；绝不触发 checkin。"""
    cookie = (cred.get("cookie") or "").strip()
    if not has_cookie_session(cookie):
        return result("fail", "缺少豆包 Cookie（sessionid / sid_tt 等）", auth_failed=True)
    opener = ctx.get("open_doubao_session")
    if not callable(opener):
        return result("fail", "内部错误：未挂载豆包浏览器会话通道")
    proxy = ctx.get("proxy") or ""
    headless = not bool(ctx.get("doubao_show_browser", False))
    cred_snapshot = dict(cred)

    def on_cookie(new_cookie: str):
        if new_cookie and new_cookie != cred_snapshot.get("cookie"):
            cred_snapshot["cookie"] = new_cookie
            fn = ctx.get("save_cred")
            if callable(fn):
                try:
                    fn(cred_snapshot)
                except Exception:
                    pass

    try:
        with opener(cookie=cookie, proxy=proxy, headless=headless,
                    account_id=ctx.get("account_id") or "",
                    on_cookie=on_cookie) as page:
            try:
                page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=25000)
            except Exception as e:
                if "doubao.com" not in (page.url or ""):
                    return result("fail", f"打不开豆包对话页：{str(e)[:100]}")
            page.wait_for_timeout(2600)
            on_cookie_safe(page, on_cookie)

            if page.evaluate(JS_IS_LOGIN):
                return result("fail", "Cookie 已失效：豆包页面仍显示「登录」入口，请点「重新登录」", auth_failed=True)

            dj, derr = _fetch_detail(page)
            quota = _fetch_quota_safe(page)
            if dj is not None:
                code = _opt_int(dj, "code", -1)
                if code == 710012001:
                    return result("fail", "登录态已失效（710012001）：请重新登录网页版豆包", auth_failed=True, balance=quota)
                if _is_campaign_not_found(dj):
                    q_s = f" · 剩余额度 {quota}" if quota is not None else ""
                    return result("wait", "凭据有效 · 今日暂无可领（豆包当前没有给该账号下发签到活动）" + q_s, balance=quota)
                if code == 0:
                    task = _find_daily_task(dj)
                    if task is not None:
                        checked, cont, amount = _checkin_state(task)
                        q_s = f" · 剩余额度 {quota}" if quota is not None else ""
                        if checked:
                            head = "凭据有效 · 今日已签" + (f"（{amount} 额度）" if amount > 0 else "")
                            tail_s = f" · 已连续 {cont} 天" if cont > 0 else ""
                            return result("already", head + tail_s + q_s, points=amount, balance=quota)
                        tail = []
                        if amount > 0:
                            tail.append(f"今日额度 {amount}")
                        if cont > 0:
                            tail.append(f"已连续 {cont} 天")
                        tail_s = (" · " + "，".join(tail)) if tail else ""
                        return result("success", "凭据有效 · 今日待签到" + tail_s + q_s,
                                      points=amount, balance=quota)
                    # detail 无 daily_signin 任务，再看只读 landing/get 判断状态（绝不调用 checkin）
                    gj, _ = _fetch_landing_get(page)
                    if gj is not None and _opt_int(gj, "code", -1) == 0:
                        d = gj.get("data") if isinstance(gj.get("data"), dict) else {}
                        q_s = f" · 剩余额度 {quota}" if quota is not None else ""
                        if _opt_int(d, "chosen_type", 0) == 2:
                            return result("already", "凭据有效 · 今日已签 · " + (_complete_text(d) or "签到任务已完成") + q_s, balance=quota)
                        card_id = _find_card_id(d)
                        has_entry = (card_id is not None) or (_opt_int(d, "chosen_type", 0) == 1 and _has_main_btn(d))
                        if has_entry:
                            return result("success", "凭据有效 · 今日待签到（有签到入口）" + q_s, balance=quota)
                        return result("wait", "凭据有效 · 今日暂无可领（该账号今日未推送签到活动）" + q_s, balance=quota)
            # detail 非 0 且无页面登录按钮
            m = _msg_of(dj) if dj else ""
            return result("fail", f"豆包接口未认可会话（code={_opt_int(dj, 'code', -1) if dj else 'ERR'} {m[:80] or derr[:60]}）",
                          auth_failed=(_opt_int(dj, "code", -1) if dj else -1) == 710012001)
    except Exception as e:
        return result("fail", f"浏览器会话异常：{type(e).__name__}: {str(e)[:200]}")
