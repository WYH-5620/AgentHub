/* SigninHub 桌面端前端逻辑（纯原生 JS，无外部依赖，CSP 友好） */
(function () {
  'use strict';

  const TOKEN = (document.querySelector('meta[name="sh-token"]') || {}).content || '';

  const PALETTE = {
    workbuddy: ['WB', 'linear-gradient(135deg,#10a37f,#0ea5e9)', 'WorkBuddy'],
    doubao: ['豆', 'linear-gradient(135deg,#3b82f6,#06b6d4)', '豆包'],
    teleagent: ['TA', 'linear-gradient(135deg,#0ea5e9,#6366f1)', 'TeleAgent'],
    raccoon: ['浣', 'linear-gradient(135deg,#f59e0b,#ef4444)', '小浣熊'],
    loomy: ['Lo', 'linear-gradient(135deg,#6366f1,#a855f7)', 'Loomy'],
    astudio: ['AS', 'linear-gradient(135deg,#8b5cf6,#ec4899)', 'AStudio'],
    trae: ['Tr', 'linear-gradient(135deg,#111827,#4f46e5)', 'Trae Solo'],
    qoder: ['Qo', 'linear-gradient(135deg,#7c3aed,#4f46e5)', 'Qoder'],
    minimax: ['MM', 'linear-gradient(135deg,#ef4444,#f97316)', 'MiniMax'],
    huawei: ['华', 'linear-gradient(135deg,#dc2626,#ef4444)', '华为码道'],
    zhipu: ['智', 'linear-gradient(135deg,#2563eb,#7c3aed)', '智谱清言'],
    dumate: ['搭', 'linear-gradient(135deg,#2563eb,#06b6d4)', '百度搭子'],
  };

  const PASTE_PLACEHOLDER = {
    workbuddy: '例如：粘贴 accessToken 字符串，或 JSON\n{"accessToken":"...","refreshToken":"...","uid":"...","enterpriseId":"..."}',
    doubao: '粘贴豆包网页完整 Cookie，例如：\nsessionid=xxxxxxxx; sid_tt=xxxxxxxx; uid_tt=xxxxxxxx; sid_guard=xxxxxxxx',
    teleagent: '粘贴 x-token 值（JWT 长串）或 Cookie：\nx-token=eyJhbGciOi...',
    raccoon: '粘贴小浣熊 Cookie（含 raccoon_token=eyJ...），或直接粘贴 JWT',
    loomy: '粘贴 Loomy Cookie（含 access_token 或 loomy_session），或 auth-session.json 内容',
    astudio: '粘贴 AStudio Cookie（含 ssoSessionId、account_id、token），或 astron-session.json 内容',
    trae: '粘贴 Cookie 值（X-Cloudide-Session=... 或整串 Cookie），或 JWT（eyJ...）',
    qoder: '粘贴 JSON：{"token":"dt-...","refresh_token":"drt-..."} 或直接粘贴 dt- 开头的 token',
    minimax: '粘贴 JSON：{"token":"...","userId":"..."} 或直接粘贴 token 字符串',
    huawei: '粘贴华为码道 Cookie（含 devclouddevuibjJ_SESSION_ID 与 cftk，推荐直接用网页登录）',
    zhipu: '粘贴 chatglm.cn Cookie（必须含 chatglm_refresh_token，且非游客态）',
    dumate: '粘贴百度控制台 Cookie（必须同时含 BDUSS 和 bce-user-info）',
  };

  const STATUS_LABEL = { success: '签到成功', already: '今日已签', fail: '失败', wait: '暂无可领' };
  const TRIGGER_LABEL = { manual: '手动', auto: '定时自动', catchup: '启动补签', tray: '托盘菜单' };

  const S = {
    state: null,
    activeTab: 'accounts',
    filterPlat: 'all',
    cardLayout: 'A',
    cardLayoutLocalTs: 0,
    modalMode: 'add',          // 'add' | 'edit'
    modalPlatform: 'workbuddy',
    modalAccMode: 'login',     // 'login' | 'paste'
    editId: null,
    dismissedJobs: new Set(),
    jobDoneSince: {},
    lastAccountsSig: '',
    lastPlatSig: '',
    lastJobsSig: '',
    prevRunning: false,
    historyDate: '',
    confirmAction: null,
    netFailCount: 0,
    pollTimer: null,
    busyButtons: new Set(),
    remarkEditId: null,
  };

  const $ = (id) => document.getElementById(id);

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function platInfo(key) {
    return PALETTE[key] || ['?', 'linear-gradient(135deg,#64748b,#475569)', key];
  }

  // 12 平台官方 LOGO（打包内嵌在 /logos/<key>.png，深浅主题均清晰）
  const LOGO_KEYS = ['workbuddy', 'doubao', 'teleagent', 'raccoon', 'loomy', 'astudio', 'trae', 'qoder', 'minimax', 'huawei', 'zhipu', 'dumate'];
  function platLogoUrl(key) {
    return LOGO_KEYS.includes(key) ? ('/logos/' + key + '.png') : '';
  }
  function platLogoImgHtml(key, cls) {
    const u = platLogoUrl(key);
    if (!u) return `<span class="dot" style="background:${platInfo(key)[1]}"></span>`;
    return `<img class="${esc(cls || 'plat-pick-logo')}" src="${u}" alt="" draggable="false">`;
  }
  function platLogoHtml(key, opts) {
    const pi = platInfo(key);
    const o = opts || {};
    const label = o.label || pi[2];
    const cls = o.cls ? (' ' + o.cls) : '';
    if (LOGO_KEYS.includes(key)) {
      return `<div class="plat-avatar plat-logo-avatar${cls}" data-logo="${esc(key)}" title="${esc(label)}"><img class="plat-logo-img" src="/logos/${esc(key)}.png" alt="${esc(label)}" draggable="false"></div>`;
    }
    return `<div class="plat-avatar${cls}" style="background:${pi[1]}">${esc(pi[0])}</div>`;
  }

  function isToday(tsSec) {
    if (!tsSec) return false;
    const d = new Date(tsSec * 1000);
    const n = new Date();
    return d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth() && d.getDate() === n.getDate();
  }

  function fmtHM(tsSec) {
    if (!tsSec) return '';
    const d = new Date(tsSec * 1000);
    return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }

  function fmtFull(tsSec) {
    if (!tsSec) return '';
    const d = new Date(tsSec * 1000);
    return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${fmtHM(tsSec)}`;
  }

  async function api(path, method, body) {
    const headers = { 'X-Auth-Token': TOKEN };
    const opts = { method: method || 'GET', headers, cache: 'no-store' };
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body || {});
    }
    const resp = await fetch(path, opts);
    let data = null;
    try { data = await resp.json(); } catch (e) { data = { ok: false, error: '响应解析失败 (HTTP ' + resp.status + ')' }; }
    return data;
  }

  function toast(msg, type, ms) {
    if (!msg) return;
    const wrap = $('toastWrap');
    const el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.textContent = msg;
    wrap.appendChild(el);
    const ttl = ms || (type === 'error' ? 6500 : 4000);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity 0.25s';
      setTimeout(() => el.remove(), 260);
    }, ttl);
    while (wrap.children.length > 5) wrap.firstChild.remove();
  }

  function showModal(id) { closeRemarkPopover(); $(id).classList.remove('hidden'); }
  function hideModal(id) { $(id).classList.add('hidden'); }

  function showConfirm(title, text, okLabel, onOk) {
    $('confirmTitle').textContent = title;
    $('confirmText').textContent = text;
    $('btnConfirmOk').textContent = okLabel || '确认';
    S.confirmAction = onOk;
    showModal('confirmModal');
  }

  // ---------------- 卡片指标解析与 A/C/D/E 渲染（纯前端展示，不改动后端签到/体检字段） ----------------
  const CARD_LAYOUTS = ['A', 'C', 'D', 'E'];
  const STREAK_RE = /(?:已连续|连续(?:签到)?|连签)\s*(\d+)\s*天/;
  const BAL_RE = /(?:当前剩余|剩余额度|可用积分|积分余额|当前积分|当前可用|当前余额|可用余额|当前|余额|累计)\s*[:：]?\s*([0-9][0-9,]*(?:\.\d+)?)\s*(?:积分|额度|Credits|分)?/;
  const ICONS = {
    bal: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:#818cf8"><rect x="2.5" y="5.5" width="19" height="14" rx="3"/><path d="M16 12h.01M2.5 9.5h19"/></svg>',
    pts: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:#22c55e"><circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/></svg>',
    streak: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:#f59e0b"><path d="M12 3c.5 3.5-2 4.8-2 7a2 2 0 0 0 4 .2c1.6 1.3 3 3.3 3 5.3a5 5 0 0 1-10 0c0-4.5 4-7.5 5-12.5z"/></svg>',
  };
  function iconHtml(kind) { return ICONS[kind] || ''; }

  function numFromStr(s) {
    if (!s) return null;
    const n = Number(String(s).replace(/,/g, ''));
    return isNaN(n) ? null : n;
  }
  function fmtNum(v) {
    if (v === null || v === undefined || v === '' || isNaN(Number(v))) return null;
    const n = Math.round(Number(v) * 100) / 100;
    return n.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  }
  function parseStreakText(txt) {
    if (!txt) return null;
    const m = String(txt).match(STREAK_RE);
    return m ? parseInt(m[1], 10) : null;
  }
  function parseStreakFor(pf, txt) {
    const v = parseStreakText(txt);
    if (v !== null) return v;
    if (pf === 'teleagent' && txt) {
      const m = String(txt).match(/本期已领\s*(\d+)\s*天/);
      return m ? parseInt(m[1], 10) : null;
    }
    return null;
  }
  function parseBalText(txt) {
    if (!txt) return null;
    const m = String(txt).match(BAL_RE);
    return m ? numFromStr(m[1]) : null;
  }
  function parseEarnedFromSigninMsg(a) {
    const msg = a.last_message || '';
    if (!msg || (a.last_status !== 'success' && a.last_status !== 'already')) return null;
    let m = msg.match(/今日已签[到]?（(\d+(?:\.\d+)?)\s*(?:分|积分|额度|Credits)/);
    if (m) return numFromStr(m[1]);
    m = msg.match(/今天领\s*(\d+(?:\.\d+)?)\s*额度/);
    if (m) return numFromStr(m[1]);
    m = msg.match(/今日\s*(\d+(?:\.\d+)?)\s*积分/);
    if (m) return numFromStr(m[1]);
    m = msg.match(/今日已签到（第\s*\d+\s*天，(\d+(?:\.\d+)?)\s*分）/);
    if (m) return numFromStr(m[1]);
    if (a.last_status === 'success') {
      m = msg.match(/\+(\d+(?:\.\d+)?)\s*(?:积分|分|Credits|额度)/);
      if (m) return numFromStr(m[1]);
    }
    if (a.last_points && Number(a.last_points) > 0) return Number(a.last_points);
    return null;
  }
  function parseProbeMsg(pf, msg, pStatus) {
    if (!msg) return { earned: null, claimable: null, streak: null, bal: null };
    const out = { earned: null, claimable: null, streak: parseStreakText(msg), bal: parseBalText(msg) };
    const isFail = pStatus === 'fail';
    const checkedToday = !isFail && ((pStatus === 'already') || /今日已签到|今日已签|今日已领取|今日已发放/.test(msg));
    const uncheckedToday = !checkedToday && !isFail && /今日待签到|今日待签|今日未签|今日可领|今日待领取|今日有签到入口/.test(msg);
    let m = msg.match(/今日已签[到]?（(\d+(?:\.\d+)?)\s*(?:分|积分|额度|Credits)/);
    if (m && checkedToday) out.earned = numFromStr(m[1]);
    m = msg.match(/今日额度\s*(\d+(?:\.\d+)?)/);
    if (m) {
      if (checkedToday && out.earned === null) out.earned = numFromStr(m[1]);
      else if (uncheckedToday) out.claimable = numFromStr(m[1]);
    }
    if (out.claimable === null && uncheckedToday) {
      m = msg.match(/(?:还可领|双端可领|今日可领|今日可领取)\s*(\d+(?:\.\d+)?)/);
      if (m) out.claimable = numFromStr(m[1]);
    }
    if (pf === 'workbuddy' && uncheckedToday) out.claimable = -1;
    if (pf === 'doubao' && uncheckedToday && /有签到入口/.test(msg) && out.claimable === null) out.claimable = -1;
    return out;
  }

  function toMs(v) {
    const n = Number(v);
    if (!n || isNaN(n)) return 0;
    return n < 1e11 ? Math.round(n * 1000) : Math.round(n);
  }
  function validNum(v) {
    if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
    const n = Number(v);
    return isFinite(n) ? n : null;
  }

  function computeMetrics(a) {
    const res = { bal: null, balSrc: '', balTime: 0, balStale: false, pts: null, ptsEarned: false, ptsClaimable: null, ptsSrc: '', streak: null, streakSrc: '', streakTime: 0 };
    // 剩余额度更新规则（已修复体检不刷新问题）：
    // 1) 后端签到与只读体检都会把最新有效余额写入统一字段 balance / balance_time(毫秒) / balance_source；
    // 2) 这里按真实时间戳取最新一次有效余额，不再用 last_status !== 'success' 锁死，也不再用整秒严格大于比较；
    // 3) 同时兼容旧版本遗留的 last_balance 与 probe_message 文本解析数据。
    const balCands = [];
    const ub = validNum(a.balance);
    if (ub !== null) {
      const bt = toMs(a.balance_time) || (a.balance_source === 'probe' ? toMs(a.probe_time) : toMs(a.last_time));
      balCands.push({ val: ub, t: bt || Date.now(), src: a.balance_source === 'probe' ? '检' : '签', prio: 3 });
    }
    if (a.probe_time) {
      const pb = parseBalText(a.probe_message);
      if (pb !== null) balCands.push({ val: pb, t: toMs(a.probe_time), src: '检', prio: 2 });
    }
    const sb = validNum(a.last_balance);
    if (sb !== null && a.last_time) {
      balCands.push({ val: sb, t: toMs(a.last_time), src: '签', prio: 1 });
    }
    if (balCands.length) {
      balCands.sort((x, y) => (y.t - x.t) || (y.prio - x.prio));
      const best = balCands[0];
      res.bal = best.val;
      res.balSrc = best.src;
      res.balTime = Math.floor(best.t / 1000);
      res.balStale = !isToday(Math.floor(best.t / 1000)) || (best.src === '签' && a.last_status === 'fail' && a.last_time && toMs(a.last_time) === best.t);
    }
    let bestTime = -1;
    if (a.last_time && isToday(a.last_time)) {
      const s1 = parseStreakFor(a.platform, a.last_message);
      if (s1 !== null) { res.streak = s1; bestTime = a.last_time; res.streakSrc = '签'; res.streakTime = a.last_time; }
    }
    if (a.probe_time && isToday(a.probe_time)) {
      const s2 = parseStreakFor(a.platform, a.probe_message);
      if (s2 !== null && a.probe_time >= bestTime) { res.streak = s2; res.streakSrc = '检'; res.streakTime = a.probe_time; }
    }
    if (res.streak === null && a.last_time && !isToday(a.last_time)) {
      const sOld = parseStreakFor(a.platform, a.last_message);
      if (sOld !== null) { res.streak = sOld; res.streakSrc = '签'; res.streakTime = a.last_time; }
    }

    let earned = null, claimable = null, ptsSrc = '签';
    if (a.last_time && isToday(a.last_time) && (a.last_status === 'success' || a.last_status === 'already')) {
      if (a.last_status === 'success' && Number(a.last_points) > 0) earned = Number(a.last_points);
      else earned = parseEarnedFromSigninMsg(a);
    }
    if (earned === null && a.probe_time && isToday(a.probe_time)) {
      const pr = parseProbeMsg(a.platform, a.probe_message, a.probe_status);
      if (pr.earned !== null) { earned = pr.earned; ptsSrc = '检'; }
      else if (pr.claimable !== null && pr.claimable !== undefined) { claimable = pr.claimable; ptsSrc = '检'; }
    }
    res.pts = earned;
    res.ptsEarned = earned !== null;
    res.ptsClaimable = (earned === null) ? claimable : null;
    res.ptsSrc = ptsSrc;
    return res;
  }

  function labelForBal(a) {
    if (a.platform === 'doubao') return '剩余额度';
    if (a.platform === 'qoder') return 'Credits';
    return '积分余额';
  }
  function unitFor(a) {
    if (a.platform === 'doubao') return '额度';
    if (a.platform === 'qoder') return 'Credits';
    return '积分';
  }
  function valueToneCls(kind, m) {
    if (kind === 'pts' && m.ptsEarned) return 'tone-pos';
    if (kind === 'streak' && m.streak !== null) return 'tone-streak';
    if (kind === 'bal') return 'tone-bal';
    return '';
  }

  function balBlockData(a, m) {
    const v = fmtNum(m.bal);
    const isEmpty = v === null;
    const lbl = labelForBal(a);
    const u = unitFor(a);
    const tip = m.bal !== null
      ? ('余额/额度：' + m.bal + ' ' + u + '（来源：' + (m.balSrc === '检' ? '体检' : '签到') + (m.balTime ? ' ' + fmtFull(m.balTime) : '') + (m.balStale ? '，非今日最新记录' : '') + '）')
      : '暂无已记录余额（签到或体检后可显示）';
    return { kind: 'bal', val: v, isEmpty, lbl, unit: '', sub: '', claimText: '', tip };
  }
  function ptsBlockData(a, m) {
    const v = m.pts !== null ? ('+' + fmtNum(m.pts)) : null;
    const isEmpty = v === null;
    const u = unitFor(a);
    const claimText = (!m.ptsEarned && m.ptsClaimable !== null && m.ptsClaimable > 0) ? ('可领 +' + fmtNum(m.ptsClaimable)) : '';
    const tip = m.ptsEarned
      ? ('今日已获得 ' + m.pts + ' ' + u + '（来源：' + (m.ptsSrc === '检' ? '体检' : '签到') + '）')
      : (m.ptsClaimable !== null && m.ptsClaimable > 0 ? ('今日尚未领取；检测到今日可领 ' + m.ptsClaimable + ' ' + u) : (m.ptsClaimable === -1 ? '今日有签到入口可领取，具体数额签到后显示' : '今日暂无已获得的签到积分记录'));
    return { kind: 'pts', val: v, isEmpty, lbl: '今日积分', unit: '', sub: '', claimText, tip };
  }
  function streakBlockData(a, m) {
    const isTele = !!(a && a.platform === 'teleagent');
    const v = m.streak !== null ? String(m.streak) : null;
    const isEmpty = v === null;
    const tip = isTele
      ? (m.streak !== null
        ? ('本期累计已领 ' + m.streak + ' 天（官方口径为本期已领天数，TeleAgent 未提供逐日连签明细；来自' + (m.streakSrc === '检' ? '体检记录' : '签到记录') + (m.streakTime ? ' ' + fmtFull(m.streakTime) : '') + '）')
        : '官方签到天数尚未返回，体检或签到后更新')
      : (m.streak !== null
        ? ('连续签到 ' + m.streak + ' 天（来自' + (m.streakSrc === '检' ? '体检记录' : '签到记录') + (m.streakTime ? ' ' + fmtFull(m.streakTime) : '') + '）')
        : '该平台接口暂未提供连签天数，或今日尚无记录');
    return { kind: 'streak', val: v, isEmpty, lbl: isTele ? '已领天数' : '连续天数', unit: '', sub: '', claimText: '', tip };
  }
  function lblInner(d) {
    return '<div class="shx-lbl" title="' + esc(d.lbl) + '">' + iconHtml(d.kind) + '<span class="shx-lbl-txt">' + esc(d.lbl) + '</span></div>';
  }
  function claimHtml(d) {
    return d.claimText ? '<div style="margin-top:0.12rem"><span class="shx-claim-pill">' + esc(d.claimText) + '</span></div>' : '';
  }

  function renderMetricsByScheme(scheme, a, m) {
    const dBal = balBlockData(a, m), dPts = ptsBlockData(a, m), dSt = streakBlockData(a, m);
    const all = [dBal, dPts, dSt];
    const styleVar = ' style="--shx-num:1.2rem"';

    if (scheme === 'A') {
      return '<div class="shx-grid-a"' + styleVar + '>' + all.map(d =>
        '<div class="shx-cell-a" title="' + esc(d.tip) + '" style="min-width:0">' +
          lblInner(d) +
          '<div class="shx-val' + (d.isEmpty ? ' tone-mute' : ' ' + valueToneCls(d.kind, m)) + '"><span class="shx-num">' + esc(d.isEmpty ? '—' : d.val) + '</span></div>' +
          claimHtml(d) +
        '</div>'
      ).join('') + '</div>';
    }
    if (scheme === 'C') {
      const rowC = (d) =>
        '<div class="shx-row-c" title="' + esc(d.tip) + '">' +
          lblInner(d) +
          '<span class="rv' + (d.isEmpty ? ' tone-mute' : ' ' + valueToneCls(d.kind, m)) + '"><span class="shx-num">' + esc(d.isEmpty ? '—' : d.val) + '</span></span>' +
        '</div>';
      return '<div class="shx-split-c"' + styleVar + '>' +
        '<div class="shx-hero-c" title="' + esc(dBal.tip) + '">' +
          lblInner(dBal) +
          '<div class="shx-val' + (dBal.isEmpty ? ' tone-mute' : ' tone-bal') + '"><span class="shx-num">' + esc(dBal.isEmpty ? '—' : dBal.val) + '</span></div>' +
        '</div>' +
        '<div class="shx-side-c">' + rowC(dPts) + rowC(dSt) +
          (dPts.claimText ? '<div><span class="shx-claim-pill">' + esc(dPts.claimText) + '</span></div>' : '') +
        '</div>' +
      '</div>';
    }
    if (scheme === 'D') {
      return '<div class="shx-div-d"' + styleVar + '>' + all.map(d =>
        '<div class="shx-col-d" title="' + esc(d.tip) + '" style="min-width:0">' +
          lblInner(d) +
          '<div class="shx-val' + (d.isEmpty ? ' tone-mute' : ' ' + valueToneCls(d.kind, m)) + '"><span class="shx-num">' + esc(d.isEmpty ? '—' : d.val) + '</span></div>' +
          claimHtml(d) +
        '</div>'
      ).join('') + '</div>';
    }
    const rowE = (d) =>
      '<div class="shx-item-e" title="' + esc(d.tip) + '">' +
        lblInner(d) +
        '<span class="ev' + (d.isEmpty ? ' tone-mute' : ' ' + valueToneCls(d.kind, m)) + '">' +
          '<span class="shx-num">' + esc(d.isEmpty ? '—' : d.val) + '</span>' +
          (d.claimText && d.isEmpty ? '<span class="shx-claim-pill" style="margin-left:0.3rem">' + esc(d.claimText) + '</span>' : '') +
        '</span>' +
      '</div>';
    return '<div class="shx-list-e"' + styleVar + '>' + all.map(rowE).join('') + '</div>';
  }

  function formatUnifiedProbe(a) {
    const fullTip = a.probe_time
      ? ('最近体检完整原文：' + (a.probe_message || '（无详情）') + '\n体检时间：' + fmtFull(a.probe_time))
      : '尚未执行过体检。点击卡片下方「体检」可查询凭据与余额（只读，不会签到领取）。';
    if (!a.probe_time) return { dotCls: 'dot-none', stCls: 'st-none', text: '体检：尚未体检', tip: fullTip };
    const msg = String(a.probe_message || '');
    const t = fmtHM(a.probe_time);
    if (a.probe_status === 'fail' || /失效|过期|重新登录|未登录/.test(msg)) {
      const isAuth = /失效|过期|重新登录|未登录|登录已失效|鉴权|401|403/.test(msg);
      if (!isAuth && /网络|超时|连接|Timeout|timeout/.test(msg)) {
        return { dotCls: 'dot-warn', stCls: '', text: '体检：查询异常 · ' + t, tip: fullTip };
      }
      return { dotCls: 'dot-bad', stCls: 'st-bad', text: '体检：凭据失效 · ' + t, tip: fullTip };
    }
    if (a.probe_status === 'wait') {
      return { dotCls: 'dot-warn', stCls: '', text: '体检：今日暂无可领 · ' + t, tip: fullTip };
    }
    if (/网络错误|连接失败|连接超时/.test(msg) && a.probe_status !== 'success' && a.probe_status !== 'already') {
      return { dotCls: 'dot-warn', stCls: '', text: '体检：查询异常 · ' + t, tip: fullTip };
    }
    if (a.probe_status === 'already' || /今日已签|今日已领取|今日已发放/.test(msg)) {
      return { dotCls: 'dot-ok', stCls: '', text: '体检：今日已签 · ' + t, tip: fullTip };
    }
    if (/今日待签到|今日待签|今日未签|今日可领|今日待领取|有签到入口/.test(msg)) {
      return { dotCls: 'dot-ok', stCls: '', text: '体检：今日待签 · ' + t, tip: fullTip };
    }
    return { dotCls: 'dot-ok', stCls: '', text: '体检：凭据正常 · ' + t, tip: fullTip };
  }

  function autoFitNumbers() {
    const boxes = document.querySelectorAll('#accountsGrid .shx-val, #accountsGrid .shx-row-c .rv, #accountsGrid .shx-item-e .ev');
    boxes.forEach(box => {
      box.style.fontSize = '';
      const numEl = box.querySelector('.shx-num') || box;
      const over = () => (numEl.scrollWidth > numEl.clientWidth + 1) || (box.scrollWidth > box.clientWidth + 1);
      if (!over()) return;
      let fs = parseFloat(getComputedStyle(box).fontSize) || 18;
      const minFs = Math.max(12.5, fs * 0.64);
      let guard = 0;
      while (fs > minFs && over() && guard < 40) {
        fs = Math.max(minFs, fs - 0.4);
        box.style.fontSize = fs.toFixed(2) + 'px';
        guard++;
      }
    });
  }

  function applyCardLayout(v, persist) {
    const layout = CARD_LAYOUTS.includes(v) ? v : 'A';
    S.cardLayout = layout;
    if (persist) S.cardLayoutLocalTs = Date.now();
    const sel = $('selCardScheme');
    if (sel && sel.value !== layout) sel.value = layout;
    if (S.state) renderAccounts(S.state, true);
    if (persist) {
      api('/api/settings', 'POST', { card_layout: layout }).catch(() => {});
    }
  }

  // ---------------- 渲染 ----------------

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme === 'light' ? 'light' : 'dark';
    $('btnTheme').textContent = theme === 'light' ? '🌙 深色' : '☀️ 浅色';
  }

  function renderSummary(st) {
    const s = st.summary || { success: 0, already: 0, fail: 0, wait: 0 };
    $('sumSuccess').textContent = s.success || 0;
    $('sumAlready').textContent = s.already || 0;
    $('sumFail').textContent = s.fail || 0;
    $('sumWait').textContent = (s.wait || 0) + (s.other || 0);
    $('todayDateLabel').textContent = new Date().toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' });
    $('appVer').textContent = (st.app && st.app.version) || '';
    $('accountCountBadge').textContent = (st.accounts || []).length;

    const edge = st.app && st.app.edge_installed;
    const eb = $('edgeBadge');
    eb.textContent = edge ? 'Edge 就绪 · 可网页登录' : '未检测到 Edge';
    eb.className = 'edge-badge' + (edge ? ' ok' : '');

    const conn = st.connectivity || {};
    const okCount = Object.keys(conn).filter(k => conn[k] && conn[k].reachable).length;
    const totalConn = Object.keys(conn).length;
    $('connOkBadge').textContent = totalConn ? (okCount + '/12 在线') : '待自检';

    const run = st.run || { running: false, done: 0, total: 0, summary: {} };
    $('btnCancelRun').classList.toggle('hidden', !run.running);
    $('btnRunAll').disabled = run.running;
    $('btnProbeAll').disabled = run.running;
    $('runProgress').classList.toggle('hidden', !run.running);
    if (run.running) {
      const pct = run.total ? Math.round((run.done || 0) * 100 / run.total) : 0;
      $('runProgressFill').style.width = pct + '%';
      const rs = run.summary || {};
      $('runProgressText').textContent = run.mode === 'probe'
        ? `只读体检中（不执行签到）：${run.done || 0}/${run.total} · 今日已签 ${rs.already || 0} · 待签/正常 ${rs.success || 0} · 暂无可领 ${rs.wait || 0} · 异常 ${rs.fail || 0}`
        : `签到执行中：${run.done || 0}/${run.total} · 成功 ${rs.success || 0} · 已签 ${rs.already || 0} · 失败 ${rs.fail || 0} · 暂无可领 ${rs.wait || 0}`;
    }
    if (S.prevRunning && !run.running) {
      const rs = run.summary || {};
      if (run.mode === 'probe') {
        toast(`体检完成（只读未签到）：今日已签 ${rs.already || 0} · 待签/正常 ${rs.success || 0} · 暂无可领 ${rs.wait || 0} · 异常 ${rs.fail || 0}`,
          (rs.fail ? 'info' : 'success'), 6000);
      } else {
        toast(`批次完成：成功 ${rs.success || 0} · 已签 ${rs.already || 0} · 失败 ${rs.fail || 0} · 暂无可领 ${rs.wait || 0}`,
          (rs.fail ? 'info' : 'success'), 6000);
      }
      if (S.activeTab === 'history') loadHistory();
    }
    S.prevRunning = !!run.running;
  }

  function renderChips(st) {
    const box = $('platformChips');
    const counts = {};
    (st.accounts || []).forEach(a => { counts[a.platform] = (counts[a.platform] || 0) + 1; });
    let html = `<button class="chip ${S.filterPlat === 'all' ? 'active' : ''}" data-chip="all">全部 (${(st.accounts || []).length})</button>`;
    (st.platforms || []).forEach(p => {
      const c = counts[p.key] || 0;
      if (!c && S.filterPlat !== p.key) return;
      html += `<button class="chip ${S.filterPlat === p.key ? 'active' : ''}" data-chip="${esc(p.key)}">${esc(p.name || platInfo(p.key)[2])} (${c})</button>`;
    });
    box.innerHTML = html;
  }

  // ---------- 卡片备注（remark，最多 20 个 Unicode 字符，与后端 storage.normalize_remark 对齐） ----------
  const REMARK_MAX = 20;
  function remarkLen(s) { return Array.from(String(s == null ? '' : s)).length; }
  function clampInputCodePoints(el, maxLen) {
    if (!el) return;
    const chars = Array.from(el.value || '');
    if (chars.length > maxLen) el.value = chars.slice(0, maxLen).join('');
  }
  function normalizeRemarkClient(v) {
    return String(v == null ? '' : v).replace(/\s+/g, ' ').trim();
  }
  function accountDisplayName(a) {
    if (!a) return '';
    const r = String(a.remark || '').trim();
    return r || (a.name || '');
  }
  function updateRemarkCounter(inputEl, countEl) {
    const n = remarkLen(inputEl ? inputEl.value : '');
    if (countEl) {
      countEl.textContent = n + '/' + REMARK_MAX;
      countEl.classList.toggle('over', n > REMARK_MAX);
    }
  }

  function openRemarkPopover(accId) {
    const acc = S.state && (S.state.accounts || []).find(x => x.id === accId);
    if (!acc) return;
    S.remarkEditId = accId;
    $('remarkPopoverOrig').textContent = acc.name || '';
    $('remarkPopoverInput').value = acc.remark || '';
    updateRemarkCounter($('remarkPopoverInput'), $('remarkPopoverCount'));
    $('remarkPopover').classList.remove('hidden');
    positionRemarkPopover();
    const inp = $('remarkPopoverInput');
    if (inp) { inp.focus(); try { inp.select(); } catch (_) {} }
  }

  function positionRemarkPopover() {
    if (!S.remarkEditId) return;
    const pop = $('remarkPopover');
    if (!pop || pop.classList.contains('hidden')) return;
    const safeId = String(S.remarkEditId).replace(/"/g, '');
    const row = document.querySelector('#accountsGrid .acc-card[data-card="' + safeId + '"] .acc-name-row');
    if (!row) { closeRemarkPopover(); return; }
    const r = row.getBoundingClientRect();
    const pw = pop.offsetWidth || 336;
    const ph = pop.offsetHeight || 200;
    const margin = 8;
    let left = Math.min(Math.max(margin, r.left), Math.max(margin, window.innerWidth - pw - margin));
    let top = r.bottom + margin;
    if (top + ph > window.innerHeight - margin) {
      top = r.top - ph - margin;
    }
    top = Math.min(Math.max(margin, top), Math.max(margin, window.innerHeight - ph - margin));
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(top) + 'px';
  }

  function closeRemarkPopover() {
    S.remarkEditId = null;
    const pop = $('remarkPopover');
    if (pop) pop.classList.add('hidden');
  }

  async function saveRemarkPopover() {
    if (!S.remarkEditId) return;
    const id = S.remarkEditId;
    const btn = $('remarkPopoverSave');
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const raw = $('remarkPopoverInput').value;
      const res = await api('/api/accounts/update', 'POST', { id, remark: raw });
      if (!res.ok) {
        toast(res.error || '保存备注失败', 'error');
        return;
      }
      const saved = typeof res.remark === 'string' ? res.remark : normalizeRemarkClient(raw);
      if (S.state && S.state.accounts) {
        const acc = S.state.accounts.find(x => x.id === id);
        if (acc) acc.remark = saved;
      }
      closeRemarkPopover();
      S.lastAccountsSig = '';
      if (S.state) renderAccounts(S.state, true);
      toast(saved ? '备注已保存' : '已恢复默认名称', 'success', 2000);
      tick();
    } catch (err) {
      toast('保存备注异常：' + String(err), 'error');
    } finally {
      btn.disabled = false;
    }
  }

  function renderAccounts(st, force) {
    const run = st.run || { running: false, items: {}, target_ids: [] };
    const items = run.items || {};
    const targetSet = new Set(run.running ? (run.target_ids || []) : []);
    const sig = JSON.stringify([
      S.cardLayout,
      S.filterPlat,
      st.accounts,
      run.running,
      Array.from(targetSet),
      Object.keys(items).map(k => k + ':' + (items[k] || {}).status),
    ]);
    if (!force && sig === S.lastAccountsSig) return;
    S.lastAccountsSig = sig;

    renderChips(st);
    const allAcc = st.accounts || [];
    const accounts = S.filterPlat === 'all' ? allAcc : allAcc.filter(a => a.platform === S.filterPlat);
    $('emptyAccounts').classList.toggle('hidden', allAcc.length > 0);
    const grid = $('accountsGrid');

    if (allAcc.length > 0 && accounts.length === 0) {
      grid.innerHTML = `<div class="panel muted center pad" style="grid-column:1/-1">该平台下暂无账号，可点击右上角「＋ 添加账号」</div>`;
      return;
    }

    grid.innerHTML = accounts.map(a => {
      const pi = platInfo(a.platform);
      const platMeta = (st.platforms || []).find(p => p.key === a.platform) || {};
      let stCls = 'idle', stText = '尚未签到';
      if (targetSet.has(a.id) && !items[a.id]) {
        stCls = 'running'; stText = '排队/执行中';
      } else if (a.probe_time && a.probe_status && toMs(a.probe_time) > toMs(a.last_time || 0)) {
        // 最近一次操作是只读体检：右上胶囊如实反映体检出的今日签到状态，不再残留旧的「签到成功」
        const pMsg = String(a.probe_message || '');
        if (a.probe_status === 'already') {
          stCls = 'already'; stText = '今日已签';
        } else if (a.probe_status === 'fail') {
          stCls = 'fail'; stText = '体检异常';
        } else if (a.probe_status === 'wait') {
          stCls = 'wait'; stText = '暂无可领';
        } else if (a.probe_status === 'success') {
          if (/今日已签/.test(pMsg)) { stCls = 'already'; stText = '今日已签'; }
          else if (/今日待签|今日未签|今日可领|有签到入口|今日待领取/.test(pMsg)) { stCls = 'wait'; stText = '今日待签'; }
          else { stCls = 'idle'; stText = '凭据正常'; }
        }
      } else if (isToday(a.last_time) && a.last_status) {
        stCls = a.last_status;
        stText = STATUS_LABEL[a.last_status] || a.last_status;
      }
      const enabled = a.enabled !== false;
      const fullRaw = (a.last_message || '尚未签到') + (a.probe_message ? ('\n最近体检：' + a.probe_message) : '');

      const variantLabel = (() => {
        if (a.platform === 'workbuddy') return a.variant === 'ai' ? '国际版' : '国内版';
        if (a.platform === 'trae') return a.variant === 'global' ? '国际版' : '国内版';
        return '';
      })();

      const remarkClean = String(a.remark || '').trim();
      const dispName = remarkClean || (a.name || '');
      const metricsHtml = renderMetricsByScheme(S.cardLayout, a, computeMetrics(a));
      let failNote = '';
      if (stCls === 'fail') {
        const msg = String(a.last_message || '登录态失效，请重新登录');
        const short = msg.length > 26 ? msg.slice(0, 25) + '…' : msg;
        failNote = `<div class="shx-off-fail" title="${esc(msg)}">${esc(short)}</div>`;
      }
      const pb = formatUnifiedProbe(a);
      const lastText = a.last_time ? ('上次 ' + (isToday(a.last_time) ? fmtHM(a.last_time) : fmtFull(a.last_time))) : '上次 —';
      const statusRow = `<div class="shx-off-status-row">
          <span class="shx-off-probe ${pb.stCls}" title="${esc(pb.tip)}"><span class="shx-off-dot ${pb.dotCls}"></span>${esc(pb.text)}</span>
          <span class="shx-off-last">${esc(lastText)}</span>
        </div>`;

      return `<div class="acc-card ${enabled ? '' : 'disabled'} ${targetSet.has(a.id) && !items[a.id] ? 'running' : ''}" data-card="${esc(a.id)}">
        <div class="acc-top">
          ${platLogoHtml(a.platform, { label: platMeta.name || pi[2] })}
          <div class="acc-title">
            <div class="acc-name-row"><span class="acc-name" title="${esc(remarkClean ? ('备注：' + remarkClean + '\n默认名称：' + (a.name || '') + '\n（双击名称或点右侧小铅笔修改备注）') : ((a.name || '') + '\n（双击名称或点右侧小铅笔设置备注）'))}">${esc(dispName)}</span><button type="button" class="remark-edit-btn" data-remark-edit="${esc(a.id)}" title="设置备注（也可双击名称修改）" aria-label="设置备注"><svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg></button></div>
            <div class="acc-plat-sub">${esc(platMeta.name || pi[2])}${variantLabel ? ' · ' + variantLabel : ''}${enabled ? '' : ' · 已停用'}</div>
          </div>
          <span class="status-pill ${esc(stCls)}" title="${esc(fullRaw)}">${targetSet.has(a.id) && !items[a.id] ? '⏳ ' : ''}${esc(stText)}</span>
        </div>
        ${metricsHtml}
        ${failNote}
        ${statusRow}
        <div class="acc-actions">
          <button class="btn btn-primary btn-sm" data-act="signin" data-id="${esc(a.id)}">签到</button>
          <button class="btn btn-secondary btn-sm" data-act="probe" data-id="${esc(a.id)}">体检</button>
          <button class="btn btn-ghost btn-sm" data-act="edit" data-id="${esc(a.id)}">编辑</button>
          <span class="spacer"></span>
          <label class="toggle-inline" title="一键签到时是否包含此账号"><input type="checkbox" class="switch enable-cb" data-id="${esc(a.id)}" ${enabled ? 'checked' : ''}>启用</label>
          <button class="btn btn-danger-ghost btn-sm" data-act="delete" data-id="${esc(a.id)}">删除</button>
        </div>
      </div>`;
    }).join('');
    autoFitNumbers();
    if (S.remarkEditId) {
      const safeId = String(S.remarkEditId).replace(/"/g, '');
      if (document.querySelector('#accountsGrid .acc-card[data-card="' + safeId + '"] .acc-name-row')) positionRemarkPopover();
      else closeRemarkPopover();
    }
  }

  function renderPlatforms(st, force) {
    if (S.activeTab !== 'platforms') return;
    const conn = st.connectivity || {};
    const sig = JSON.stringify([st.platforms, conn]);
    if (!force && sig === S.lastPlatSig) return;
    S.lastPlatSig = sig;

    $('platformsGrid').innerHTML = (st.platforms || []).map(p => {
      const pi = platInfo(p.key);
      const c = conn[p.key];
      let cls = 'unknown', txt = '检测中…';
      if (c) {
        cls = c.reachable ? 'ok' : 'bad';
        txt = (c.reachable ? '接口在线' : '连接异常') + (c.ms ? ' · ' + c.ms + 'ms' : '');
      }
      const authFull = p.auth_mode === 'oauth'
        ? '官方 OAuth 授权 + 纯 HTTP 协议直连（无需常驻浏览器）'
        : '网页登录采集 Cookie/Token + 协议 / 页面签名直连';
      const authShort = p.auth_mode === 'oauth' ? '官方 OAuth 授权' : '网页登录采集';
      const variants = p.variants || [];
      const vsFull = variants.map(v => v.label).join(' / ');
      const vsShort = variants.length
        ? variants.map(v => String(v.label || '').split(/[\s(（]/)[0]).join(' / ')
        : '标准版本';
      const descFull = p.desc || '平台每日签到接口协议直连';
      const httpCode = (c && c.http !== undefined && c.http !== null) ? c.http : '-';
      const detailTxt = (c && c.detail) ? c.detail : '尚未返回自检结果';
      const connFull = 'HTTP ' + httpCode + ' · ' + detailTxt;
      return `<div class="panel plat-card" data-plat-card="${esc(p.key)}">
        <div class="plat-card-head">
          ${platLogoHtml(p.key, { label: p.name || pi[2], cls: 'plat-logo-lg' })}
          <div class="acc-title">
            <div class="acc-name-row"><span class="acc-name" title="${esc(p.name || pi[2])}">${esc(p.name || pi[2])}</span></div>
            <div class="plat-key-line mono">${esc(p.key)}</div>
          </div>
          <span class="conn-pill ${cls}" title="${esc(connFull)}">${esc(txt)}</span>
        </div>
        <div class="plat-kv-list">
          <div class="plat-kv" title="${esc(authFull)}"><b>接入方式</b><span class="kv-ellipsis">${esc(authShort)}</span></div>
          <div class="plat-kv" title="${esc(vsFull || vsShort)}"><b>版本支持</b><span class="kv-ellipsis">${esc(vsShort)}</span></div>
          <div class="plat-kv plat-kv-desc" title="${esc(descFull)}"><b>协议说明</b><span class="kv-clamp2">${esc(descFull)}</span></div>
          <div class="plat-kv" title="${esc(connFull)}"><b>匿名自检</b><span class="kv-ellipsis kv-mono">HTTP ${esc(httpCode)}<i class="kv-sep">·</i>${esc(detailTxt)}</span></div>
        </div>
        <div class="acc-actions plat-card-actions">
          <button class="btn btn-primary btn-sm" data-act="add-plat" data-plat="${esc(p.key)}">添加该平台账号</button>
          <button class="btn btn-ghost btn-sm" data-act="open-login-plat" data-plat="${esc(p.key)}">网页登录</button>
        </div>
      </div>`;
    }).join('');
  }

  function renderJobs(st) {
    const jobs = (st.jobs || []).filter(j => {
      if (S.dismissedJobs.has(j.id)) return false;
      if (j.status === 'done' || j.status === 'cancelled') {
        if (!S.jobDoneSince[j.id]) S.jobDoneSince[j.id] = Date.now();
        const ttl = j.status === 'done' ? 12000 : 8000;
        if (Date.now() - S.jobDoneSince[j.id] > ttl) {
          S.dismissedJobs.add(j.id);
          return false;
        }
      }
      return true;
    }).slice(0, 4);

    const sig = JSON.stringify(jobs.map(j => [j.id, j.status, j.message]));
    if (sig === S.lastJobsSig) return;
    S.lastJobsSig = sig;

    const dock = $('loginDock');
    if (!jobs.length) { dock.innerHTML = ''; return; }
    dock.innerHTML = jobs.map(j => {
      const running = j.status === 'running';
      const isOAuth = j.platform === 'workbuddy' || j.platform === 'qoder';
      const titleWord = running ? (isOAuth ? '授权中' : '登录中') : (j.status === 'done' ? '已完成' : (j.status === 'cancelled' ? '已取消' : '未成功'));
      return `<div class="job-card ${esc(j.status)}">
        <div class="job-head">
          <div class="job-head-left">
            ${running ? '<span class="spin-dot"></span>' : (j.status === 'done' ? '<span style="color:var(--success)">✔</span>' : '<span style="color:var(--fail)">!</span>')}
            <span>${esc(j.label || j.platform)} · ${titleWord}</span>
          </div>
          <button class="icon-btn" data-job-close="${esc(j.id)}" title="关闭提示">✕</button>
        </div>
        <div class="job-msg">${esc(j.message || '')}</div>
        ${running ? `<div class="stack-row">
          ${!isOAuth && !j.force_capture ? `<button class="btn btn-primary btn-sm" data-job-force="${esc(j.id)}">我已登录，立即抓取</button>` : ''}
          <button class="btn btn-ghost btn-sm" data-job-cancel="${esc(j.id)}">${isOAuth ? '取消授权' : '取消登录'}</button>
        </div>` : ''}
      </div>`;
    }).join('');
  }

  async function loadHistory() {
    const q = S.historyDate ? ('?limit=400&date=' + encodeURIComponent(S.historyDate)) : '?limit=400';
    const res = await api('/api/history' + q, 'GET');
    const items = (res && res.items) || [];
    $('historyBody').innerHTML = items.map(h => {
      const pi = platInfo(h.platform);
      const stTag = STATUS_LABEL[h.status] || h.status;
      const cls = h.status || 'wait';
      const bal = (h.balance === null || h.balance === undefined) ? '—' : esc(h.balance);
      return `<tr>
        <td class="mono small">${esc(new Date(h.ts * 1000).toLocaleString('zh-CN', { hour12: false }))}</td>
        <td>${esc(pi[2])}</td>
        <td>${esc(h.account_name)}</td>
        <td>${esc(TRIGGER_LABEL[h.trigger_type] || h.trigger_type)}</td>
        <td><span class="tag ${esc(cls)}">${esc(stTag)}</span></td>
        <td>${h.points ? ('+' + esc(h.points)) : '0'}</td>
        <td>${bal}</td>
        <td>${esc(h.message || '')}</td>
      </tr>`;
    }).join('');
    $('historyEmpty').classList.toggle('hidden', items.length > 0);
  }

  // ---------------- 弹窗：账号添加 / 编辑 ----------------

  function currentModalPlatformObj() {
    const list = (S.state && S.state.platforms) || [];
    return list.find(p => p.key === S.modalPlatform) || list[0] || { key: S.modalPlatform, label: S.modalPlatform };
  }

  function currentVariant(which) {
    const el = $(which === 'login' ? 'loginVariantSelect' : 'pasteVariantSelect');
    return el && el.value ? el.value : (currentModalPlatformObj().variants || [{}]).map(v => v.value)[0] || '';
  }

  function openAccountModal(platformKey, mode, accId) {
    S.modalMode = mode || 'add';
    S.modalPlatform = platformKey || (S.state && S.state.platforms && S.state.platforms[0] ? S.state.platforms[0].key : 'workbuddy');
    S.editId = accId || null;
    S.modalAccMode = 'login';

    // 渲染平台选择列表
    const st = S.state || { platforms: [] };
    $('platPicker').innerHTML = (st.platforms || []).map(p => {
      const pi = platInfo(p.key);
      return `<button type="button" class="plat-pick ${p.key === S.modalPlatform ? 'active' : ''}" data-pickplat="${esc(p.key)}" title="${esc(p.label || pi[2])}">${platLogoImgHtml(p.key)}<span class="pick-name">${esc(p.label || pi[2])}</span></button>`;
    }).join('');

    if (S.modalMode === 'edit') {
      const acc = (st.accounts || []).find(a => a.id === S.editId);
      if (!acc) { toast('账号不存在', 'error'); return; }
      S.modalPlatform = acc.platform;
      $('accModalTitle').textContent = '编辑账号 · ' + accountDisplayName(acc);
      $('accPlatformField').classList.add('hidden');
      $('platMetaBox').classList.add('hidden');
      $('accModeTabs').classList.add('hidden');
      $('accPaneLogin').classList.add('hidden');
      $('accPanePaste').classList.add('hidden');
      $('accPaneEdit').classList.remove('hidden');
      $('editNameInput').value = acc.remark || '';
      $('editOrigName').textContent = acc.name || '';
      updateRemarkCounter($('editNameInput'), $('editRemarkCount'));
      $('editPasteInput').value = '';
      $('editPasteInput').placeholder = PASTE_PLACEHOLDER[acc.platform] || '粘贴新凭据（留空不修改）';
      $('editCredSummary').textContent = acc.cred_summary || '';
      $('btnReloginEdit').classList.remove('hidden');
      // 保存当前变体供重新登录用
      S.editVariant = acc.variant || '';
      $('loginVariantSelect').innerHTML = variantOptionsHtml(currentModalPlatformObj(), acc.variant);
    } else {
      $('accModalTitle').textContent = '添加账号';
      $('accPlatformField').classList.remove('hidden');
      $('platMetaBox').classList.remove('hidden');
      $('accModeTabs').classList.remove('hidden');
      $('accPaneEdit').classList.add('hidden');
      refreshAddModalPlatformUI();
    }

    showModal('accountModal');
  }

  function variantOptionsHtml(p, selected) {
    const vs = p.variants || [];
    return (vs || []).map(v => `<option value="${esc(v.value)}" ${selected === v.value ? 'selected' : ''}>${esc(v.label)}</option>`).join('');
  }

  function refreshAddModalPlatformUI() {
    const p = currentModalPlatformObj();
    document.querySelectorAll('[data-pickplat]').forEach(el => {
      el.classList.toggle('active', el.dataset.pickplat === S.modalPlatform);
    });

    const pi = platInfo(p.key);
    $('platMetaBox').innerHTML = `
      <div style="display:flex;align-items:center;gap:0.55rem;margin-bottom:0.3rem">${platLogoImgHtml(p.key, 'plat-meta-logo')}<strong>${esc(p.name || pi[2])}</strong><span class="muted small mono">${esc(p.key)}</span></div>
      <div class="small muted">${esc(p.auth_mode === 'oauth' ? '官方 OAuth 授权接入' : '协议 / 页面签名直连')} · ${esc(p.desc || '')}</div>`;

    $('loginHintText').textContent = p.login_hint || '点击按钮打开独立 Edge 窗口完成登录/授权，程序自动识别并保存凭据。';
    $('pasteHintText').textContent = p.paste_hint || p.paste_placeholder || '粘贴对应平台的 Cookie 或 Token 凭据。';

    const vs = p.variants || [];
    const firstV = vs.length ? vs[0].value : '';
    $('loginVariantSelect').innerHTML = variantOptionsHtml(p, firstV);
    $('pasteVariantSelect').innerHTML = variantOptionsHtml(p, firstV);
    $('loginVariantRow').classList.toggle('hidden', vs.length === 0);
    $('pasteVariantRow').classList.toggle('hidden', vs.length === 0);

    $('btnImportLocal').classList.toggle('hidden', !['workbuddy', 'qoder', 'trae', 'minimax'].includes(p.key));
    $('pasteTextInput').placeholder = PASTE_PLACEHOLDER[p.key] || '粘贴 Cookie 或 Token';

    setAccModeTab(S.modalAccMode);
  }

  function setAccModeTab(mode) {
    S.modalAccMode = mode;
    document.querySelectorAll('#accModeTabs .mode-tab').forEach(b => {
      b.classList.toggle('active', b.dataset.accmode === mode);
    });
    $('accPaneLogin').classList.toggle('hidden', mode !== 'login');
    $('accPanePaste').classList.toggle('hidden', mode !== 'paste');
  }

  async function startWebLogin(platform, variant, accountId, displayName) {
    const res = await api('/api/login/start', 'POST', { platform, variant, account_id: accountId || '', display_name: displayName || '' });
    if (!res.ok) {
      toast(res.error || '启动登录窗口失败', 'error');
      return false;
    }
    toast('已弹出 Edge 登录窗口，请在窗口内完成登录；进度和「立即抓取」按钮在右下角悬浮卡片', 'success', 6000);
    return true;
  }

  // ---------------- 事件绑定 ----------------

  function bindEvents() {
    $('btnTheme').addEventListener('click', async () => {
      const cur = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
      const next = cur === 'light' ? 'dark' : 'light';
      applyTheme(next);
      try { await api('/api/settings', 'POST', { theme: next }); } catch (e) {}
    });

    $('selCardScheme').addEventListener('change', (e) => {
      applyCardLayout(e.target.value, true);
    });
    let _fitRaf = 0;
    window.addEventListener('resize', () => {
      if (_fitRaf) return;
      _fitRaf = requestAnimationFrame(() => { _fitRaf = 0; autoFitNumbers(); });
    });

    $('btnOpenSettings').addEventListener('click', () => {
      if (!S.state) return;
      const s = S.state.settings || {};
      $('setAutoSignin').checked = !!s.auto_signin;
      $('setDailyTime').value = s.daily_time || '08:30';
      $('setCatchup').checked = !!s.catchup_on_start;
      $('setAutoStart').checked = !!S.state.autostart;
      $('setCloseToTray').checked = !!s.close_to_tray;
      $('setNotify').checked = !!s.notify_toast;
      $('setDoubaoShow').checked = !!s.doubao_show_browser;
      $('setProxy').value = s.proxy || '';
      $('setParallel').value = s.parallel || 3;
      showModal('settingsModal');
    });

    $('btnSaveSettings').addEventListener('click', async () => {
      const body = {
        auto_signin: $('setAutoSignin').checked,
        daily_time: $('setDailyTime').value || '08:30',
        catchup_on_start: $('setCatchup').checked,
        auto_start: $('setAutoStart').checked,
        close_to_tray: $('setCloseToTray').checked,
        notify_toast: $('setNotify').checked,
        doubao_show_browser: $('setDoubaoShow').checked,
        proxy: $('setProxy').value.trim(),
        parallel: Math.max(1, Math.min(5, parseInt($('setParallel').value || '3', 10))),
      };
      const res = await api('/api/settings', 'POST', body);
      if (res.ok) { toast('设置已保存', 'success'); hideModal('settingsModal'); tick(); }
      else toast(res.error || '保存失败', 'error');
    });

    $('btnClearAllData').addEventListener('click', () => {
      showConfirm('清空本地数据', '确定清空全部本地账号与凭据、签到记录与登录缓存吗？签到参数将恢复默认（保留当前外观主题与卡片布局），此操作不可撤销。', '全部清空', async () => {
        const res = await api('/api/data/clear', 'POST', {});
        if (res && res.ok) {
          S.lastAccountsSig = '';
          S.historyDate = '';
          if ($('historyDate')) $('historyDate').value = '';
          hideModal('settingsModal');
          toast(res.message || '本地数据已清空', 'success');
          await tick();
          loadHistory();
        } else {
          toast((res && (res.error || res.message)) || '清空失败，请稍后重试', 'error');
        }
      });
    });

    document.querySelectorAll('[data-close-modal]').forEach(el => {
      el.addEventListener('click', () => hideModal(el.dataset.closeModal));
    });
    document.querySelectorAll('.modal-backdrop').forEach(bd => {
      bd.addEventListener('mousedown', (e) => {
        if (e.target === bd && bd.id !== 'confirmModal') hideModal(bd.id);
      });
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        closeRemarkPopover();
        ['confirmModal', 'accountModal', 'settingsModal'].forEach(id => hideModal(id));
      }
    });

    $('btnConfirmOk').addEventListener('click', async () => {
      const fn = S.confirmAction;
      S.confirmAction = null;
      hideModal('confirmModal');
      if (typeof fn === 'function') { try { await fn(); } catch (e) { toast(String(e), 'error'); } }
    });

    // 页签切换
    document.querySelectorAll('.tabs .tab').forEach(tab => {
      tab.addEventListener('click', () => {
        S.activeTab = tab.dataset.tab;
        closeRemarkPopover();
        document.querySelectorAll('.tabs .tab').forEach(t => t.classList.toggle('active', t === tab));
        ['accounts', 'platforms', 'history'].forEach(k => $('tab-' + k).classList.toggle('active', k === S.activeTab));
        S.lastPlatSig = '';
        if (S.activeTab === 'history') loadHistory();
        if (S.state) { renderPlatforms(S.state, true); renderAccounts(S.state, true); }
      });
    });

    // 主按钮
    $('btnRunAll').addEventListener('click', async () => {
      const res = await api('/api/signin/run', 'POST', { mode: 'signin' });
      toast(res.message || res.error, res.ok ? 'info' : 'error');
      tick();
    });
    $('btnProbeAll').addEventListener('click', async () => {
      const res = await api('/api/signin/run', 'POST', { mode: 'probe' });
      toast(res.message || res.error, res.ok ? 'info' : 'error');
      tick();
    });
    $('btnCancelRun').addEventListener('click', async () => {
      const res = await api('/api/signin/cancel', 'POST', {});
      toast(res.message || '', 'info');
    });
    $('btnQuickConn').addEventListener('click', async (e) => {
      const b = e.currentTarget;
      b.disabled = true; b.textContent = '正在自检 12 平台接口…';
      const res = await api('/api/connectivity', 'POST', {});
      b.disabled = false; b.textContent = '↻ 刷新平台接口连通状态';
      toast(res.message || (res.ok ? '已刷新' : res.error), res.ok ? 'success' : 'error');
      tick();
    });

    $('btnOpenAdd').addEventListener('click', () => openAccountModal('workbuddy', 'add'));
    $('btnEmptyAddWb').addEventListener('click', () => openAccountModal('workbuddy', 'add'));
    $('btnEmptyAddDb').addEventListener('click', () => openAccountModal('doubao', 'add'));
    $('btnEmptyAddOther').addEventListener('click', () => openAccountModal('teleagent', 'add'));

    $('platformChips').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-chip]');
      if (!btn) return;
      S.filterPlat = btn.dataset.chip;
      if (S.state) { S.lastAccountsSig = ''; renderAccounts(S.state, true); }
    });

    // 账号卡片事件委托
    $('accountsGrid').addEventListener('click', async (e) => {
      const rBtn = e.target.closest('[data-remark-edit]');
      if (rBtn) { e.preventDefault(); e.stopPropagation(); openRemarkPopover(rBtn.dataset.remarkEdit); return; }
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      const id = btn.dataset.id;
      if (act === 'signin' || act === 'probe') {
        const res = await api('/api/signin/run', 'POST', { mode: act, account_ids: [id] });
        if (!res.ok) toast(res.error || res.message, 'error');
        tick();
      } else if (act === 'edit') {
        openAccountModal('', 'edit', id);
      } else if (act === 'delete') {
        const acc = S.state && (S.state.accounts || []).find(a => a.id === id);
        showConfirm('删除账号', `确定删除账号「${acc ? acc.name : id}」吗？本地保存的加密凭据将被移除，签到历史记录保留。`, '确认删除', async () => {
          const r = await api('/api/accounts/delete', 'POST', { id });
          toast(r.message || '', r.ok ? 'success' : 'error');
          tick();
        });
      }
    });

    $('accountsGrid').addEventListener('change', async (e) => {
      if (!e.target.classList.contains('enable-cb')) return;
      const id = e.target.dataset.id;
      await api('/api/accounts/update', 'POST', { id, enabled: !!e.target.checked });
      tick();
    });
    $('accountsGrid').addEventListener('dblclick', (e) => {
      const nm = e.target.closest('.acc-name');
      if (!nm) return;
      const card = nm.closest('[data-card]');
      if (card) { e.preventDefault(); openRemarkPopover(card.dataset.card); }
    });

    // 备注输入：编辑弹窗与快捷气泡共用 20 字（Unicode 码点）上限与计数
    $('editNameInput').addEventListener('input', () => {
      clampInputCodePoints($('editNameInput'), REMARK_MAX);
      updateRemarkCounter($('editNameInput'), $('editRemarkCount'));
    });
    $('remarkPopoverInput').addEventListener('input', () => {
      clampInputCodePoints($('remarkPopoverInput'), REMARK_MAX);
      updateRemarkCounter($('remarkPopoverInput'), $('remarkPopoverCount'));
    });
    $('remarkPopoverInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); saveRemarkPopover(); }
      else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeRemarkPopover(); }
    });
    $('remarkPopoverSave').addEventListener('click', saveRemarkPopover);
    $('remarkPopoverCancel').addEventListener('click', closeRemarkPopover);
    $('remarkPopoverClose').addEventListener('click', closeRemarkPopover);
    document.addEventListener('mousedown', (e) => {
      if (!S.remarkEditId) return;
      const pop = $('remarkPopover');
      if (pop.contains(e.target) || e.target.closest('[data-remark-edit]') || e.target.closest('.acc-name')) return;
      closeRemarkPopover();
    });
    window.addEventListener('resize', () => { if (S.remarkEditId) positionRemarkPopover(); });
    window.addEventListener('scroll', () => { if (S.remarkEditId) positionRemarkPopover(); }, true);

    // 平台自检页事件
    $('btnConnRefresh').addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await api('/api/connectivity', 'POST', {});
        toast(res.message || (res.ok ? '自检完成' : ''), res.ok ? 'success' : 'error');
        S.lastPlatSig = '';
        tick();
      } catch (err) {
        toast('自检请求异常：' + String(err), 'error');
      } finally {
        btn.disabled = false;
      }
    });

    $('platformsGrid').addEventListener('click', async (e) => {
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const p = btn.dataset.plat;
      if (btn.dataset.act === 'add-plat') openAccountModal(p, 'add');
      else if (btn.dataset.act === 'open-login-plat') openAccountModal(p, 'add');
    });

    // 历史
    $('historyDate').addEventListener('change', (e) => { S.historyDate = e.target.value; loadHistory(); });
    $('btnHistoryAll').addEventListener('click', () => { S.historyDate = ''; $('historyDate').value = ''; loadHistory(); });
    $('btnHistoryRefresh').addEventListener('click', () => loadHistory());
    $('btnClearHistory').addEventListener('click', () => {
      showConfirm('清空签到历史', '确定清空全部本地签到历史记录吗？账号与凭据不受影响。', '清空', async () => {
        await api('/api/history/clear', 'POST', {});
        toast('历史已清空', 'success');
        loadHistory();
      });
    });

    // 弹窗内部交互
    $('platPicker').addEventListener('click', (e) => {
      const b = e.target.closest('[data-pickplat]');
      if (!b) return;
      S.modalPlatform = b.dataset.pickplat;
      S.modalAccMode = 'login';
      refreshAddModalPlatformUI();
    });
    document.querySelectorAll('#accModeTabs .mode-tab').forEach(b => {
      b.addEventListener('click', () => setAccModeTab(b.dataset.accmode));
    });

    $('btnStartWebLogin').addEventListener('click', async () => {
      const p = currentModalPlatformObj();
      const variant = (p.variants && p.variants.length) ? currentVariant('login') : '';
      const ok = await startWebLogin(p.key, variant, '', '');
      if (ok) hideModal('accountModal');
    });

    $('btnImportLocal').addEventListener('click', async (e) => {
      const p = currentModalPlatformObj();
      const variant = (p.variants && p.variants.length) ? currentVariant('login') : '';
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await api('/api/accounts/import_local', 'POST', { platform: p.key, variant });
        toast(res.ok ? res.message : res.error, res.ok ? 'success' : 'info', 8000);
        if (res.ok) { hideModal('accountModal'); tick(); }
      } catch (err) {
        toast('本机导入异常：' + String(err), 'error');
      } finally {
        btn.disabled = false;
      }
    });

    $('btnSavePaste').addEventListener('click', async (e) => {
      const p = currentModalPlatformObj();
      const variant = (p.variants && p.variants.length) ? currentVariant('paste') : '';
      const text = $('pasteTextInput').value;
      if (!text.trim()) { toast('请粘贴凭据内容', 'error'); return; }
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await api('/api/accounts/paste', 'POST', {
          platform: p.key, variant, text, name: $('pasteNameInput').value.trim(),
        });
        if (!res.ok) { toast(res.error || '保存失败', 'error'); return; }
        $('pasteTextInput').value = '';
        toast(res.message, 'success', 6000);
        hideModal('accountModal');
        S.lastAccountsSig = '';
        tick();
      } catch (err) {
        toast('保存凭据异常：' + String(err), 'error');
      } finally {
        btn.disabled = false;
      }
    });

    $('btnSaveEdit').addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await api('/api/accounts/update', 'POST', {
          id: S.editId, remark: $('editNameInput').value, text: $('editPasteInput').value,
        });
        if (!res.ok) { toast(res.error || '保存失败', 'error'); return; }
        toast(res.message, 'success');
        $('editPasteInput').value = '';
        hideModal('accountModal');
        S.lastAccountsSig = '';
        tick();
      } catch (err) {
        toast('保存修改异常：' + String(err), 'error');
      } finally {
        btn.disabled = false;
      }
    });

    $('btnReloginEdit').addEventListener('click', async () => {
      const acc = S.state && (S.state.accounts || []).find(a => a.id === S.editId);
      if (!acc) return;
      const ok = await startWebLogin(acc.platform, S.editVariant || acc.variant || '', acc.id, '');
      if (ok) hideModal('accountModal');
    });

    // 悬浮任务坞事件委托
    $('loginDock').addEventListener('click', async (e) => {
      const c = e.target.closest('[data-job-close]');
      if (c) { S.dismissedJobs.add(c.dataset.jobClose); S.lastJobsSig = ''; renderJobs(S.state || { jobs: [] }); return; }
      const f = e.target.closest('[data-job-force]');
      if (f) {
        f.disabled = true;
        const r = await api('/api/login/force', 'POST', { job_id: f.dataset.jobForce });
        if (!r.ok) toast(r.error || '', 'error');
        S.lastJobsSig = '';
        return;
      }
      const x = e.target.closest('[data-job-cancel]');
      if (x) {
        x.disabled = true;
        await api('/api/login/cancel', 'POST', { job_id: x.dataset.jobCancel });
        S.lastJobsSig = '';
        tick();
      }
    });
  }

  // ---------------- 轮询主循环 ----------------

  let polling = false;
  async function tick() {
    if (polling) return;
    polling = true;
    try {
      const st = await api('/api/state', 'GET');
      if (st && st.ok) {
        S.netFailCount = 0;
        const prevPlatformKey = S.state && S.state.accounts ? JSON.stringify(S.state.accounts.map(a => a.id + ':' + a.name)) : '';
        S.state = st;
        applyTheme((st.settings || {}).theme || 'dark');
        const srvLayout = (st.settings || {}).card_layout;
        if (CARD_LAYOUTS.includes(srvLayout) && srvLayout !== S.cardLayout && (Date.now() - S.cardLayoutLocalTs > 3000)) {
          S.cardLayout = srvLayout;
          const sel = $('selCardScheme');
          if (sel && sel.value !== srvLayout) sel.value = srvLayout;
        }
        renderSummary(st);
        renderAccounts(st, false);
        renderPlatforms(st, false);
        renderJobs(st);
        // 编辑弹窗打开期间若外部名称变了不干扰用户输入
      } else {
        S.netFailCount++;
        if (S.netFailCount === 5) toast('本地服务响应异常：' + ((st && st.error) || ''), 'error');
      }
    } catch (e) {
      S.netFailCount++;
      if (S.netFailCount === 5) toast('无法连接本地签到服务，请确认程序未被安全软件拦截后重试', 'error', 10000);
    } finally {
      polling = false;
      const busy = (S.state && S.state.run && S.state.run.running) ||
        (S.state && (S.state.jobs || []).some(j => j.status === 'running'));
      S.pollTimer = setTimeout(tick, busy ? 700 : 1100);
    }
  }

  // 历史页在执行批次运行期间低频刷新
  setInterval(() => {
    if (S.activeTab === 'history' && S.state && !S.state.run.running) loadHistory();
  }, 15000);

  applyTheme('dark');
  applyCardLayout('A', false);
  bindEvents();
  tick();
})();
