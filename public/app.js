/* 看剧聚合前端：hash 路由 + 原生 DOM，无框架依赖 */
(() => {
  'use strict';
  // ── 设备标识（DEVICE-ID-20261121 / FINGERPRINT-20261124）─────
  // [FINGERPRINT-20261124] 指纹优先：清缓存后仍能算出同一个 ID。
  // 指纹源 = 固有设备/环境特征（清缓存清不掉），哈希成稳定十六进制串。
  function __kjSha(str) {
    let h1 = 0x811c9dc5, h2 = 0x01000193;
    for (let i = 0; i < str.length; i++) {
      const c = str.charCodeAt(i);
      h1 = ((h1 ^ c) * 0x01000193) >>> 0;
      h2 = ((h2 + c) * 0x85ebca6b) >>> 0;
      h2 = (h2 ^ (h2 >>> 13)) >>> 0;
    }
    const w = n => ('0000000' + (n >>> 0).toString(16)).slice(-8);
    return w(h1) + w(h2) + w(h1 ^ h2) + w(h2 + h1);
  }
  // [FINGERPRINT-STABLE-20261201] 指纹只取「清缓存清不掉」的字段。
  // 老的实现混入了 screen.width/height、devicePixelRatio、hardwareConcurrency、canvas 渲染哈希：
  //   · 手机上清缓存会重置缩放/DPR，screen 从 412 变 980 → 指纹整串改变 → 后台多一台设备
  //   · 部分电视/WebView 不支持 canvas，或 GPU 纹理缓存重置后渲染像素不同 → 同样漂移
  // 现在只保留 UA（机型+系统+浏览器版本）、语言、时区——这三项跨会话恒定。
  // 同型号同系统同浏览器的两台手机在 HTTP 层无法区分，由后端「同 UA + 同 IP 段接管」兜底。
  function __kjCollect() {
    const parts = [];
    try { parts.push(String(navigator.userAgent || '')); } catch (e) { }
    try { parts.push(String(navigator.language || '')); } catch (e) { }
    try { parts.push(String(navigator.languages ? navigator.languages.join(',') : '')); } catch (e) { }
    try { parts.push(Intl.DateTimeFormat().resolvedOptions().timeZone || ''); } catch (e) { }
    return parts.join('|');
  }
  function __kjFingerprintId() {
    try { const id = 'fp' + __kjSha(__kjCollect());
          return /^[A-Za-z0-9_-]{8,64}$/.test(id) ? id : null; } catch (e) { return null; }
  }
  // [COOKIE-DID-20261204] 设备 ID 优先级：服务端 cookie > localStorage > 指纹 > 随机。
  // 原因：浏览器拿不到真实设备码，指纹在同款手机上必然冲突（实测两台 vivo V2417A
  // UA 一字不差，被记成两台设备）。cookie 由服务端颁发，清 localStorage 不会丢。
  function __kjCookie(name) {
    try {
      const m = document.cookie.match(new RegExp('(?:^|;\\s*)' + name + '=([A-Za-z0-9_-]{8,64})'));
      return m ? m[1] : null;
    } catch (e) { return null; }
  }
  const DEV_ID = (() => {
    const ok = v => v && /^[A-Za-z0-9_-]{8,64}$/.test(v);

    // ① 服务端 cookie（最稳，清缓存不清它）
    const ck = __kjCookie('kj_did');
    if (ok(ck)) {
      try { localStorage.setItem('kanju_dev_id', ck); } catch (e) { }
      return ck;
    }

    // ② localStorage 里上次用的
    try {
      const saved = localStorage.getItem('kanju_dev_id');
      if (ok(saved)) return saved;
    } catch (e) { }

    // ③ 指纹（cookie 与 localStorage 都没有时的兜底）
    try {
      const fp = __kjFingerprintId();
      if (ok(fp)) {
        try { localStorage.setItem('kanju_dev_id', fp); } catch (e) { }
        return fp;
      }
    } catch (e) { }

    // ④ 极端环境 → 纯随机
    try {
      const rnd = new Uint8Array(16);
      (crypto.getRandomValues ? crypto : { getRandomValues: a => { for (let i = 0; i < a.length; i++) a[i] = Math.random() * 256 | 0; return a; } }).getRandomValues(rnd);
      const id = 'd' + Array.from(rnd, b => b.toString(16).padStart(2, '0')).join('');
      localStorage.setItem('kanju_dev_id', id);
      return id;
    } catch (e) { return 'anon0000000000000'; }
  })();

  const view = document.getElementById('view');
  const toastEl = document.getElementById('toast');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  let toastTimer;
  // [INPAGE-CONFIRM-20261214] 网页内确认框，替代原生 confirm（去掉浏览器标题栏）
  function askConfirm(message, onOk) {
    let mask = document.getElementById('kjConfirm');
    if (!mask) {
      mask = document.createElement('div');
      mask.id = 'kjConfirm';
      mask.className = 'kj-confirm-mask';
      mask.innerHTML = '<div class="kj-confirm-box"><p class="kj-confirm-msg"></p><div class="kj-confirm-actions"><button type="button" class="kj-confirm-cancel">取消</button><button type="button" class="kj-confirm-ok">确定</button></div></div>';
      document.body.appendChild(mask);
    }
    mask.querySelector('.kj-confirm-msg').textContent = message || '';
    const okBtn = mask.querySelector('.kj-confirm-ok');
    const cancelBtn = mask.querySelector('.kj-confirm-cancel');
    const close = () => { mask.hidden = true; okBtn.onclick = null; cancelBtn.onclick = null; mask.onclick = null; };
    okBtn.onclick = () => { close(); if (typeof onOk === 'function') onOk(); };
    cancelBtn.onclick = close;
    mask.onclick = (e) => { if (e.target === mask) close(); };
    mask.hidden = false;
  }

  function toast(msg, ms = 2200) {
    toastEl.textContent = msg;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, ms);
  }

  const cache = new Map();
  async function api(path, { ttl = 0, post = null } = {}) {
    const key = path;
    if (ttl && cache.has(key) && Date.now() - cache.get(key).t < ttl) return cache.get(key).d;
    // 所有请求都带设备标识，后台据此统计在线设备（DEVICE-ID-20261121）
    const hdr = { 'x-device-id': DEV_ID };
    const res = await fetch(path, post ? {
      method: 'POST', headers: { ...hdr, 'content-type': 'application/json' }, body: JSON.stringify(post),
    } : { headers: hdr });
    const data = await res.json().catch(() => ({ ok: false, message: '响应解析失败' }));
    // [CACHE-FAIL-20261208] 只缓存成功响应。旧实现把超时/失败也缓存了 ttl 秒，
    // 导致一次上游抖动之后，同一页面几十秒内都拿的是错误结果，用户只能反复刷新。
    if (ttl && data && data.ok) cache.set(key, { d: data, t: Date.now() });
    return data;
  }


  // ── 心跳（DEVICE-ID-20261121）────────────────────────────────
  // 用户看视频时可能很长时间不点任何东西，只靠业务请求会让后台误判离线。
  // 页面不可见时暂停（手机锁屏、切后台），回来立刻补一次，避免白白耗流量。
  (function heartbeat() {
    const ping = () => {
      if (document.hidden) return;
      fetch('/api/hb', { method: 'POST', headers: { 'x-device-id': DEV_ID } }).catch(() => {});
    };
    ping();
    setInterval(ping, 20000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) ping(); });
  })();

  try { window.__DEV_ID = DEV_ID; } catch (e) {}
  function skeleton(n = 12) {
    return `<div class="grid">${Array.from({ length: n }, () =>
      '<div class="skel" style="aspect-ratio:2/3"></div>').join('')}</div>`;
  }

  /* 海报 <img> 的统一属性串，列表卡片与详情大图共用，避免两处规则漂移。
     规则：
       ① loading=lazy + 容器固定比例（.pic 有 aspect-ratio:2/3），未加载也不塌陷
       ② decoding=async 不阻塞首屏
       ③ referrerpolicy=no-referrer 绕开源站防盗链（代理地址同源，无影响）
       ④ 主地址优先用本站代理 /img/...：客户端不再直连百度图床，
          绕开运营商对它超时/限流造成的「部分卡片空白」
       ⑤ data-fb 兜底：代理挂了 → 回原图直连；再挂 → 隐藏露渐变底
       ⑥ 上游批量塞的 placeholder-poster.svg 原站已 404，直接当没有海报
     真正的 error 处理在全局捕获阶段监听里，不写内联 onerror。 */
  function posterAttrs(poster, lazy) {
    const attrs = [`referrerpolicy="no-referrer"`, `decoding="async"`];
    if (lazy) attrs.unshift('loading="lazy"');
    // 代理失败时回退到原图直连地址（只有百度图床 URL 能从中还原）。
    // 后端已把 poster 换成本站 /img/... 代理地址，此时无法从 token 反推，
    // 但仍有用：一旦某条数据没走代理（异常兜底），这里能接住。
    const m = poster && /gimg\d*\.baidu\.com/.test(poster) && /[?&]src=([^&]+)/.exec(poster);
    if (m) attrs.push(`data-fb="https://${m[1]}"`);
    return attrs.join(' ');
  }

  // 真·空海报判定：本站代理地址或 http(s) 直链都算有；失效占位图不算
  function posterOk(poster) {
    if (typeof poster !== 'string') return false;
    if (/placeholder-poster\.svg/i.test(poster)) return false;
    return /^\/img\//.test(poster) || /^https?:\/\//.test(poster);
  }

  function cardHtml(c) {
    // [PLAYABLE-UI-20261210] 区分三种状态：
    //   ① cinema_nowplaying：院线正在上映，片库无资源 → 显示「正在上映」蓝标
    //   ② playable === false 且无 state：真的没资源 → 显示「暂无片源」灰标
    //   ③ 正常：什么都不显示
    const st = c.playState || null;
    const isCinema = st === 'cinema_nowplaying';
    const off = c.playable === false && !isCinema;
    const statusTag = isCinema
      ? '<span class="stag cinema">正在上映</span>'
      : (off ? '<span class="stag noplay">暂无片源</span>' : '');
    return `<a class="card" href="#/movie/${encodeURIComponent(c.id)}">
      <div class="pic">
        ${posterOk(c.poster) ? `<img src="${esc(c.poster)}" alt="${esc(c.title)}" ${posterAttrs(c.poster, true)}>` : ''}
        ${c.kind ? `<span class="badge">${esc(kindLabel(c.kind))}</span>` : ''}
        ${statusTag}
        ${c.heat ? `<span class="heat">${Math.round(c.heat)}</span>` : ''}
      </div>
      <div class="meta">
        <div class="tt">${esc(c.title)}</div>
        <div class="st">${esc([c.year, c.remarks || c.area].filter(Boolean).join(' · '))}</div>
      </div></a>`;
  }

  const kindLabel = k => ({ movie: '电影', series: '剧集', anime: '动漫', variety: '综艺', short_drama: '短剧', documentary: '纪录' }[k] || k || '');

  /* ---------------- 首页 ---------------- */
  async function renderHome() {
    const alive = routeGuard();
    view.innerHTML = skeleton(12);
    const d = await api('/api/home', { ttl: 60000 });
    if (!alive()) return;                       // [ROUTE-GUARD-20261210] 已切页则丢弃
    if (!d.ok) { view.innerHTML = `<div class="empty">首页加载失败：${esc(d.message || d.code)}</div>`; return; }
    view.innerHTML = d.sections.map((sec, i) => `
      <div class="sechead${i === 0 ? ' first' : ''}">
        <h2>${esc(sec.title)}</h2>
        ${sec.subtitle ? `<span class="secsub">${esc(sec.subtitle)}</span>` : ''}
      </div>
      <div class="grid">${sec.cards.map(cardHtml).join('')}</div>`).join('');
  }

  /* ---------------- 排行 ---------------- */
  let rankFilter = { kind: '', genre: '' };
  const RANK_KINDS = [['', '全部'], ['movie', '电影'], ['series', '剧集'], ['anime', '动漫'],
    ['variety', '综艺'], ['short_drama', '短剧']];
  const RANK_GENRES = [['', '不限'], ['国产剧', '国产剧'], ['韩剧', '韩剧'], ['美剧', '美剧'],
    ['日剧', '日剧'], ['悬疑', '悬疑'], ['动作', '动作'], ['爱情', '爱情']];

  async function renderRank() {
    const alive = routeGuard();
    view.innerHTML = `
      <div class="pagehead">
        <div>
          <h2>热度排行</h2>
          <span class="pagehead-sub">实时更新 · 每日刷新</span>
        </div>
      </div>
      <div class="filterrow" id="filterKind">
        ${RANK_KINDS.map(([v, l]) =>
          `<button class="fchip ${rankFilter.kind === v ? 'on' : ''}" data-kind="${v}">${l}</button>`).join('')}
      </div>
      <div class="filterrow" id="filterGenre">
        ${RANK_GENRES.map(([v, l]) =>
          `<button class="fchip ${rankFilter.genre === v ? 'on' : ''}" data-genre="${v}">${l}</button>`).join('')}
      </div>
      <div id="rankList">${skeleton(9)}</div>`;

    view.querySelectorAll('[data-kind]').forEach(el => el.onclick = () => {
      if (rankFilter.kind === el.dataset.kind) return;
      rankFilter.kind = el.dataset.kind; renderRank();
    });
    view.querySelectorAll('[data-genre]').forEach(el => el.onclick = () => {
      if (rankFilter.genre === el.dataset.genre) return;
      rankFilter.genre = el.dataset.genre; renderRank();
    });

    const qs = new URLSearchParams({ limit: '30' });
    if (rankFilter.kind) qs.set('kind', rankFilter.kind);
    if (rankFilter.genre) qs.set('genre', rankFilter.genre);
    const d = await api('/api/rank?' + qs, { ttl: 120000 });
    if (!alive()) return;
    const box = document.getElementById('rankList');
    if (!box) return;

    if (!d.ok || !d.items || !d.items.length) {
      // [RANK-ERR-20261210] 区分「上游故障」与「真的没数据」
      const isErr = d.code === 'upstream_error' || d.code === 'timeout';
      box.innerHTML = '<div class="emptybox">'
        + '<svg class="eb-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20V10"></path><path d="M10 20V4"></path><path d="M16 20v-7"></path><path d="M22 20H2"></path></svg>'
        + '<div class="eb-t">' + (isErr ? '数据源临时不可用' : '该筛选下暂无数据') + '</div>'
        + '<div class="eb-s">' + (isErr ? '上游数据源正在维护，稍后刷新即可<br>已看过的影片可从「历史」继续' : '换个分类试试') + '</div>'
        + '</div>';
      return;
    }

    const items = d.items;
    const cardsHtml = items.map((c, i) => {
      const rank = i + 1;
      const st = c.playState || null;
      const isCinema = st === 'cinema_nowplaying';
      const off = c.playable === false && !isCinema;
      const statusTag = isCinema
        ? '<span class="stag cinema">正在上映</span>'
        : (off ? '<span class="stag noplay">暂无片源</span>' : '');
      return '<a class="card rankcard" href="#/movie/' + encodeURIComponent(c.id) + '">'
        + '<div class="pic">'
        +   (posterOk(c.poster) ? '<img src="' + esc(c.poster) + '" alt="' + esc(c.title) + '" ' + posterAttrs(c.poster, true) + '>' : '')
        +   '<span class="rankno">' + rank + '</span>'
        +   (c.kind ? '<span class="badge">' + esc(kindLabel(c.kind)) + '</span>' : '')
        +   statusTag
        +   (c.heat ? '<span class="heat">' + Math.round(c.heat) + '</span>' : '')
        + '</div>'
        + '<div class="meta">'
        +   '<div class="tt">' + esc(c.title) + '</div>'
        +   '<div class="st">' + esc([c.year, c.remarks || c.area].filter(Boolean).join(' · ')) + '</div>'
        + '</div></a>';
    }).join('');
    // [RANK-GRID-FIX-20261213] 单一网格，不再分 3 组，避免行间错位
    const html = '<div class="grid">' + cardsHtml + '</div>';

    box.innerHTML = html;
  }

  function renderSearch(q = '') {
    // [SEARCH-NOBOX-20261210] 顶部已有搜索框，页内不再重复放一个。
    // 只回填顶部搜索框的关键词，方便用户修改后重搜。
    view.innerHTML = `
      <div id="sugChips" class="chips"></div>
      <div id="sr"></div>`;
    if (window.__fillTopSearch) window.__fillTopSearch(q);
    if (q) { setLastQuery(''); doSearch(q); }
    else document.getElementById('sr').innerHTML = '<div class="empty">输入关键词开始搜索</div>';
  }

  // [SEARCH-GUARD-20261210] 放在最前，避免 TDZ / 未声明
  if (typeof window.__lastQuery === 'undefined') window.__lastQuery = '';
  function getLastQuery() { return window.__lastQuery; }
  function setLastQuery(v) { window.__lastQuery = v; }

  async function doSearch(kw) {
    // [SEARCH-GUARD-20261210] 同一关键词不重复请求；但页面切换后允许重跑
    if (kw === getLastQuery() && document.getElementById('sr')) return;
    setLastQuery(kw);
    const alive = routeGuard();
    const sr = document.getElementById('sr');
    if (!sr) return;
    sr.innerHTML = skeleton(9);
    const d = await api('/api/search?q=' + encodeURIComponent(kw), { ttl: 60000 });
    if (!alive()) return;                       // 已切页则丢弃
    if (!sr.isConnected) return;
    if (!d || !d.ok) { sr.innerHTML = `<div class="empty">${esc((d && d.message) || '搜索失败')}</div>`; return; }
    const sugBox = document.getElementById('sugChips');
    if (sugBox && d.suggest?.length) {
      sugBox.innerHTML = d.suggest.map(s =>
        `<span class="chip" data-q="${esc(s.label)}">${esc(s.label)}<em style="opacity:.5;font-style:normal"> ${esc(s.subtitle || '')}</em></span>`).join('');
      sugBox.querySelectorAll('[data-q]').forEach(el => el.onclick = () => {
        const input = document.getElementById('q');
        input.value = el.dataset.q;
        setLastQuery('');
        location.hash = '#/search?q=' + encodeURIComponent(el.dataset.q);
      });
    }
    if (d.items && d.items.length) {
      sr.innerHTML = `<h2 class="sec">搜索结果 <small>${d.items.length} 部</small></h2><div class="grid">${d.items.map(cardHtml).join('')}</div>`;
      return;
    }
    // [SEARCH-FALLBACK-20261204] 上游资源中心对个别词条会返回「数据源暂时不可用」，
    // 表现为搜不到任何结果。此时给一个明确的入口去采集站搜，避免用户以为站坏了。
    // 判断依据：sourceStatuses 里 catalog 源 status=failed → 说「源暂时不可用」，
    // 否则说「没有找到」，两种情况都提供备用源按钮。
    const st = (d.sourceStatuses || []).find(x => x.sourceId === 'catalog') || {};
    const upstreamFailed = String(st.status || '') === 'failed';
    const tip = upstreamFailed
      ? '官方片源暂时不可用（资源中心故障），可以试试备用源'
      : '没有找到相关影片，可以试试备用源';
    sr.innerHTML = `<div class="empty" style="padding:36px 0 18px">${esc(tip)}</div>
      <div style="text-align:center;padding-bottom:40px">
        <a class="fallback-btn" href="#/cms?q=${encodeURIComponent(kw)}">用备用源搜索「${esc(kw)}」</a>
      </div>`;
  }


  /* ---------------- 收藏 [FAV_LAYER_20261107] ----------------
     纯本地存储，不发请求：localStorage key = kanju_favs
     结构 { [catalogId]: {id,title,pic,year,area,kind,remarks,ts} }
     为什么用对象而不是数组：按 id 去重 O(1)，取消收藏无需遍历查找。 */
  const FAV_KEY = 'kanju_favs';

  function favAll() {
    try {
      const raw = localStorage.getItem(FAV_KEY);
      const o = raw ? JSON.parse(raw) : {};
      return (o && typeof o === 'object' && !Array.isArray(o)) ? o : {};
    } catch (e) { return {}; }
  }

  function favSave(o) {
    try { localStorage.setItem(FAV_KEY, JSON.stringify(o)); } catch (e) {
      // 配额满 / 隐私模式：只提示，不抛错，避免整页崩
      toast('收藏保存失败（浏览器存储不可用）');
    }
  }

  function favHas(id) { return !!favAll()[id]; }

  /* ---------------- 观看进度（本地存储） ----------------
   * [PROGRESS-20261204] 纯 localStorage，与服务端无关。
   * 结构：{ [movieId]: { token, title, ep, epNum, sec, dur, at } }
   *   · 每 10 秒存一次（timeupdate 里节流），暂停/切集/离开页面时立即存
   *   · 上限 200 条，按 at 倒序淘汰
   *   · 剩余 < 15 秒 或 已看完 90% 视为看完，下次从头播
   */
  const PROG_KEY = 'kanju_progress';
  const PROG_MAX = 200;
  const PROG_SAVE_MS = 10000;      // 播放中节流写入间隔
  const PROG_NEAR_END = 15;        // 距结尾 15 秒内视为看完

  function progAll() {
    try {
      const raw = localStorage.getItem(PROG_KEY);
      const o = raw ? JSON.parse(raw) : {};
      return (o && typeof o === 'object' && !Array.isArray(o)) ? o : {};
    } catch (e) { return {}; }
  }

  function progSave(map) {
    try {
      const keys = Object.keys(map);
      if (keys.length > PROG_MAX) {
        keys.sort((a, b) => (map[a].at || 0) - (map[b].at || 0));
        for (let i = 0; i < keys.length - PROG_MAX; i++) delete map[keys[i]];
      }
      localStorage.setItem(PROG_KEY, JSON.stringify(map));
    } catch (e) { /* 存储满或被禁，静默失败 */ }
  }

  /** 取某部剧的记录（自动把旧结构迁移成新结构） */
  function progEnt(movieId) {
    if (!movieId) return null;
    const map = progAll();
    let e = map[movieId];
    if (!e) return null;
    // [PROGRESS-EP-20261204] 旧结构 {epNum, sec, dur, at} → 新结构 {last, eps:{}}
    // 旧结构只有一集的位置，切集就覆盖；新结构按集存，切集互不影响。
    if (!e.eps) {
      const migrated = { last: e.epNum || 1, eps: {} };
      if (e.epNum && e.sec > 0) {
        migrated.eps[e.epNum] = { sec: e.sec, dur: e.dur || 0, at: e.at || Date.now(), token: e.token, title: e.title };
      }
      map[movieId] = migrated;
      progSave(map);
      e = migrated;
    }
    return e;
  }

  /** 取某集进度 */
  function progGetEp(movieId, epNum) {
    const e = progEnt(movieId);
    if (!e || !e.eps) return null;
    return e.eps[Number(epNum)] || null;
  }

  /** 取「最后在看」的那一集进度（详情页用） */
  function progGet(movieId) {
    const e = progEnt(movieId);
    if (!e) return null;
    const n = e.last;
    const p = e.eps && e.eps[n];
    if (!p) return null;
    return Object.assign({ epNum: n }, p);
  }

  /** 写入某集进度 */
  function progSet(movieId, data) {
    if (!movieId || !data || !data.epNum) return;
    const map = progAll();
    let e = map[movieId];
    if (!e || !e.eps) {
      e = { last: data.epNum, eps: {} };
      map[movieId] = e;
      progEnt(movieId);   // 触发旧结构迁移（若有）
      e = map[movieId];
    }
    const n = Number(data.epNum);
    const cur = Math.max(0, Math.floor(Number(data.sec) || 0));
    const dur = Math.max(0, Math.floor(Number(data.dur) || 0));
    // 同一集：不倒退。只有明显前进或 force 才写，避免 0 秒覆盖已看进度
    const prev = e.eps[n];
    if (prev && cur < prev.sec && !data.force) return;
    if (cur === 0 && (!prev || prev.sec === 0)) return;   // 刚初始化不发无意义写入
    const oldRec = e.eps[n] || {};
    e.eps[n] = {
      sec: cur, dur, at: Date.now(),
      token: data.token || null,
      title: data.title || oldRec.title || null,
      poster: data.poster || oldRec.poster || null,   // [HISTORY-POSTER-20261210]
    };
    e.last = n;
    progSave(map);
  }

  /** 删除某集进度（看完时） */
  function progDel(movieId, epNum) {
    if (!movieId) return;
    const map = progAll();
    const e = map[movieId];
    if (!e || !e.eps) return;
    if (epNum != null) delete e.eps[Number(epNum)];
    else { delete map[movieId]; }
    progSave(map);
  }

  /** 把秒数格式化成 mm:ss / hh:mm:ss */
  function fmtSec(sec) {
    sec = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = n => (n < 10 ? '0' + n : '' + n);
    return h > 0 ? h + ':' + pad(m) + ':' + pad(s) : m + ':' + pad(s);
  }

  /** 这条进度是否值得提示续播（>15 秒且没看完） */
  function progResumable(p) {
    if (!p || !p.sec) return false;
    if (p.sec < 5) return false;   // [PROGRESS-FIX2-20261204] 15→5 秒，稍看一点也能续播
    if (p.dur && p.sec >= p.dur - PROG_NEAR_END) return false;
    if (p.dur && p.dur > 0 && p.sec / p.dur >= 0.9) return false;
    return true;
  }

  function favToggle(m, id) {
    const o = favAll();
    if (o[id]) { delete o[id]; favSave(o); toast('已取消收藏'); return false; }
    o[id] = {
      id: id,
      title: m.title || '',
      pic: m.poster || m.pic || '',
      year: m.year || '',
      area: m.area || '',
      kind: m.kind || '',
      remarks: m.progressText || '',
      ts: Date.now()
    };
    favSave(o);
    toast('已加入收藏');
    return true;
  }

  /* ---------------- [NAV-20261210] 观看历史 ---------------- */
  async function renderHistory() {
    CUR_MODE = 'history';
    let raw = {};
    try { raw = JSON.parse(localStorage.getItem('kanju_progress') || '{}'); } catch (e) { raw = {}; }

    const ids = Object.keys(raw).filter(k => raw[k] && raw[k].eps && Object.keys(raw[k].eps).length);
    if (!ids.length) {
      view.innerHTML = '<div class="pagehead"><h2>观看历史</h2></div>'
        + '<div class="empty">还没有观看记录<br><span style="opacity:.6">看过的影片会自动出现在这里</span></div>';
      return;
    }

    // 每部片取「最近看的那一集」
    const rows = [];
    for (const id of ids) {
      const ent = raw[id];
      let best = null, bestEp = 0;
      for (const k of Object.keys(ent.eps)) {
        const r = ent.eps[k];
        if (!r) continue;
        if (!best || (r.at || 0) > (best.at || 0)) { best = r; bestEp = Number(k); }
      }
      if (!best || !best.at) continue;
      rows.push({
        id,
        ep: bestEp || Number(ent.last) || 1,
        sec: Number(best.sec) || 0,
        dur: Number(best.dur) || 0,
        at: Number(best.at) || 0,
        title: best.title || '',
        poster: best.poster || null,
      });
    }
    rows.sort((a, b) => b.at - a.at);

    if (!rows.length) {
      view.innerHTML = '<div class="pagehead"><h2>观看历史</h2></div><div class="empty">还没有观看记录</div>';
      return;
    }

    const html = rows.map((r, i) => {
      const pct = r.dur > 0 ? Math.min(100, Math.round(r.sec / r.dur * 100)) : 0;
      const left = r.dur > 0 ? Math.max(0, r.dur - r.sec) : 0;
      const done = pct >= 99;
      const img = r.poster
        ? '<img src="' + esc(r.poster) + '" alt="" loading="lazy" onerror="this.style.visibility=\'hidden\'">'
        : '<div class="histitem-ph"></div>';
      return '<a class="histitem" href="#/play/' + encodeURIComponent(r.id) + '/' + (r.ep || 1) + '" data-hist="' + i + '">'
        +   img
        +   '<div class="histitem-m">'
        +     '<div class="histitem-t">' + esc(r.title || '未知影片') + '</div>'
        +     '<div class="histitem-s">第 ' + (r.ep || 1) + ' 集 · 看到 ' + fmtSec(r.sec)
        +       (left > 0 ? ' · 剩 ' + fmtSec(left) : ' · 已看完') + '</div>'
        +     '<div class="histitem-bar"><i' + (done ? ' class="done"' : '') + ' style="width:' + pct + '%"></i></div>'
        +   '</div>'
        +   '<div class="histitem-side">'
        +     '<button class="hist-del" data-del="' + i + '" aria-label="删除">'
        +       '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16"></path><path d="M9 7V5.2a1.2 1.2 0 0 1 1.2-1.2h3.6A1.2 1.2 0 0 1 15 5.2V7"></path><path d="M6.5 7l.8 12.2a1.6 1.6 0 0 0 1.6 1.5h6.2a1.6 1.6 0 0 0 1.6-1.5L17.5 7"></path></svg>'
        +     '</button>'
        +     '<span class="histitem-go">' + (done ? '重看 ›' : '继续 ›') + '</span>'
        +   '</div>'
        + '</a>';
    }).join('');

    view.innerHTML =
        '<div class="pagehead">'
      +   '<h2>观看历史</h2>'
      +   '<button class="hist-clear" id="histClear">清空</button>'
      + '</div>'
      + '<div class="histlist">' + html + '</div>';

    // [HISTORY-POSTER-FILL-20261210] 老记录没有 poster，异步补一次并回写 localStorage
    (async function fillPosters() {
      const need = rows.filter(r => !r.poster).slice(0, 8);
      if (!need.length) return;
      let dirty = false;
      for (const r of need) {
        try {
          const d = await api('/api/movie/' + encodeURIComponent(r.id));
          const p = d && d.ok && d.movie && d.movie.poster;
          if (!p) continue;
          const ent = raw[r.id];
          if (!ent || !ent.eps) continue;
          for (const k of Object.keys(ent.eps)) {
            const rec = ent.eps[k];
            if (rec && !rec.poster) rec.poster = p;
          }
          dirty = true;
          const idx = rows.indexOf(r);
          const el = view.querySelector('[data-hist="' + idx + '"]');
          if (el) {
            const ph = el.querySelector('.histitem-ph');
            if (ph) {
              const im = document.createElement('img');
              im.src = p; im.alt = ''; im.loading = 'lazy';
              im.onerror = function () { this.style.visibility = 'hidden'; };
              ph.replaceWith(im);
            }
          }
        } catch (e) { }
      }
      if (dirty) { try { localStorage.setItem('kanju_progress', JSON.stringify(raw)); } catch (e) { } }
    })();

    // 单条删除
    view.querySelectorAll('[data-del]').forEach(btn => {
      btn.onclick = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const r = rows[Number(btn.dataset.del)];
        if (!r) return;
        const el = btn.closest('.histitem');
        try {
          const m2 = JSON.parse(localStorage.getItem('kanju_progress') || '{}');
          delete m2[r.id];
          localStorage.setItem('kanju_progress', JSON.stringify(m2));
        } catch (e) { }
        if (el) {
          el.classList.add('histitem-out');
          setTimeout(() => {
            el.remove();
            const left = view.querySelectorAll('.histitem').length;
            if (!left) renderHistory();
          }, 180);
        }
        toast('已删除');
      };
    });

    // 清空全部
    const clr = document.getElementById('histClear');
    if (clr) clr.onclick = () => {
      askConfirm('清空全部观看历史？此操作不可恢复。', () => {
        try { localStorage.removeItem('kanju_progress'); } catch (e) { }
        toast('已清空');
        renderHistory();
      });
    };

    // 点击卡片：从上次位置继续播放
    view.querySelectorAll('[data-hist]').forEach(el => {
      el.onclick = (ev) => {
        if (ev.target.closest('[data-del]')) return;
        const r = rows[Number(el.dataset.hist)];
        if (!r) return;
        try {
          sessionStorage.setItem('kanju_resume_seek', String(r.sec || 0));
          sessionStorage.setItem('kanju_resume_id', r.id);
        } catch (e) { }
      };
    });
  }

  /* ---------------- [NAV-20261210] 顶部搜索 ---------------- */
  (function bindTopSearch() {
    const form = document.getElementById('topSearchForm');
    const input = document.getElementById('topSearchInput');
    if (!form || !input) return;
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const kw = String(input.value || '').trim();
      if (!kw) return;
      input.blur();
      location.hash = '#/search?q=' + encodeURIComponent(kw);
    });
    // 进入搜索页时回填关键词
    window.__fillTopSearch = (kw) => { input.value = kw || ''; };
  })();

  function renderFav() {
    const o = favAll();
    const list = Object.values(o).sort((a, b) => (b.ts || 0) - (a.ts || 0));
    if (!list.length) {
      view.innerHTML = '<div class="pagehead"><h2>我的收藏</h2></div>'
        + '<div class="emptybox">'
        +   '<svg class="eb-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3.6l2.6 5.3 5.9.86-4.25 4.14 1 5.86L12 16.98 6.75 19.76l1-5.86L3.5 9.76l5.9-.86z"></path></svg>'
        +   '<div class="eb-t">还没有收藏</div>'
        +   '<div class="eb-s">进详情页点「收藏」即可<br>收藏只存在本机浏览器，换设备不同步</div>'
        + '</div>';
      return;
    }
    view.innerHTML = '<div class="pagehead"><h2>我的收藏</h2>'
      + '<span class="pagehead-sub">' + list.length + ' 部</span></div>'
      + '<div class="grid">' + list.map(c => {
          return '<div class="card favcard" data-id="' + esc(c.id) + '">'
            + '<div class="pic">'
            +   (c.pic ? '<img src="' + esc(c.pic) + '" alt="' + esc(c.title) + '" ' + posterAttrs(c.pic, false) + '>' : '')
            +   '<button class="favdel" data-del="' + esc(c.id) + '" title="取消收藏" aria-label="取消收藏">×</button>'
            + '</div>'
            + '<div class="meta">'
            +   '<div class="tt">' + esc(c.title) + '</div>'
            +   '<div class="st">' + esc([c.year, c.area, c.remarks].filter(Boolean).join(' · ')) + '</div>'
            + '</div></div>';
        }).join('') + '</div>'
      + '<div class="eptip">共 ' + list.length + ' 部 · 点击进入详情 · 右上角 × 取消收藏</div>';

    view.querySelectorAll('.favcard').forEach(el => {
      el.onclick = (ev) => {
        if (ev.target.closest('[data-del]')) return;   // 点删除不跳转
        location.hash = '#/movie/' + encodeURIComponent(el.dataset.id);
      };
    });
    view.querySelectorAll('[data-del]').forEach(btn => {
      btn.onclick = (ev) => {
        ev.stopPropagation();
        const id = btn.dataset.del;
        const o2 = favAll();
        delete o2[id];
        favSave(o2);
        toast('已取消收藏');
        renderFav();
      };
    });
  }

  function bindFavBtn(m, id) {
    const btn = document.getElementById('favBtn');
    if (!btn) return;
    btn.onclick = () => {
      const on = favToggle(m, id);
      btn.classList.toggle('on', on);
      btn.innerHTML = on ? '★ 已收藏' : '☆ 收藏';
    };
  }

  /* ---------------- 详情 + 播放 ---------------- */
  async function renderMovie(id) {
    CUR_MODE = 'movie';   // [DOM-SWITCH-20261204] 离开播放页
    view.innerHTML = skeleton(6);
    CUR_MOVIE_ID = id;
    const d = await api('/api/movie/' + encodeURIComponent(id));
    // [NULL-GUARD-20261208] 三重校验：请求成功、ok 为真、movie 对象存在
    if (!d || !d.ok || !d.movie) {
      view.innerHTML = `<div class="empty">详情加载失败：${esc((d && (d.message || d.code)) || '数据为空')}</div>`;
      return;
    }
    const m = d.movie;
    view.innerHTML = `
      <div class="detail">
        <div class="poster">${posterOk(m.poster) ? `<img src="${esc(m.poster)}" alt="${esc(m.title || '')}" ${posterAttrs(m.poster, false)}>` : ''}</div>
        <div>
          <h1>${esc(m.title)}</h1>
          <div class="facts">
            ${m.year ? `<span>${m.year}</span>` : ''}
            ${m.area ? `<span>${esc(m.area)}</span>` : ''}
            ${m.kind ? `<span>${esc(kindLabel(m.kind))}</span>` : ''}
            <span>${esc(m.progressText || '')}</span>
          </div>
          <div class="facts" style="margin-top:6px">
            ${(m.genres || []).slice(0, 5).map(g => `<span>${esc(g)}</span>`).join('')}
          </div>
          <div style="margin-top:10px">
            <button id="favBtn" class="favbtn">${favHas(id) ? '★ 已收藏' : '☆ 收藏'}</button>
          </div>
        </div>
      </div>
      ${m.description ? `<p class="desc">${esc(m.description)}</p>` : ''}
      <h2 class="sec">选集 <small>${esc(m.progressText || '')}</small></h2>
      <div id="epsWrap">${epsHtml(d.episodes, m.title, 0, watchEpOf(id))}</div>`;
    bindEps(d.episodes, m.title, watchEpOf(id));
    bindFavBtn(m, id);
  }

  /**
   * 选集分页。上游 /v1/catalog/{id}/episodes 的标准页大小就是 48（不带 limit 时
   * 也只回 48 条），本地照抄这个粒度：一屏最多 48 集 + 页码条，避免 197 集铺满整页。
   */
  const EP_PAGE = 48;
  /** 取某部片「正在看」的集号（用于详情页高亮），没有进度或已看完返回 null */
  function watchEpOf(movieId) {
    const p = progGet(movieId);
    if (!p || !progResumable(p)) return null;
    return p.epNum || null;
  }

  function epsHtml(all, title, page, activeN) {
    const total = all.length;
    const pages = Math.max(1, Math.ceil(total / EP_PAGE));
    const cur = Math.min(Math.max(page, 0), pages - 1);
    const slice = all.slice(cur * EP_PAGE, cur * EP_PAGE + EP_PAGE);
    // [PROGRESS-UI-20261204] 正在看的那一集加标记，方便用户一眼看到停在哪
    const _wp = progGet(CUR_MOVIE_ID);
    const watchN = (_wp && progResumable(_wp)) ? _wp.epNum : null;
    const nav = pages > 1
      ? `<div class="epnav">${
          Array.from({ length: pages }, (_, i) => {
            const a = i * EP_PAGE + 1, b = Math.min(total, (i + 1) * EP_PAGE);
            return `<button class="epg ${i === cur ? 'on' : ''}" data-page="${i}">${a}-${b}</button>`;
          }).join('')
        }</div>`
      : '';
    return nav + `<div class="eps" id="eps">${slice.map(e =>
      `<div class="ep${Number(e.number) === Number(activeN) ? ' on' : ''}${Number(e.number) === Number(watchN) ? ' watching' : ''}" data-n="${e.number}">${esc(e.title || '第' + e.number + '集')}${Number(e.number) === Number(watchN) ? '<i class="ep-prog"></i>' : ''}</div>`).join('')}</div>`
      + `<div class="eptip">共 ${total} 集${pages > 1 ? `，分 ${pages} 页` : ''} · 点击剧集进入播放页</div>`;
  }

  function bindEps(all, title, activeN) {
    const wrap = document.getElementById('epsWrap');
    if (!wrap) return;
    const repaint = page => {
      wrap.innerHTML = epsHtml(all, title, page, activeN);
      bindEps(all, title, activeN);
    };
    wrap.querySelectorAll('.epg').forEach(b => b.onclick = () => {
      repaint(Number(b.dataset.page));
      wrap.scrollIntoView({ block: 'nearest' });
    });
    wrap.querySelectorAll('.ep').forEach(el => el.onclick = () => {
      const n = Number(el.dataset.n);
      // [DOM-SWITCH-20261204] 已在播放页时，点选集直接在原地切，不重建整页。
      // 用户反馈：「切换集数页面像重新刷新一次，画面框直接播那一集不就好了」。
      // 原因：以前一律改 location.hash → 触发 hashchange → route() 整个重建 view，
      // 播放器被销毁重建，看起来就是刷新了一次页面。
      if (CUR_MODE === 'play' && typeof switchEpisodeInPlace === 'function') {
        switchEpisodeInPlace(n);
        return;
      }
      location.hash = '#/play/' + encodeURIComponent(CUR_MOVIE_ID) + '/' + n;
    });
  }

  /**
   * [DOM-SWITCH-20261204] 播放页内原地切集：
   * 只更新顶栏标题/上一集下一集链接、高亮选中态、重挂播放器与线路列表，
   * 不动页面骨架，也不触发 hashchange 重新路由。
   */
  async function switchEpisodeInPlace(n) {
    const id = CUR_MOVIE_ID;
    if (!id) return;
    // [PROGRESS-FIX2-20261204] 切集前先结算当前集的播放位置，
    // 否则这一集看了一半的位置会丢。
    try {
      const curVideo = document.querySelector('#player video');
      if (curVideo && curVideo.__kjProgress) curVideo.__kjProgress.flush();
    } catch (e) { }
    const d = await api('/api/movie/' + encodeURIComponent(id)).catch(() => null);
    if (!d || !d.ok) { toast('选集加载失败'); return; }
    const all = d.episodes || [];
    const cur = all.find(e => Number(e.number) === Number(n)) || all[0];
    if (!cur) return;
    const idx = all.findIndex(e => Number(e.number) === Number(cur.number));
    const prev = idx > 0 ? all[idx - 1] : null;
    const next = idx < all.length - 1 ? all[idx + 1] : null;

    // 顶栏：只改文本与链接，不重建
    const pep = document.querySelector('.playbar .pep');
    if (pep) pep.textContent = cur.title || ('第' + cur.number + '集');
    const pnav = document.querySelector('.playbar .pnav');
    if (pnav) {
      pnav.innerHTML =
        (prev ? `<a href="#/play/${encodeURIComponent(id)}/${prev.number}" data-ep="${prev.number}">上一集</a>` : '<i>上一集</i>') +
        ' ' +
        (next ? `<a href="#/play/${encodeURIComponent(id)}/${next.number}" data-ep="${next.number}">下一集</a>` : '<i>下一集</i>');
      pnav.querySelectorAll('a[data-ep]').forEach(a => a.onclick = (ev) => {
        ev.preventDefault();
        switchEpisodeInPlace(Number(a.dataset.ep));
      });
    }

    // 选集区：重画（保持分页位置）
    // [NULL-GUARD-20261208] d.ok 为 true 不代表 d.movie 一定存在
    // （超时/上游异常时可能返回 ok:true 但 movie 为空），这里加保护避免
    // "Cannot read properties of null (reading 'id')" 之类崩溃。
    const movieTitle = (d.movie && d.movie.title) || CUR.title || '';
    const wrap = document.getElementById('epsWrap');
    if (wrap) {
      wrap.innerHTML = epsHtml(all, movieTitle, Math.floor(idx / EP_PAGE), cur.number);
      bindEps(all, movieTitle, cur.number);
    }

    // 播放器：只换视频，不动外层容器
    const player = document.getElementById('player');
    // [PROGRESS-FIX3-20261204] 必须在 innerHTML 清空之前结算旧 video 的进度并解绑。
    // 放到 mountPlayer 里查不到（那时 box 已被清空，旧 video 已从 DOM 移除），
    // 导致旧 video 的 pause/timeupdate 残留监听把 0 秒写进新集（实测第2集反复被写成 0）。
    try {
      const oldVideo = player && player.querySelector('video');
      if (oldVideo && oldVideo.__kjProgress) {
        oldVideo.__kjProgress.flush();
        oldVideo.__kjProgress.detach();
      }
    } catch (e) { }
    if (player) player.innerHTML = '<span style="color:#666">线路解析中…</span>';
    const linesBox = document.getElementById('lines');
    if (linesBox) linesBox.innerHTML = '<div class="line"><i class="dot wait"></i><span class="nm">正在探测官方源</span></div>';

    // 静默同步地址栏（replaceState 不触发 hashchange，不重刷）
    try { history.replaceState(null, '', '#/play/' + encodeURIComponent(id) + '/' + n); } catch (e) { }

    await playEpisode(cur.token, movieTitle, Number(cur.number), null, { poster: CUR.poster || null });
  }

  let CUR_MOVIE_ID = '';

  let CUR = { token: null, title: '', ep: 0, provider: null, mode: 'native', cmsPick: null };
  // [DOM-SWITCH-20261204] 当前路由模式：'play' 表示在播放页，选集可原地切换
  let CUR_MODE = '';

  function lineStatus(x) {
    if (x.ok === false) return 'fail';
    // HEVC 线路：后端只能告诉我们「编码是 hevc」，但能否解码取决于本机。
    // 安卓 WebView / Safari / 装了 HEVC 扩展的 Edge 都能解，不能一刀切判 fail。
    const isHevc = /hevc|hvc1|hev1|h\.?265/i.test(String(x.codecs || ''));
    if (isHevc) return hevcSupported() ? 'ok' : 'fail';
    if (x.playable === true) return 'ok';
    if (x.playable === null || x.playable === undefined) return 'warn';
    return 'fail';
  }

  // ── HEVC 解码能力探测（全局缓存）──────────────────────────────
  // 裸 codec 串 "hvc1" 在所有 Chrome 系（含安卓 WebView）都不是合法参数，
  // canPlayType 恒返回 ""，必须用带 profile/level 的完整串，并同时查 MediaSource。
  let _hevcOk = null;
  function hevcSupported() {
    if (_hevcOk !== null) return _hevcOk;
    const probes = [
      'video/mp4; codecs="hvc1.1.6.L150.B0"',
      'video/mp4; codecs="hvc1.1.6.L120.90"',
      'video/mp4; codecs="hev1.1.6.L150.B0"',
      'video/mp4; codecs="hev1.1.6.L120.90"',
      'video/mp4; codecs="hvc1.2.4.L123.B0"',
    ];
    let ok = false;
    try {
      const v = document.createElement('video');
      ok = probes.some(c =>
        v.canPlayType(c) !== '' ||
        (window.MediaSource && MediaSource.isTypeSupported && MediaSource.isTypeSupported(c))
      );
    } catch (e) { ok = false; }
    _hevcOk = ok;
    return ok;
  }

  // 官方源（isOfficial=true）才算「原生源」，采集站一律归 CMS 模式。
  // 【自动跟随上游】判据完全交给上游的 isOfficial 字段，不做 provider 名字匹配：
  // 上游新增 bytevod-xxx / kuaishou / mgtv 等任何官方线，只要它标了 isOfficial，
  // 这里下一轮请求就会自动出现，无需改代码。
  // 旧接口没返回 isOfficial 时，才退回到 label 里是否含「官方」的弱兜底。
  function nativeOnly(d) {
    const all = d.allLines || [];
    const off = all.filter(x => x.isOfficial === true);
    if (off.length) return off;
    // 弱兜底：上游标签普遍形如「1080P-官方S」「AI 4K-官方A」，含「官方」即视为原生源
    const byLabel = all.filter(x => /官方/.test(String(x.label || x.sourceLabel || '')));
    if (byLabel.length) return byLabel;
    // 最后兜底：provider 前缀（仅当上游两个字段都没给）
    const OFFICIAL = /^(bytevod-|official-|bytedance$|dong$)/;
    return all.filter(x => OFFICIAL.test(String(x.provider || '')));
  }

  function renderLineList(d) {
    const box = document.getElementById('lines');
    if (!box) return;
    // 只渲染官方源；采集站不在原生模式里出现
    const list = nativeOnly(d);
    const tried = d.lines || [];
    const byProv = {};
    for (const t of tried) byProv[t.provider] = t;

    const items = list.map(a => {
      const t = byProv[a.provider] || null;
      return {
        provider: a.provider, label: a.label || a.provider, isOfficial: true,
        ok: t ? t.ok : null, playable: t ? t.playable : null, codecs: t ? t.codecs : null,
        latency: t ? t.latency : null, error: t ? t.error : null, probed: !!t,
      };
    });
    const rank = { ok: 0, warn: 1, fail: 2 };
    // 排序：状态（可播 → 待确认 → 失败）→ **分辨率优先** → 延迟。
    // 之前第二关键字是延迟，导致 hls.js 能解的 4K/HEVC 线路（lineStatus 判 ok，
    // 但它们的延迟是缓存值 0ms）被顶到 2~3 位，用户看到「4K 跑到前面去了」。
    // 上游的线路面板是按 provider 原始顺序排的，这里至少保证 1080P 在 4K 之前，
    // 4K 想用往下翻一格即可。
    const resRank = (x) => {
      const s = String(x.label || '');
      if (/AI\s*4K/i.test(s)) return 4;
      if (/4K/i.test(s)) return 3;
      if (/1080/i.test(s)) return 2;
      if (/720/i.test(s)) return 1;
      return 0;
    };
    items.sort((a, b) => {
      const ra = rank[lineStatus(a)] ?? 3, rb = rank[lineStatus(b)] ?? 3;
      if (ra !== rb) return ra - rb;
      const qa = resRank(a), qb = resRank(b);
      if (qa !== qb) return qa - qb;
      return (a.latency || 99999) - (b.latency || 99999);
    });

    const okN = items.filter(x => lineStatus(x) === 'ok').length;
    // 待确认数：探测还没回来（playable 为 null/undefined）或编码未知的线路。
    // 只报「可播 N 条」会让用户以为线路真的只剩几条，必须把待确认一并显示。
    const pendN = items.filter(x => lineStatus(x) === 'warn').length;
    const pendTxt = pendN ? ` · 待确认 <b style="color:var(--warn)">${pendN}</b> 条` : '';
    const head = `<div class="lnhead"><span>官方源 <b>${items.length}</b> 条 · 可播 <b style="color:var(--ok)">${okN}</b> 条${pendTxt}${d.early ? ' · <span style="color:var(--warn)">已快速返回，其余后台探测中</span>' : ''}</span></div>` +
      // 采集源默认不测（省首屏时间）。这里明说一句，免得用户误以为「只剩这几条」。
      (d.canTryNative ? `<div class="lnnote" style="margin-top:2px"><i class="dot wait"></i>采集源 ${d.deferredCount} 条未探测 · 官方源全部失效时才会提示启用</div>` : '');
    const chips = items.map(x => {
      const st = lineStatus(x);
      const on = x.provider === CUR.provider;
      const tip = (x.error ? esc(x.error) : (x.codecs || '')) || '';
      const ms = x.latency != null && st !== 'fail' ? `<em>${x.latency}ms</em>` : '';
      return `<button class="lnchip ${st} ${on ? 'on' : ''}" data-prov="${esc(x.provider)}" title="${tip}" ${st === 'fail' ? 'disabled' : ''}>${esc(x.label)}${ms}</button>`;
    }).join('');
    box.innerHTML = head + `<div class="lngrid">${chips}</div>
      <div class="lntip">点击切换原生源 · <span class="d ok"></span>可播 <span class="d warn"></span>待确认 <span class="d fail"></span>失败</div>`;

    box.querySelectorAll('.lnchip').forEach(btn => {
      btn.onclick = () => {
        if (btn.disabled) return;
        // 复用全局缓存的 HEVC 能力，不重复探测
        const item = items.find(i => i.provider === btn.dataset.prov);
        if (item && /hevc|h265|h\.265/i.test(String(item.codecs || '')) && !hevcSupported()) {
          toast('该线路是 HEVC(H.265) 编码，当前浏览器可能不支持硬解；建议选择 1080P 线路。', 3500);
          return;
        }
        CUR.provider = btn.dataset.prov;
        playEpisode(CUR.token, CUR.title, CUR.ep, CUR.provider);
      };
    });
  }

  // ── CMS 模式（采集站源）────────────────────────────────────────
  // 只在官方源全挂、且用户点「进入 CMS 模式」后才出现。独立于原生源列表。
  function renderCmsList(list, hint) {
    const box = document.getElementById('lines');
    if (!box) return;
    const items = (list || []).map(x => ({
      key: x.source + '|' + x.vod_id,
      label: (x.name || x.source) + (x.title && x.title !== CUR.title ? ' · ' + x.title : ''),
      episodes: x.episodes || 0,
      source: x.source, vod_id: x.vod_id, title: x.title,
    }));
    const head = `<div class="lnhead"><span class="cmstag">CMS 模式</span> 备用源 <b>${items.length}</b> 条${hint ? ' · <span style="color:var(--warn)">' + esc(hint) + '</span>' : ''}</div>`;
    const chips = items.map(x => {
      const on = CUR.cmsPick && CUR.cmsPick === x.key;
      return `<button class="lnchip cms ${on ? 'on' : ''}" data-key="${esc(x.key)}" data-src="${esc(x.source)}" data-vid="${esc(String(x.vod_id))}" title="${esc(x.title || '')}">${esc(x.label)}${x.episodes ? `<em>${x.episodes}集</em>` : ''}</button>`;
    }).join('') || '<div class="lnnote"><i class="dot fail"></i>该剧在所有采集站都没有可用源</div>';
    box.innerHTML = head + `<div class="lngrid">${chips}</div>
      <div class="lntip"><button class="lnback" id="backNative">← 返回原生源</button></div>`;

    box.querySelectorAll('.lnchip.cms').forEach(btn => {
      btn.onclick = async () => {
        CUR.cmsPick = btn.dataset.key;
        box.querySelectorAll('.lnchip.cms').forEach(c => c.classList.toggle('on', c === btn));
        await playCms(btn.dataset.src, btn.dataset.vid);
      };
    });
    const back = document.getElementById('backNative');
    if (back) back.onclick = () => { CUR.mode = 'native'; CUR.cmsPick = null; playEpisode(CUR.token, CUR.title, CUR.ep, null); };
  }

  async function playCms(source, vodId) {
    const player = document.getElementById('player');
    player.innerHTML = '<span style="color:var(--warn);font-size:13px">正在拉取 CMS 片源…</span>';
    const q = `?id=${encodeURIComponent(vodId)}&source=${encodeURIComponent(source)}&ep=${CUR.ep || 1}`;
    const d = await api(`/api/cms/play${q}`);
    if (d.ok && d.url) {
      mountPlayer({ url: d.url, type: d.kind === 'hls' ? 'mpegurl' : 'mp4', label: (d.name || source) }, player);
      return;
    }
    player.innerHTML = `<span style="color:var(--red);font-size:13px">该 CMS 源不可用${d.reason ? '（' + esc(d.reason) + '）' : ''}</span>`;
  }

  // ── 方案 B：官方源全挂但当前仍能播（正在用采集源）──
  // 用户要求「官方源挂了要问一声」，但不能因为问一句就把正在看的画面掐掉，
  // 所以这里只在右侧线路面板底部插一条询问条，播放器完全不动。
  function askCmsWhilePlaying(d) {
    const box = document.getElementById('lines');
    if (!box) return;
    const old = box.querySelector('#cmsAskBar');
    if (old) old.remove();                    // 同一集重复请求时只留最新一条
    const p = d.cmsProbe;
    const cur = esc(d.label || d.provider || '采集源');

    let found = '';
    if (p && p.matched) {
      const epTxt = p.episodeCount ? ` · 共 ${p.episodeCount} 集` : '';
      const playTxt = p.play ? '首集已探测可播' : '需进入后手动选线路';
      found = `<div class="lnnote" style="margin-top:4px"><i class="dot ok"></i>采集中有同一部片：<b>${esc(p.name || d.title || '')}</b>${esc(epTxt)} · ${esc(playTxt)}</div>`;
    } else if (p && p.matched === false && p.tried) {
      found = `<div class="lnnote" style="margin-top:4px"><i class="dot fail"></i>采集中未搜到同名影片（已检索 ${p.tried} 条）</div>`;
    } else if (p && p.error) {
      found = `<div class="lnnote" style="margin-top:4px"><i class="dot fail"></i>采集站预检失败：${esc(p.error)}</div>`;
    }

    // [NO-ALT-20261216] 换源候选按钮已移除
    const others = [];
    const altBtns = '';

    const bar = document.createElement('div');
    bar.id = 'cmsAskBar';
    bar.className = 'lnnote';
    bar.style.cssText = 'margin-top:10px;padding:8px;border-left:3px solid var(--warn)';
    bar.innerHTML =
      `<div><i class="dot warn"></i><b>官方源全部失效</b>，当前在用 <b>${cur}</b> 播放</div>` +
      found +
      `<div class="lnact" style="margin-top:6px">` +
      `<button id="askGoCms">切换到采集源</button>` +
      `<button id="askStay" style="margin-left:6px">继续看现在的</button>` +
      altBtns +
      `</div>`;
    box.appendChild(bar);

    const go = bar.querySelector('#askGoCms');
    // 只有用户点这一下才真的切换 —— 切到预检命中的那一集/那一条
    if (go) go.onclick = () => openCms(d.title || CUR.title);
    const stay = bar.querySelector('#askStay');
    if (stay) stay.onclick = () => bar.remove();
  }

  // 官方源全挂 -> 问用户是否进 CMS 模式（绝不自动跳）
  async function askCms(d) {
    const box = document.getElementById('lines');
    if (!box) return;
    const n = nativeOnly(d).length;
    const head = `<div class="lnhead">官方源 <b>${n}</b> 条 · <span style="color:var(--red)">全部不可用</span></div>`;
    const note = `<div class="lnnote"><i class="dot fail"></i>原生源失效</div>`;

    // 关键分支：默认只探官方源，采集源一条都没测过。
    // 这时候真正该问的是「要不要启用采集源」，而不是直接把人塞进 CMS 站点。
    const canNative = d.canTryNative && d.deferredCount > 0;
    const nativeLine = canNative
      ? `<div class="lnnote" style="margin-top:6px"><i class="dot wait"></i>还有 <b>${d.deferredCount}</b> 条采集源未探测（按设定，官方源失败后才启用）</div>`
      : '';

    const p = d.cmsProbe;
    if (p && p.matched) {
      const epTxt = p.episodeCount ? ` · 共 ${p.episodeCount} 集` : '';
      const playTxt = p.play ? '首个线路已探测可播' : '线路需进入后手动选';
      const others = [];
      const altBtns = '';
      box.innerHTML = head + note + nativeLine +
        `<div class="lnnote" style="margin-top:8px"><i class="dot ok"></i>采集中找到同一部片：<b>${esc(p.name || d.title || '')}</b>${esc(epTxt)} · ${esc(playTxt)}</div>
         <div class="lnact">
           ${canNative ? '<button id="tryNative">启用采集源（本片内）</button>' : ''}
           <button id="goCms" style="${canNative ? 'margin-left:6px' : ''}">切到采集站播放</button>
           <button id="stayNative" style="margin-left:6px">取消</button>
           ${altBtns}
         </div>`;
      bindAsk(d, box, others, canNative);
      return;
    }

    // 预检没找到（或预检失败）：保持商量式询问，绝不擅自跳转
    let probeLine = '';
    if (p && p.matched === false && p.tried) probeLine = `<div class="lnnote"><i class="dot fail"></i>采集中未搜到同名影片（已检索 ${p.tried} 条结果）</div>`;
    else if (p && p.error) probeLine = `<div class="lnnote"><i class="dot fail"></i>采集站预检失败：${esc(p.error)}</div>`;
    box.innerHTML = head + note + nativeLine + probeLine +
      `<div class="lnact">
         ${canNative ? '<button id="tryNative">启用采集源（本片内）</button>' : ''}
         <button id="goCms" style="${canNative ? 'margin-left:6px' : ''}">进入 CMS 模式（采集站备用源）</button>
       </div>`;
    bindAsk(d, box, [], canNative);
  }

  // 统一绑定询问面板上的按钮：
  //  · tryNative —— 用户确认后才带 ?cms=1 重新探测采集源（这是唯一会去测采集源的地方）
  //  · goCms     —— 跳到 CMS 站点页
  //  · stayNative—— 直接收起提示
  function bindAsk(d, box, others, canNative) {
    const tryBtn = box.querySelector('#tryNative');
    if (tryBtn) {
      tryBtn.onclick = () => {
        tryBtn.disabled = true;
        tryBtn.textContent = '探测中…';
        // 关键：这里是用户点了确认，才允许后端去动采集源
        playEpisode(CUR.token, d.title || CUR.title, CUR.ep || 1, null, { cms: true });
      };
    }
    const go = box.querySelector('#goCms');
    if (go) go.onclick = () => openCms(d.title || CUR.title);
    const stay = box.querySelector('#stayNative');
    if (stay) stay.onclick = () => {
      const b = box.querySelector('.lnact'); if (b) b.remove();
    };
  }

  // 后台探测补全：d.early 时其余线路还在测，过几秒再取一次列表。
  // 只刷新线路面板，绝不再 mountPlayer（否则会把用户正在看的画面打断）。
  let _lineTimer = null;
  function refreshLinesAfterProbe(token, title, epNum) {
    if (_lineTimer) clearTimeout(_lineTimer);
    let tries = 0;
    const tick = async () => {
      tries++;
      if (CUR.token !== token) return;                    // 已切剧/换集，放弃
      const d = await api(`/api/play/${encodeURIComponent(token)}?title=${encodeURIComponent(title)}&ep=${epNum}&mid=${encodeURIComponent(CUR_MOVIE_ID)}`).catch(() => null);
      if (!d || !d.ok) return;
      if (CUR.token === token) renderLineList(d);         // 只重画列表
      // 还有待确认的线就继续追，最多 6 次（约 18 秒）
      const pending = (d.lines || []).some(x => x.playable === null || x.playable === undefined);
      if ((d.early || pending) && tries < 6) _lineTimer = setTimeout(tick, 3000);
    };
    _lineTimer = setTimeout(tick, 3000);
  }

  async function openCms(title) {
    const box = document.getElementById('lines');
    if (!box) return;
    CUR.mode = 'cms';
    box.innerHTML = '<div class="lnhead">CMS 模式 · 正在检索采集站…</div>';
    const d = await api(`/api/cms/sources?title=${encodeURIComponent(title)}&ep=${CUR.ep || 1}&pages=3`);
    if (!d.ok) { box.innerHTML = '<div class="lnnote"><i class="dot fail"></i>CMS 检索失败</div>'; return; }
    renderCmsList(d.items, d.count ? null : '未找到该剧的采集站源');
  }

  async function playEpisode(token, title, epNum, provider, opts) {
    const wantCms = !!(opts && opts.cms);
    const player = document.getElementById('player');
    const linesBox = document.getElementById('lines');
    CUR.token = token; CUR.title = title; CUR.ep = epNum; CUR.provider = provider || null;
    if (opts && opts.poster) CUR.poster = opts.poster;   // [HISTORY-POSTER-20261210]
    if (!provider) {
      player.innerHTML = '<span style="color:var(--warn);font-size:13px">线路解析中…</span>';
      // 默认只探官方源，采集源要等用户确认后才去测，所以文案要如实说明
      linesBox.innerHTML = '<div class="line"><i class="dot wait"></i><span class="nm">' +
        (wantCms ? '正在探测官方源与采集源' : '正在探测官方源（采集源待确认）') + '</span></div>';
    } else {
      // 切线路时不清空播放器：保持当前画面，只在列表上标「切换中」
      const cur = linesBox.querySelector('.lnchip.on');
      if (cur) cur.classList.add('switching');
    }
    const q = `?title=${encodeURIComponent(title)}&ep=${epNum}`
      + (provider ? `&provider=${encodeURIComponent(provider)}` : '')
      + (wantCms ? '&cms=1' : '');
    // [NO-CACHE-PLAY-20261214] 每次点进播放页都带时间戳，绕过 playCache，确保拿到最新凭证
    const d = await api(`/api/play/${encodeURIComponent(token)}${q}&mid=${encodeURIComponent(CUR_MOVIE_ID)}&_t=${Date.now()}`);

    if (d.ok) {
      CUR.provider = d.provider;
      mountPlayer({ url: pickSrc(d), type: d.kind === 'hls' ? 'mpegurl' : 'mp4', label: d.label, probe: d.probe }, player);
      CUR.mode = 'native';
      renderLineList(d);
      // ── 方案 B：官方源全挂也询问（不打断播放）──
      // 此时画面已在播采集源，只是官方源一条都没成功。按用户要求必须问一声，
      // 但默认保留当前画面 —— 用户点「切换」才跳采集站，点「留在本页」就收起提示。
      if (d.officialAllFailed) askCmsWhilePlaying(d);
      // 后端为抢首屏会在第一条确认可播时提前返回（d.early=true），此时其余线路仍在后台探测。
      // 稍后再拉一次列表，把「待确认」更新成真实结论，否则用户永远只看到那 2-3 条。
      if (d.early) refreshLinesAfterProbe(token, title, epNum);
      return;
    }
    // 手动指定的线路自己挂了：如实报错，保持当前线路不变（绝不悄悄换线）
    if (d.locked) {
      const boxes = [...linesBox.querySelectorAll('.lnchip')];
      for (const c of boxes) c.classList.remove('switching');
      const t = (d.tried || [])[0] || {};
      const why = t.error || d.reason || '不可用';
      // 只标红这一条，不动其它线路和正在播的画面
      const bad = boxes.find(c => c.dataset.prov === (t.provider || d.provider));
      if (bad) { bad.classList.remove('on', 'ok', 'warn'); bad.classList.add('fail'); bad.disabled = true; }
      const tip = linesBox.querySelector('.lnnote') || document.createElement('div');
      tip.className = 'lnnote';
      tip.innerHTML = `<i class="dot fail"></i>线路 <b>${esc(t.label || d.provider || '')}</b> 不可用：${esc(why)}（画面保持原线路）`;
      linesBox.appendChild(tip);
      return;
    }
    // 官方源全挂：出原生源清单 + 询问是否进 CMS 模式（不自动跳）
    if (d.nativeExhausted) {
      player.innerHTML = '<span style="color:var(--red);font-size:13px">原生源全部不可用</span>';
      await askCms(d);
      return;
    }
    player.innerHTML = '<span style="color:var(--red);font-size:13px">全部线路不可用</span>';
    linesBox.innerHTML = `<div class="line"><i class="dot fail"></i><span class="nm">${esc((d.tried || []).map(t => t.provider + ':' + t.error).join(' | ') || '解析失败')}</span></div>`;
  }

  // ── 播放地址选择：直连优先，中继兜底 ──
  // 后端 /api/play 已经算好 direct 字段（探测了 CORS / 跳转 / 伪装分片）：
  //   direct:true  → d.url 可直接给浏览器拉，字节不经过本站
  //   direct:false → 必须走 d.relayUrl（伪装分片剥头 / 无 CORS / 有跳转）
  // 之前这里写死 `d.relayUrl || d.url`，等于把后端辛苦判定的结果整个丢掉，
  // 所有线路一律走中继 —— 这是「看电视仍在消耗服务器流量」的直接原因。
  function pickSrc(d) {
    if (!d) return '';
    if (d.direct === true && d.url) return d.url;
    return d.relayUrl || d.url || '';
  }

  /**
   * [CAST-20261206] 投屏。
   * 方案：
   *   ① Remote Playback API（Chrome/Edge/安卓 WebView）—— video.remote.prompt()
   *      由浏览器自己列设备，用户选一个电视即可，视频流由电视直接拉取。
   *   ② iOS Safari 的 AirPlay 用原生控制条上的图标，这里给个提示。
   *   ③ 都不支持时给出明确文案，不假装成功。
   * 注意：投屏要求媒体地址可被电视访问。中继地址 /relay/... 是本站同源，
   *      电视能访问到公网 IP 即可；直连地址要求 CDN 允许电视 UA 访问。
   */
  /* ══════════ [TV-CAST-20261208] 投屏 ══════════
     协议：上游 kanju tv-cast
       ① POST /api/cast/pair  （我们后端转发，用游客账号）
          → { token, device }
       ② 浏览器直连 wss://kanju.ai/v1/tv-cast/ws（实测不校验 Origin/Cookie）
       ③ controller.hello → controller.ready
       ④ controller.cast_intent { variant_id, episode, line }
     视频流量走电视 → 上游 CDN，不经过我们服务器。
  */
  const CAST_UP_WS = 'wss://kanju.ai/v1/tv-cast/ws';
  const CAST_SID_KEY = 'kanju_cast_sid';
  const CAST_TOKEN_KEY = 'kanju_cast_token';

  function castSid() {
    try {
      let v = localStorage.getItem(CAST_SID_KEY);
      if (!v) {
        v = 'web_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
        localStorage.setItem(CAST_SID_KEY, v);
      }
      return v;
    } catch (e) { return 'web_' + Date.now(); }
  }

  /** 输入配对码 → 换 controller_session_token */
  async function castPair(code) {
    const d = await api('/api/cast/pair', { post: { code, sessionId: castSid() } });
    if (d.ok && d.token) {
      try { localStorage.setItem(CAST_TOKEN_KEY, d.token); } catch (e) { }
    }
    return d;
  }

  /** 投屏 WS 客户端 */
  function createCastSocket(token, cb) {
    const ws = new WebSocket(CAST_UP_WS);
    let seq = 0;
    let hb = null;
    let lastPong = Date.now();
    const nextSeq = () => (seq = (seq % 2147483647) + 1);
    const send = (o) => { try { ws.send(JSON.stringify(o)); } catch (e) { } };

    ws.onopen = () => { cb.onOpen && cb.onOpen(); };
    ws.onerror = () => { cb.onError && cb.onError('投屏连接失败'); };
    ws.onclose = () => {
      if (hb) clearInterval(hb);
      cb.onClose && cb.onClose();
    };
    ws.onmessage = (ev) => {
      let m; try { m = JSON.parse(ev.data); } catch { return; }
      if (m.type === 'server.hello') {
        send({ type: 'controller.hello', controller_session_token: token });
        const iv = Math.max(8000, Math.min(Number(m.heartbeat_interval_ms) || 15000, 25000));
        lastPong = Date.now();
        if (hb) clearInterval(hb);
        hb = setInterval(() => {
          if (ws.readyState !== 1) return;
          if (Date.now() - lastPong > iv * 3.5) { try { ws.close(); } catch (e) { } return; }
          send({ type: 'ping', ts: Date.now() });
        }, iv);
        return;
      }
      if (m.type === 'pong') { lastPong = Date.now(); return; }
      if (m.type === 'controller.ready') { cb.onReady && cb.onReady(m); return; }
      if (m.type === 'controller.command_accepted') { cb.onAck && cb.onAck(m); return; }
      if (m.type === 'receiver.player_state') { cb.onPlayerState && cb.onPlayerState(m); return; }
      if (m.type === 'receiver.player_ack') { cb.onPlayerAck && cb.onPlayerAck(m); return; }
      if (m.type === 'receiver.connection') { cb.onReceiver && cb.onReceiver(m); return; }
      if (m.type === 'error') { cb.onError && cb.onError(m.message || ('错误 ' + (m.code || ''))); return; }
    };

    return {
      sendCastIntent(payload) {
        const id = 'cast_' + (crypto.randomUUID ? crypto.randomUUID() : Date.now());
        const clean = Object.fromEntries(Object.entries(payload).filter(([, v]) => v != null && v !== ''));
        send({
          type: 'controller.cast_intent',
          request_id: id,
          controller_session_token: token,
          sequence: nextSeq(),
          idempotency_key: 'cast:' + id,
          payload: clean,
        });
        return id;
      },
      close() { if (hb) clearInterval(hb); try { ws.close(); } catch (e) { } },
      get readyState() { return ws.readyState; },
    };
  }

  /** 投屏面板 */
  function openCastPanel() {
    const old = document.getElementById('castPanel');
    if (old) old.remove();

    // [CAST-UI-20261208] 投屏面板：TV版配对（内嵌展开式，不遮挡视频）
    const el = document.createElement('div');
    el.id = 'castPanel';
    el.className = 'cast-inline';
    el.innerHTML = `
      <div class="cast-box">
        <div class="cast-head">
          <span>投屏到电视</span>
          <button class="cast-x" id="castClose">×</button>
        </div>
        <div class="cast-body">

            <div class="cast-sec">
              <div class="cast-sec-hd">
                <span>已绑定电视</span>
                <button class="cast-refresh" id="castRefresh">刷新</button>
              </div>
              <div id="castDevices" class="cast-devices">
                <div class="cast-empty">暂无已绑定电视</div>
              </div>
              <div class="cast-hint">添加设备后，连接成功会自动投送当前播放内容。</div>
            </div>

            <button class="cast-add" id="castAdd">添加设备</button>



            <div class="cast-sec">
              <div class="cast-sec-hd"><span>下载与教程</span></div>
              <div class="cast-dlrow">
                <span class="cast-dlname">下载TV版</span>
                <a class="cast-dlbtn" href="/download/tv.apk" download>下载</a>
                <button class="cast-copy" data-copy="/download/tv.apk">复制地址</button>
              </div>
              <div class="cast-dlrow">
                <span class="cast-dlname">下载野草助手</span>
                <a class="cast-dlbtn" href="https://www.yecao.me/download/" target="_blank" rel="noopener">下载</a>
                <button class="cast-copy" data-copy="https://www.yecao.me/download/">复制地址</button>
              </div>
              <ol class="cast-steps">
                <li>电视安装并打开 TV 版。</li>
                <li>点击添加设备，输入电视上的 6 位配对码。</li>
                <li>连接成功后，网页播放会自动发送到电视。</li>
              </ol>
            </div>


        </div>
      </div>`;
    // [CAST-INLINE-20261208] 插在投屏按钮所在行之后（向下展开）
    const castAnchor = document.getElementById('castBtn');
    if (castAnchor && castAnchor.parentElement) {
      castAnchor.parentElement.after(el);
    } else {
      document.body.appendChild(el);
    }

    // [CAST-CLOSE-20261208] 补回关闭按钮（之前删 Tab 逻辑时被连带删掉，导致 × 点不动）
    const closeBtn = document.getElementById('castClose');
    if (closeBtn) closeBtn.onclick = (ev) => { ev.preventDefault(); ev.stopPropagation(); el.remove(); };
    // 点遮罩空白处也关闭
    el.onclick = (e) => { if (e.target === el) el.remove(); };

    // ── 复制地址 ──
    el.querySelectorAll('.cast-copy').forEach(b => {
      b.onclick = async () => {
        const url = location.origin + b.dataset.copy;
        try {
          await navigator.clipboard.writeText(url);
          const t = b.textContent;
          b.textContent = '已复制';
          setTimeout(() => { b.textContent = t; }, 1500);
        } catch (e) {
          // 老浏览器降级
          const ta = document.createElement('textarea');
          ta.value = url; document.body.appendChild(ta); ta.select();
          try { document.execCommand('copy'); b.textContent = '已复制'; setTimeout(() => { b.textContent = '复制地址'; }, 1500); } catch (e2) { }
          ta.remove();
        }
      };
    });

    // ── 添加设备：弹出独立对话框（学上游）──
    const addBtn = document.getElementById('castAdd');

    const msg = (t, cls) => {
      let m = document.querySelector('.cast-dlg-msg');
      if (!m) return;
      m.textContent = t || '';
      m.className = 'cast-dlg-msg' + (cls ? ' ' + cls : '');
    };

    addBtn.onclick = () => {
      // 如果已有对话框则关闭
      const old = document.querySelector('.cast-dlg-mask');
      if (old) { old.remove(); return; }

      const mask = document.createElement('div');
      mask.className = 'cast-dlg-mask';
      mask.innerHTML = `
        <div class="cast-dlg">
          <div class="cast-dlg-head">
            <div>
              <h3>添加电视设备</h3>
              <p>扫描电视二维码，或输入电视端显示的 6 位配对码。成功后会立即连接并投送当前内容。</p>
            </div>
            <button class="cast-dlg-x" id="castDlgX">\u00d7</button>
          </div>
          <div class="cast-dlg-divider"><span>输入电视上的 6 位配对码</span></div>
          <input class="cast-dlg-input" id="castDlgCode" inputmode="numeric" maxlength="6" placeholder="000 000" autocomplete="off">
          <div class="cast-dlg-msg" id="castDlgMsg"></div>
          <div class="cast-dlg-actions">
            <button class="cast-dlg-cancel" id="castDlgCancel">取消</button>
            <button class="cast-dlg-go" id="castDlgGo">连接并投屏</button>
          </div>
        </div>`;
      document.body.appendChild(mask);

      const close = () => mask.remove();
      mask.addEventListener('click', ev => { if (ev.target === mask) close(); });
      document.getElementById('castDlgX').onclick = close;
      document.getElementById('castDlgCancel').onclick = close;

      const codeInput = document.getElementById('castDlgCode');
      codeInput.focus();

      // [CAST-SCAN-20261208] 扫码：用 qr-scanner 库（学上游）
      // 连接
      const doPair = async () => {
        const code = codeInput.value.replace(/\D/g, '');
        if (code.length !== 6) { msg('请输入 6 位数字配对码', 'err'); return; }
        msg('正在连接…', 'info');
        try {
          const r = await api('/api/cast/pair', { post: { code } });
          if (r && r.ok && r.token) {
            msg('连接成功！正在投送…', 'ok');
            setTimeout(() => { close(); }, 1500);
          } else {
            msg((r && r.message) || '配对失败', 'err');
          }
        } catch (e) {
          msg('网络错误，请重试', 'err');
        }
      };
      document.getElementById('castDlgGo').onclick = doPair;
      codeInput.addEventListener('keydown', ev => { if (ev.key === 'Enter') doPair(); });
    };

    // ── 刷新已绑定设备 ──
    const renderDevices = async () => {
      const box = document.getElementById('castDevices');
      box.innerHTML = '<div class="cast-empty">加载中…</div>';
      try {
        const d = await api('/api/cast/devices');
        const items = (d && d.items) || [];
        if (!items.length) {
          box.innerHTML = '<div class="cast-empty">暂无已绑定电视</div>';
          return;
        }
        box.innerHTML = items.map(x => `
          <div class="cast-dev">
            <span class="cast-dev-name">${esc(x.name || x.device_name || x.id || '电视')}</span>
            <span class="cast-dev-st">${x.online ? '在线' : '离线'}</span>
          </div>`).join('');
      } catch (e) {
        box.innerHTML = '<div class="cast-empty">读取失败</div>';
      }
    };
    document.getElementById('castRefresh').onclick = renderDevices;

    // [CAST-SCAN-20261208] 扫码：上游暂未开放扫码接口，这里给出明确提示而不是假装成功
    const scanBtn = document.getElementById('castScanBtn');
    if (scanBtn) {
      scanBtn.onclick = () => {
        toast('电视端暂不支持扫码，请输入 6 位配对码');
        form.hidden = false;
        setTimeout(() => input.focus(), 60);
      };
    }

    // ── 配对 ──
    const go = async () => {
      const code = (input.value || '').replace(/\D/g, '');
      if (code.length !== 6) { msg('请输入 6 位数字配对码', 'err'); return; }
      btn.disabled = true;
      msg('正在连接电视…');
      const r = await castPair(code);
      if (!r.ok) { btn.disabled = false; msg(r.message || '配对失败', 'err'); return; }
      msg('配对成功，正在建立投屏连接…', 'ok');

      const sock = createCastSocket(r.token, {
        onReady: (m) => {
          btn.disabled = false;
          renderDevices();
          if (m.receiver_online === false) {
            msg('电视已配对，但当前离线，请确认电视 App 正在运行', 'err');
            return;
          }
          msg('已连接，正在投送当前播放内容…', 'ok');
          if (CUR && CUR.token) {
            sock.sendCastIntent({
              variant_id: CUR.token,
              episode: String(CUR.ep || 1),
              line: CUR.provider || undefined,
            });
            toast('已投屏到电视');
          }
        },
        onError: (t) => { btn.disabled = false; msg(t || '连接失败', 'err'); },
        onClose: () => { btn.disabled = false; },
        onAck: () => { msg('电视已开始播放', 'ok'); },
      });
      window.__castSock = sock;
    };

    btn.onclick = go;
    input.onkeydown = (e) => { if (e.key === 'Enter') go(); };

    // 打开时加载设备列表
    renderDevices();
  }

  async function openCast() {
    const v = document.querySelector('#player video');
    if (!v) { toast('播放器还没准备好'); return; }

    // ① Remote Playback API
    if (v.remote && typeof v.remote.prompt === 'function') {
      // 先看有没有可用设备；有就弹选择框
      try {
        if (typeof v.remote.watchAvailability === 'function') {
          // 不阻塞：直接 prompt，浏览器会自己处理无设备的情况
        }
        await v.remote.prompt();
        toast('已连接投屏设备');
        return;
      } catch (e) {
        const msg = String((e && e.message) || e);
        if (/NotAllowedError|cancel|Abort/i.test(msg)) {
          toast('已取消投屏');
        } else if (/NotFoundError|no.*device/i.test(msg)) {
          toast('没有找到可投屏的设备');
        } else if (/NotSupportedError/i.test(msg)) {
          // 落到 ②
        } else {
          toast('投屏失败：' + msg.slice(0, 40));
        }
        // NotSupportedError 时继续尝试 AirPlay
        if (!/NotSupportedError/i.test(msg)) return;
      }
    }

    // ② iOS Safari：提示用户用原生控制条
    const ua = navigator.userAgent || '';
    if (/iPhone|iPad|iPod/i.test(ua)) {
      toast('请点视频控制条上的 AirPlay 图标投屏');
      return;
    }

    // ③ 都不支持
    toast('当前浏览器不支持投屏，请用 Chrome 或电视自带浏览器');
  }

  // [DANMAKU-READONLY-20261212] 原生上游集只读懒加载。
  function attachDanmaku(v, box) {
    const token = CUR.mode === 'cms' ? '' : String(CUR.token || '');
    if (!/^av_[A-Za-z0-9_-]{8,512}$/.test(token)) return;
    const attach = () => {
      if (!v.isConnected || !box.contains(v) || !window.KanjuDanmaku) return;
      try { window.KanjuDanmaku.attach(v, box, token); } catch (_) {}
    };
    if (window.KanjuDanmaku) { attach(); return; }
    let s = document.getElementById('kjDanmakuClient');
    if (s) { s.addEventListener('load', attach, { once: true }); return; }
    s = document.createElement('script'); s.id = 'kjDanmakuClient';
    s.src = '/danmaku-client.js?v=20261213z'; s.onload = attach;
    s.onerror = () => { s.remove(); };
    document.head.appendChild(s);
  }

  // [REFCTRL-20261213] 参照 pages-knaju 的自绘播放器控制层
  function buildRefPlayer(v, box, info) {
    var wrap = box;
    wrap.classList.add('kj-p-wrap');
    var old = wrap.querySelectorAll('.kj-p-gesture,.kj-p-controls,.kj-p-preview');
    for (var oi = 0; oi < old.length; oi++) old[oi].remove();

    var gesture = document.createElement('div');
    gesture.className = 'kj-p-gesture';
    gesture.setAttribute('aria-hidden', 'true');

    var preview = document.createElement('div');
    preview.className = 'kj-p-preview';
    preview.innerHTML = '<strong></strong><span></span>';

    var controls = document.createElement('div');
    controls.className = 'kj-p-controls';
    controls.innerHTML =
      '<div class="kj-p-timeline"><input class="kj-p-seek" type="range" min="0" max="1000" value="0" aria-label="播放进度" disabled>' +
      '<span class="kj-p-time">0:00 / 0:00</span></div>' +
      '<div class="kj-p-row">' +
      '<button type="button" class="kj-p-icon kj-p-play" aria-label="播放" title="播放">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5l12 7-12 7z"/></svg></button>' +
      '<button type="button" class="kj-p-act kj-p-rate" aria-label="播放倍速" title="播放倍速">1x</button>' +
      '<button type="button" class="kj-p-icon kj-p-full" aria-label="全屏" title="全屏">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5"/></svg></button>' +
      '</div>';

    wrap.appendChild(gesture);
    wrap.appendChild(preview);
    wrap.appendChild(controls);

    var play = controls.querySelector('.kj-p-play');
    var seek = controls.querySelector('.kj-p-seek');
    var time = controls.querySelector('.kj-p-time');
    var full = controls.querySelector('.kj-p-full');
    var rate = controls.querySelector('.kj-p-rate');
    var hideTimer, tapTimer, holdTimer;
    var tap = null, press = null, suppressClick = false, hidden = false;
    var RATES = [1, 1.25, 1.5, 2, 0.75];
    var rateIdx = 0;

    function fmt(t) {
      t = Math.max(0, Math.floor(t || 0));
      var m = Math.floor(t / 60), sec = t % 60;
      return m + ':' + (sec < 10 ? '0' : '') + sec;
    }
    function setVisible(on) {
      hidden = !on;
      controls.classList.toggle('kj-p-hidden', !on);
      if (on) scheduleHide();
    }
    function scheduleHide() {
      clearTimeout(hideTimer);
      if (v.paused || press) return;
      hideTimer = setTimeout(function () { setVisible(false); }, 3000);
    }
    function syncPlay() {
      var paused = v.paused || v.ended;
      if (paused) {
        play.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5l12 7-12 7z"/></svg>';
      } else {
        play.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" style="fill:none;stroke:currentColor;stroke-width:2.4;stroke-linecap:round"><path d="M9 5v14m6-14v14"/></svg>';
      }
      var playLabel = paused ? '播放' : '暂停';
      play.title = playLabel;
      play.setAttribute('aria-label', playLabel);
    }
    function syncTime() {
      var d = Number(v.duration), ok = isFinite(d) && d > 0;
      var cur = ok ? Math.min(press && press.target !== undefined ? press.target : v.currentTime, d) : 0;
      seek.disabled = !ok;
      seek.value = ok ? Math.round(cur / d * 1000) : 0;
      var label = fmt(cur) + ' / ' + fmt(ok ? d : 0);
      if (time.textContent !== label) time.textContent = label;
    }
    function togglePlay() {
      if (!v.paused && !v.ended) { v.pause(); return; }
      try { v.muted = false; if (v.volume === 0) v.volume = 1; } catch (e) { }
      var r = v.play();
      if (r && r.catch) r.catch(function (err) {
        // 自动播放/手势策略拒绝时，退回静音尝试，保证画面先出来
        try { v.muted = true; var r2 = v.play(); if (r2 && r2.catch) r2.catch(function () {}); } catch (e) { }
      });
    }
    function setFullIcon(on) {
      full.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="' +
        (on ? 'M3 8h5V3m8 0v5h5M8 21v-5H3m18 0h-5v5' : 'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5') + '"/></svg>';
      var fullLabel = on ? '退出全屏' : '全屏';
      full.title = fullLabel;
      full.setAttribute('aria-label', fullLabel);
    }

    play.addEventListener('click', function (e) { e.stopPropagation(); togglePlay(); });
    rate.addEventListener('click', function (e) {
      e.stopPropagation();
      rateIdx = (rateIdx + 1) % RATES.length;
      try { v.playbackRate = RATES[rateIdx]; } catch (_) { }
      rate.textContent = RATES[rateIdx] + 'x';
    });
    seek.addEventListener('input', function () {
      if (!seek.disabled && isFinite(v.duration)) v.currentTime = Number(seek.value) / 1000 * v.duration;
      syncTime();
    });
    full.addEventListener('click', function (e) {
      e.stopPropagation();
      if (typeof window.__kjToggleFullscreen === 'function') window.__kjToggleFullscreen();
    });
    controls.addEventListener('pointerenter', scheduleHide);

    v.addEventListener('play', function () { syncPlay(); setVisible(true); clearTimeout(hideTimer); });
    v.addEventListener('pause', function () { syncPlay(); setVisible(true); });
    v.addEventListener('ended', function () { syncPlay(); setVisible(true); });
    ['timeupdate', 'loadedmetadata', 'durationchange', 'seeking', 'canplay'].forEach(function (ev) {
      v.addEventListener(ev, syncTime);
    });
    v.addEventListener('loadedmetadata', function () { syncTime(); syncPlay(); });

    // 单击：显示/隐藏控制条；双击：播放/暂停
    gesture.addEventListener('click', function (e) {
      if (suppressClick) { suppressClick = false; return; }
      if (tap && Date.now() - tap.at <= 400 && Math.hypot(e.clientX - tap.x, e.clientY - tap.y) <= 48) {
        clearTimeout(tapTimer); tap = null; togglePlay(); return;
      }
      tap = { at: Date.now(), x: e.clientX, y: e.clientY };
      tapTimer = setTimeout(function () { tap = null; setVisible(hidden); }, 400);
    });

    // 拖动进度 / 长按 2 倍速
    gesture.addEventListener('pointerdown', function (e) {
      if (!e.isPrimary || (e.button !== undefined && e.button !== 0)) return;
      suppressClick = false;
      press = { id: e.pointerId, x: e.clientX, start: v.currentTime };
      try { gesture.setPointerCapture(e.pointerId); } catch (_) { }
      holdTimer = setTimeout(function () {
        if (!press) return;
        press.held = true;
        try { v.playbackRate = 2; } catch (_) { }
      }, 320);
    });
    gesture.addEventListener('pointermove', function (e) {
      if (!press || press.id !== e.pointerId || press.held) return;
      var dx = e.clientX - press.x;
      if (!press.moved) {
        if (Math.abs(dx) < 10) return;
        press.moved = true;
        clearTimeout(holdTimer);
      }
      var d = v.duration;
      if (!isFinite(d) || d <= 0) return;
      press.target = Math.max(0, Math.min(d, press.start + dx / Math.max(1, v.clientWidth) * Math.min(d, 120)));
      preview.querySelector('strong').textContent = fmt(press.target);
      preview.querySelector('span').textContent = ' / ' + fmt(d);
      preview.classList.add('on');
      setVisible(true);
      syncTime();
    });
    function endPress(e) {
      if (!press || press.id !== e.pointerId) return;
      clearTimeout(holdTimer);
      var done = press; press = null;
      suppressClick = !!(done.moved || done.held) || e.type !== 'pointerup';
      try { v.playbackRate = RATES[rateIdx]; } catch (_) { }
      if (done.target !== undefined && e.type === 'pointerup') v.currentTime = done.target;
      setTimeout(function () { preview.classList.remove('on'); }, 600);
      syncTime(); scheduleHide();
    }
    ['pointerup', 'pointercancel'].forEach(function (ev) { gesture.addEventListener(ev, endPress); });
    gesture.addEventListener('contextmenu', function (e) { e.preventDefault(); });

    // 全屏状态同步（由 danmaku-client 的伪全屏调用）
    window.__kjSyncFullIcon = setFullIcon;
    window.__kjResetControls = function () {
      setVisible(true); syncPlay(); syncTime(); setFullIcon(false);
    };

    syncPlay(); syncTime(); setVisible(true);
  }

  async function mountPlayer(info, box) {
    const isHls = /mpegurl|m3u8/i.test(info.type || info.url || '');
    // [PROGRESS-FIX2-20261204] 换播放器之前，先让旧 video 结算进度并解绑监听，
    // 否则它残留的 pause/timeupdate 会把旧位置写进新集的记录（实测第2集被写成 0 秒）。
    try {
      const oldVideo = box.querySelector('video');
      if (oldVideo && oldVideo.__kjProgress) {
        oldVideo.__kjProgress.flush();
        oldVideo.__kjProgress.detach();
      }
    } catch (e) { }

    const v = document.createElement('video');
    // [REFCTRL-20261213] 参照 pages-knaju：不用浏览器原生控制条。
    // 原生控制条带有自己的全屏按钮，一点就进浏览器级全屏，DOM 弹幕层会被盖住；
    // 自绘控制条 + 透明手势层可以保证全屏永远走网页层。
    v.controls = false; v.autoplay = true; v.playsInline = true;
    try { v.setAttribute('playsinline', ''); } catch (e) { }
    try { v.setAttribute('webkit-playsinline', 'true'); } catch (e) { }
    // 【关键】必须禁止发送 Referer：
    // 实测 v6-cha.toutiaovod.com（bytedance 线路）对 referer=本站 返回 403，
    // 只认「无 Referer」或 referer=toutiao.com 的请求。浏览器跨域取媒体必然自带
    // 页面 URL 作 Referer，所以播放器必须显式声明 no-referrer，否则这条线路必黑屏
    // （表现为 video.error.code=4 Format error）。
    // 中继必须 no-referrer；直连不能用（部分 CDN 要求带 Referer 才放行）
    v.referrerPolicy = /\/relay\//.test(info.url || '') ? 'no-referrer' : 'origin';
    // 注意：不要设 crossorigin="anonymous"
    // relay 已把媒体同源化（/relay/... = 本站），走同源请求；
    // 一旦声明 crossorigin，seek 时浏览器会重新按 CORS 校验 Range 请求，
    // 部分环境下会中断加载（表现为 buffered 卡住、拖进度条失效）。
    // [GESTURE-20261213] no forced mute: try autoplay with sound first;
    // if blocked, the transparent gesture layer replays with a real user gesture.
    try { v.muted = false; } catch (e) { }
    try { v.volume = 1; } catch (e) { }
    box.innerHTML = ''; box.appendChild(v);
    buildRefPlayer(v, box, info);
    attachDanmaku(v, box);

    // [TV-CAST-20261208] 绑定投屏按钮：打开配对面板
    try {
      const cb = document.getElementById('castBtn');
      if (cb) {
        cb.onclick = (ev) => { ev.preventDefault(); ev.stopPropagation(); const p = document.querySelector('.cast-inline'); if (p) { p.remove(); } else { openCastPanel(); } };
      }
    } catch (e) { }

    // [PROGRESS-20261204] 观看进度：自动续播 + 定时保存
    (function bindProgress(video) {
      const movieId = CUR.movieId || CUR_MOVIE_ID || '';
      if (!movieId) return;
      // [PROGRESS-FIX4-20261204] 必须在这里把本集的 token/epNum 快照下来。
      // 事故：save() 里读 CUR.token / CUR.ep（全局变量），切集后它们已指向新集，
      // 旧 video 残留的 pause 事件就把「旧集的位置」写进「新集的记录」，
      // 导致刚切过去的集进度永远是 0，续播提示消失。
      const EP_TOKEN = CUR.token;
      const EP_NUM = CUR.ep;
      const EP_TITLE = CUR.title;
      // [HISTORY-POSTER-20261210] 记录海报，供观看历史展示
      const EP_POSTER = (typeof CUR.poster === 'string' && CUR.poster) ? CUR.poster : null;
      const saved = progGetEp(movieId, EP_NUM);   // [PROGRESS-EP-20261204] 按集取
      // [PROGRESS-RESUME-20261204] 续播判定不再比 token。
      // 事故：详情页点「继续观看」跳到第 N 集后，视频从 0 秒开始、没有续播提示。
      // 原因：saved.token 是上次保存时的数据，而 EP_TOKEN 是本次进页面拿到的，
      // 上游 token 可能轮换 → sameEp=false → 跳过续播。
      // progGetEp(movieId, EP_NUM) 本身已经按「剧 + 集号」精确取到了本集记录，
      // 再比 token 是多余的；只在「时长差太多」时才认为记录不属于这一集
      // （应对同剧多语言版本共用集号的情况）。
      let lastSave = 0;
      let applied = false;
      let restoring = false;   // [PROGRESS-FIX-20261204] seek 恢复期间禁止写入

      // 续播：metadata 载入后跳到上次位置
      if (progResumable(saved)) {
        video.addEventListener('loadedmetadata', () => {
          if (applied) return;
          // [PROGRESS-RESUME-20261204] 时长校验：保存的 dur 与本次的真实时长
          // 相差超过 20%（且两者都 > 0）时认为不是同一集，跳过续播。
          const realDur = video.duration;
          if (saved.dur > 0 && isFinite(realDur) && realDur > 0) {
            const ratio = Math.abs(realDur - saved.dur) / saved.dur;
            if (ratio > 0.2) return;
          }
          applied = true;
          const target = Math.floor(saved.sec);
          restoring = true;

          // [QUARK-SEEK-20261204] 夸克浏览器会「接管」<video>：它在 loadedmetadata 之后
          // 创建自己的播放器覆盖层，并把 currentTime 重置为 0。
          // 实测：手机夸克上看过第 106 集到 5:00，再点「继续观看」进去仍然从头播。
          // 对策：在接管发生后的几个时间点重复 seek，只要位置被重置回 0 就再设一次。
          const seekTo = () => {
            try {
              if (Math.abs(video.currentTime - target) > 2) video.currentTime = target;
            } catch (e) { }
          };
          seekTo();

          // 多点重试：夸克接管时机不固定，覆盖 100ms ~ 2.5s
          [100, 300, 700, 1500, 2500].forEach(ms => setTimeout(seekTo, ms));

          toast('已续播 ' + fmtSec(target));

          // 恢复期间禁止写入，避免把 seek 过程中的 0 秒覆盖掉记录
          const done = () => { restoring = false; video.removeEventListener('seeked', done); };
          video.addEventListener('seeked', done, { once: true });
          setTimeout(done, 3000);   // 兜底：3 秒后一定解除
        }, { once: true });
      }

      const save = (force) => {
        try {
          if (restoring && !force) return;   // 恢复过程中不写，交给 seeked 后的正常节流
          const now = Date.now();
          if (!force && now - lastSave < PROG_SAVE_MS) return;
          lastSave = now;
          const dur = video.duration;
          if (!isFinite(dur) || dur <= 0) {
            // 直播/未知时长：仍记录秒数，dur 记 0
          }
          const cur = Math.floor(video.currentTime || 0);
          // 恢复中且位置还是 0 → 不覆盖已有进度
          if (restoring && cur === 0 && saved && saved.sec > 0) return;
          progSet(movieId, {
            token: EP_TOKEN,
            title: EP_TITLE,
            poster: (typeof EP_POSTER === 'string' ? EP_POSTER : null),
            epNum: EP_NUM,
            provider: CUR.provider || null,
            sec: cur,
            dur: isFinite(dur) ? Math.floor(dur) : 0,
          });
        } catch (e) { }
      };

      const onTime = () => save(false);
      const onPause = () => save(true);
      const onEnded = () => { progDel(movieId, EP_NUM); };   // [PROGRESS-EP] 只清本集
      const onHide = () => { if (document.visibilityState === 'hidden') save(true); };
      video.addEventListener('timeupdate', onTime);
      video.addEventListener('pause', onPause);
      video.addEventListener('ended', onEnded);
      window.addEventListener('pagehide', () => save(true));
      document.addEventListener('visibilitychange', onHide);

      // [PROGRESS-FIX2-20261204] 切集/换线时，旧 video 要先「结算」再解绑：
      //   结算：把当前位置立即写入当前集的 movieId
      //   解绑：移除所有监听，之后再也不会把旧位置写进新集
      // 事故现象：切到第 2 集后，第 2 集的进度被旧视频的 0 秒覆盖，续播提示消失。
      video.__kjProgress = {
        flush: () => {
          try {
            const cur = Math.floor(video.currentTime || 0);
            if (cur > 0) save(true);
          } catch (e) { }
        },
        detach: () => {
          try {
            video.removeEventListener('timeupdate', onTime);
            video.removeEventListener('pause', onPause);
            video.removeEventListener('ended', onEnded);
            document.removeEventListener('visibilitychange', onHide);
          } catch (e) { }
          delete video.__kjProgress;
        },
      };
    })(v);

    // 一律优先 hls.js：原生 HLS 对「302 到对象存储 + 无 CORS」的分片几乎必挂，
    // hls.js 走 XHR 拉本地 /relay，行为可控、可重试、可诊断。
    //
    // 之前这里写的是
    //   nativeHls = canPlayType(...) !== '' && !(await loadHlsLib().catch(()=>null))
    // 是个反向 bug：安卓 WebView 的 canPlayType 返回 "maybe"（不是空串），
    // 而 loadHlsLib 一旦在首屏前就把 /hls.hevc.js 加进 <head>，window.Hls 已存在，
    // 于是 `!(Hls)` 为真 → nativeHls 恒真 → hls.js 分支被整段跳过，
    // 4K/HEVC 线路一律落到 <video src=m3u8> 原生播放失败，并弹「不支持 HLS」。
    // ── 与上游判定完全一致（react-player-frame-BoU2cwBx.js）──
    //   function Gr(line, runtime){ return no(line) && !!runtime.hls?.isSupported?.() }
    //     no(line) = line.url_kind==='m3u8' || url 含 '.m3u8'
    //   Qs():  if (!Gr(line, runtime) || !hls.isSupported()) { video.src = line.url; return null }
    //   I():   if (no(line) && !runtime.hls?.isSupported?.()) runtime.hls = await 载入 hls
    // 上游全程不弹任何进度/兼容性提示，只 console.warn；这里照抄，不额外造 toast。
    let HlsLib = null;
    if (isHls) {
      HlsLib = await loadHlsLib().catch(() => null);
    }
    const canUseHls = !!(isHls && HlsLib && typeof HlsLib.isSupported === 'function' && HlsLib.isSupported());
    if (canUseHls) {
        const Hls = HlsLib;
        {
          // 切换线路/换集时必须先销毁旧实例，否则旧实例继续拉分片：
          // 占内存、抢带宽，还会向同一个 <video> 争抢 MediaSource。
          try { if (v.__hls && v.__hls.destroy) v.__hls.destroy(); } catch (e) {}
          v.__hls = null;
          try { v.removeAttribute('src'); v.load(); } catch (e) {}

          const hls = new Hls({ maxBufferLength: 30, enableWorker: true });
          // 关键：必须 attachMedia 在前、loadSource 在后。
          // 顺序颠倒时 loadSource 发生在 media 为 null 的状态，manifest 加载链
          // 不会挂到 MediaSource 上，表现为 levels 有数据但 mediaSource=null、
          // sourceBuffers=0、readyState 永远停在 0，一个分片都 append 不进去。
          hls.attachMedia(v);
          hls.loadSource(info.url);
          hls.on(Hls.Events.ERROR, (_e, data) => {
            if (!data.fatal) return;
            // 上游只看 fatal 后交给上层处理，自己全程只 console.warn（见 Hn()）。
            // 这里同样不弹 toast：一次解码失败就横幅刷屏比不提示更糟。
            if (window.console) console.warn('[hls] fatal', data.details, (data.error && data.error.message) || '');
          });
          v.__hls = hls;
          return;
        }
    }
    // 和上游 I() 的非 hls 分支一致：直接 video.src = url，无提示、无横幅。
    // 上游 Ds() 也是先 removeAttribute('src') + load() 再赋新 src，避免旧流残留。
    if (isHls && window.console) console.warn('[play] fallback native, HlsLib=' + (HlsLib ? 'ok' : 'null'));
    try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {}
    v.src = info.url;
    v.load();
    v.onerror = () => {
      // 上游 onNativeMediaError 也只是把错误交给上层 console.warn，不弹 toast
      if (window.console) console.warn('[play] native error', v.error && v.error.code, v.error && v.error.message);
    };

    // [CMS-AUTOPLAY-20261216] 自动播放失败时先静音重试，保证进入 CMS 播放页也能出画面
    const p0 = v.play();
    if (p0 && p0.catch) p0.catch(function () {
      try { v.muted = true; const p1 = v.play(); if (p1 && p1.catch) p1.catch(function () { }); } catch (e) { }
    });
  }

  // 自包含 hls.js 加载器：本地 public/hls.min.js 优先，其次 CDN
  let _hlsPromise = null;
  function loadHlsLib() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (_hlsPromise) return _hlsPromise;
    const srcs = [
      // 优先用自建的 HEVC 版 hls.js：官方 npm 构建把 MPEG-TS 里的 HEVC
      // (stream_type 0x24) 硬编码成 "Unsupported HEVC in M2TS found" 直接返回，
      // 该构建已启用 __USE_M2TS_ADVANCED_CODECS__，能正常解出 hvc1。
      '/hls.hevc.js',
      '/hls.min.js',
      'https://cdn.jsdelivr.net/npm/hls.js@1.5.17/dist/hls.min.js',
    ];
    _hlsPromise = new Promise((resolve, reject) => {
      let i = 0;
      const next = () => {
        if (i >= srcs.length) return reject(new Error('hls.js load failed'));
        const s = document.createElement('script');
        s.src = srcs[i++];
        s.onload = () => (window.Hls ? resolve(window.Hls) : next());
        s.onerror = next;
        document.head.appendChild(s);
      };
      next();
    });
    return _hlsPromise;
  }

  // 自包含 mpegts.js 加载器。
  // 为什么需要它：hls.js 官方构建把 MPEG-TS 里的 HEVC（stream_type 0x24/36）
  // 硬编码成「Unsupported HEVC in M2TS found」直接返回，配置改不动。
  // mpegts.js 会从 SPS 解析出 hvc1.x.1.Lx.B0 再建 SourceBuffer，是真能解 HEVC 的。
  let _mpegtsPromise = null;
  function loadMpegtsLib() {
    if (window.mpegts) return Promise.resolve(window.mpegts);
    if (_mpegtsPromise) return _mpegtsPromise;
    const srcs = [
      '/mpegts.js',
      'https://cdn.jsdelivr.net/npm/mpegts.js@1.8.0/dist/mpegts.js',
      'https://registry.npmmirror.com/mpegts.js/latest/files/dist/mpegts.js',
    ];
    _mpegtsPromise = new Promise((resolve, reject) => {
      let i = 0;
      const next = () => {
        if (i >= srcs.length) return reject(new Error('mpegts.js load failed'));
        const s = document.createElement('script');
        s.src = srcs[i++];
        s.onload = () => (window.mpegts ? resolve(window.mpegts) : next());
        s.onerror = next;
        document.head.appendChild(s);
      };
      next();
    });
    return _mpegtsPromise;
  }

  /* ---------------- CMS 备用源 ---------------- */
  function renderCms(q = '') {
    const alive = () => true;   // [ROUTE-GUARD-20261210] 同步渲染，无需守卫
    view.innerHTML = `
      <div class="pagehead">
        <div>
          <h2>备用片源</h2>
          <span class="pagehead-sub">多采集站并发 · 主源不可用时使用</span>
        </div>
      </div>
      <div class="cmssearch">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.6-3.6"></path></svg>
        <input id="cq" placeholder="在采集站中搜索…" value="${esc(q)}">
        <button id="cgo">搜索</button>
      </div>
      <div id="cr">${skeleton(9)}</div>`;
    document.getElementById('cgo').onclick = () => {
      const kw = document.getElementById('cq').value.trim();
      if (kw) location.hash = '#/cms?q=' + encodeURIComponent(kw);
    };
    loadCms(q);
  }

  /* 备用源页：站表秒开 → 点哪个源才拉哪个源的内容
     为什么这么改：12 个采集站里有 3 个（wujin/jyzy/hhzy）必然跑满 8s 超时，
     原来的 fanout 必须等全部返回，整页固定卡 8 秒以上。
     站表是纯内存的，0 网络请求，先出来；内容按需单站拉取，最多等一个站。 */
  let CMS_SITES = null;      // 站表缓存，切路由回来不用重拉
  let CMS_CUR = null;        // 当前选中的源 key

  async function loadCms(kw) {
    const box = document.getElementById('cr');
    if (kw) { box.innerHTML = skeleton(9); return loadCmsSearch(kw); }

    // ① 站表：毫秒级，一次拿到全部源
    if (!CMS_SITES) {
      box.innerHTML = '<div class="chips"><span class="chip">加载源列表…</span></div>';
      try {
        const s = await api('/api/cms/sites');
        CMS_SITES = (s && s.sites) || [];
      } catch (e) { CMS_SITES = []; }
    }
    if (!CMS_SITES.length) { box.innerHTML = '<div class="empty">没有可用采集源</div>'; return; }
    // ② 默认源：优先用上次选中的，否则站表第一位
    const pick = CMS_CUR && CMS_SITES.some(x => x.key === CMS_CUR) ? CMS_CUR : CMS_SITES[0].key;
    CMS_CUR = pick;              // 先落值，paintCmsShell 才能把 on 态打对
    paintCmsShell();
    loadCmsHome(pick);
  }

  // 先渲染 chip + 占位，点击只换内容区
  function paintCmsShell() {
    const box = document.getElementById('cr');
    const chips = CMS_SITES.map(s => {
      const lat = s.latency_ms;
      const slow = lat != null && lat >= 4000;
      return `<span class="chip ${s.key === CMS_CUR ? 'on' : ''}${slow ? ' dim' : ''}" data-site="${esc(s.key)}">${esc(s.label || s.name || s.key)}${lat != null ? ` <small>${lat >= 1000 ? (lat / 1000).toFixed(1) + 's' : lat + 'ms'}</small>` : ''}</span>`;
    }).join('');
    box.innerHTML = `<div class="chips" id="cmsChips">${chips}</div><div id="cmsBody"></div>`;
    box.querySelectorAll('#cmsChips .chip').forEach(el => {
      el.onclick = () => {
        const k = el.getAttribute('data-site');
        if (k === CMS_CUR) return;
        box.querySelectorAll('#cmsChips .chip').forEach(c => c.classList.remove('on'));
        el.classList.add('on');
        loadCmsHome(k);
      };
    });
  }

  // 单站拉内容：只请求这一个源，慢也只等它一个
  async function loadCmsHome(siteKey) {
    CMS_CUR = siteKey;
    const body = document.getElementById('cmsBody');
    if (!body) return;
    body.innerHTML = skeleton(9);
    const t0 = Date.now();
    let d = null;
    try { d = await api('/api/cms/home?limit=24&site=' + encodeURIComponent(siteKey)); } catch (e) { d = null; }
    if (!body.isConnected) return;   // 期间已切走，丢弃
    const ms = Date.now() - t0;
    const items = (d && d.items) || [];
    if (!items.length) {
      const why = d && d.providers && d.providers[0] && d.providers[0].error;
      body.innerHTML = `<div class="empty">该源暂无内容${why ? '（' + esc(why) + '，' + ms + 'ms）' : ''}</div>`
        + `<div class="empty" style="opacity:.6">换个源试试，上面的源不用测速，直接点</div>`;
      return;
    }
    body.innerHTML = `<div class="grid">${items.map(it => `
        <a class="card" href="#/cmseps?src=${encodeURIComponent(it.source)}&id=${encodeURIComponent(it.vod_id)}&title=${encodeURIComponent(it.title)}">
          <div class="pic">${it.pic ? `<img loading="lazy" src="${esc(it.pic)}" referrerpolicy="no-referrer" alt="">` : ''}
            <span class="badge">${esc(it.sources?.length || 1)} 源</span></div>
          <div class="meta"><div class="tt">${esc(it.title)}</div>
          <div class="st">${esc([it.year, it.remarks].filter(Boolean).join(' · '))}</div></div>
        </a>`).join('')}</div>`;
  }

  async function loadCmsSearch(kw) {
    const box = document.getElementById('cr');
    const d = await api('/api/cms/search?q=' + encodeURIComponent(kw));
    if (!d || (!d.ok && !d.items)) { box.innerHTML = '<div class="empty">采集站暂时都不可用</div>'; return; }
    const prov = (d.providers || []).map(p =>
      `<span class="chip ${p.ok ? 'on' : ''}">${esc(p.name || p.site)} ${p.ok ? p.latency_ms + 'ms' : '×'}</span>`).join('');
    const items = d.items || [];
    box.innerHTML = `<div class="chips">${prov}</div>` + (items.length
      ? `<div class="grid">${items.map(it => `
          <a class="card" href="#/cmseps?src=${encodeURIComponent(it.source)}&id=${encodeURIComponent(it.vod_id)}&title=${encodeURIComponent(it.title)}">
            <div class="pic">${it.pic ? `<img loading="lazy" src="${esc(it.pic)}" referrerpolicy="no-referrer" alt="">` : ''}
              <span class="badge">${esc(it.sources?.length || 1)} 源</span></div>
            <div class="meta"><div class="tt">${esc(it.title)}</div>
            <div class="st">${esc([it.year, it.remarks].filter(Boolean).join(' · '))}</div></div>
          </a>`).join('')}</div>`
      : '<div class="empty">没有结果</div>');
  }

  async function renderCmsPlay(q) {
    const src = q.get('src'), id = q.get('id'), ep = Number(q.get('ep') || 1), title = q.get('title') || '';
    CUR_CMS = { src, id, ep, title };
    view.innerHTML = `<div class="playbar">
        <a class="back" href="#/cmseps?src=${encodeURIComponent(src)}&id=${encodeURIComponent(id)}&title=${encodeURIComponent(title)}" id="toSel">‹ 选集</a>
        <span class="ptitle">${esc(title || 'CMS 播放')}</span>
        <span class="pep" id="pep">第${ep}集</span>
        <span class="pnav" id="pn"></span>
      </div>
      <div class="player" id="player"><span style="color:var(--warn)">解析中…</span></div>`;
    const d = await api(`/api/cms/play?id=${encodeURIComponent(id)}&source=${encodeURIComponent(src)}&ep=${ep}`);
    if (!d.ok) { document.getElementById('player').innerHTML = `<span style="color:var(--red)">${esc(d.reason || '失败')}</span>`; }
    else mountPlayer({ url: pickSrc(d), type: d.kind === 'hls' ? 'mpegurl' : 'mp4' }, document.getElementById('player'));
    const pn = document.getElementById('pn');
    if (pn) pn.innerHTML = '';
    // [CAST-BIND-20261208] 同上
    (function bindCastBtn2() {
      const cb = document.getElementById('castBtn');
      if (cb) cb.onclick = (ev) => { ev.preventDefault(); ev.stopPropagation(); const p = document.querySelector('.cast-inline'); if (p) { p.remove(); } else { openCastPanel(); } };
    })();
  }

  /* 选集独立页：/cmseps?src=&id=&title=&page= —— 只列集数，不带播放器 */
  async function renderCmsEps(q) {
    const src = q.get('src'), id = q.get('id'), title = q.get('title') || '';
    const page = Number(q.get('page') || 0);
    view.innerHTML = `<div class="playbar">
        <a class="back" href="#/cms">‹ 返回</a>
        <span class="ptitle">${esc(title || '选集')}</span>
        <span class="pep">${esc(src)}</span>
      </div>
      <h2 class="sec">选集 <small id="epsCount"></small></h2>
      <div id="epsWrap"></div>`;
    const det = await api(`/api/cms/detail?id=${encodeURIComponent(id)}&source=${encodeURIComponent(src)}`);
    if (!det.ok) { document.getElementById('epsWrap').innerHTML = `<div class="empty">${esc(det.reason || '详情失败')}</div>`; return; }
    const list = det.episodes || (det.item && det.item.episodes) || [];
    const linkOf = n => `#/cmsplay?src=${encodeURIComponent(src)}&id=${encodeURIComponent(id)}&ep=${n}&title=${encodeURIComponent(title)}`;
    paintCmsEps(list, page, linkOf);
  }

  let CUR_CMS = {};

  // 复用原生选的 48 集/页分页逻辑，只换链接生成方式
  function paintCmsEps(list, page, linkOf) {
    const wrap = document.getElementById('epsWrap');
    const total = list.length;
    const pages = Math.max(1, Math.ceil(total / EP_PAGE));
    const cur = Math.min(Math.max(page, 0), pages - 1);
    const slice = list.slice(cur * EP_PAGE, cur * EP_PAGE + EP_PAGE);
    const cnt = document.getElementById('epsCount');
    if (cnt) cnt.textContent = `共 ${total} 集，分 ${pages} 页`;
    const nav = pages > 1
      ? `<div class="epnav">${Array.from({ length: pages }, (_, i) => {
          const a = i * EP_PAGE + 1, b = Math.min(total, (i + 1) * EP_PAGE);
          return `<button class="epg ${i === cur ? 'on' : ''}" data-page="${i}">${a}-${b}</button>`;
        }).join('')}</div>`
      : '';
    wrap.innerHTML = nav + `<div class="eps">${slice.map((e, i) => {
      const n = cur * EP_PAGE + i + 1;
      return `<a class="ep" href="${linkOf(n)}">${esc(e.name || '第' + n + '集')}</a>`;
    }).join('')}</div><div class="eptip">点击剧集进入播放页</div>`;
    wrap.querySelectorAll('.epg').forEach(b => b.onclick = () => {
      paintCmsEps(list, Number(b.dataset.page), linkOf);
      wrap.scrollIntoView({ block: 'nearest' });
    });
  }

  /* ---------------- 账号 / 额度 / 会话 ---------------- */
  const drawer = document.getElementById('drawer');
  document.getElementById('drawerClose').onclick = () => { drawer.hidden = true; };
  // [NAV-20261210] 账号入口从顶部栏移到底部栏
  (function bindAcctTab() {
    const tab = document.getElementById('acctTab');
    if (!tab) return;
    tab.onclick = async (e) => {
      e.preventDefault();
      // [ACCT-OPT-20261210] 再点一次收起
      if (!drawer.hidden) { drawer.hidden = true; return; }
      drawer.hidden = false;
      await renderAccounts();
    };
  })();

  async function renderAccounts() {
    const body = document.getElementById('acctBody');
    body.innerHTML = '<div class="skel" style="height:64px"></div>';
    const d = await api('/api/session');
    if (!d) { body.innerHTML = '<div class="empty">读取失败</div>'; return; }
    if (!d.ok) { body.innerHTML = '<div class="empty">读取失败</div>'; return; }

    const clsOf = (a) => a.state === 'ready' ? '' : a.state === 'low' ? 'low' : 'dead';
    const pctOf = (a) => a.remainRatio == null ? 0 : Math.round(a.remainRatio * 100);
    const lineOf = (a) => {
      const pct = pctOf(a);
      const used = a.used == null ? '?' : a.used;
      const total = a.total == null ? '?' : a.total;
      return '<div class="acc-mini"><i class="' + clsOf(a) + '" style="width:' + pct + '%"></i></div>'
        + '<span>' + pct + '%</span><span style="opacity:.55">' + used + '/' + total + '</span>';
    };
    const card = (a, isCur) => {
      return '<div class="acc' + (isCur ? ' active' : '') + '">'
        + '<span class="acc-dot ' + clsOf(a) + '"></span>'
        + '<div class="acc-main">'
        + '  <div class="acc-id">' + esc(a.id || '') + '</div>'
        + '  <div class="acc-meta">' + lineOf(a) + '</div>'
        + '</div>'
        + (isCur
            ? '<span class="acc-act cur">使用中</span>'
            : '<span class="acc-act" data-switch="' + esc(a.id) + '">切换</span>')
        + '</div>';
    };

    const active = d.active || null;
    const others = d.accounts.filter(a => !active || a.id !== active.id);
    const readyCnt = others.filter(a => a.state === 'ready').length;

    let html = '';
    if (active) {
      html += '<div class="acct-sec"><b>当前会话</b><span>剩余 ' + pctOf(active) + '%</span></div>';
      html += card(active, true);
    }
    html += '<div class="acct-sec"><b>其他账号</b><span>' + others.length + ' 个 · 可用 ' + readyCnt + '</span></div>';
    html += others.length ? others.map(a => card(a, false)).join('')
                          : '<div class="empty" style="padding:18px 0">没有其他账号</div>';
    html += '<button class="chip" id="newAcc" style="width:100%;padding:11px;margin-top:10px">+ 新建匿名账号</button>';

    body.innerHTML = html;

    body.querySelectorAll('[data-switch]').forEach(el => {
      el.onclick = async () => {
        el.textContent = '切换中…';
        const r = await api('/api/session/switch', { post: { id: el.dataset.switch } });
        if (r.ok) { toast('已切换会话'); cache.clear(); renderAccounts(); }
        else { toast(r.message || '切换失败'); el.textContent = '切换'; }
      };
    });
    const nb = document.getElementById('newAcc');
    if (nb) nb.onclick = async () => {
      nb.textContent = '创建中…';
      const r = await api('/api/accounts/refresh', { post: { count: 1 } });
      toast(r.ok ? '已创建 ' + r.created.length + ' 个账号' : '创建失败');
      renderAccounts();
    };
  }

  /* ---------------- 路由 ---------------- */
  function parseHash() {
    const h = location.hash.slice(1) || '/';
    const [path, qs] = h.split('?');
    return { path, q: new URLSearchParams(qs || '') };
  }

  // [ROUTE-GUARD-20261210] 防止旧页面的 async 渲染覆盖新页面
  let ROUTE_SEQ = 0;
  function routeGuard() {
    const my = ++ROUTE_SEQ;
    return () => my === ROUTE_SEQ;
  }

  async function route() {
    const { path, q } = parseHash();
    // [NAV-20261210] 底部栏高亮
    const btab = path === '/' || path === ''
      ? 'home'
      : (path.startsWith('/rank') ? 'rank'
        : path.startsWith('/fav') ? 'fav'
        : path.startsWith('/history') ? 'history'
        : path.startsWith('/cms') ? 'cms'
        : path.startsWith('/search') ? 'acct'
        : '');
    document.querySelectorAll('.bottombar a').forEach(a => {
      a.classList.toggle('on', a.dataset.btab === btab);
    });
    if (path === '/' || path === '') return renderHome();
    if (path === '/rank') return renderRank();
    if (path === '/search') { setLastQuery(''); return renderSearch(q.get('q') || ''); }
    if (path === '/fav') return renderFav();
    if (path === '/history') return renderHistory();
    if (path === '/cms') return renderCms(q.get('q') || '');
    if (path === '/cmsplay') return renderCmsPlay(q);
    if (path === '/cmseps') return renderCmsEps(q);
    const pm = path.match(/^\/play\/([^/]+)\/(\d+)$/);
    if (pm) return renderPlay(decodeURIComponent(pm[1]), Number(pm[2]));
    const m = path.match(/^\/movie\/(.+)$/);
    if (m) return renderMovie(decodeURIComponent(m[1]));
    view.innerHTML = '<div class="empty">页面不存在</div>';
  }

  /* ---------------- 独立播放页（选集与播放分离） ---------------- */
  async function renderPlay(id, ep) {
    CUR_MODE = 'play';   // [DOM-SWITCH-20261204]
    view.innerHTML = skeleton(4);
    const d = await api('/api/movie/' + encodeURIComponent(id));
    // [NULL-GUARD-20261208] 同 renderMovie：不信任 ok:true 就等于有 movie
    if (!d || !d.ok || !d.movie) {
      view.innerHTML = `<div class="empty">详情加载失败：${esc((d && (d.message || d.code)) || '数据为空')}</div>`;
      return;
    }
    const m = d.movie;
    const all = d.episodes || [];
    const cur = all.find(e => Number(e.number) === Number(ep)) || all[0];
    if (!cur) { view.innerHTML = '<div class="empty">该影片没有可用剧集</div>'; return; }
    const total = all.length;
    const idx = all.findIndex(e => Number(e.number) === Number(cur.number));
    const prev = idx > 0 ? all[idx - 1] : null;
    const next = idx < total - 1 ? all[idx + 1] : null;
    CUR_MOVIE_ID = id;
    view.innerHTML = `
      <div class="playbar">
        <a class="back" href="#/movie/${encodeURIComponent(id)}">‹ 选集</a>
        <span class="ptitle">${esc(m.title)}</span>
        <span class="pep">${esc(cur.title || '第' + cur.number + '集')}</span>
        <span class="pnav">
          ${prev ? `<a href="#/play/${encodeURIComponent(id)}/${prev.number}">上一集</a>` : '<i>上一集</i>'}
          ${next ? `<a href="#/play/${encodeURIComponent(id)}/${next.number}">下一集</a>` : '<i>下一集</i>'}
        </span>
      </div>
      <h2 class="sec">播放 <small id="lineCount"></small></h2>
      <div class="player" id="player"><span style="color:#666">线路解析中…</span></div>
      <div id="lines"></div>
      <h2 class="sec sec-cast">切换剧集 <small>共 ${total} 集</small>
        <button class="castbtn" id="castBtn" title="投屏到电视">投屏</button>
      </h2>
      <div id="epsWrap">${epsHtml(all, m.title, Math.floor(idx / EP_PAGE), cur.number)}</div>`;
    bindEps(all, m.title, cur.number);
    // [CAST-BIND-20261208] 投屏按钮在页面渲染时就绑定，不能只在 mountPlayer 里绑。
    // 事故：线路全部失败时 mountPlayer 不执行 → 按钮点了没反应。
    (function bindCastBtn() {
      const cb = document.getElementById('castBtn');
      if (cb) cb.onclick = (ev) => { ev.preventDefault(); ev.stopPropagation(); const p = document.querySelector('.cast-inline'); if (p) { p.remove(); } else { openCastPanel(); } };
    })();
    playEpisode(cur.token, m.title, Number(cur.number), null, { poster: m.poster || null });
  }

  /* 海报加载兜底（捕获阶段统一处理，避免给每张图挂 onerror 内联代码）：
     ① 百度图床失败 → 换 data-fb 里的原图直连再试一次
     ② 再失败 / 无兜底地址 → 隐藏 img，露出 .pic 的渐变底
     用捕获阶段是因为 img 的 error 事件不冒泡。 */
  document.addEventListener('error', (e) => {
    const el = e.target;
    if (!el || el.tagName !== 'IMG') return;
    const fb = el.getAttribute('data-fb');
    if (fb && el.src !== fb) { el.removeAttribute('data-fb'); el.src = fb; return; }
    el.style.display = 'none';
  }, true);

  window.addEventListener('hashchange', () => { window.scrollTo(0, 0); route(); });
  route();
})();
