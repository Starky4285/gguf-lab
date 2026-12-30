'use strict';
/* Paper Trader: phone app for the paper-trader engine. Reads the engine's JSON files from this site,
   sends orders by writing small files to the repo through the GitHub API (token kept on the phone). */

const APP_VERSION = '3.6.0';                       // set by .github/scripts/app_version.py, together with version.json
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const safeUrl = u => (/^https?:\/\//i.test(u || '') ? u : '#');
const enc = encodeURIComponent;
const APK = +((navigator.userAgent.match(/PaperTraderApp\/(\d+)/) || [])[1] || 0);   // app shell version inside the APK, 0 in a browser
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const pretty = s => esc(s).replace(/\bRs\.? ?(?=\d)/g, '₹').replace(/₹(\d{4,})(?=\D|$)/g, (m, n) => '₹' + nf(0).format(+n))
  .replace(/(^|[\s(])-(?=[₹\d])/g, '$1−').replace(/(\d)x\b/g, '$1×').replace(/\.{2}(?!\.)/g, '.').replace(/\.:/g, ':').replace(/\b(\d{4})-(\d{2})-(\d{2})\b/g, (m, y, mo, d) => `${+d} ${MON[+mo - 1]}`);

const LS = {
  get(k, d) { try { const v = localStorage.getItem('pt_' + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('pt_' + k, JSON.stringify(v)); } catch { /* storage full or blocked */ } },
};

function detectRepo() {
  const h = location.hostname;
  if (h.endsWith('.github.io')) {
    const repo = location.pathname.split('/').filter(Boolean)[0];
    if (repo) return { owner: h.split('.')[0], repo, branch: 'paper-trader' };
  }
  return { owner: 'Starky4285', repo: 'gguf-lab', branch: 'paper-trader' };
}
let S = { token: '', theme: 'system', autoRefresh: true, ...detectRepo(), ...LS.get('settings', {}) };
const saveSettings = () => LS.set('settings', S);
const RAW = () => `https://raw.githubusercontent.com/${S.owner}/${S.repo}/${S.branch}/docs/`;
const reportHref = rep => (APK ? RAW() : '') + 'data/' + rep;   // in the APK the Word file opens in the browser

/* ---------------------------------------------------------------- formatting */
const NF = {};
const nf = d => (NF[d] ||= new Intl.NumberFormat('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d }));
const bad = x => x == null || Number.isNaN(+x);
const num = (x, d = 2) => (bad(x) ? '–' : nf(d).format(x));
const rs = (x, d = 2) => (bad(x) ? '–' : (x < 0 ? '−₹' : '₹') + nf(d).format(Math.abs(x)));
const signed = (x, d = 2) => (bad(x) ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + nf(d).format(Math.abs(x)));
const srs = (x, d = 2) => (bad(x) ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + '₹' + nf(d).format(Math.abs(x)));
const pct = (x, d = 2) => (bad(x) ? '–' : signed(x, d) + '%');
const tone = x => (bad(x) ? '' : x > 0 ? 'up' : x < 0 ? 'dn' : '');
function compact(x) {
  if (bad(x)) return '–';
  const a = Math.abs(x);
  if (a >= 1e7) return (x / 1e7).toFixed(2) + ' Cr';
  if (a >= 1e5) return (x / 1e5).toFixed(2) + ' L';
  if (a >= 1e3) return (x / 1e3).toFixed(1) + 'K';
  return String(Math.round(x));
}
const IST = 'Asia/Kolkata';
const fmtHM = new Intl.DateTimeFormat('en-IN', { timeZone: IST, hour: 'numeric', minute: '2-digit' });
const fmtDT = new Intl.DateTimeFormat('en-IN', { timeZone: IST, day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
const fmtDay = new Intl.DateTimeFormat('en-IN', { timeZone: IST, weekday: 'short', day: 'numeric', month: 'short' });
const fmtDM = new Intl.DateTimeFormat('en-IN', { timeZone: IST, day: 'numeric', month: 'short' });
const fmtMY = new Intl.DateTimeFormat('en-IN', { timeZone: IST, month: 'short', year: '2-digit' });
const istDate = d => new Intl.DateTimeFormat('en-CA', { timeZone: IST }).format(d);
const ymd = s => new Date(s + 'T12:00:00+05:30');
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
const dayLabel = s => (s ? fmtDay.format(ymd(s)) : '–');
function when(iso) {
  if (!iso) return '–';
  const d = new Date(iso);
  if (Number.isNaN(+d)) return esc(iso);
  return istDate(d) === istDate(new Date()) ? 'Today ' + fmtHM.format(d) : fmtDT.format(d);
}
const whenIn = iso => when(iso).replace(/^Today/, 'today');      // inside a sentence
function ago(iso) {
  const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 90) return 'just now';
  if (s < 3600) return Math.round(s / 60) + ' min ago';
  if (s < 86400) return Math.round(s / 3600) + ' h ago';
  return Math.round(s / 86400) + ' d ago';
}
function istClock(d = new Date()) {
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { timeZone: IST, weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
    .formatToParts(d).map(x => [x.type, x.value]));
  return { wd: p.weekday, mins: +p.hour * 60 + +p.minute };
}
const inSession = d => { const t = istClock(d); return t.wd !== 'Sat' && t.wd !== 'Sun' && t.mins >= 555 && t.mins <= 930; };
function marketOpenNow() {
  if (!inSession()) return false;
  const q = D.quotes;
  return !(q && q.note === 'Market closed today' && q.updated && istDate(new Date(q.updated)) === istDate(new Date()));
}

/* ---------------------------------------------------------------- data */
const D = { meta: null, daily: null, review: null, corrections: null, study: null, past: null, studyFor: null, watchlist: null, quotes: null, signals: null, news: null, newscheck: null, acc: { bot: null, mine: null, every: null, friday: null, vision: null, karen: null, veronica: null, mark7: null }, calls: null, bars: {}, ind: {}, version: null, loadedAt: 0, error: null, tokenProblem: null };
const UI = { acct: ['bot', 'every', 'friday', 'vision', 'karen', 'veronica', 'mark7'].includes(LS.get('acct', 'bot')) ? LS.get('acct', 'bot') : 'bot', wl: LS.get('wl', 'mine'), sort: LS.get('sort', 'list'), q: '', otab: null, day: 0, rv: 'day', rvi: 0, rvm: 'bots', mv: { g: 'all', p: 'day', l: 'moves', open: null }, range: LS.get('range', '3M'), loading: false, scroll: {} };
let pending = LS.get('pending', []);
const savePending = () => LS.set('pending', pending);
let STOCK = new Map();

const stocks = () => D.watchlist?.stocks || [];
const Q = s => D.quotes?.symbols?.[s];
const SIG = s => D.signals?.status?.[s];
const NEWS = s => D.news?.by_symbol?.[s] || [];
const POS = (a, s) => D.acc[a]?.positions?.[s];
const apiBase = () => `https://api.github.com/repos/${enc(S.owner)}/${enc(S.repo)}`;
const ghHeaders = (extra = {}) => ({ Authorization: 'Bearer ' + S.token, ...extra });

async function getJSON(rel) {
  if (S.token) {
    try {
      const r = await fetch(`${apiBase()}/contents/docs/data/${rel}?ref=${enc(S.branch)}&_=${Date.now()}`,
        { headers: ghHeaders({ Accept: 'application/vnd.github.raw+json' }), cache: 'no-store' });
      if (r.ok) { D.tokenProblem = null; return await r.json(); }
      if (r.status === 401) D.tokenProblem = 'GitHub says the token is not valid (expired or mistyped).';
    } catch { /* fall back to the website copy */ }
  }
  const r = await fetch(`data/${rel}?_=${Date.now()}`, { cache: 'no-store' });
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`${rel}: HTTP ${r.status}`);
  return r.json();
}

async function loadAll(force) {
  if (UI.loading) return;
  UI.loading = true;
  $('#refresh').classList.add('spin');
  try {
    const meta = await getJSON('meta.json');
    if (!meta) { D.error = 'not-ready'; return; }
    const changed = force || !D.meta || meta.version !== D.meta.version || !D.quotes;
    D.meta = meta;
    D.error = null;
    if (changed) {
      const files = { daily: 'daily.json', review: 'review.json', corrections: 'corrections.json', quotes: 'quotes.json', signals: 'signals.json', news: 'news.json', newscheck: 'newscheck.json', bot: 'accounts/bot.json', mine: 'accounts/mine.json', every: 'accounts/every.json', friday: 'accounts/friday.json', vision: 'accounts/vision.json', karen: 'accounts/karen.json', veronica: 'accounts/veronica.json', mark7: 'accounts/mark7.json', calls: 'calls.json' };
      if (!D.watchlist || force) files.watchlist = 'watchlist.json';
      const keys = Object.keys(files);
      const res = await Promise.all(keys.map(k => getJSON(files[k]).catch(e => { console.warn(e); return undefined; })));
      keys.forEach((k, i) => {
        if (res[i] === undefined) return;
        if (k in D.acc) D.acc[k] = res[i]; else D[k] = res[i];
      });
      if (D.watchlist) STOCK = new Map(D.watchlist.stocks.map(s => [s.symbol, s]));
      if (meta.version !== D.version) { D.bars = {}; D.ind = {}; }
      D.version = meta.version;
    }
    D.loadedAt = Date.now();
    reconcilePending();
    maybeTick();
  } catch (e) {
    D.error = String(e.message || e);
    if (!D.meta) toast('Could not load data: ' + D.error, 'bad');
  } finally {
    UI.loading = false;
    $('#refresh').classList.remove('spin');
    render(true);
    schedulePoll();
  }
}

/* The market study is only fetched when its screen is open, and again after each new engine run. */
async function loadStudy() {
  const v = D.version || 'x';
  if (D.studyFor === v) return;
  D.studyFor = v;
  const [st, past] = await Promise.all([getJSON('study.json').catch(() => undefined), D.past ? D.past : getJSON('study_past.json').catch(() => null)]);
  if (st === undefined) { D.studyFor = null; return; }
  D.study = st || false; D.past = past;
  if (route().name === 'review' && UI.rvm === 'market') render(true);
}

async function loadBars(sym) {
  if (D.bars[sym]) return D.bars[sym];
  const st = STOCK.get(sym);
  if (!st) return null;
  const j = await getJSON(`bars/${st.file}.json`).catch(() => null);
  D.bars[sym] = j?.bars || [];
  return D.bars[sym];
}

/* ---------------------------------------------------------------- GitHub writes */
function ghError(status, msg) {
  if (status === 401) return 'GitHub rejected the token (expired or mistyped). Paste a new one in Settings.';
  if (status === 403) return `Your token can read ${S.repo} but not write to it. On GitHub, edit the token: Permissions → Contents → Read and write → Update. No need to paste it again.`;
  if (status === 404) return `GitHub could not find ${S.owner}/${S.repo} (branch ${S.branch}) for this token. Check the token's repository access.`;
  return `GitHub error ${status}${msg ? ': ' + msg : ''}`;
}
async function ghPut(path, obj, message) {
  const bytes = new TextEncoder().encode(JSON.stringify(obj, null, 1));
  let bin = '';
  bytes.forEach(b => { bin += String.fromCharCode(b); });
  const body = JSON.stringify({ message, content: btoa(bin), branch: S.branch });
  for (let i = 0; i < 4; i++) {
    let r;
    try {
      r = await fetch(`${apiBase()}/contents/${path}`, { method: 'PUT', body, headers: ghHeaders({ Accept: 'application/vnd.github+json', 'Content-Type': 'application/json' }) });
    } catch {
      if (i < 3) { await sleep(1500); continue; }
      throw new Error('No internet connection. The order was not sent.');
    }
    if (r.ok) return true;
    if ((r.status === 409 || r.status === 422 || r.status >= 500) && i < 3) { await sleep(1200 * (i + 1)); continue; }
    let msg = '';
    try { msg = (await r.json()).message || ''; } catch { /* no body */ }
    throw new Error(ghError(r.status, msg));
  }
  throw new Error('GitHub was busy. Please try again.');
}
const isoNow = () => new Date().toISOString().replace(/\.\d+Z$/, 'Z');
const newId = p => p + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);

async function sendOrder(o) {
  const id = newId('m');
  const req = { id, action: 'place', symbol: o.symbol, side: o.side, qty: o.qty, type: o.type, limit: o.limit ?? null, stop: o.stop ?? null, sent: isoNow() };
  await ghPut(`orders/inbox/${id}.json`, req, `order: ${o.side} ${o.qty} ${o.symbol}`);
  pending.push({ ...req, at: Date.now() });
  savePending();
  schedulePoll();
  return id;
}
async function cancelOrder(id) {
  if (!S.token) return openSheet(tokenNeededHTML());
  if (!confirm('Cancel this order?')) return;
  const cid = newId('c');
  try {
    await ghPut(`orders/inbox/${cid}.json`, { id: cid, action: 'cancel', target: id, sent: isoNow() }, `cancel ${id}`);
    pending.push({ id: cid, action: 'cancel', target: id, at: Date.now() });
    savePending();
    toast('Cancel request sent');
    render(true);
    schedulePoll();
  } catch (e) { toast(e.message, 'bad'); }
}
function reconcilePending() {
  const mine = D.acc.mine;
  if (!mine) return;
  const byId = new Map(mine.orders.map(o => [o.id, o]));
  const done = [];
  pending = pending.filter(p => {
    if (p.action === 'cancel') {
      const t = byId.get(p.target);
      if (t && t.status !== 'open') { done.push([p, t]); return false; }
      return Date.now() - p.at < 3 * 3600e3;
    }
    const o = byId.get(p.id);
    if (o) { done.push([p, o]); return false; }
    return Date.now() - p.at < 24 * 3600e3;
  });
  savePending();
  for (const [p, o] of done) {
    if (p.action === 'cancel') toast(o.status === 'cancelled' ? `Order cancelled: ${o.symbol}` : `${o.symbol}: order was already ${o.status}`);
    else if (o.status === 'filled') toast(`${o.side} ${o.qty} ${o.symbol} executed at ${rs(o.fill_price)}`, 'ok');
    else if (o.status === 'rejected') toast(`${o.symbol} order rejected: ${o.reason}`, 'bad');
    else if (o.status === 'open') toast(`${o.symbol} order accepted. ${isAMO(o) ? 'It fills at the next open.' : 'Waiting for the price.'}`);
  }
}

/* If the scheduled runs are late, opening the app wakes the engine (at most every 20 minutes). */
async function maybeTick() {
  if (!S.token || !D.meta) return;
  const t = istClock();
  if (t.wd === 'Sat' || t.wd === 'Sun' || Date.now() - LS.get('lastTick', 0) < 20 * 60e3) return;
  const today = istDate(new Date());
  const ranToday = k => D.meta.runs?.[k] && istDate(new Date(D.meta.runs[k])) === today;
  const quotesAge = D.quotes?.updated ? (Date.now() - new Date(D.quotes.updated)) / 60e3 : 1e9;
  const botWaiting = (D.acc.bot?.orders || []).some(o => o.status === 'open');
  const stale = (marketOpenNow() && quotesAge > 25)
    || (t.mins >= 990 && !ranToday('eod'))
    || (t.mins >= 480 && t.mins < 555 && botWaiting && D.meta.news_check?.date !== today);
  if (!stale) return;
  LS.set('lastTick', Date.now());
  try { await ghPut(`orders/inbox/${newId('t')}.json`, { action: 'refresh', sent: isoNow() }, 'refresh from the app'); } catch { /* next time */ }
}

/* ---------------------------------------------------------------- polling */
let pollTimer = null;
function schedulePoll() {
  clearTimeout(pollTimer);
  const fast = pending.length > 0;
  const ms = fast ? 15000 : marketOpenNow() ? 60000 : 300000;
  pollTimer = setTimeout(async () => {
    if (document.visibilityState === 'visible' && (S.autoRefresh || fast)) await loadAll(false);
    else schedulePoll();
  }, ms);
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && Date.now() - D.loadedAt > 30000) loadAll(false);
});

/* ---------------------------------------------------------------- live prices for the profiles (display only) */
// Jarvis and Ultron trade only in the scheduled engine runs. While the app is open in market hours the
// Profiles page fetches prices about once a minute so the holdings and P&L move on screen. Nothing is saved.
const LIVE = { q: {}, at: 0, busy: false, failed: 0 };
let liveTimer = null;
function liveSymbols() {
  const syms = new Set(['NIFTY 50']);
  for (const k of PKEYS) Object.keys(D.acc[k]?.positions || {}).forEach(s => syms.add(s));
  return [...syms].map(s => [s, s === 'NIFTY 50' ? '^NSEI' : STOCK.get(s)?.yahoo]).filter(([, t]) => t);
}
async function liveViaApp(tickers) {
  const r = await fetch('live/quote?t=' + tickers.map(enc).join(','), { cache: 'no-store' });
  if (!r.ok) throw new Error('live ' + r.status);
  return r.json();
}
async function liveDirect(tickers) {                 // browsers and older APKs: works only where Yahoo allows it
  const out = {};
  await Promise.all(tickers.map(async t => {
    try {
      const r = await fetch(`https://query1.finance.yahoo.com/v8/finance/chart/${enc(t)}?range=1d&interval=5m`, { cache: 'no-store' });
      const m = (await r.json())?.chart?.result?.[0]?.meta;
      if (m?.regularMarketPrice) out[t] = { p: m.regularMarketPrice, pc: m.chartPreviousClose ?? m.previousClose, ts: m.regularMarketTime };
    } catch { /* blocked or offline */ }
  }));
  return out;
}
async function fetchLive() {
  if (LIVE.busy || !D.acc.bot || !marketOpenNow() || document.visibilityState !== 'visible') return;
  const pairs = liveSymbols();
  if (!pairs.length) return;
  LIVE.busy = true;
  try {
    const tickers = pairs.map(([, t]) => t);
    const got = APK >= 2 ? await liveViaApp(tickers) : await liveDirect(tickers);
    let n = 0;
    for (const [s, t] of pairs) if (got[t]?.p) { LIVE.q[s] = got[t]; n++; }
    if (n) { LIVE.at = Date.now(); LIVE.failed = 0; } else LIVE.failed++;
  } catch { LIVE.failed++; }
  // Friday is checked every minute by its own run; pick up its latest state (buy, sell, stop moves).
  try { const f = await getJSON('accounts/friday.json'); if (f) D.acc.friday = f; } catch { /* next minute */ }
  LIVE.busy = false;
  if (['portfolio', 'orders'].includes(route().name)) render(true);
}
function startLive() {
  clearInterval(liveTimer);
  const on = () => ['portfolio', 'orders'].includes(route().name);
  liveTimer = setInterval(() => { if (on()) fetchLive(); }, 60000);
  if (on() && Date.now() - LIVE.at > 50000) fetchLive();
}
// A copy of the account with live prices put in (only for prices newer than the last engine run).
function liveAcct(A) {
  if (!A || !LIVE.at || !marketOpenNow()) return A;
  const runAt = Date.parse(D.quotes?.updated || 0) || 0;
  const positions = {};
  let invested = 0, used = false;
  for (const [s, p] of Object.entries(A.positions || {})) {
    const l = LIVE.q[s], fresh = l && l.p && (l.ts || 0) * 1000 > runAt;
    if (!fresh) { positions[s] = p; invested += p.value || 0; continue; }
    used = true;
    const value = p.qty * l.p;
    positions[s] = { ...p, ltp: l.p, value, pnl: (l.p - p.avg) * p.qty, pnl_pct: (l.p / p.avg - 1) * 100,
      day_change_pct: l.pc ? (l.p / l.pc - 1) * 100 : p.day_change_pct, live: true };
    invested += value;
  }
  if (!used) return A;
  const B = { ...A, positions, invested };
  if (A.unlimited) { B.pnl = A.cash + invested; B.value = (A.capital_used || 0) + B.pnl; B.pnl_pct = A.capital_used ? (100 * B.pnl) / A.capital_used : 0; }
  else { B.value = A.cash + invested; B.pnl = B.value - A.start_capital; B.pnl_pct = (B.value / A.start_capital - 1) * 100; }
  B.live = true;
  return B;
}
function liveNote() {
  if (!marketOpenNow()) return `Prices from the last engine run${D.quotes?.updated ? ', ' + when(D.quotes.updated) : ''}. Market closed.`;
  if (LIVE.at) return `Live prices, updated ${new Intl.DateTimeFormat('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit' }).format(new Date(LIVE.at))}. Profit and loss on screen only; Jarvis and Ultron trade in the 30-minute runs, Friday every minute.`;
  if (LIVE.failed && APK && APK < 2) return 'Live prices need the new app version: More → App update.';
  return LIVE.failed ? 'Live prices could not load just now; showing the last engine run.' : 'Getting live prices…';
}
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') startLive(); });

/* ---------------------------------------------------------------- indicators (same maths as the engine) */
function emaArr(v, n) {
  const out = Array(v.length).fill(null);
  if (v.length < n) return out;
  let e = 0;
  for (let i = 0; i < n; i++) e += v[i];
  e /= n;
  out[n - 1] = e;
  const k = 2 / (n + 1);
  for (let i = n; i < v.length; i++) { e = v[i] * k + e * (1 - k); out[i] = e; }
  return out;
}
function rsiArr(c, n = 14) {
  const out = Array(c.length).fill(null);
  if (c.length <= n) return out;
  let g = 0, l = 0;
  for (let i = 1; i <= n; i++) { const d = c[i] - c[i - 1]; if (d > 0) g += d; else l -= d; }
  g /= n; l /= n;
  out[n] = l ? 100 - 100 / (1 + g / l) : 100;
  for (let i = n + 1; i < c.length; i++) {
    const d = c[i] - c[i - 1];
    g = (g * (n - 1) + Math.max(d, 0)) / n;
    l = (l * (n - 1) + Math.max(-d, 0)) / n;
    out[i] = l ? 100 - 100 / (1 + g / l) : 100;
  }
  return out;
}
function macdArr(c) {
  const f = emaArr(c, 12), s = emaArr(c, 26);
  const line = c.map((_, i) => (s[i] == null ? null : f[i] - s[i]));
  const sig = Array(c.length).fill(null);
  const first = line.findIndex(v => v != null);
  if (first >= 0) emaArr(line.slice(first), 9).forEach((v, j) => { sig[first + j] = v; });
  const hist = line.map((v, i) => (sig[i] == null ? null : v - sig[i]));
  return { macd: line, sig, hist };
}
function indicators(sym) {
  if (D.ind[sym]) return D.ind[sym];
  const c = (D.bars[sym] || []).map(b => b[4]);
  return (D.ind[sym] = { e20: emaArr(c, 20), e50: emaArr(c, 50), e200: emaArr(c, 200), rsi: rsiArr(c), ...macdArr(c) });
}

/* ---------------------------------------------------------------- charts */
const cssv = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function setupCanvas(cv, h) {
  const dpr = Math.min(window.devicePixelRatio || 1, 3);
  const w = Math.max(200, cv.parentElement.clientWidth - 0);
  cv.style.width = w + 'px';
  cv.style.height = h + 'px';
  cv.width = Math.round(w * dpr);
  cv.height = Math.round(h * dpr);
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w, h };
}
function niceTicks(lo, hi, count = 4) {
  const raw = (hi - lo) / count;
  if (!(raw > 0)) return [lo];
  const p = 10 ** Math.floor(Math.log10(raw));
  const m = raw / p;
  const step = (m < 1.5 ? 1 : m < 3 ? 2 : m < 7 ? 5 : 10) * p;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(10));
  return out;
}
const axisNum = v => (Math.abs(v) >= 1000 ? nf(0).format(v) : Math.abs(v) >= 100 ? nf(1).format(v) : nf(2).format(v));

function drawPriceChart(sym) {
  const cv = $('#chart'), lg = $('#legend');
  const all = D.bars[sym];
  if (!cv || !all || !all.length) return;
  const N = { '1M': 22, '3M': 66, '6M': 130, '1Y': 400 }[UI.range] || 66;
  const st = Math.max(0, all.length - N);
  const B = all.slice(st), I = indicators(sym), n = B.length;
  const cut = a => a.slice(st);
  const E20 = cut(I.e20), E50 = cut(I.e50), E200 = cut(I.e200), R = cut(I.rsi), M = cut(I.macd), SG = cut(I.sig), H = cut(I.hist);
  const HP = 210, HR = 62, HM = 70, G = 12, AX = 18;
  const total = HP + G + HR + G + HM + AX;
  const { ctx, w } = setupCanvas(cv, total);
  const L = 4, RX = w - 46, pw = RX - L, step = pw / n;
  const cw = Math.max(1, Math.min(10, step * 0.62));
  const X = i => L + step * (i + 0.5);
  const col = { up: cssv('--up'), dn: cssv('--dn'), grid: cssv('--line'), txt: cssv('--muted'), text: cssv('--text'), e20: cssv('--e20'), e50: cssv('--e50'), e200: cssv('--e200'), acc: cssv('--accent'), bg: cssv('--card') };
  const marks = new Map();
  const dateIx = new Map(B.map((b, i) => [b[0], i]));
  for (const k of PKEYS) for (const t of D.acc[k]?.trades || []) {
    if (t.symbol !== sym) continue;
    const i = dateIx.get(istDate(new Date(t.time)));
    if (i != null) (marks.get(i) || marks.set(i, []).get(i)).push({ side: t.side, who: k });
  }
  let lo = Infinity, hi = -Infinity;
  B.forEach((b, i) => {
    lo = Math.min(lo, b[3]); hi = Math.max(hi, b[2]);
    for (const v of [E20[i], E50[i], E200[i]]) if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  });
  const padv = (hi - lo) * 0.08 || 1;
  lo -= padv; hi += padv;
  const top = 6, pb = HP;
  const Y = v => top + ((hi - v) / (hi - lo)) * (pb - top - 4);
  const vmax = Math.max(...B.map(b => b[5])) || 1;
  const rTop = HP + G, rBot = rTop + HR, YR = v => rTop + ((100 - v) / 100) * HR;
  const mTop = rBot + G, mBot = mTop + HM;
  let mm = 0;
  for (let i = 0; i < n; i++) for (const v of [M[i], SG[i], H[i]]) if (v != null) mm = Math.max(mm, Math.abs(v));
  mm = mm || 1;
  const YM = v => mTop + HM / 2 - (v / mm) * (HM / 2 - 3);

  function line(arr, Yf, color, width = 1.4, dash) {
    ctx.beginPath(); ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dash || []);
    let on = false;
    arr.forEach((v, i) => { if (v == null) { on = false; return; } if (on) ctx.lineTo(X(i), Yf(v)); else { ctx.moveTo(X(i), Yf(v)); on = true; } });
    ctx.stroke(); ctx.setLineDash([]);
  }
  function draw(hv) {
    ctx.clearRect(0, 0, w, total);
    ctx.font = '10px system-ui, sans-serif'; ctx.textBaseline = 'middle';
    // price grid
    ctx.strokeStyle = col.grid; ctx.lineWidth = 1; ctx.fillStyle = col.txt; ctx.textAlign = 'left';
    for (const v of niceTicks(lo, hi, 4)) {
      const y = Math.round(Y(v)) + 0.5;
      if (y < top || y > pb - 2) continue;
      ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(RX, y); ctx.stroke();
      ctx.fillText(axisNum(v), RX + 4, y);
    }
    // volume
    const vh = (pb - top) * 0.2;
    B.forEach((b, i) => {
      const hgt = (b[5] / vmax) * vh;
      ctx.fillStyle = (b[4] >= b[1] ? col.up : col.dn) + '33';
      ctx.fillRect(X(i) - cw / 2, pb - hgt, cw, hgt);
    });
    // candles
    B.forEach((b, i) => {
      const upc = b[4] >= b[1], c = upc ? col.up : col.dn, x = X(i);
      ctx.strokeStyle = c; ctx.fillStyle = c; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, Y(b[2])); ctx.lineTo(x, Y(b[3])); ctx.stroke();
      const y1 = Y(Math.max(b[1], b[4])), y2 = Y(Math.min(b[1], b[4]));
      ctx.fillRect(x - cw / 2, y1, cw, Math.max(1, y2 - y1));
    });
    line(E200, Y, col.e200, 1.3, [4, 3]); line(E50, Y, col.e50); line(E20, Y, col.e20);
    // trade markers: filled = Jarvis, outlined = Ultron, dot = Friday
    for (const [i, arr] of marks) arr.forEach((m, j) => {
      const b = B[i], x = X(i), buy = m.side === 'BUY';
      const y = buy ? Y(b[3]) + 9 + j * 11 : Y(b[2]) - 9 - j * 11;
      ctx.beginPath();
      if (m.who === 'friday') { ctx.arc(x, y, 3.6, 0, 7); ctx.fillStyle = buy ? col.up : col.dn; ctx.fill(); return; }
      if (buy) { ctx.moveTo(x, y - 5); ctx.lineTo(x - 5, y + 4); ctx.lineTo(x + 5, y + 4); } else { ctx.moveTo(x, y + 5); ctx.lineTo(x - 5, y - 4); ctx.lineTo(x + 5, y - 4); }
      ctx.closePath();
      const c = buy ? col.up : col.dn;
      if (m.who === 'bot') { ctx.fillStyle = c; ctx.fill(); } else { ctx.strokeStyle = c; ctx.lineWidth = 1.6; ctx.stroke(); }
    });
    // RSI pane
    ctx.fillStyle = col.acc + '14'; ctx.fillRect(L, YR(70), pw, YR(30) - YR(70));
    ctx.strokeStyle = col.grid; ctx.lineWidth = 1;
    for (const v of [30, 70]) { const y = Math.round(YR(v)) + 0.5; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(RX, y); ctx.stroke(); ctx.setLineDash([]); ctx.fillStyle = col.txt; ctx.fillText(String(v), RX + 4, y); }
    line(R, YR, col.acc, 1.4);
    ctx.fillStyle = col.txt; ctx.textAlign = 'left'; ctx.fillText('RSI 14', L + 2, rTop + 6);
    // MACD pane
    const z = Math.round(YM(0)) + 0.5;
    ctx.strokeStyle = col.grid; ctx.beginPath(); ctx.moveTo(L, z); ctx.lineTo(RX, z); ctx.stroke();
    H.forEach((v, i) => { if (v == null) return; ctx.fillStyle = (v >= 0 ? col.up : col.dn) + '88'; const y = YM(v); ctx.fillRect(X(i) - cw / 2, Math.min(y, z), cw, Math.abs(y - z)); });
    line(M, YM, col.acc, 1.3); line(SG, YM, col.e20, 1.2);
    ctx.fillStyle = col.txt; ctx.fillText('MACD 12,26,9', L + 2, mTop + 6);
    // date axis
    ctx.fillStyle = col.txt; ctx.textAlign = 'center';
    const fmt = n > 140 ? fmtMY : fmtDM, ticks = 4;
    for (let k = 0; k <= ticks; k++) {
      const i = Math.round((k / ticks) * (n - 1));
      const x = Math.min(Math.max(X(i), L + 22), RX - 22);
      ctx.fillText(fmt.format(ymd(B[i][0])), x, mBot + AX / 2 + 2);
    }
    // crosshair
    if (hv != null) {
      const x = Math.round(X(hv.i)) + 0.5;
      ctx.strokeStyle = col.text + '88'; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, mBot); ctx.stroke();
      if (hv.y != null && hv.y > top && hv.y < pb) {
        ctx.beginPath(); ctx.moveTo(L, hv.y + 0.5); ctx.lineTo(RX, hv.y + 0.5); ctx.stroke(); ctx.setLineDash([]);
        const v = hi - ((hv.y - top) / (pb - top - 4)) * (hi - lo);
        ctx.fillStyle = col.text; ctx.fillRect(RX, hv.y - 8, w - RX, 16);
        ctx.fillStyle = col.bg; ctx.textAlign = 'left'; ctx.fillText(axisNum(v), RX + 3, hv.y);
      }
      ctx.setLineDash([]);
    }
  }
  function legend(i) {
    const b = B[i], prev = i > 0 ? B[i - 1][4] : st > 0 ? all[st - 1][4] : null;
    const ch = prev ? (b[4] / prev - 1) * 100 : null;
    lg.innerHTML = `<b>${dayLabel(b[0])}</b> &nbsp;O ${num(b[1])} H ${num(b[2])} L ${num(b[3])} C <b class="${tone(ch)}">${num(b[4])}</b> <span class="${tone(ch)}">${pct(ch)}</span><br>`
      + `<span class="k e20">EMA20 ${num(E20[i])}</span> · <span class="k e50">EMA50 ${num(E50[i])}</span>`
      + (E200[i] != null ? ` · <span class="k e200">EMA200 ${num(E200[i])}</span>` : '')
      + ` · Vol ${compact(b[5])} · RSI ${num(R[i], 0)} · MACD ${num(M[i])}`;
  }
  draw(null); legend(n - 1);
  let hideT = null;
  const pick = e => {
    const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    const i = Math.min(n - 1, Math.max(0, Math.floor((x - L) / step)));
    draw({ i, y }); legend(i);
  };
  cv.onpointerdown = e => { clearTimeout(hideT); pick(e); };
  cv.onpointermove = e => { if (e.pointerType === 'mouse' || e.buttons || e.pressure) pick(e); };
  cv.onpointerup = e => { if (e.pointerType !== 'mouse') { clearTimeout(hideT); hideT = setTimeout(() => { draw(null); legend(n - 1); }, 3000); } };
  cv.onpointerleave = e => { if (e.pointerType === 'mouse') { draw(null); legend(n - 1); } };
  cv.onpointercancel = () => { clearTimeout(hideT); hideT = setTimeout(() => { draw(null); legend(n - 1); }, 1500); };
}

function drawLines(cv, dates, series, h = 190) {
  if (!cv) return;
  const { ctx, w } = setupCanvas(cv, h);
  const L = 4, RX = w - 44, top = 8, bot = h - 20, n = dates.length;
  const col = { grid: cssv('--line'), txt: cssv('--muted'), text: cssv('--text') };
  let lo = 0, hi = 0;
  series.forEach(s => s.vals.forEach(v => { if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }));
  const pad = (hi - lo) * 0.12 || 1;
  lo -= pad; hi += pad;
  const X = i => (n === 1 ? (L + RX) / 2 : L + (i / (n - 1)) * (RX - L));
  const Y = v => top + ((hi - v) / (hi - lo)) * (bot - top);
  ctx.font = '10px system-ui, sans-serif'; ctx.textBaseline = 'middle';
  for (const v of niceTicks(lo, hi, 4)) {
    const y = Math.round(Y(v)) + 0.5;
    ctx.strokeStyle = Math.abs(v) < 1e-9 ? col.txt : col.grid; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(RX, y); ctx.stroke();
    ctx.fillStyle = col.txt; ctx.textAlign = 'left'; ctx.fillText((v > 0 ? '+' : '') + nf(Math.abs(v) < 10 ? 1 : 0).format(v) + '%', RX + 4, y);
  }
  for (const s of series) {
    ctx.beginPath(); ctx.strokeStyle = s.color; ctx.lineWidth = s.width || 2; ctx.setLineDash(s.dash || []);
    let on = false;
    s.vals.forEach((v, i) => { if (v == null) return; if (on) ctx.lineTo(X(i), Y(v)); else { ctx.moveTo(X(i), Y(v)); on = true; } });
    ctx.stroke(); ctx.setLineDash([]);
    const li = s.vals.length - 1;
    if (s.vals[li] != null) { ctx.fillStyle = s.color; ctx.beginPath(); ctx.arc(X(li), Y(s.vals[li]), 3, 0, 7); ctx.fill(); }
  }
  ctx.fillStyle = col.txt; ctx.textAlign = 'left';
  if (n) ctx.fillText(fmtDM.format(ymd(dates[0])), L, h - 8);
  ctx.textAlign = 'right';
  if (n > 1) ctx.fillText(fmtDM.format(ymd(dates[n - 1])), RX, h - 8);
}

/* ---------------------------------------------------------------- helpers for views */
const RULE_NAME = { R1: 'Reversal', R2: 'Breakout', R3: 'Trend (MACD)', CALL: 'Outside calls', MOM: 'Momentum', M5: 'Model pick', M7: 'Steady momentum' };
const PROFILES = {
  bot: { name: 'Jarvis', tag: 'Limited cash', desc: st => `${rs(st.start_capital || 100000, 0)}, up to ${st.bot_max_positions || 10} stocks, ${rs(st.bot_trade_amount || 10000, 0)} a buy` },
  every: { name: 'Ultron', tag: 'Unlimited cash', desc: st => `every buy signal, ${rs(st.every_trade_amount || 20000, 0)} a buy, no limit on money or stocks` },
  vision: { name: 'Vision', tag: 'Monthly momentum', desc: () => `${rs(100000, 0)}, holds the 10 strongest stocks by 6- and 12-month return, re-ranked once a month; cash while NIFTY is below its 200-day EMA` },
  friday: { name: 'Friday', tag: 'One trade a day, compounding', desc: () => `${rs(100000, 0)} start, the best-scoring signal with all its cash, sold the same day at +2%, -1% or 3:15 pm` },
  karen: { name: 'Karen', tag: 'Outside calls', desc: () => `${rs(100000, 0)}, up to 10 stocks, ${rs(10000, 0)} a buy. Follows insiders buying their own company, big funds' deals and broker rating changes instead of chart signals` },
  veronica: { name: 'Veronica', tag: 'Model picks, held 5 sessions', desc: () => `${rs(100000, 0)}, up to 25 stocks. After each close a model scores about 500 liquid NSE stocks and she buys the 5 best at the next open, each with 1/25 of the account. Every stock is sold at the open after 5 sessions. No stop-loss, no news check` },
  mark7: { name: 'Mark 7', tag: 'Steady momentum, monthly', desc: () => `${rs(100000, 0)}, up to 15 stocks that rose steadily over 6 and 12 months, picked from about 500 liquid NSE stocks and re-ranked at the first close of each month. Calmer stocks get more money, at most 10% each. All sizes are halved while NIFTY is below its 200-day EMA. No stop-loss, no news check` },
};
const PKEYS = ['bot', 'every', 'friday', 'vision', 'karen', 'veronica', 'mark7'];
const PNAME = k => PROFILES[k]?.name || (k === 'mine' ? 'You' : k);
const srcText = s => ({ app: 'You', stop: 'Stop-loss' }[s] || '');
function isAMO(o) { return !inSession(new Date(o.created)); }
function statusText(o) {
  if (o.status === 'open') return isAMO(o) ? 'AMO · open' : 'Open';
  return { filled: 'Executed', rejected: 'Rejected', cancelled: 'Cancelled', expired: 'Expired' }[o.status] || o.status;
}
function chipsFor(sym) {
  const g = SIG(sym), out = [];
  if (g) {
    g.buy.forEach(r => out.push(`<span class="chip buy">BUY ${esc(r)}</span>`));
    if (g.watch.length) out.push('<span class="chip warn">WATCH</span>');
    if (g.exit_hint && (POS('bot', sym) || POS('every', sym))) out.push('<span class="chip sell">EXIT?</span>');
    if (g.cautions.length) out.push(`<span class="chip">⚠ ${g.cautions.length}</span>`);
  }
  const nn = NEWS(sym).length;
  if (nn) out.push(`<span class="chip info">NEWS ${nn}</span>`);
  if (POS('bot', sym)) out.push('<span class="chip me">JARVIS</span>');
  if (POS('every', sym)) out.push('<span class="chip bot">ULTRON</span>');
  if (POS('friday', sym)) out.push('<span class="chip info">FRIDAY</span>');
  if (POS('vision', sym)) out.push('<span class="chip warn">VISION</span>');
  if (POS('karen', sym)) out.push('<span class="chip kar">KAREN</span>');
  if (POS('veronica', sym)) out.push('<span class="chip ver">VERONICA</span>');
  if (POS('mark7', sym)) out.push('<span class="chip mk7">MARK 7</span>');
  return out.join('');
}
function acctSeg() {
  return `<div class="seg wrap" style="margin-bottom:10px">${[['bot', 'Jarvis'], ['every', 'Ultron'], ['friday', 'Friday'], ['vision', 'Vision'], ['karen', 'Karen'], ['veronica', 'Veronica'], ['mark7', 'Mark 7']].map(([k, t]) =>
    `<button class="${UI.acct === k ? 'on' : ''}" data-act="acct" data-v="${k}">${t}</button>`).join('')}</div>`;
}
function reservedCash(A) {
  return (A?.orders || []).filter(o => o.status === 'open' && o.side === 'BUY').reduce((s, o) => {
    const px = o.type === 'LIMIT' ? o.limit : Q(o.symbol)?.ltp || 0;
    return s + (o.amount || (o.qty || 0) * px) * (1 + (D.meta?.settings?.cost_pct || 0.0012));
  }, 0);
}
function notReadyHTML() {
  return `<div class="card prose"><h2>Waiting for the first engine run</h2>
    <p>The app is installed, but the engine on GitHub has not produced any data yet. The first run takes about two minutes after it starts.</p>
    <p class="note">${D.error && D.error !== 'not-ready' ? 'Last error: ' + esc(D.error) : ''}</p>
    <div class="btnrow"><button class="btn small" data-act="refresh">Check again</button>
    <a class="btn small line" href="https://github.com/${esc(S.owner)}/${esc(S.repo)}/actions" target="_blank" rel="noopener">Open GitHub Actions</a></div></div>`;
}
function failBanner() {
  const notes = D.meta?.notes || [];
  const f = notes.find(n => String(n).startsWith('FAILED'));
  return f ? `<a class="banner bad" href="#/status" style="display:block"><b>Last engine run failed (${esc(D.meta.last_mode)}).</b> Tap for details.</a>` : '';
}

/* ---------------------------------------------------------------- views */
const V = {};

/* ---------------------------------------------------------------- today: the daily assessment */
const BOT_COLOR = { bot: '--accent', every: '--e50', friday: '--e200', vision: '--e20', karen: '--karen', veronica: '--veronica', mark7: '--mark7' };
function botCard(b) {
  const col = `var(${BOT_COLOR[b.key] || '--accent'})`;
  if (!b.started || b.total_pct == null) {
    return `<section class="card td-bot" style="--bc:${col}"><div class="td-head"><div class="td-name"><i></i>${esc(b.name)}</div><span class="pill">Not started</span></div>
      <ul class="td-pts">${(b.points || []).map(p => `<li>${pretty(p)}</li>`).join('')}</ul></section>`;
  }
  const st = b.stats || {}, v = b.verdict;
  const pill = v === 'ahead' ? `<span class="pill good">Ahead of NIFTY ${pct(b.vs_nifty, 1)}</span>` : v === 'behind' ? `<span class="pill bad">Behind NIFTY ${pct(b.vs_nifty, 1)}</span>` : `<span class="pill">${v === 'idle' ? 'No trades yet' : 'New'}</span>`;
  const pts = b.points || [], isWarn = p => /^Warning|^Self-correction|only .* above its stop/.test(p), next = pts.find(p => p.startsWith('Next session: '));
  const warns = pts.filter(isWarn), rest = pts.filter(p => !isWarn(p) && p !== next);
  const tr = (b.trades || []).map(t => `<a class="td-tr" href="#/stock/${enc(t.symbol)}"><span class="chip ${t.side === 'BUY' ? 'buy' : 'sell'}">${t.side}</span><span class="m"><b>${esc(t.symbol)}</b>
      <span class="muted small">${t.qty} × ${rs(t.price)}${t.time ? ' · ' + fmtHM.format(new Date(t.time)) : ''}</span></span>${t.pnl != null ? `<span class="r ${tone(t.pnl)}">${srs(t.pnl, 0)}<small>${pct(t.pnl_pct, 1)}</small></span>` : ''}</a>`).join('');
  return `<section class="card td-bot" style="--bc:${col}">
    <div class="td-head"><a class="td-name" href="#/portfolio" data-act="acct" data-v="${esc(b.key)}" data-go="1"><i></i>${esc(b.name)}</a>${pill}</div>
    <div class="td-nums"><div><div class="k">Today</div><div class="v ${tone(b.day_pnl)}">${srs(b.day_pnl, 0)}</div><div class="s ${tone(b.day_pct)}">${pct(b.day_pct)}</div></div>
      <div><div class="k">Since start</div><div class="v ${tone(b.total_pct)}">${pct(b.total_pct)}</div><div class="s muted">NIFTY ${pct(b.nifty_pct)}</div></div>
      <div><div class="k">Holdings</div><div class="v">${b.holdings}</div><div class="s muted">${b.cash != null ? 'cash ' + rs(b.cash, 0) : 'in use ' + rs(b.invested, 0)}</div></div></div>
    ${tr ? `<div class="td-trades">${tr}</div>` : ''}
    ${warns.length ? `<ul class="td-pts">${warns.map(p => `<li class="warn">${pretty(p)}</li>`).join('')}</ul>` : ''}
    ${next ? `<div class="td-next"><b>Next session</b> ${pretty(next.replace(/^Next session: (.)/, (m, c) => c.toUpperCase()))}</div>` : ''}
    <details class="fold"><summary>Details</summary><div class="td-mini"><span>Closed <b>${st.closed ?? 0}</b></span><span>Won <b>${st.closed ? st.win_pct + '%' : '–'}</b></span>
      <span>Profit factor <b>${st.profit_factor != null && st.closed ? num(st.profit_factor) : '–'}</b></span><span>Deepest fall <b>${st.max_drop_pct ? pct(-st.max_drop_pct, 1) : '–'}</b></span></div>
      <ul class="td-pts">${rest.map(p => `<li>${pretty(p)}</li>`).join('')}</ul></details></section>`;
}
V.today = {
  title: 'Today',
  html() {
    if (!D.meta) return notReadyHTML();
    const days = D.daily?.days || [];
    const top = failBanner() + newVersionBanner() + updateBanner() + installCard() + compareCard();
    if (!days.length) {
      return top + '<section class="card"><h3>Daily report</h3><div class="note">The first report arrives after the next market close (about 4:20 pm).</div></section>';
    }
    UI.day = Math.max(0, Math.min(days.length - 1, UI.day));
    const d = days[UI.day], n = d.nifty || {};
    for (const b of d.bots || []) for (const t of b.trades || [])       // reports written before 22 Dec have no times: take them from the account
      t.time ||= (D.acc[b.key]?.trades || []).find(x => x.symbol === t.symbol && x.side === t.side && x.price === t.price && istDate(new Date(x.time)) === d.date)?.time;
    const sc = D.signals?.scanned;
    const ahead = (d.bots || []).filter(b => b.verdict === 'ahead').length, judged = ahead + (d.bots || []).filter(b => b.verdict === 'behind').length;
    return top + `<section class="card hero">
        <div class="row2"><button class="h-nav" data-act="day" data-v="1" ${UI.day >= days.length - 1 ? 'disabled' : ''} aria-label="Earlier day">‹</button>
          <div class="h-date">Report for ${dayLabel(d.date)}${UI.day === 0 ? '<small>Latest close</small>' : ''}</div>
          <button class="h-nav" data-act="day" data-v="-1" ${UI.day <= 0 ? 'disabled' : ''} aria-label="Later day">›</button></div>
        <div class="h-nifty"><span>NIFTY 50</span><b>${num(n.close)}</b><span class="${tone(n.day_pct)}">${pct(n.day_pct)}</span></div>
        ${judged ? `<div class="h-line">${ahead} of the ${plural(judged, 'bot')} that ${judged === 1 ? 'has' : 'have'} traded ${ahead === 1 ? 'is' : 'are'} ahead of NIFTY.</div>` : ''}
        <div class="h-sub">Written ${whenIn(d.generated)}${sc && UI.day === 0 ? ` · ${sc.stocks} stocks scanned` : ''}</div></section>
      ${(d.bots || []).map(botCard).join('')}
      <a class="card rv-link" href="#/review"><div><b>Review</b><div class="note">Our trades: what went wrong and why. The market: what moved, why, and what we missed</div></div><span>›</span></a>
      <div class="note" style="text-align:center;margin:4px 0 10px">Paper money only. A few weeks of results say little about a strategy.</div>`;
  },
  mount() { drawCompare(); },
};

/* ---------------------------------------------------------------- review: what went wrong, what to improve */
function rvList(title, cls, items) {
  return items?.length ? `<div class="rv-h ${cls}">${title}</div><ul class="td-pts rv-${cls}">${items.map(x => `<li>${pretty(x)}</li>`).join('')}</ul>` : '';
}
function rvBot(b) {
  const col = `var(${BOT_COLOR[b.key] || '--accent'})`;
  return `<section class="card td-bot" style="--bc:${col}"><div class="td-head"><div class="td-name"><i></i>${esc(b.name)}</div>
      <span class="pill ${b.ret_pct == null || b.nifty_pct == null ? '' : b.ret_pct >= b.nifty_pct ? 'good' : 'bad'}">${b.ret_pct == null ? 'No figures' : pct(b.ret_pct) + ' · NIFTY ' + pct(b.nifty_pct)}</span></div>
    <div class="td-mini"><span>Closed <b>${b.closed}</b></span><span>Won <b>${b.wins}</b></span><span>Booked <b class="${tone(b.net)}">${srs(b.net, 0)}</b></span></div>
    ${b.note ? `<div class="note" style="margin-top:8px">${esc(b.note)}</div>` : ''}${rvList('What went well', 'well', b.well)}${rvList('What went wrong', 'wrong', b.wrong)}${rvList('What to improve', 'imp', b.improve)}</section>`;
}
function rvTrade(t) {
  const ab = t.at_buy;
  return `<a class="rv-tr" href="#/stock/${enc(t.symbol)}"><div class="row2"><div><b>${esc(t.symbol)}</b> <span class="muted small">${esc(PNAME(t.account))}${t.rule ? ' · ' + esc(t.rule) : ''} · ${dayLabel(t.in)} → ${dayLabel(t.out)}</span></div>
      <b class="${tone(t.pnl)}">${pct(t.pnl_pct, 1)}</b></div>
    <div class="rv-tags">${(t.tags || []).map(g => `<span class="chip ${['tight', 'early', 'never', 'gaveback', 'fast', 'overheated', 'extended', 'gap', 'market'].includes(g) ? 'warn' : 'buy'}">${esc(D.review?.tags?.[g] || g)}</span>`).join('')}</div>
    <div class="o-sub">${pretty(t.verdict || '')}</div>
    ${ab ? `<div class="o-sub2">At the buy: RSI ${num(ab.rsi, 0)} · ${pct(ab.above_ema20_pct, 1)} vs 20-day EMA · volume ${num(ab.vol_x, 1)}× · open ${pct(ab.gap_pct, 1)} vs signal close${t.reason ? ' · sold: ' + pretty(t.reason) : ''}</div>` : ''}</a>`;
}
/* Self-correction: what a losing bot changed by itself (engine/correct.py) */
const FIX_TYPE = { correct: ['Corrected', 'warn'], undo: ['Undone', 'sell'], keep: ['Kept', 'buy'], release: ['Full size', 'buy'] };
function correctionCard() {
  const C = D.corrections;
  if (!C?.bots) return '';
  const rows = PKEYS.map(k => [k, C.bots[k]]).filter(([, b]) => b);
  const item = e => { const [t, c] = e.type === 'correct' && !e.opt && C.bots[e.account]?.mode === 'fix' ? ['No change', ''] : FIX_TYPE[e.type] || ['', '']; return `<div class="ev"><div class="row2"><span class="chip ${c}">${t}</span><span class="muted small">${dayLabel(e.date)}</span></div><div class="o-sub">${pretty(e.text)}</div></div>`; };
  const log = C.log || [];
  return `<section class="card"><h3>Self-correction</h3><div class="note">After 5 losses in a row, or a 5% fall from its high, a bot corrects itself.</div>
    <ul class="td-pts">${rows.map(([k, b]) => `<li><b>${esc(PNAME(k))}</b>: ${pretty(b.status || 'Normal rules.')}</li>`).join('')}<li><b>Vision</b>: left alone. In past prices, cutting it back after a fall cost more than it saved.</li><li><b>Veronica</b>: left alone. She repeats her past-data test exactly, so that the two can be compared.</li><li><b>Mark 7</b>: left alone, for the same reason.</li></ul>
    ${log.length ? log.slice(0, 3).map(item).join('') : '<div class="note" style="margin-top:8px">No corrections so far.</div>'}
    ${log.length > 3 ? `<details class="fold"><summary>Earlier corrections</summary>${log.slice(3, 40).map(item).join('')}</details>` : ''}
    <details class="fold"><summary>How it works</summary><ul class="td-pts"><li>Jarvis and Ultron change one rule, picked from a fixed list. The change must match what their losing trades had in common, and must have done better on the last year of prices.</li>
      <li>Every 20 sessions the change is checked again. If the bot would have done better without it, it is undone.</li><li>Karen and Friday buy at half size until two trades win, or for 20 sessions. Their trades cannot be replayed on past prices.</li><li>Only new buys are affected.</li></ul></details></section>`;
}
/* ---------------------------------------------------------------- market study: what moved, why, and what usually comes next */
const MV_PERIODS = [['day', 'Today'], ['week', 'Week'], ['month', 'Month'], ['year', 'Year']];
const MV_LISTS = [['moves', 'Movers', [['gain', 'Went up', 'up'], ['lose', 'Went down', 'down']]],
  ['hl', '52-week highs and lows', [['high', 'New highs', 'highs'], ['low', 'New lows', 'lows']]]];
function mvRow(r, st, l) {
  const { p, open } = UI.mv, key = `${p}:${r.s}`, w = l === 'gain' || l === 'lose' ? st.why?.[key] : null;
  const name = st.names?.[r.s], on = open === key && w, L = st.labels || {};
  const right = `<div class="r"><b>${num(r.c)}</b><span class="${tone(r.p)}">${pct(r.p)}</span></div>`;
  const sub = r.at ? `${l === 'high' ? 'High' : 'Low'} ${num(r.lvl)} on ${pretty(r.at)} · now ${pct(r.off, 1)}`
    : w?.had ? `Held by ${esc(w.had.map(h => h.split(' (')[0]).join(', '))}` : w?.news?.sure ? esc(w.news.title) : w ? esc(L.blocks?.[w.tag] || 'Tap to see why') : '';
  const head = `<div class="mv-l"><b>${esc(r.s)}</b>${name && name !== r.s ? `<span class="muted small"> ${esc(name)}</span>` : ''}<div class="o-sub">${sub}</div></div>${right}`;
  if (!w) return STOCK.has(r.s) ? `<a class="mv" href="#/stock/${enc(r.s)}">${head}</a>` : `<div class="mv">${head}</div>`;
  return `<button class="mv" data-act="mvopen" data-v="${esc(key)}" aria-expanded="${!!on}">${head}</button>${on ? `<div class="mv-why">
    ${w.news ? `<div class="rv-h">${w.news.sure ? 'Likely reason' : 'In the news then (may not be the reason)'}</div><a class="lnk" href="${esc(safeUrl(w.news.url))}" target="_blank" rel="noopener">${esc(w.news.title)}</a><div class="o-sub2">${esc(w.news.source || '')} · ${when(w.news.time)}</div>`
      : p === 'month' ? '' : '<div class="rv-h">Likely reason</div><div class="o-sub">No headline explains it.</div>'}
    ${w.during?.length ? `<div class="rv-h">During the move</div><ul class="td-pts">${w.during.map(x => `<li>${pretty(x)}</li>`).join('')}</ul>` : ''}
    <div class="rv-h">Just before it</div><div class="rv-tags">${w.before?.length ? w.before.map(t => `<span class="chip info">${esc(L.setups?.[t] || t)}</span>`).join(' ') : '<span class="o-sub">None of the setups we track was there.</span>'}</div>
    ${w.had ? `<div class="rv-h well">A bot had it</div><div class="o-sub">${pretty(w.had.join(', '))}</div>` : w.missed ? `<div class="rv-h wrong">Why no bot had it</div><div class="o-sub">${pretty(w.missed)}</div>` : ''}
    ${STOCK.has(r.s) ? `<a class="linkbtn" href="#/stock/${enc(r.s)}">Open ${esc(r.s)}</a>` : ''}</div>` : ''}`;
}
/* One plain sentence per kind of event, from the 5-year numbers. "vs" is against the average stock over the same sessions. */
function pastCards() {
  const P = D.past;
  if (!P?.events) return '';
  const verdict = k => ({ yes: ['Did better after', 'good'], no: ['Did worse after', 'bad'] }[P.verdicts?.[k]] || ['No clear edge', '']);
  const any = P.base?.then || {};
  const then = { high52: t => `${t.higher20?.pct}% made a higher high within 20 sessions, ${t.higher60?.pct}% within 60. Within 20 sessions ${t.plus5_20?.pct}% touched +5% and ${t.minus5_20?.pct}% touched −5% (any stock: ${any.plus5_20?.pct}% and ${any.minus5_20?.pct}%).`,
    low52: t => `${t.lower20?.pct}% fell to a lower low within 20 sessions, ${t.lower60?.pct}% within 60. Within 20 sessions ${t.plus5_20?.pct}% touched +5% and ${t.minus5_20?.pct}% touched −5% (any stock: ${any.plus5_20?.pct}% and ${any.minus5_20?.pct}%).` };
  const undone = (k, t) => (k.startsWith('lose') ? `${t.undone20?.pct}% were back at the price they fell from within 20 sessions, ${t.undone60?.pct}% within 60.`
    : `${t.undone20?.pct}% gave the whole gain back within 20 sessions, ${t.undone60?.pct}% within 60.`);
  const row = k => {
    const e = P.events[k];
    if (!e?.d20) return '';
    const [t, c] = verdict(k);
    return `<div class="ev"><div class="row2"><b>${esc(P.labels.events[k])}</b><span class="pill ${c}">${t}</span></div>
      <div class="ev-n"><span>Next 5 <b class="${tone(e.d5?.ex)}">${signed(e.d5?.ex, 1)}</b></span><span>20 <b class="${tone(e.d20.ex)}">${signed(e.d20.ex, 1)}</b></span><span>60 <b class="${tone(e.d60?.ex)}">${signed(e.d60?.ex, 1)}</b></span><span class="muted">${num(e.n, 0)} cases</span></div>
      <div class="o-sub">${(then[k] || (x => undone(k, x)))(e.then || {})}</div>
      <div class="o-sub2">20 sessions, by year: ${Object.entries(e.years || {}).map(([y, v]) => `${y} ${signed(v, 1)}`).join(' · ')}</div></div>`;
  };
  return `<section class="card"><h3>Highs, lows and what came next</h3><div class="note">${dayLabel(P.from)} ${P.from.slice(0, 4)} to ${dayLabel(P.to)} ${P.to.slice(0, 4)}, ${num(P.stocks, 0)} stocks. The numbers are points ahead of or behind the average stock over the next 5, 20 and 60 sessions.</div>
      ${['high52', 'gain_day', 'gain_week', 'gain_month', 'gain_year'].map(row).join('')}<div class="rv-h">And the ones that fell</div>${['low52', 'lose_day', 'lose_week', 'lose_month', 'lose_year'].map(row).join('')}
      <div class="note" style="margin-top:10px">Uses today's stock list. Companies that fell and dropped out of the NIFTY 500 are missing, so fallen stocks look safer here than they were.</div></section>`;
}
function studyHTML() {
  const st = D.study;
  if (st == null) return '<div class="card"><div class="skel"></div><div class="skel"></div></div>';
  if (!st) return '<div class="card empty">The first market study is written after the next market close (about 4:20 pm).</div>' + pastCards();
  const m = UI.mv, G = st.lists[m.g] || st.lists.all;
  if (m.p === 'year') m.l = 'moves';
  const P = G[m.p], parts = MV_LISTS.find(([k]) => k === m.l)[2], pat = st.patterns || {}, L = st.labels || {};
  const past = r => (r.past ? `<b class="${tone(r.past.ex)}">${signed(r.past.ex, 1)}</b>` : '–');
  return `<section class="card hero"><div class="h-date">${dayLabel(st.date)}</div>
      <div class="h-line">${st.lists.all.day.up} stocks rose and ${st.lists.all.day.down} fell. ${st.lists.all.day.highs} made a new 52-week high, ${st.lists.all.day.lows} a new 52-week low.</div>
      <div class="h-sub">${st.stocks} stocks that trade ₹5 crore or more a day · written ${when(st.updated)}</div></section>
    <section class="card"><h3>What we learned so far</h3><ul class="td-pts rv-imp">${(st.lessons || []).map(x => `<li>${x.k === 'test' ? '<b>To test:</b> ' : ''}${pretty(x.t)}</li>`).join('')}</ul>
      <div class="note" style="margin-top:8px">Nothing changes by itself. You decide what gets tested and what goes live.</div></section>
    ${st.lists.n50 ? `<div class="seg" style="margin-bottom:8px">${[['all', 'All stocks'], ['n50', 'NIFTY 50']].map(([k, t]) => `<button class="${m.g === k ? 'on' : ''}" data-act="mv" data-k="g" data-v="${k}">${t}</button>`).join('')}</div>` : ''}
    <div class="seg" style="margin-bottom:8px">${MV_PERIODS.map(([k, t]) => `<button class="${m.p === k ? 'on' : ''}" data-act="mv" data-k="p" data-v="${k}">${t}</button>`).join('')}</div>
    ${m.p === 'year' ? '' : `<div class="seg" style="margin-bottom:8px">${MV_LISTS.map(([k, t]) => `<button class="${m.l === k ? 'on' : ''}" data-act="mv" data-k="l" data-v="${k}">${t}</button>`).join('')}</div>`}
    ${parts.map(([k, t, n]) => `<section class="card flush"><h3>${t} <span class="muted">${P[n]}</span></h3>${P[k]?.length ? P[k].slice(0, 10).map(r => mvRow(r, st, k)).join('') : '<div class="empty">None in this period.</div>'}</section>`).join('')}
    <div class="note" style="margin:-4px 4px 12px">Up to 10 of each. ${m.l === 'moves' ? (m.p === 'year' ? 'Change since a year ago.' : 'Tap a stock to see why it moved. The headline is a likely reason, not a proof.') : 'The % is the change over the period.'}</div>
    ${pastCards()}
    <section class="card"><h3>Setups before big weekly gains</h3><div class="note">Weeks since the trial began: ${pat.weeks || 0}. "Top 10": how many of the ${pat.gainers || 0} biggest weekly gainers had the setup just before. "Times": every stock that had it, and what share of those rose or fell 5% in the week (any stock: ${pat.stocks ? Math.round(100 * pat.rose / pat.stocks) : '–'}% rose). "Past": points against the average stock over 20 sessions, from the 4-year numbers.</div>
      <div class="mtw"><table class="mst"><thead><tr><th>Setup</th><th>Top 10</th><th>Times</th><th>Rose 5%</th><th>Fell 5%</th><th>Past</th></tr></thead><tbody>
      ${(pat.setups || []).map(r => `<tr><td>${esc(L.setups?.[r.key] || r.key)}</td><td>${r.top}</td><td>${r.n}</td><td>${Math.round(100 * r.rose / r.n)}%</td><td>${Math.round(100 * r.fell / r.n)}%</td><td>${past(r)}</td></tr>`).join('')}</tbody></table></div></section>
    <section class="card"><h3>What kept the bots out</h3><div class="note">Big weekly gainers no bot had, by the rule that said no. "Past" is what happened when stocks were bought against that rule, in points against the average stock over 20 sessions.</div>
      <div class="mtw"><table class="mst"><thead><tr><th>Reason</th><th>Gainers</th><th>Past</th></tr></thead><tbody>${(pat.blocks || []).map(r => `<tr><td>${esc(L.blocks?.[r.key] || r.key)}</td><td>${r.n}</td><td>${past(r)}</td></tr>`).join('')}</tbody></table></div></section>
    ${(st.days || []).length > 1 ? `<section class="card"><h3>Earlier days</h3>${st.days.slice(1).map(d => `<div class="ev"><div class="row2"><b>${dayLabel(d.date)}</b><span class="muted small">${d.up} up · ${d.down} down</span></div>
      ${[...d.gain, ...d.lose].map(x => `<div class="o-sub"><b class="${tone(x.p)}">${esc(x.s)} ${pct(x.p, 1)}</b> ${x.had ? 'A bot had it. ' : ''}${esc(x.news || L.blocks?.[x.tag] || '')}</div>`).join('')}</div>`).join('')}</section>` : ''}`;
}

V.review = {
  title: 'Review',
  detail: true,
  html() {
    const top = `<div class="seg" style="margin-bottom:10px">${[['bots', 'Our trades'], ['market', 'Market study']].map(([k, t]) => `<button class="${UI.rvm === k ? 'on' : ''}" data-act="rvm" data-v="${k}">${t}</button>`).join('')}</div>`;
    if (UI.rvm === 'market') return top + studyHTML();
    const R = D.review;
    if (!R) return top + `<div class="card empty">The first review is written after the next market close (about 4:20 pm).</div>`;
    const kinds = [['day', 'Day'], ['week', 'Week'], ['month', 'Month'], ['all', 'Whole trial']];
    const list = UI.rv === 'all' ? [R.all] : (R[UI.rv] || []);
    UI.rvi = Math.max(0, Math.min(list.length - 1, UI.rvi));
    const P = list[UI.rvi];
    const label = P ? (UI.rv === 'day' ? dayLabel(P.to) : UI.rv === 'week' ? `Week of ${dayLabel(P.from)}` : UI.rv === 'all' ? `${dayLabel(P.from)} to ${dayLabel(P.to)}` : esc(P.label)) : '';
    const shown = (R.trades || []).filter(t => !P || (t.out >= P.from && t.out <= P.to)).slice(0, 60);
    return top + `<div class="seg small" style="margin-bottom:10px">${kinds.map(([k, t]) => `<button class="${UI.rv === k ? 'on' : ''}" data-act="rv" data-v="${k}">${t}</button>`).join('')}</div>
      ${P ? `<section class="card hero"><div class="row2"><button class="h-nav" data-act="rvi" data-v="1" ${UI.rvi >= list.length - 1 ? 'disabled' : ''} aria-label="Earlier">‹</button>
          <div class="h-date">${label}<small>NIFTY ${pct(P.nifty_pct)}</small></div><button class="h-nav" data-act="rvi" data-v="-1" ${UI.rvi <= 0 ? 'disabled' : ''} aria-label="Later">›</button></div>
        <div class="h-sub">${UI.rv === 'day' ? 'Suggestions appear in the week and month reviews, once a mistake has repeated at least 3 times.' : 'A suggestion appears only when the same mistake has shown up at least 3 times. These are ideas to test. What the bots change themselves is under Self-correction.'}</div></section>
        ${correctionCard()}${P.bots.map(rvBot).join('')}` : '<div class="card empty">No review for this period yet.</div>'}
      <section class="card flush"><h3>Trade post-mortems (${shown.length})</h3>${shown.length ? shown.map(rvTrade).join('') : '<div class="empty">No closed trades in this period.</div>'}</section>`;
  },
  mount() { if (UI.rvm === 'market') loadStudy(); },
};

V.watchlist = {
  title: 'Watchlist',
  html() {
    if (!D.meta) return notReadyHTML();
    const tabs = [['mine', 'My stocks'], ['bots', 'Bots’ stocks']];
    if (!tabs.some(([k]) => k === UI.wl)) UI.wl = 'mine';       // older versions had one tab for every list
    const sorts = [['list', 'List order'], ['signals', 'Signals first'], ['chg-desc', 'Top gainers'], ['chg-asc', 'Top losers'], ['price-asc', 'Price: low → high'], ['price-desc', 'Price: high → low'], ['name', 'Name A–Z']];
    return failBanner() + updateBanner() + installCard() + `<div class="indices scroll-x" id="ix">${indicesHTML()}</div>
      <div class="seg" style="margin-bottom:10px">${tabs.map(([k, t]) => `<button class="${UI.wl === k ? 'on' : ''}" data-act="wl" data-v="${k}">${t} <span class="muted">${stocks().filter(s => inList(s, k)).length}</span></button>`).join('')}</div>
      <div class="tools"><input id="wl-q" type="search" placeholder="Search symbol or name" value="${esc(UI.q)}" autocomplete="off">
      <select id="wl-sort">${sorts.map(([k, t]) => `<option value="${k}" ${UI.sort === k ? 'selected' : ''}>${t}</option>`).join('')}</select></div>
      <div id="wl-list">${wlListHTML()}</div>`;
  },
  soft() { const ix = $('#ix'), l = $('#wl-list'); if (!ix || !l) return false; ix.innerHTML = indicesHTML(); l.innerHTML = wlListHTML(); return true; },
  mount() {
    $('#wl-q')?.addEventListener('input', e => { UI.q = e.target.value; $('#wl-list').innerHTML = wlListHTML(); });
    $('#wl-sort')?.addEventListener('change', e => { UI.sort = e.target.value; LS.set('sort', UI.sort); $('#wl-list').innerHTML = wlListHTML(); });
  },
};
function indicesHTML() {
  return Object.entries(D.quotes?.indices || {}).map(([n, q]) =>
    `<div class="ix"><div class="ix-n">${esc(n)}</div><div class="ix-v">${num(q.ltp)}</div><div class="ix-c ${tone(q.chg)}">${signed(q.chg)} (${pct(q.pct)})</div></div>`).join('');
}
/* Two lists: the stocks you chose, and the ones the bots hold or found by themselves in the NIFTY 500. */
const inList = (s, k) => (k === 'mine' ? !(s.lists || []).includes('N500') : (s.lists || []).includes('N500') || PKEYS.some(b => POS(b, s.symbol)));
function wlItems() {
  let arr = stocks().filter(s => inList(s, UI.wl));
  const q = UI.q.trim().toLowerCase();
  if (q) arr = arr.filter(s => s.symbol.toLowerCase().includes(q) || (s.name || '').toLowerCase().includes(q));
  const lp = s => Q(s.symbol)?.ltp, cp = s => Q(s.symbol)?.pct;
  const rank = s => { const g = SIG(s.symbol); return g ? g.buy.length * 100 + g.watch.length * 10 + (NEWS(s.symbol).length ? 1 : 0) : 0; };
  const by = {
    name: (a, b) => a.symbol.localeCompare(b.symbol),
    'price-asc': (a, b) => (lp(a) ?? 1e15) - (lp(b) ?? 1e15),
    'price-desc': (a, b) => (lp(b) ?? -1) - (lp(a) ?? -1),
    'chg-desc': (a, b) => (cp(b) ?? -1e9) - (cp(a) ?? -1e9),
    'chg-asc': (a, b) => (cp(a) ?? 1e9) - (cp(b) ?? 1e9),
    signals: (a, b) => rank(b) - rank(a),
  };
  return by[UI.sort] ? [...arr].sort(by[UI.sort]) : arr;
}
function wlListHTML() {
  const arr = wlItems();
  if (!arr.length) return `<div class="list"><div class="empty">No matches.</div></div>`;
  return `<div class="count">${arr.length} symbol${arr.length === 1 ? '' : 's'}</div><div class="list">${arr.map(s => {
    const q = Q(s.symbol);
    return `<a class="wrow" href="#/stock/${enc(s.symbol)}"><div class="l"><div class="sym">${esc(s.symbol)}<small>${esc(s.exchange)}${s.type !== 'stock' ? ' · ' + esc(s.type.toUpperCase()) : ''}</small></div>
      <div class="nm">${esc(s.name)}</div><div>${chipsFor(s.symbol)}</div></div>
      <div class="r"><div class="ltp">${q ? num(q.ltp) : '–'}</div><div class="chg ${tone(q?.chg)}">${q ? `${signed(q.chg)} (${pct(q.pct)})` : 'no price'}</div></div></a>`;
  }).join('')}</div>`;
}

V.stock = {
  title: a => a,
  detail: true,
  html(sym) {
    const s = STOCK.get(sym);
    if (!D.meta) return notReadyHTML();
    if (!s) return `<div class="card empty">${esc(sym)} is not in the watchlist.</div>`;
    const q = Q(sym), g = SIG(sym), news = NEWS(sym);
    const ranges = ['1M', '3M', '6M', '1Y'];
    let pos52 = null;
    if (g && g.high52 > g.low52 && q) pos52 = Math.min(100, Math.max(0, ((q.ltp - g.low52) / (g.high52 - g.low52)) * 100));
    const trades = PKEYS.flatMap(k => (D.acc[k]?.trades || []).filter(t => t.symbol === sym).map(t => ({ ...t, who: k })))
      .sort((a, b) => (a.time < b.time ? 1 : -1));
    return `<section class="card">
      <div class="sh-top"><div><div class="sym-big">${esc(sym)}</div><div class="note">${esc(s.name)} · ${esc(s.exchange)}</div></div>
        <div><div class="ltp-big">${q ? num(q.ltp) : '–'}</div><div class="chg ${tone(q?.chg)}">${q ? `${signed(q.chg)} (${pct(q.pct)})` : ''}</div></div></div>
      ${q ? `<div class="ohlc grid4"><div class="kv"><div class="k">Open</div><div class="v">${num(q.open)}</div></div><div class="kv"><div class="k">High</div><div class="v">${num(q.high)}</div></div>
        <div class="kv"><div class="k">Low</div><div class="v">${num(q.low)}</div></div><div class="kv"><div class="k">Prev close</div><div class="v">${num(q.prev)}</div></div></div>
        <div class="note" style="margin-top:6px">Price of ${dayLabel(q.date)} · volume ${compact(q.vol)}${D.quotes?.updated ? ' · updated ' + whenIn(D.quotes.updated) : ''}</div>` : ''}
      ${pos52 != null ? `<div class="range52"><div class="row2 small muted"><span>52-week low ${num(g.low52)}</span><span>high ${num(g.high52)}</span></div><div class="bar52"><i style="left:${pos52.toFixed(1)}%"></i></div></div>` : ''}
    </section>
    <section class="card chart-card">
      <div class="seg small">${ranges.map(r => `<button class="${UI.range === r ? 'on' : ''}" data-act="range" data-v="${r}">${r}</button>`).join('')}</div>
      <div class="legend" id="legend">Loading chart…</div>
      <div><canvas id="chart"></canvas></div>
      <div class="keys"><span><i style="background:var(--e20)"></i>EMA 20</span><span><i style="background:var(--e50)"></i>EMA 50</span><span><i style="background:var(--e200)"></i>EMA 200</span><span>▲▼ filled = Jarvis, outlined = Ultron</span></div>
    </section>
    ${signalCard(sym, g)}
    ${g ? indicatorCard(g, q) : ''}
    ${positionCard(sym)}
    <section class="card"><h3>News</h3>${news.length ? news.map(newsItem).join('') : `<div class="note">No new headlines for ${esc(sym)} in the last morning scan.</div>`}</section>
    ${trades.length ? `<section class="card flush"><h3>Bot calls in ${esc(sym)}</h3>${trades.map(tradeRow).join('')}</section>` : ''}`;
  },
  async mount(sym) {
    const bars = await loadBars(sym);
    if (route().arg !== sym) return;
    if (!bars || !bars.length) { const l = $('#legend'); if (l) l.textContent = 'No chart data for this symbol.'; return; }
    drawPriceChart(sym);
  },
};
function signalCard(sym, g) {
  if (!g) return `<section class="card"><h3>Signals</h3><div class="note">Not analysed (needs at least 70 days of prices).</div></section>`;
  const date = D.signals?.date;
  const buys = (D.signals?.buy || []).filter(b => b.symbol === sym);
  const parts = [];
  for (const b of buys) parts.push(`<div class="sig buy"><div class="t">BUY signal · ${esc(b.rule)} ${esc(RULE_NAME[b.rule] || '')}</div><ul>${b.why.map(w => `<li>${pretty(w)}</li>`).join('')}</ul>
    <p class="muted">Close ${rs(b.close)} on ${dayLabel(b.date)}. Suggested stop-loss ${rs(b.stop)} (2 × ATR).</p></div>`);
  for (const w of g.watch) parts.push(`<div class="sig warn"><div class="t">Reversal watch</div><p>${pretty(w)}</p></div>`);
  if (g.exit_hint) parts.push(`<div class="sig sell"><div class="t">Exit hint</div><p>${pretty(g.exit_hint)} The bot sells a holding on this (after 3 sessions).</p></div>`);
  for (const c of g.cautions) parts.push(`<div class="sig dim"><div class="t">Caution</div><p>${pretty(c)}</p></div>`);
  const nc = newsCheckHTML(sym);
  return `<section class="card"><h3>Signals · close of ${dayLabel(date)}</h3>${parts.length ? parts.join('') : '<div class="note">No buy signal, watch or caution at the last close.</div>'}${nc ? '<h3 style="margin-top:12px">News check</h3>' + nc : ''}</section>`;
}
function indicatorCard(g, q) {
  const c = q?.ltp ?? g.close;
  const above = [['20', g.ema20], ['50', g.ema50], ['200', g.ema200]].filter(([, v]) => v != null);
  const upN = above.filter(([, v]) => c > v).length;
  const trend = !above.length ? '–' : upN === above.length ? 'Above all its EMAs: uptrend' : upN === 0 ? 'Below all its EMAs: downtrend'
    : 'Mixed: above ' + above.filter(([, v]) => c > v).map(([k]) => k).join(' & ') + ', below ' + above.filter(([, v]) => c <= v).map(([k]) => k).join(' & ');
  const rsi = g.rsi, rz = rsi == null ? '' : rsi >= 70 ? 'overbought: stretched, pullbacks are common' : rsi <= 30 ? 'oversold: washed out, watch for a turn' : rsi >= 50 ? 'bullish zone' : 'bearish zone';
  const md = g.macd == null || g.signal == null ? '–' : `${g.macd > g.signal ? 'Above' : 'Below'} its signal line (momentum ${g.macd > g.signal ? 'up' : 'down'}), ${g.macd >= 0 ? 'above' : 'below'} zero`;
  return `<section class="card"><h3>Indicators · close of ${dayLabel(D.signals?.date)}</h3><div class="ind">
    <div><span class="k">Trend</span><span class="v">${esc(trend)}<br><span class="muted small">EMA 20 <b>${num(g.ema20)}</b> · 50 <b>${num(g.ema50)}</b> · 200 <b>${num(g.ema200)}</b></span></span></div>
    <div><span class="k">RSI 14</span><span class="v"><b>${num(rsi, 1)}</b> ${rz ? '· ' + rz : ''}</span></div>
    <div><span class="k">MACD</span><span class="v">${esc(md)}<br><span class="muted small">MACD <b>${num(g.macd, 3)}</b> · signal <b>${num(g.signal, 3)}</b></span></span></div>
    <div><span class="k">Volume</span><span class="v"><b>${num(g.vol_x, 2)}×</b> the 20-day average</span></div>
    <div><span class="k">ATR 14</span><span class="v">Moves about <b>${rs(g.atr)}</b> a day · bot stop 2 × ATR = <b>${rs(2 * g.atr)}</b> below the buy</span></div>
    <div><span class="k">1-year return</span><span class="v ${tone(g.ret1y)}"><b>${pct(g.ret1y * 100, 1)}</b></span></div>
    <div><span class="k">P/E</span><span class="v muted">Not tracked: meaningless for loss-makers. Check results and news.</span></div></div></section>`;
}
function positionCard(sym) {
  const rows = PKEYS.map(k => [k, PNAME(k)]).map(([k, who]) => {
    const p = POS(k, sym);
    if (!p) return '';
    return `<div class="sig ${p.pnl >= 0 ? 'buy' : 'sell'}"><div class="t">${who}: ${p.qty} shares @ ${rs(p.avg)}</div>
      <p>LTP ${rs(p.ltp)} · value ${rs(p.value)} · P&amp;L <b class="${tone(p.pnl)}">${srs(p.pnl)} (${pct(p.pnl_pct)})</b></p>
      <p class="muted">Since ${whenIn(p.opened)} · ${p.days || 0} session${p.days === 1 ? '' : 's'}${p.stop ? ' · stop-loss ' + rs(p.stop) : ' · no stop-loss'}${p.target ? ' · target ' + rs(p.target) : ''}${p.rule ? ' · rule ' + esc(p.rule) : ''}</p></div>`;
  }).join('');
  return rows ? `<section class="card"><h3>Holdings</h3>${rows}</section>` : '';
}
function newsItem(n) {
  const tags = (n.tags || []).map(t => `<span class="chip ${n.mood > 0 ? 'buy' : n.mood < 0 ? 'sell' : ''}">${esc(t)}</span>`).join('');
  return `<a class="news-i" href="${esc(safeUrl(n.url))}" target="_blank" rel="noopener noreferrer"><div class="t">${esc(n.title)}</div>
    <div class="m">${n.symbol ? `<b>${esc(n.symbol)}</b> · ` : ''}${esc(n.source || '')}${n.time ? ' · ' + when(n.time) : ''}${n.filing ? ' · NSE filing' : ''}</div><div>${tags}</div></a>`;
}
const WHO = { mine: 'You', bot: 'Jarvis', every: 'Ultron', friday: 'Friday', vision: 'Vision', karen: 'Karen', veronica: 'Veronica', mark7: 'Mark 7' };
/* the buy that a sale closed: the last one of that stock before it */
function buyOf(k, t) {
  return t.side === 'SELL' ? (D.acc[k]?.trades || []).filter(x => x.side === 'BUY' && x.symbol === t.symbol && !x.resize && x.time <= t.time).pop() : null;
}
function tradeRow(t) {
  const b = buyOf(t.who, t);
  return `<div class="trow"><div><span class="side ${t.side === 'BUY' ? 'b' : 's'}">${t.side}</span> <a class="sym" href="#/stock/${enc(t.symbol)}">${esc(t.symbol)}</a>
    <div class="o-sub">${t.qty} @ ${rs(t.price)} · ${WHO[t.who] || 'You'}${t.rule ? ' · ' + esc(t.rule) : ''}</div>
    ${b ? `<div class="o-sub2">Bought ${whenIn(b.time)} @ ${rs(b.price)}</div>` : ''}
    <div class="o-sub2">${t.side === 'SELL' ? 'Sold' : 'Bought'} ${whenIn(t.time)}${t.reason ? ' · ' + pretty(t.reason) : ''}</div></div>
    <div class="r">${t.pnl != null ? `<div class="${tone(t.pnl)}"><b>${srs(t.pnl)}</b></div><div class="small ${tone(t.pnl_pct)}">${pct(t.pnl_pct)}</div>` : `<div class="muted small">${rs(t.value)}</div>`}</div></div>`;
}

V.signals = {
  title: 'Signals',
  html() {
    if (!D.meta) return notReadyHTML();
    const sg = D.signals;
    if (!sg) return '<div class="card empty">No signals yet. They are worked out after the close (around 4:20 pm).</div>';
    const set = D.meta.settings || {};
    const buys = (sg.buy || []).slice().sort((a, b) => a.rule.localeCompare(b.rule));
    const bySym = [...buys.reduce((m, b) => m.set(b.symbol, [...(m.get(b.symbol) || []), b]), new Map()).values()];
    const cauBy = {};
    (sg.cautions || []).forEach(c => { (cauBy[c.symbol] ||= []).push(c.text); });
    const nCau = Object.keys(cauBy).length;
    return failBanner() + `<div class="card"><div class="row2"><div><b>Close of ${dayLabel(sg.date)}</b><div class="note">Worked out ${whenIn(sg.generated)}</div></div>
        <div class="small muted" style="text-align:right">${plural(bySym.length, 'stock')} to buy · ${(sg.watch || []).length} watch<br>${nCau} with cautions</div></div>
      <details class="fold"><summary>What the bots do with these</summary><div class="note">After the news check, Jarvis buys new signals at the next open with ${rs(set.bot_trade_amount || 10000, 0)} each, up to ${set.bot_max_positions || 10} holdings. Ultron buys every one with ${rs(set.every_trade_amount || 20000, 0)}. Friday scores them and may take the best one${D.acc.friday?.plan?.symbol ? ` (next: <b>${esc(D.acc.friday.plan.symbol)}</b>, score ${D.acc.friday.plan.score})` : ''}.</div></details></div>
      <section class="card flush"><h3>Buy signals (${bySym.length})</h3>${buys.length ? bySym.map(signalRow).join('') : '<div class="empty">No buy signals at this close. That is normal: the rules are strict.</div>'}</section>
      ${(sg.watch || []).length ? `<section class="card flush"><h3>Reversal watch</h3>${sg.watch.map(w => `<div class="scard"><div class="top"><a class="sym" href="#/stock/${enc(w.symbol)}">${esc(w.symbol)}</a>${priceTag(w.symbol)}</div><div class="note" style="margin-top:4px">${pretty(w.text)}</div></div>`).join('')}</section>` : ''}
      ${newsCheckHTML()}
      ${scorecardHTML(sg)}
      ${nCau ? `<section class="card flush"><details><summary>Cautions (${nCau} stocks)</summary><div class="cau">${Object.entries(cauBy).sort().map(([s, arr]) =>
        `<div><a href="#/stock/${enc(s)}"><b>${esc(s)}</b></a> · ${arr.map(pretty).join(' ')}</div>`).join('')}</div></details></section>` : ''}
      <section class="card prose"><h3>The rules</h3>${Object.entries(sg.rules || {}).map(([k, t]) => `<p><b>${esc(k)}</b> ${esc(t)}</p>`).join('')}<p class="note">More in More → Guide.</p></section>`;
  },
};
function newsCheckHTML(sym) {
  const since = Date.now() - 10 * 864e5;
  const rows = (D.newscheck?.entries || []).filter(e => (!sym || e.symbol === sym) && new Date(e.checked || e.time) > since).slice(0, sym ? 5 : 15);
  if (!rows.length) return sym ? '' : `<section class="card"><h3>News check</h3><div class="note">No red-flag news for the bot's picks or holdings in the last 10 days.${D.meta?.news_check?.time ? ' Last check ' + whenIn(D.meta.news_check.time) + '.' : ''}</div></section>`;
  const items = rows.map(e => `<div class="sig ${e.serious ? 'sell' : 'warn'}"><div class="t">${sym ? '' : `<a href="#/stock/${enc(e.symbol)}">${esc(e.symbol)}</a> · `}${esc(e.action)} · ${esc(e.flag)}</div>
    <p><a class="lnk" href="${esc(safeUrl(e.url))}" target="_blank" rel="noopener noreferrer">${esc(e.title)}</a></p><p class="muted small">${esc(e.source || '')} · ${when(e.time)}</p></div>`).join('');
  return sym ? items : `<section class="card"><h3>News check</h3>${items}<div class="note">Last check ${whenIn(D.meta?.news_check?.time)}.</div></section>`;
}
function priceTag(sym) {
  const q = Q(sym);
  return q ? `<div style="text-align:right"><div class="ltp num"><b>${num(q.ltp)}</b></div><div class="chg small ${tone(q.chg)}">${pct(q.pct)}</div></div>` : '';
}
function botStatus(sym, date) {
  const bot = D.acc.bot;
  if (!bot) return '';
  const p = bot.positions[sym];
  const o = [...bot.orders].reverse().find(x => x.symbol === sym && x.side === 'BUY' && istDate(new Date(x.created)) >= date);
  if (o && o.status === 'open') return `Jarvis: buy order queued for the next open (${rs(o.amount || 0, 0)})`;
  if (p) return `Jarvis holds ${p.qty} @ ${rs(p.avg)} (${pct(p.pnl_pct)})`;
  if (o) return `Jarvis: order ${o.status}${o.reason ? ': ' + o.reason : ''}`;
  const max = D.meta?.settings?.bot_max_positions || 10;
  if (Object.keys(bot.positions).length >= max) return `Jarvis skipped it: already holds ${max} stocks`;
  return 'Jarvis skipped it (other signals took the slots, or it starts after the first close)';
}
function signalRow(list) {                       // every signal of one stock, together
  const b = list[0], blocked = list.find(x => x.news);
  const s = STOCK.get(b.symbol), q = Q(b.symbol);
  const since = q && b.close && q.date !== b.date ? (q.ltp / b.close - 1) * 100 : null;
  return `<div class="scard"><a class="top" href="#/stock/${enc(b.symbol)}"><div><span class="sym">${esc(b.symbol)}</span><div class="nm">${esc(s?.name || '')}</div></div>${priceTag(b.symbol)}</a>
    <div>${list.map(x => `<span class="chip buy">${esc(x.rule)} ${esc(RULE_NAME[x.rule] || '')}</span>`).join('')}</div>
    <div class="grid3 s-kv"><div class="kv"><div class="k">Signal close</div><div class="v">${rs(b.close)}</div></div><div class="kv"><div class="k">Stop-loss</div><div class="v">${rs(b.stop)}</div></div>
      <div class="kv"><div class="k">Since signal</div><div class="v ${tone(since)}">${since == null ? '–' : pct(since)}</div></div></div>
    ${blocked ? `<div class="sig sell" style="margin:8px 0 0"><div class="t">Skipped because of news</div><p>${esc(blocked.news.flag)}: <a class="lnk" href="${esc(safeUrl(blocked.news.url))}" target="_blank" rel="noopener noreferrer">${esc(blocked.news.title)}</a></p></div>` : `<div class="meta">${pretty(botStatus(b.symbol, b.date))}</div>`}
    <details class="fold"><summary>Why it signalled</summary><ul>${[...new Set(list.flatMap(x => x.why))].map(w => `<li>${pretty(w)}</li>`).join('')}</ul></details></div>`;
}
function scorecardHTML(sg) {
  const hist = sg.history || [];
  if (!hist.length) return '';
  const rows = {};
  for (const h of hist) {
    const q = Q(h.symbol);
    if (!q || !h.close || q.date <= h.date) continue;      // no trading day since the signal yet
    const r = (q.ltp / h.close - 1) * 100;
    const k = h.news_block ? 'NEWS' : h.rule;
    (rows[k] ||= []).push(r);
  }
  const keys = Object.keys(rows).sort((a, b) => (a === 'NEWS') - (b === 'NEWS') || a.localeCompare(b));
  const avg = a => a.reduce((s, x) => s + x, 0) / a.length;
  const recent = hist.slice(-12).reverse();
  return `<section class="card"><h3>Signal scorecard</h3><div class="note" style="margin-bottom:6px">Every signal so far, measured from its signal-day close to the latest price.</div>
    ${keys.length ? `<table class="score"><tr><th>Rule</th><th>Signals</th><th>Avg since</th><th>Up now</th></tr>
    ${keys.map(k => `<tr><td>${k === 'NEWS' ? '<b>Skipped</b> by news' : `<b>${esc(k)}</b> ${esc(RULE_NAME[k] || '')}`}</td><td>${rows[k].length}</td><td class="${tone(avg(rows[k]))}">${pct(avg(rows[k]), 1)}</td><td>${Math.round((100 * rows[k].filter(x => x > 0).length) / rows[k].length)}%</td></tr>`).join('')}</table>` : '<div class="note">Results appear from the next trading day.</div>'}
    <details style="margin:8px -14px -14px"><summary>Latest ${recent.length} signals</summary><div class="cau">${recent.map(h => {
      const q = Q(h.symbol), r = q && q.date > h.date ? (q.ltp / h.close - 1) * 100 : null;
      return `<div class="row2"><span><a href="#/stock/${enc(h.symbol)}"><b>${esc(h.symbol)}</b></a> ${esc(h.rule)} · ${dayLabel(h.date)} @ ${num(h.close)}</span><span class="${tone(r)}">${r == null ? 'new' : pct(r, 1)}</span></div>`;
    }).join('')}</div></details></section>`;
}

V.orders = {
  title: 'Calls',
  html() {
    if (!D.meta) return notReadyHTML();
    const k = UI.acct, A = liveAcct(D.acc[k]);
    if (!A) return acctSeg() + '<div class="card empty">No calls yet.</div>';
    const open = (A.orders || []).filter(o => o.status === 'open').slice().reverse();
    const made = (A.trades || []).slice().reverse();
    const skipped = (A.orders || []).filter(o => ['rejected', 'expired', 'cancelled'].includes(o.status)).slice().reverse();
    const tabs = [['open', `${k === 'friday' ? 'Planned' : 'Next open'} (${open.length})`], ['done', `Made (${made.length})`], ['skip', `Skipped (${skipped.length})`]];
    const otab = UI.otab || (open.length ? 'open' : 'done');
    const body = otab === 'open' ? (open.length ? open.map(o => queuedRow(o)).join('') : `<div class="empty">No calls waiting. ${esc(PNAME(k))} makes new ones ${k === 'karen' ? 'at about 7:40 am, before the open' : 'after the close'}.</div>`)
      : otab === 'skip' ? (skipped.length ? skipped.map(o => queuedRow(o)).join('') : '<div class="empty">Nothing skipped.</div>')
      : (made.length ? made.map(t => callRow(A, t)).join('') : '<div class="empty">No calls made yet.</div>');
    return failBanner() + acctSeg() + `<div class="seg small" style="margin-bottom:10px">${tabs.map(([t, l]) => `<button class="${otab === t ? 'on' : ''}" data-act="otab" data-v="${t}">${l}</button>`).join('')}</div>
      <section class="list">${body}</section>
      <div class="note" style="margin:10px 4px">${esc(liveNote())}</div>
      <div class="note" style="margin:10px 4px">${k === 'friday' ? 'Friday picks after the close and trades during the day: it buys when the price goes above the 9:15 to 9:45 high, and sells at +2%, at the stop or at 3:15 pm. It is checked every minute. Each call shows its score out of 100.'
        
        : k === 'karen' ? 'Karen decides at about 7:40 am, once the evening\'s filings, fund deals and broker calls are out. Her buys fill at that day\'s opening price; stop-losses are checked every 30 minutes.'
        : k === 'veronica' ? 'Veronica decides after the close, at about 4:20 pm. Her buys fill at the next day\'s opening price, and each stock is sold at the open after 5 sessions. She uses no stop-loss.'
        : k === 'mark7' ? 'Mark 7 ranks once a month, after the first close. Its buys, sells and changes of size fill at the next day\'s opening price. It uses no stop-loss.'
        : `${esc(PNAME(k))} decides after the close. Its buys and sells fill at the next day's opening price; stop-losses are checked every 30 minutes.`}</div>`;
  },
  mount() { startLive(); },
};
function why(o) {
  if (!o) return '';
  if (o.side === 'BUY' && o.rule === 'CALL') return pretty(o.note || 'Outside calls');
  if (o.resize) return pretty(o.note);
  if (o.side === 'BUY' && o.rule) return `${esc(o.rule)} ${esc(RULE_NAME[o.rule] || '')} signal${o.score != null ? ` · score <b>${o.score}</b>` : ''}`;
  return o.note ? pretty(o.note) : '';
}
function queuedRow(o) {
  const qty = o.qty ? `Qty ${o.qty}` : o.amount ? `${rs(o.amount, 0)} worth` : o.plan_day ? 'All its cash' : '';
  return `<div class="orow"><div class="o-l"><span class="side ${o.side === 'BUY' ? 'b' : 's'}">${o.side}</span> <a class="sym" href="#/stock/${enc(o.symbol)}">${esc(o.symbol)}</a>
      <div class="o-sub">${qty}${why(o) ? ' · ' + why(o) : ''}${srcText(o.source) ? ' · ' + esc(srcText(o.source)) : ''}</div>
      <div class="o-sub2">Called ${whenIn(o.created)}${o.reason ? ' · ' + pretty(o.reason) : ''}</div></div>
    <div class="o-r"><span class="st ${esc(o.status)}">${o.status === 'open' ? (o.plan_day ? `${dayLabel(o.plan_day)}, from 9:45` : 'At next open') : esc(statusText(o))}</span></div></div>`;
}
function callRow(A, t) {
  const o = (A.orders || []).find(x => x.id === t.order);
  let res = '';
  if (t.side === 'SELL') {
    res = `<div class="${tone(t.pnl)}"><b>${srs(t.pnl)}</b></div><div class="small ${tone(t.pnl_pct)}">${pct(t.pnl_pct)}</div>`;
  } else {
    const p = A.positions?.[t.symbol];
    const sold = (A.trades || []).find(x => x.side === 'SELL' && !x.resize && x.symbol === t.symbol && x.time > t.time);
    if (p && !sold) res = `<div class="${tone(p.pnl_pct)}"><b>${pct(p.pnl_pct)}</b></div><div class="small muted">held now</div>`;
    else if (sold) res = `<div class="${tone(sold.pnl)}"><b>${pct(sold.pnl_pct)}</b></div><div class="small muted">sold</div>`;
  }
  const reason = t.side === 'BUY' ? why(o) || (t.rule ? esc(t.rule) : '') : pretty(t.reason || o?.note || '');
  return `<div class="trow"><div><span class="side ${t.side === 'BUY' ? 'b' : 's'}">${t.side}</span> <a class="sym" href="#/stock/${enc(t.symbol)}">${esc(t.symbol)}</a>
    <div class="o-sub">${t.qty} @ ${rs(t.price)} · ${rs(t.value, 0)}${reason ? ' · ' + reason : ''}</div>
    <div class="o-sub2">${t.side === 'SELL' ? 'Sold' : 'Bought'} ${whenIn(t.time)}${t.side === 'SELL' && t.held_days != null ? ` · held ${plural(t.held_days, 'session')}` : ''}</div></div>
    <div class="r">${res}</div></div>`;
}

const FSTATUS = { waiting: 'Waiting for 9:45', watching: 'Watching for the breakout', bought: 'Holding', done: 'Done for the day', skipped: 'Skipped today' };
function fridayNote(A) {
  const hb = A.heartbeat, fresh = hb && Date.now() - Date.parse(hb) < 6 * 60000;
  if (!marketOpenNow()) return '<div class="note" style="margin-top:8px">Friday is checked every minute from 9:25 am to 3:20 pm on market days.</div>';
  return `<div class="note" style="margin-top:8px">${fresh ? `Checked every minute; last check ${whenIn(hb)}.` : `The minute-by-minute check has not reported since ${hb ? when(hb) : 'today'}; the 30-minute runs catch it up.`}</div>`;
}
function fridayPlanCard(A) {
  const p = A.plan, j = (A.journal || []).slice(-6).reverse();
  const plan = p ? `<div class="sig ${p.status === 'skipped' ? 'warn' : 'buy'}"><div class="t"><a href="#/stock/${enc(p.symbol)}">${esc(p.symbol)}</a> for ${dayLabel(p.day)} · score ${p.score}/100 · ${esc(FSTATUS[p.status] || p.status)}</div>
      <p>${pretty(p.note || '')}</p>
      ${p.or_high ? `<p class="muted small">9:15 to 9:45 range ${rs(p.or_low)} to ${rs(p.or_high)}${p.nifty_gap_pct != null ? ` · NIFTY opened ${pct(p.nifty_gap_pct)}` : ''}${p.vix != null ? ` · India VIX ${num(p.vix, 1)} (${pct(p.vix_change_pct)})` : ''}</p>` : ''}
      <details><summary class="small">Why this stock</summary><div class="cau">${(p.parts || []).map(([t, n]) => `<div class="row2"><span>${pretty(t)}</span><span class="${n < 0 ? 'dn' : 'up'}">${n > 0 ? '+' : ''}${n}</span></div>`).join('')}
        <div class="row2"><span>Average daily turnover</span><span>${rs(p.turnover_cr, 0)} crore</span></div></div></details></div>`
    : '<div class="note">No stock planned. Friday picks one after each close, if a signal scores high enough.</div>';
  const others = (A.candidates?.list || []).filter(c => c.symbol !== p?.symbol).slice(0, 3);
  return `<section class="card"><h3>Today's plan</h3>${plan}
    ${others.length ? `<div class="note" style="margin-top:6px">Next best scores: ${others.map(c => `${esc(c.symbol)} ${c.score}`).join(', ')}.</div>` : ''}
    ${j.length ? `<details style="margin:8px -14px -14px"><summary>Day by day</summary><div class="cau">${j.map(x => `<div class="row2"><span><b>${dayLabel(x.date)}</b> · ${pretty(x.text)}</span></div>`).join('')}</div></details>` : ''}</section>`;
}
function fridayRulesCard() {
  return `<section class="card prose"><details><summary><b>Friday's rules</b></summary><ul>
    <li>After the close it scores every buy signal out of 100 (rule strength, volume, RSI, daily range, trend, cautions). The best one is tomorrow's pick if it scores 60 or more; otherwise Friday keeps its cash.</li>
    <li>Only large, heavily traded stocks (₹80 crore a day or more), with no red-flag news and no results or big news (mergers, acquisitions, block deals and the like) in the last day.</li>
    <li>It stays out when NIFTY opens 1% or more down, when India VIX is 20 or higher or up 15% on the day, and on RBI policy and Budget days.</li>
    <li>From 9:45 to 11:00 it buys with all its cash when the price goes above the 9:15 to 9:45 high. If the price drops below that range first, it skips the day.</li>
    <li>Sells at +2% or at the stop-loss of -1%. Once up 1%, the stop moves to the buy price. Anything still held is sold at 3:15 pm.</li>
    <li>After 3 losing trades in a row it sits out one day. If it is down 4% in a week, it stops until the next week.</li>
    <li>Prices are Yahoo's 1-minute candles. Targets and stops fill at their price within the minute, so real fills can be a little worse.</li></ul></details></section>`;
}

V.portfolio = {
  title: 'Bots',
  html() {
    if (!D.meta) return notReadyHTML();
    const k = UI.acct, A = liveAcct(D.acc[k]);
    if (!A) return failBanner() + acctSeg() + `<div class="card empty">${esc(PNAME(k))} has no data yet. ${k === 'karen' ? 'Karen starts with the next engine run.' : 'It starts after its first close.'}</div>` + (k === 'karen' ? karenCallsCard() : '');
    const pos = Object.entries(A.positions || {}).sort((a, b) => (b[1].value || 0) - (a[1].value || 0));
    const dayPL = pos.reduce((s, [, p]) => s + (p.day_change_pct != null ? p.value - p.value / (1 + p.day_change_pct / 100) : 0), 0);
    const st = statsOf(A);
    const closed = A.trades.filter(t => t.side === 'SELL' && !t.resize).slice().reverse();
    const U = !!A.unlimited, P = PROFILES[k], set = { ...(D.meta?.settings || {}), start_capital: A.start_capital };
    const buys = A.trades.filter(t => t.side === 'BUY' && !t.resize).length, queued = A.orders.filter(o => o.status === 'open').length;
    return failBanner() + acctSeg() + `<section class="card summary">
        <div class="note">${U ? 'Profit' : 'Account value'}</div>
        <div class="big">${U ? srs(A.pnl) : rs(A.value)}</div>
        <div class="pl ${tone(A.pnl)}">${U ? `${pct(A.pnl_pct)} on the money it used` : `${srs(A.pnl)} (${pct(A.pnl_pct)}) since ${when(A.created)}`}</div>
        <div class="grid3" style="margin-top:12px">
          <div class="kv"><div class="k">${U ? 'Capital used' : 'Cash'}</div><div class="v">${rs(U ? A.capital_used || 0 : A.cash, 0)}</div></div>
          <div class="kv"><div class="k">Invested (now)</div><div class="v">${rs(A.invested, 0)}</div></div>
          <div class="kv"><div class="k">Today</div><div class="v ${tone(dayPL)}">${srs(dayPL, 0)}</div></div></div>
        <div class="note" style="margin-top:8px">${esc(liveNote())}</div>
        ${k === 'friday' ? fridayNote(A) : ''}
        ${U ? '<div class="note" style="margin-top:8px">Capital used is the most money Ultron has had in shares at one time. Its return is profit divided by that, so it compares fairly with Jarvis.</div>' : ''}
        <details class="fold"><summary>How ${esc(P.name)} trades</summary><div class="note"><b>${esc(P.tag)}.</b> ${P.desc(set)}.</div></details>
        <div class="note" style="margin-top:8px"><a class="lnk" href="#/orders">${plural(buys, 'buy')} and ${plural(closed.length, 'sell')} made${queued ? `, ${queued} ${k === 'friday' ? 'planned' : 'waiting for the next open'}` : ''}. See all calls</a></div>
      </section>
      ${k === 'friday' ? fridayPlanCard(A) : ''}
      ${k === 'karen' ? karenPlanCard(A) : ''}
      ${k === 'veronica' ? veronicaPlanCard(A) : ''}
      ${k === 'mark7' ? mark7PlanCard(A) : ''}
      <section class="card flush"><h3>Holdings (${pos.length})</h3>${pos.length ? pos.map(([s, p]) => holdingRow(s, p)).join('') : `<div class="empty">No holdings.${k === 'friday' ? ' Friday holds only during the day.' : ''}</div>`}</section>
      ${k === 'friday' ? fridayRulesCard() : ''}
      ${k === 'karen' ? karenCallsCard() + karenRulesCard() : ''}
      ${k === 'veronica' ? veronicaRulesCard() : ''}
      ${k === 'mark7' ? mark7RulesCard() : ''}
      <section class="card"><h3>Results so far</h3><table class="stats">
        <tr><td>Closed trades</td><td class="n">${st.closed}</td></tr>
        <tr><td>Winners</td><td class="n">${st.closed ? `${st.wins} (${Math.round((100 * st.wins) / st.closed)}%)` : '–'}</td></tr>
        <tr><td>Average winner / loser</td><td class="n"><span class="up">${pct(st.avgWin, 1)}</span> / <span class="dn">${pct(st.avgLoss, 1)}</span></td></tr>
        <tr><td>Best / worst trade</td><td class="n"><span class="up">${pct(st.best, 1)}</span> / <span class="dn">${pct(st.worst, 1)}</span></td></tr>
        <tr><td>Average holding</td><td class="n">${st.avgDays != null ? num(st.avgDays, 1) + ' sessions' : '–'}</td></tr>
        <tr><td>Realised P&amp;L</td><td class="n ${tone(st.realised)}">${srs(st.realised)}</td></tr>
        <tr><td>Unrealised P&amp;L</td><td class="n ${tone(st.unrealised)}">${srs(st.unrealised)}</td></tr>
        <tr><td>Charges paid</td><td class="n">${rs(st.charges)}</td></tr>
        <tr><td>Deepest fall from a high</td><td class="n dn">${st.dd != null ? pct(-st.dd, 1) : '–'}</td></tr></table></section>
      <section class="card flush"><h3>Closed trades (${closed.length})</h3>${closed.length ? closed.map(t => tradeRow({ ...t, who: k })).join('') : '<div class="empty">No sells yet.</div>'}</section>`;
  },
  mount() { drawCompare(); startLive(); },
};
/* Karen: what she decided this morning, the outside calls she read, and her rules */
const CALL_KIND = { insider_buy: ['Insider buying', 'buy'], insider_sell: ['Insider selling', ''], fund_buy: ['Funds buying', 'buy'], fund_sell: ['Funds selling', ''],
  upgrade: ['Upgrade', 'buy'], initiate: ['New buy call', 'buy'], target_raise: ['Target raised', 'info'], target_cut: ['Target cut', 'warn'], downgrade: ['Downgrade', 'sell'], view: ['View', ''] };
function karenPlanCard(A) {
  const st = A.state;
  if (!st?.at) return '<section class="card"><h3>This morning\'s decision</h3><div class="note">Karen makes her first decision at about 7:40 am on the next market day.</div></section>';
  const rows = st.ranked || [];
  return `<section class="card flush"><h3>Decision of ${when(st.at)}</h3>${rows.length ? rows.map(r => `<div class="scard"><div class="top"><div><a class="sym" href="#/stock/${enc(r.symbol)}">${esc(r.symbol)}</a>
      <span class="chip ${r.action === 'buy' ? 'buy' : ''}">${r.action === 'buy' ? 'BUY' : 'Skipped'}</span></div><div class="small"><b>${r.points}</b> point${r.points === 1 ? '' : 's'}</div></div>
      <ul>${(r.why || []).map(w => `<li>${esc(w)}</li>`).join('')}</ul>${r.reason ? `<div class="meta">${pretty(r.reason)}</div>` : ''}</div>`).join('') : '<div class="empty">No new outside call was worth a look.</div>'}</section>`;
}
function karenCallsCard() {
  const C = D.calls;
  if (!C) return '';
  const list = (C.calls || []).slice(0, 60), bad = Object.values(C.feeds || {}).filter(f => !f.ok);
  return `<section class="card flush"><h3>Outside calls</h3><div class="note" style="padding:0 14px 6px">Read ${whenIn(C.updated)}.${bad.length ? ` <span class="dn">Not reachable: ${bad.map(f => esc(f.label)).join(', ')}.</span>` : ''}</div>
    ${list.length ? `<details><summary>Latest ${list.length} calls</summary>${list.map(c => {
      const [name, cls] = CALL_KIND[c.kind] || [c.kind, ''];
      return `<a class="news-i" href="${esc(safeUrl(c.url))}" target="_blank" rel="noopener noreferrer"><div class="t"><b>${esc(c.symbol)}</b> <span class="chip ${cls}">${esc(name)}</span></div>
        <div class="o-sub">${esc(c.text)}</div><div class="m">${c.house ? esc(c.house) + ' · ' : ''}${when(c.time)}</div></a>`;
    }).join('')}</details>` : '<div class="empty">None yet.</div>'}</section>`;
}
function karenRulesCard() {
  return `<section class="card prose"><h3>Karen's rules</h3><ul>
    <li>Points for each stock from the last 5 days: insiders bought ₹25 lakh or more in the market <b>3</b>; a broker upgrade <b>3</b>; a broker starts with "buy" <b>2</b>; funds bought ₹50 crore or more net in bulk or block deals <b>2</b>; a raised target <b>1</b>; a cut target <b>−1</b>; a downgrade <b>−3</b>. A repeated "buy" scores nothing.</li>
    <li>With 3 points or more she buys ₹10,000 at the open, at most 3 new stocks a day and 10 in all.</li>
    <li>She skips stocks already up more than 10% since before the call, thinly traded ones (under ₹5 crore a day), red-flag news, and all buys while NIFTY is below its 50-day EMA.</li>
    <li>She sells at a stop 3 × ATR below the buy price, after 20 sessions, on serious bad news, or when brokers downgrade the stock after she bought.</li></ul>
    <p class="note">In past data insider buying helped for about 20 sessions and then faded; fund buying was a weak signal; selling by insiders or funds was not a warning. Broker calls could not be tested on past data, so this account is their test.</p></section>`;
}
/* Veronica: the model's latest ranking, and her rules */
function veronicaPlanCard(A) {
  const st = A.state;
  if (!st?.day) return '<section class="card"><h3>The model\'s picks</h3><div class="note">Veronica makes her first picks after the next close, at about 4:20 pm, and buys them at the following open.</div></section>';
  const rows = st.top || [];
  return `<section class="card flush"><h3>The model's ranking, ${dayLabel(st.day)}</h3><div class="note" style="padding:0 14px 6px">${st.scored} stocks scored. ${st.bought?.length ? `Buying ${st.bought.length} at the next open, about ${rs(st.amount, 0)} each.` : 'No new buys.'}${st.sold?.length ? ` Selling ${st.sold.map(esc).join(', ')} after 5 sessions.` : ''}${st.skipped?.length ? ` Skipped ${st.skipped.map(esc).join(', ')}: one share costs more than a place.` : ''}</div>
    ${rows.slice(0, 5).map(veronicaRow).join('')}${rows.length > 5 ? `<details><summary>Ranks 6 to ${rows.length}</summary>${rows.slice(5).map(veronicaRow).join('')}</details>` : ''}
    <div class="note" style="padding:6px 14px 10px">The score is how much the model expects a stock to beat the average liquid stock over the next 5 sessions. It is a ranking, not a forecast to rely on.</div></section>`;
}
function veronicaRow(r) {
  return `<div class="scard"><div class="top"><div><b>${r.rank}.</b> <a class="sym" href="#/stock/${enc(r.symbol)}">${esc(r.symbol)}</a>
    <span class="chip ${r.bought ? 'buy' : ''}">${r.bought ? 'BUY' : r.held ? 'Already held' : 'Not bought'}</span></div><div class="small"><b>${pct(r.score, 1)}</b></div></div>
    <div class="meta">5 sessions ${pct(r.r5, 1)} · 20 sessions ${pct(r.r20, 1)} · ${r.high52 > -0.5 ? 'at its 52-week high' : pct(r.high52, 0) + ' from its 52-week high'} · moves ${num(r.atr, 1)}% a day · ₹${num(r.turnover_cr, 0)} crore traded a day</div></div>`;
}
function veronicaRulesCard() {
  return `<section class="card prose"><h3>Veronica's rules</h3><ul>
    <li>After each close a model scores every NSE stock that trades ₹25 crore or more a day and costs ₹50 or more, about 500 stocks. Many are outside the other bots' list.</li>
    <li>She buys the 5 best scores she does not already hold at the next open, each with 1/25 of the account, and holds at most 25 stocks.</li>
    <li>Every stock is sold at the open after 5 sessions, win or lose. No stop-loss, no target, no market filter and no news check, because that is how she was tested.</li>
    <li>The model looks only at prices, volumes and results dates: how jumpy a stock is, its recent moves, how far it is from its 52-week high, and the market's mood.</li></ul>
    <p class="note">On past prices (30 Dec 2026) the same rules made +120% in 2018-22 and +328% in 2023-26, against NIFTY's +72% and +40%. In 2018-22 the lead came mostly from one year and disappeared with double charges. She trades about 25 times a week and swings more than the other bots. This account is the real test.</p></section>`;
}
/* Mark 7: the month's ranking, and its rules */
function mark7PlanCard(A) {
  const st = A.state;
  if (!st?.day) return '<section class="card"><h3>This month\'s ranking</h3><div class="note">Mark 7 makes its first ranking after the first close of January 2027, at about 4:20 pm, and buys at the following open. Until then it holds cash.</div></section>';
  const rows = st.top || [], list = a => a.map(esc).join(', ');
  return `<section class="card flush"><h3>The ranking of ${dayLabel(st.day)}</h3><div class="note" style="padding:0 14px 6px">${st.ranked} stocks passed the filters. ${st.calm ? 'NIFTY was above its 200-day EMA, so sizes are full.' : 'NIFTY was below its 200-day EMA, so every size is halved.'}${st.bought?.length ? ` New: ${list(st.bought)}.` : ''}${st.leave?.length ? ` Leaving: ${list(st.leave)}.` : ''}${st.resized?.length ? ` Resized: ${list(st.resized)}.` : ''}${st.skipped?.length ? ` Passed over because one share costs more than its place: ${list(st.skipped)}.` : ''}</div>
    ${rows.slice(0, 15).map(mark7Row).join('')}${rows.length > 15 ? `<details><summary>Ranks 16 to ${rows.length}</summary>${rows.slice(15).map(mark7Row).join('')}</details>` : ''}</section>`;
}
function mark7Row(r) {
  return `<div class="scard"><div class="top"><div><b>${r.rank}.</b> <a class="sym" href="#/stock/${enc(r.symbol)}">${esc(r.symbol)}</a>
    <span class="chip ${r.bought ? 'buy' : ''}">${r.bought ? 'BUY' : r.held ? 'Kept' : 'Not bought'}</span></div><div class="small">${r.weight != null ? `<b>${num(r.weight, 1)}%</b> of the account` : ''}</div></div>
    <div class="meta">6 months ${pct(r.r6, 0)} · 12 months ${pct(r.r12, 0)} (both without the last month) · yearly swing ${num(r.vol, 0)}% · score ${num(r.score, 2)}</div></div>`;
}
function mark7RulesCard() {
  return `<section class="card prose"><h3>Mark 7's rules</h3><ul>
    <li>At the first close of each month it ranks every NSE stock that trades ₹25 crore or more a day, costs ₹50 or more, is above its 200-day EMA and swings less than 60% a year. Orders fill at the next open.</li>
    <li>The score is the average of the 6- and 12-month return, leaving out the last month, divided by how much the stock swings. Steady risers beat wild ones.</li>
    <li>It holds the top 15 and keeps a holding while it ranks in the top 30.</li>
    <li>Calmer stocks get more money, at most 10% of the account each and 98% in all. Changes under 2% of the account are skipped.</li>
    <li>If NIFTY is below its 200-day EMA on ranking day, every size is halved for the month.</li>
    <li>No stop-loss, no news check and no self-correction, because that is how it was tested.</li></ul>
    <p class="note">On past prices (30 Dec 2026) the same rules made +106% in 2018-22 and +137% in 2023-26, against Vision's +132% and +34% and NIFTY's +72% and +40%. Its biggest fall was 27%. It trailed NIFTY in 2018, 2019 and 2025. This account is the real test.</p></section>`;
}
function holdingRow(sym, p) {
  return `<a class="hrow" href="#/stock/${enc(sym)}"><div><span class="sym">${esc(sym)}</span> <span class="muted small">${p.qty} × ${rs(p.avg)}</span>
      <div class="o-sub">Now ${rs(p.ltp)}${p.day_change_pct != null ? ` · <span class="${tone(p.day_change_pct)}">${pct(p.day_change_pct)}</span> today` : ''}</div>
      <div class="o-sub2">Bought ${whenIn(p.opened)}${p.stop ? ' · stop ' + rs(p.stop) : ''}${p.target ? ' · target ' + rs(p.target) : ''}${SIG(sym)?.exit_hint ? ' · <span class="dn">below 20-day EMA</span>' : ''}</div></div>
    <div class="r"><div class="${tone(p.pnl)}"><b>${srs(p.pnl)}</b></div><div class="small ${tone(p.pnl_pct)}">${pct(p.pnl_pct)}</div></div></a>`;
}
function statsOf(A) {
  const sells = A.trades.filter(t => t.side === 'SELL' && !t.resize);
  const wins = sells.filter(t => t.pnl > 0), losses = sells.filter(t => t.pnl <= 0);
  const avg = a => (a.length ? a.reduce((s, x) => s + x, 0) / a.length : null);
  let peak = -Infinity, dd = 0;
  for (const e of A.equity || []) { const v = A.unlimited ? (e.capital_used ? e.value / e.capital_used : 1) : e.value; peak = Math.max(peak, v); dd = Math.max(dd, (1 - v / peak) * 100); }
  return {
    closed: sells.length, wins: wins.length,
    avgWin: avg(wins.map(t => t.pnl_pct)), avgLoss: avg(losses.map(t => t.pnl_pct)),
    best: sells.length ? Math.max(...sells.map(t => t.pnl_pct)) : null, worst: sells.length ? Math.min(...sells.map(t => t.pnl_pct)) : null,
    avgDays: avg(sells.filter(t => t.held_days != null).map(t => t.held_days)),
    realised: A.trades.reduce((s, t) => s + (t.pnl || 0), 0),
    unrealised: Object.values(A.positions || {}).reduce((s, p) => s + (p.pnl || 0), 0),
    charges: A.trades.reduce((s, t) => s + (t.charges || 0), 0),
    dd: (A.equity || []).length ? dd : null,
  };
}
const SERIES = [['bot', 'Jarvis', '--accent'], ['every', 'Ultron', '--e50'], ['friday', 'Friday', '--e200'], ['vision', 'Vision', '--e20'], ['karen', 'Karen', '--karen'], ['veronica', 'Veronica', '--veronica'], ['mark7', 'Mark 7', '--mark7'], ['nifty', 'NIFTY 50', '--muted']];
function compareData() {
  const dates = [...new Set(PKEYS.flatMap(k => (D.acc[k]?.equity || []).map(e => e.date)))].sort();
  if (!dates.length) return null;
  const map = k => new Map((D.acc[k]?.equity || []).map(e => [e.date, e]));
  const b = map('bot'), ev = map('every'), fr = map('friday'), vi = map('vision'), ka = map('karen'), ve = map('veronica'), m7 = map('mark7');
  const ret = (A, e) => (!e ? null : A?.unlimited ? (e.capital_used ? (e.value / e.capital_used - 1) * 100 : null) : (e.value / A.start_capital - 1) * 100);
  const benchOf = d => b.get(d)?.bench ?? ev.get(d)?.bench ?? fr.get(d)?.bench ?? null;
  const b0 = dates.map(benchOf).find(v => v != null);
  return {
    dates,
    bot: dates.map(d => ret(D.acc.bot, b.get(d))),
    every: dates.map(d => ret(D.acc.every, ev.get(d))),
    friday: dates.map(d => ret(D.acc.friday, fr.get(d))),
    vision: dates.map(d => ret(D.acc.vision, vi.get(d))),
    karen: dates.map(d => ret(D.acc.karen, ka.get(d))),
    veronica: dates.map(d => ret(D.acc.veronica, ve.get(d))),
    mark7: dates.map(d => ret(D.acc.mark7, m7.get(d))),
    nifty: dates.map(d => (benchOf(d) != null && b0 ? (benchOf(d) / b0 - 1) * 100 : null)),
  };
}
function compareCard() {
  const c = compareData();
  if (!c) return '';
  const last = a => [...a].reverse().find(v => v != null);
  const lb = liveAcct(D.acc.bot), le = liveAcct(D.acc.every), lf = liveAcct(D.acc.friday), lv = liveAcct(D.acc.vision), lk = liveAcct(D.acc.karen), lw = liveAcct(D.acc.veronica), lm = liveAcct(D.acc.mark7), ln = LIVE.at && marketOpenNow() ? LIVE.q['NIFTY 50'] : null;
  const b0 = D.acc.bot?.equity?.find(e => e.bench)?.bench;
  const now = { bot: lb?.pnl_pct, every: le?.capital_used ? le.pnl_pct : null, friday: lf?.pnl_pct, vision: lv?.pnl_pct, karen: lk?.pnl_pct, veronica: lw?.pnl_pct, mark7: lm?.pnl_pct, nifty: ln?.p && b0 ? (ln.p / b0 - 1) * 100 : last(c.nifty) };
  return `<section class="card"><h3>Return since each bot started</h3>
    <div class="cmp">${SERIES.map(([k, t, v]) => `<div${k === 'nifty' ? '' : ` data-act="acct" data-v="${k}" data-go="1" role="link"`}><div class="n"><i style="background:var(${v})"></i>${t}</div><div class="v ${tone(now[k])}">${now[k] == null ? '–' : pct(now[k], 1)}</div></div>`).join('')}</div>
    ${c.dates.length > 1 ? '<div><canvas id="cmp"></canvas></div>' : '<div class="note">The comparison chart starts after the second trading day.</div>'}
    <div class="note" style="margin-top:6px">Measured from the close of ${dayLabel(c.dates[0])}. ${ln ? 'Live prices.' : `Prices as of ${whenIn(D.quotes?.updated)}.`}</div></section>`;
}
function drawCompare() {
  const c = compareData(), cv = $('#cmp');
  if (!c || !cv) return;
  drawLines(cv, c.dates, SERIES.map(([k, , v]) => ({ vals: c[k], color: cssv(v), width: k === 'nifty' ? 1.5 : 2.2, dash: k === 'nifty' ? [4, 3] : null })));
}

/* App updates. docs/version.json names the newest version; app.js, style.css and index.html each carry their own.
   The Android shell answers with its saved copy of a file and fetches the new one behind it, so an update means:
   ask for the three files until the saved copies carry the new version, then reload. */
const UP = { info: null, state: '', at: 0, busy: false, touched: 0 };
let UPDATE = null;                                   // a newer Android shell (needs a new APK, rare)
addEventListener('pointerdown', () => { UP.touched = Date.now(); }, { passive: true, capture: true });
function newer(a, b) {
  const x = String(a || '0').split('.').map(Number), y = String(b || '0').split('.').map(Number);
  for (let i = 0; i < 3; i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0);
  return false;
}
const APP_FILES = [['app.js', /APP_VERSION = '([\d.]+)'/], ['style.css', /app-version: ([\d.]+)/], ['index.html', /name="app-version" content="([\d.]+)"/]];
async function fetchUpdate(want) {
  for (let i = 0; i < 10; i++) {
    const got = await Promise.all(APP_FILES.map(([f, re]) => fetch(f, { cache: 'reload' }).then(r => (r.ok ? r.text() : '')).then(t => t.match(re)?.[1]).catch(() => null)));
    if (got[0] && !newer(want, got[0]) && got.every(v => v === got[0])) return true;
    await sleep(1500);
  }
  return false;
}
function upState(s) {
  UP.state = s;
  if (['more', 'updates'].includes(route().name)) render(true);
}
async function checkUpdate(manual) {
  if (UP.busy) return;
  UP.busy = true;
  const began = Date.now();
  upState('checking');
  try {
    const r = await fetch('version.json?_=' + Date.now(), { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const v = await r.json();
    UP.info = v; UP.at = Date.now();
    if (APK && v.shell > APK && v.apk) UPDATE = v;
    if (!newer(v.app, APP_VERSION)) { upState('latest'); if (manual) toast(`You have the latest version (${APP_VERSION}).`, 'ok'); return; }
    upState('loading');
    if (!await fetchUpdate(v.app)) { upState('late'); if (manual) toast(`Version ${v.app} is still being published. Try again in a few minutes.`); return; }
    // Restart by itself only when nobody is using the screen, and only once per version.
    let tried = null;
    try { tried = sessionStorage.getItem('pt_tried'); sessionStorage.setItem('pt_tried', v.app); } catch { tried = v.app; }
    if (manual || (tried !== v.app && UP.touched < began && !sheetOpen && route().name !== 'settings')) { location.reload(); return; }
    UP.state = 'ready';
    render(true);
  } catch {
    upState('offline');
    if (manual) toast('Could not check for updates. Check your internet connection.', 'bad');
  } finally { UP.busy = false; }
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && Date.now() - UP.at > 5 * 60e3) checkUpdate();
});
setInterval(() => { if (document.visibilityState === 'visible' && Date.now() - UP.at > 30 * 60e3) checkUpdate(); }, 60e3);
function updateBanner() {
  const app = UP.state === 'ready' ? `<div class="banner info row2"><span><b>Version ${esc(UP.info.app)} is ready.</b></span><button class="btn tiny" data-act="applyupdate">Update now</button></div>` : '';
  return app + (UPDATE ? `<a class="banner info" style="display:block" href="${esc(safeUrl(UPDATE.apk))}"><b>New Android app available.</b> Tap to download it, uninstall this version, then install the new one.</a>` : '');
}
function newVersionBanner() {
  if (LS.get('seenVersion', '') === APP_VERSION) return '';
  return `<div class="banner info row2"><span><b>Updated to version ${APP_VERSION}</b></span><span class="btnrow"><a class="btn tiny" href="#/updates">What’s new</a><button class="btn tiny" data-act="seenversion" aria-label="Dismiss">✕</button></span></div>`;
}
function updateCard() {
  const text = { checking: 'Checking for updates…', loading: `Getting version ${esc(UP.info?.app || '')}…`, ready: `Version ${esc(UP.info?.app || '')} is ready`, offline: 'Could not check. No connection?',
    late: `Version ${esc(UP.info?.app || '')} is still being published. Try again in a few minutes.`, latest: `Up to date · checked ${whenIn(new Date(UP.at).toISOString())}` }[UP.state] || 'Updates install by themselves';
  const wait = UP.state === 'checking' || UP.state === 'loading';
  return `<section class="card"><div class="k-lab">Version</div><div class="ver">${APP_VERSION}</div><div class="note" aria-live="polite">${text}</div>
    <button class="btn small wide" data-act="${UP.state === 'ready' ? 'applyupdate' : 'checkupdate'}" ${wait ? 'disabled' : ''}>${UP.state === 'ready' ? 'Update now' : wait ? 'Please wait…' : 'Check for updates'}</button></section>`;
}
V.updates = {
  title: 'App updates',
  detail: true,
  html() {
    const log = UP.info?.log || [];
    return updateCard() + `<section class="card"><h3>What’s new</h3>${log.length ? log.map(e => `<div class="log"><div class="row2"><b>${esc(e.v)}${e.v === APP_VERSION ? ' <span class="chip info">This version</span>' : ''}</b><span class="muted small">${dayLabel(e.date)}</span></div>
      <ul>${(e.notes || []).map(n => `<li>${esc(n)}</li>`).join('')}</ul></div>`).join('') : '<div class="note">The list appears once the app has checked for updates.</div>'}</section>`;
  },
  mount() { LS.set('seenVersion', APP_VERSION); },
};
let installEvt = null;
window.addEventListener('beforeinstallprompt', e => { e.preventDefault(); installEvt = e; if (route().name === 'watchlist' || route().name === 'more') render(); });
const standalone = () => matchMedia('(display-mode: standalone)').matches;
function installCard() {
  if (standalone() || !installEvt || LS.get('noInstall', false)) return '';
  return `<div class="banner info row2"><span><b>Install Paper Trader</b> on your home screen so it opens like an app.</span>
    <span class="btnrow"><button class="btn tiny" data-act="install">Install</button><button class="btn tiny" data-act="noinstall">Later</button></span></div>`;
}

V.more = {
  title: 'More',
  html() {
    const rep = D.news?.report;
    const ico = p => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
    const item = (href, icon, t, s, ext) => `<a href="${esc(href)}"${ext ? ' target="_blank" rel="noopener"' : ''}>${ico(icon)}<div><div class="t">${t}</div><div class="s">${s}</div></div></a>`;
    return updateBanner() + installCard() + updateCard() + `<section class="card flush menu">
      ${item('#/updates', '<path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M4 21h16"/>', 'What’s new', 'Every version and what changed in it')}
      ${item('#/news', '<path d="M4 5h13v14H6a2 2 0 0 1-2-2z"/><path d="M17 8h3v9a2 2 0 0 1-2 2"/><path d="M8 9h5M8 13h5"/>', 'Market news', D.news ? `${(D.news.top || []).length} top stories · ${when(D.news.generated)}` : 'After the 7:37 am scan')}
      ${rep ? item(reportHref(rep), '<path d="M14 3H6v18h12V7z"/><path d="M14 3v4h4"/><path d="M9 13h6M9 17h6"/>', 'Today’s Word report', 'The morning news report as a .docx file', true) : ''}
      ${item('#/review', '<path d="M4 4h16v16H4z"/><path d="M8 15l3-3 2 2 3-4"/>', 'Review', 'What went wrong, why, and what to improve')}
      ${item('#/guide', '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14"/><path d="M12 17.5h.01"/>', 'Guide', 'How signals, Jarvis, Ultron and Friday work')}
      ${item('#/settings', '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>', 'Settings', 'Theme, refresh and the optional GitHub token')}
      ${item('#/status', '<path d="M3 12h4l3-8 4 16 3-8h4"/>', 'Engine status', D.meta ? 'Last run ' + whenIn(D.meta.updated) : 'Not run yet')}
      ${item(`https://github.com/${S.owner}/${S.repo}/tree/${S.branch}`, '<path d="M9 19c-4 1.5-4-2-6-2.5m12 5v-3.5c0-1 .1-1.4-.5-2 2.8-.3 5.5-1.4 5.5-6a4.6 4.6 0 0 0-1.3-3.2 4.2 4.2 0 0 0-.1-3.2s-1-.3-3.4 1.3a11.6 11.6 0 0 0-6 0C6.8 2.4 5.8 2.7 5.8 2.7a4.2 4.2 0 0 0-.1 3.2A4.6 4.6 0 0 0 4.4 9c0 4.6 2.7 5.7 5.5 6-.6.6-.6 1.2-.5 2V21"/>', 'Code and data on GitHub', `${esc(S.owner)}/${esc(S.repo)} · ${esc(S.branch)} branch`, true)}
    </section><div class="note" style="text-align:center">Paper money only. Not investment advice.</div>`;
  },
};

V.news = {
  title: 'Market news',
  detail: true,
  html() {
    const n = D.news;
    if (!n) return '<div class="card empty">No news yet. The scan runs at 7:37 am on weekdays.</div>';
    const by = Object.entries(n.by_symbol || {}).sort((a, b) => a[0].localeCompare(b[0]));
    return `<div class="note" style="margin:0 4px 8px">Scanned ${whenIn(n.generated)}${n.report ? ` · <a class="lnk" href="${esc(reportHref(n.report))}" target="_blank" rel="noopener"><b>Word report</b></a>` : ''}</div>
      <section class="card"><h3>Top stories</h3>${(n.top || []).length ? n.top.map(newsItem).join('') : '<div class="note">Nothing important in the last scan.</div>'}</section>
      ${by.length ? `<section class="card flush">${by.map(([s, arr]) => `<details><summary><span>${esc(s)} <span class="muted small">${arr.length}</span></span></summary><div style="padding:0 14px 6px">${arr.map(newsItem).join('')}</div></details>`).join('')}</section>` : ''}
      ${(n.notes || []).length ? `<div class="note" style="margin:6px 4px">${n.notes.map(pretty).join('<br>')}</div>` : ''}`;
  },
};

V.status = {
  title: 'Engine status',
  detail: true,
  html() {
    const m = D.meta;
    const runs = m?.runs || {};
    const lab = { morning: 'Morning news (7:37 am)', intraday: 'Prices, fills, stops (every 30 min)', eod: 'End of day: candles, signals, bot (4:17 pm)', orders: 'Orders from the app', init: 'First run' };
    return `<section class="card"><h3>Last runs</h3><table class="stats">${Object.keys(lab).filter(k => runs[k]).map(k => `<tr><td>${lab[k]}</td><td class="n">${when(runs[k])}</td></tr>`).join('') || '<tr><td>No runs yet</td></tr>'}</table>
        ${m ? `<div class="note" style="margin-top:8px">Data loaded ${ago(new Date(D.loadedAt).toISOString())}${S.token ? ' straight from GitHub' : APK ? ' from GitHub (can lag up to 5 minutes)' : ' from the website copy (can lag by about a minute)'}.</div>` : ''}</section>
      ${m?.news_check ? `<section class="card"><h3>News check</h3><div class="note">Last check ${whenIn(m.news_check.time)}: ${m.news_check.checked} stock(s), ${m.news_check.flags} action(s)${(m.news_check.failed || []).length ? '; could not check ' + m.news_check.failed.map(esc).join(', ') : ''}.</div></section>` : ''}
      ${(m?.notes || []).length ? `<section class="card"><h3>Notes from the last run</h3><div class="note">${m.notes.map(x => pretty(x)).join('<br><br>')}</div></section>` : ''}
      ${D.tokenProblem ? `<div class="banner bad">${esc(D.tokenProblem)}</div>` : ''}
      <section class="card prose"><h3>Schedule (Mon–Fri, IST)</h3><ul><li>7:37 am: outside calls and Karen’s orders, news scan and the Word report</li><li>9:37 am to 3:37 pm, every 30 minutes: prices, order fills, stop-losses</li><li>4:17 pm: daily candles, indicators, new signals, the bot’s orders for tomorrow</li><li>Any time you send an order: the order run starts within about a minute</li></ul>
      <p class="note">GitHub sometimes starts scheduled runs 5–20 minutes late. If a run is missed, the next one catches up.</p>
      <div class="btnrow"><a class="btn small line" href="https://github.com/${esc(S.owner)}/${esc(S.repo)}/actions" target="_blank" rel="noopener">Open GitHub Actions</a><button class="btn small ghost" data-act="refresh">Refresh</button></div></section>`;
  },
};

V.guide = {
  title: 'Guide',
  detail: true,
  html() {
    const st = D.meta?.settings || {};
    return `<section class="card prose"><h2>How it works</h2>
      <p>Three bots trade the same signals with paper money, no broker link: <b>Jarvis</b> has limited cash (₹1,00,000, up to ${st.bot_max_positions || 10} stocks, ${rs(st.bot_trade_amount || 10000, 0)} a buy). <b>Ultron</b> has unlimited cash and takes every buy signal at ${rs(st.every_trade_amount || 20000, 0)} a buy; its return is measured on the most money it has had invested. <b>Friday</b> starts with ₹1,00,000 and makes at most one trade a day with all its cash, so profits compound; it is watched every minute. Its rules are on its profile.</p>
      <ul><li>The engine runs on GitHub: news at 7:37 am, prices and fills every 30 minutes in market hours, signals after the close.</li>
      <li>Prices come from Yahoo Finance (NSE). They refresh every 30 minutes, not tick by tick.</li>
      <li>On the Profiles page, prices update about once a minute while the app is open in market hours. That is for viewing only; the bots act in the engine runs.</li>
      <li>After about two months we compare Jarvis, Ultron and NIFTY, see which rules made money, and improve the rules. If Ultron does well, the calls are good; Jarvis shows how they work with limited money.</li></ul></section>
    <section class="card prose"><h2>How the bots' orders fill</h2><ul>
      <li><b>Market, during market hours:</b> fills at the latest price when the engine picks it up (usually 1–3 minutes).</li>
      <li><b>Outside market hours:</b> becomes an after-market order (AMO) and fills at the next session’s opening price.</li>
      <li><b>Limit:</b> buys only at or below your price (sells at or above). A day order: it expires at the close if not reached.</li>
      <li><b>Stop-loss (optional):</b> if the price trades at or below it, the holding is sold at the stop, or at the open if it gaps below.</li>
      <li><b>Charges:</b> ${num((st.cost_pct || 0.0012) * 100, 2)}% of the value on every buy and sell, roughly STT, exchange fees, GST and stamp duty on delivery trades. Friday trades within the day, where charges are lower: ${num((D.acc.friday?.cost_pct || 0.0005) * 100, 2)}% a side.</li>
      <li>Delivery only: no short selling, no leverage.</li></ul></section>
    <section class="card prose"><h2>What the bots do</h2><ul>
      <li><b>Jarvis</b> buys ${rs(st.bot_trade_amount || 10000, 0)} of each new buy signal at the next open, up to ${st.bot_max_positions || 10} holdings. It takes R2 and R3 signals only (no R1), and when there are more signals than free places, the stocks with the highest 6-month return go first. Each pick has to pass the news check first.</li>
      <li><b>Ultron</b> buys ${rs(st.every_trade_amount || 20000, 0)} of every buy signal that passes the news check, with no limit on money or holdings.</li>
      <li><b>Market filter:</b> Jarvis and Ultron place no new buys while NIFTY closes below its 50-day EMA. Their sells and stop-losses go on as usual.${D.signals?.market?.note ? ' ' + pretty(D.signals.market.note) : ''}</li>
      <li><b>Where they look:</b> the watchlist, plus every NIFTY 500 stock that trades ₹25 crore or more a day and costs ₹50 or more.</li>
      <li><b>Vision</b> works differently: once a month it holds the 10 strongest stocks (average of the 6- and 12-month return, above the 200-day EMA) in equal amounts, keeps a holding while it stays in the top 20, and moves to cash while NIFTY is below its 200-day EMA. No stop-losses.</li>
      <li><b>Karen</b> ignores the chart signals and follows outside calls: insiders buying their own company, big funds' bulk and block deals, and broker rating changes. Her points and rules are on her profile.</li>
      <li><b>Veronica</b> follows a model: after each close it scores about 500 liquid NSE stocks, she buys the 5 best at the next open and sells each at the open after 5 sessions. No stop-losses. Her rules are on her profile.</li>
      <li><b>Mark 7</b> is a calmer cousin of Vision: at the first close of each month it holds the 15 stocks that rose most steadily, gives calmer ones more money, and halves every size while NIFTY is below its 200-day EMA. No stop-losses. Its rules are on its profile.</li>
      <li>Jarvis and Ultron use the same stop-loss and sell rules:</li>
      <li>Stop-loss: ${st.stop_atr_mult || 2} × ATR below its buy price.</li>
      <li>Sells at the next open when the close drops below the 20-day EMA (after at least 3 sessions), or after ${st.max_hold_days || 20} sessions.</li></ul></section>
    <section class="card prose"><h2>The market study</h2>
      <p>Review → Market study looks past our own trades: the biggest gainers and losers over a day, a week, a month and a year, and new 52-week highs and lows. For each top mover it shows what was true just before, what happened during the move, whether a bot had it, and which rule kept the bots out.</p>
      <p>It also counts how often the same setup appeared and led nowhere, and compares with 5 years of past prices. It only suggests things to test; it never changes a rule.</p></section>
    <section class="card prose"><h2>The news check</h2>
      <p>Before buying, and again each morning before the open, the bot searches Google News for its picks and holdings. Only headlines that name the company count; market round-ups are ignored.</p>
      <ul><li><b>Serious</b> (last 7 days): fraud probes, raids or arrests, regulator bans or curbs, USFDA warning letters, default or insolvency, pledge invoked, the auditor quitting, credit-rating cuts. The bot skips the buy, and sells a holding if this news comes after it bought.</li>
      <li><b>Caution</b> (last 3 days): weak results, broker downgrades, promoter selling, regulator penalties, a CEO leaving, plant fires, fraud allegations, surveillance. The bot skips the buy but keeps holdings.</li>
      <li>Cost cutting, layoffs and city exits are <b>not</b> red flags: for loss-makers they are often good news (Swiggy, Dec 2026).</li>
      <li>A buy planned for the open is only cancelled by news from before the open. The scorecard tracks skipped signals separately, so we can see whether the check helps.</li></ul></section>
    <section class="card prose"><h2>The signals</h2>
      <p><b>R1 Reversal.</b> The stock is in a downtrend and makes a new 60-day low, but RSI stays at least 5 points above its reading at the earlier low (selling is fading). The buy comes when it closes back above the 20-day EMA on twice the normal volume. Swiggy: watch from 8 Dec 2026, signal on 10 Dec at ₹192.80, the day before the jump.</p>
      <p><b>R2 Breakout.</b> Closes above its highest close of the previous 55 sessions on 1.5× volume, with the 20-day EMA above the 50-day and RSI under 80.</p>
      <p><b>R3 Trend.</b> Above the 200-day EMA, 50-day EMA above the 200-day, and MACD crosses above its signal line.</p>
      <p><b>Reversal watch</b> means the first half of R1 is in place. <b>Cautions</b>: RSI 70+ (stretched), RSI 30 or less (washed out), below the 200-day EMA (long-term downtrend), a heavy-volume fall, or near the 52-week low.</p></section>
    <section class="card prose"><h2>The indicators</h2><ul>
      <li><b>EMA 20 / 50 / 200:</b> average prices that weight recent days more. Price above them means an uptrend.</li>
      <li><b>RSI 14:</b> momentum from 0 to 100. Above 70 is stretched, below 30 is washed out.</li>
      <li><b>MACD 12, 26, 9:</b> the gap between two EMAs. Crossing above its signal line means momentum is turning up.</li>
      <li><b>ATR 14:</b> how much the stock typically moves in a day, in rupees. Used to set stop-losses.</li>
      <li><b>Volume ×:</b> today’s volume against the 20-day average. Moves on 2× volume are more believable.</li>
      <li><b>P/E</b> is left out: it is blank for loss-makers like Swiggy. Results and news matter more there.</li></ul></section>
    <section class="card prose"><h2>Keep in mind</h2><ul>
      <li>Signals are rules, not advice. They fail often; the trial is how we find out how often.</li>
      <li>Never trade on non-public information.</li>
      <li>The GitHub repo is public: your watchlist and the bots' paper trades can be seen by anyone who finds it. Your token stays on this phone.</li></ul></section>`;
  },
};

V.settings = {
  title: 'Settings',
  detail: true,
  html() {
    return `<section class="card prose"><h2>GitHub token (optional)</h2>
      <p>Trading is now done only by Jarvis and Ultron. A token is only used to nudge the engine when a scheduled run is late. It can write to <b>${esc(S.repo)}</b> only and is stored on this phone and nowhere else.</p>
      <ol><li>Open <a class="lnk" href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener"><b>GitHub → new fine-grained token</b></a> (sign in if asked).</li>
      <li>Token name: <code>Paper Trader</code>. Expiration: 90 days (covers the trial).</li>
      <li>Repository access: <b>Only select repositories</b> → <code>${esc(S.repo)}</code>.</li>
      <li>Permissions → Repository permissions → <b>Contents: Read and write</b>. Nothing else.</li>
      <li>Generate token, copy it, paste it below and tap Save.</li></ol>
      <label class="field"><span>GitHub token</span><input id="tok" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="${S.token ? 'Saved (hidden). Paste a new one to replace it.' : 'github_pat_…'}"></label>
      <div class="btnrow"><button class="btn small" data-act="savetok">Save</button><button class="btn small ghost" data-act="testtok">Test</button>${S.token ? '<button class="btn small ghost" data-act="deltok">Remove</button>' : ''}</div>
      <div class="note" id="tokmsg" style="margin-top:8px">${S.token ? 'A token is saved.' : 'No token saved. Everything still works; the engine runs on its own clock.'}</div></section>
    <section class="card"><h2>App</h2>
      <label class="field"><span>Theme</span><select id="theme">${[['system', 'Same as phone'], ['light', 'Light'], ['dark', 'Dark']].map(([k, t]) => `<option value="${k}" ${S.theme === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
      <label class="field"><span>Auto-refresh</span><select id="auto"><option value="1" ${S.autoRefresh ? 'selected' : ''}>On (every minute in market hours)</option><option value="0" ${S.autoRefresh ? '' : 'selected'}>Off</option></select></label>
      <details><summary>Repository (advanced)</summary><div style="padding:0 14px 12px">
        <label class="field"><span>Owner</span><input id="own" value="${esc(S.owner)}"></label>
        <label class="field"><span>Repository</span><input id="rep" value="${esc(S.repo)}"></label>
        <label class="field"><span>Branch</span><input id="brn" value="${esc(S.branch)}"></label>
        <button class="btn small ghost" data-act="saverepo">Save repository</button></div></details></section>`;
  },
  mount() {
    $('#theme').addEventListener('change', e => { S.theme = e.target.value; saveSettings(); applyTheme(); });
    $('#auto').addEventListener('change', e => { S.autoRefresh = e.target.value === '1'; saveSettings(); schedulePoll(); });
  },
};

/* ---------------------------------------------------------------- order ticket */
let T = null;
function tokenNeededHTML() {
  return `<div class="grip"></div><div class="prose"><h2>Set up order sending first</h2>
    <p>Paper orders are sent to the engine through your GitHub repo. Add a GitHub token in Settings once (it takes about two minutes) and you can trade from any stock page.</p></div>
    <button class="btn big" data-act="gosettings">Open Settings</button>`;
}
function openTicket(sym, side) {
  const s = STOCK.get(sym);
  if (!s) return;
  if (s.type === 'index') return toast('Indices cannot be traded. Use an index ETF.');
  if (!S.token) return openSheet(tokenNeededHTML());
  const q = Q(sym), held = POS('mine', sym)?.qty || 0;
  if (!q) return toast('No price for this symbol yet.', 'bad');
  if (side === 'SELL' && !held) return toast(`You don't hold ${sym} in My trades. Short selling is not allowed.`, 'bad');
  const qty = side === 'SELL' ? held : Math.max(1, Math.floor(10000 / q.ltp));
  T = { sym, side, type: 'MARKET', qty, limit: '', stop: '', busy: false, err: '' };
  openSheet(ticketHTML());
}
function ticketCalc() {
  const q = Q(T.sym), A = D.acc.mine, cost = D.meta?.settings?.cost_pct || 0.0012;
  const price = T.type === 'LIMIT' ? +T.limit || 0 : q?.ltp || 0;
  const qty = Math.floor(+T.qty || 0), value = qty * price, ch = value * cost;
  const avail = (A?.cash || 0) - reservedCash(A);
  const held = POS('mine', T.sym)?.qty || 0;
  const openSells = (A?.orders || []).filter(o => o.status === 'open' && o.side === 'SELL' && o.symbol === T.sym).reduce((s, o) => s + (o.qty || 0), 0);
  let warn = '';
  if (qty < 1) warn = 'Enter a quantity of at least 1.';
  else if (T.type === 'LIMIT' && !(+T.limit > 0)) warn = 'Enter a limit price.';
  else if (T.side === 'BUY' && value + ch > avail + 0.01) warn = `Not enough cash: this needs ${rs(value + ch)} and ${rs(avail)} is free.`;
  else if (T.side === 'SELL' && qty > held - openSells) warn = `You can sell at most ${Math.max(0, held - openSells)} (you hold ${held}${openSells ? `, ${openSells} already in sell orders` : ''}).`;
  else if (T.stop !== '' && T.side === 'BUY' && +T.stop >= price) warn = 'The stop-loss must be below the buy price.';
  return { q, price, qty, value, ch, avail, held, warn, cost };
}
function ticketHTML() {
  const c = ticketCalc(), g = SIG(T.sym), b = T.side === 'BUY';
  const atrStop = g?.atr && c.q ? Math.round((c.q.ltp - 2 * g.atr) * 20) / 20 : null;
  const quick = b ? [5000, 10000, 25000].map(a => `<button data-act="tk-amt" data-v="${a}">${rs(a, 0)}</button>`).join('') + '<button data-act="tk-amt" data-v="max">Max</button>'
    : `<button data-act="tk-all">All ${c.held}</button>`;
  return `<div class="grip"></div>
    <div class="tk-head"><div><span class="s">${esc(T.sym)}</span> <span class="muted small">${esc(STOCK.get(T.sym)?.exchange || '')} · My trades</span></div>
      <div class="num"><b>${num(c.q?.ltp)}</b> <span class="small ${tone(c.q?.chg)}">${pct(c.q?.pct)}</span></div></div>
    <div class="seg tk-side"><button class="b ${b ? 'on' : ''}" data-act="tk-side" data-v="BUY">BUY</button><button class="s ${b ? '' : 'on'}" data-act="tk-side" data-v="SELL">SELL</button></div>
    <label class="field"><span>Quantity</span><div class="qty"><button data-act="tk-step" data-v="-1">−</button><input id="tk-qty" type="number" inputmode="numeric" min="1" step="1" value="${esc(T.qty)}"><button data-act="tk-step" data-v="1">+</button></div></label>
    <div class="quick">${quick}</div>
    <div class="seg small" style="margin-bottom:12px"><button class="${T.type === 'MARKET' ? 'on' : ''}" data-act="tk-type" data-v="MARKET">Market</button><button class="${T.type === 'LIMIT' ? 'on' : ''}" data-act="tk-type" data-v="LIMIT">Limit</button></div>
    ${T.type === 'LIMIT' ? `<label class="field"><span>Limit price (₹)</span><input id="tk-limit" type="number" inputmode="decimal" step="0.05" min="0" value="${esc(T.limit)}"></label>` : ''}
    ${b ? `<label class="field"><span>Stop-loss (₹, optional)</span><input id="tk-stop" type="number" inputmode="decimal" step="0.05" min="0" value="${esc(T.stop)}" placeholder="Sell automatically if it falls to this price">
      ${atrStop ? `<button class="linkbtn" data-act="tk-atr" data-v="${atrStop}">Use 2 × ATR: ${rs(atrStop)}</button>` : ''}</label>` : ''}
    <div class="tk-sum" id="tk-sum">${ticketSum(c)}</div>
    <div class="tk-note">${marketOpenNow() ? (T.type === 'MARKET' ? 'Market is open. It fills at the latest price when the engine picks it up, usually within 1–3 minutes.' : 'Market is open. A limit order is a day order: it expires at the close if the price is not reached.')
      : 'Market is closed. This becomes an after-market order (AMO) and fills at the next session’s opening price' + (T.type === 'LIMIT' ? ', if your limit allows.' : '.')}</div>
    <div class="tk-warn" id="tk-warn">${esc(T.err || c.warn)}</div>
    <button class="btn big ${b ? 'buy' : 'sell'}" id="tk-go" data-act="tk-go" ${c.warn || T.busy ? 'disabled' : ''}>${T.busy ? 'Sending…' : `${b ? 'Buy' : 'Sell'} ${c.qty || ''} ${esc(T.sym)}`}</button>`;
}
function ticketSum(c) {
  const b = T.side === 'BUY';
  return `<div><span>${c.qty} × ${num(c.price)}${T.type === 'MARKET' ? ' (last price)' : ''}</span><span>${rs(c.value)}</span></div>
    <div><span>Charges (${num(c.cost * 100, 2)}%)</span><span>${rs(c.ch)}</span></div>
    <div class="tot"><span>${b ? 'Total' : 'You receive'}</span><span>${rs(b ? c.value + c.ch : c.value - c.ch)}</span></div>
    <div class="muted"><span>${b ? 'Free cash' : 'Holding'}</span><span>${b ? rs(c.avail) : c.held + ' shares'}</span></div>`;
}
function refreshTicket(full) {
  if (!T || !sheetOpen) return;
  if (full) { $('.sheet-card').innerHTML = ticketHTML(); bindTicketInputs(); return; }
  const c = ticketCalc();
  $('#tk-sum').innerHTML = ticketSum(c);
  $('#tk-warn').textContent = T.err || c.warn;
  const go = $('#tk-go');
  go.disabled = !!c.warn || T.busy;
  go.textContent = T.busy ? 'Sending…' : `${T.side === 'BUY' ? 'Buy' : 'Sell'} ${c.qty || ''} ${T.sym}`;
}
function bindTicketInputs() {
  const on = (id, k) => $(id)?.addEventListener('input', e => { T[k] = e.target.value; T.err = ''; refreshTicket(false); });
  on('#tk-qty', 'qty'); on('#tk-limit', 'limit'); on('#tk-stop', 'stop');
}
async function submitTicket() {
  const c = ticketCalc();
  if (c.warn || T.busy) return;
  T.busy = true; T.err = '';
  refreshTicket(false);
  try {
    await sendOrder({ symbol: T.sym, side: T.side, qty: c.qty, type: T.type, limit: T.type === 'LIMIT' ? +T.limit : null, stop: T.side === 'BUY' && T.stop !== '' ? +T.stop : null });
    UI.acct = 'mine'; UI.otab = 'open'; LS.set('acct', 'mine');
    leaveSheetTo('#/orders');
    toast('Order sent. It shows as “Sent” until the engine picks it up.', 'ok');
  } catch (e) {
    T.busy = false; T.err = e.message;
    refreshTicket(false);
  }
}

/* ---------------------------------------------------------------- sheet, toast, theme */
let sheetOpen = false;
function openSheet(html) {
  const s = $('#sheet');
  s.innerHTML = `<div class="sheet-bg" data-act="close-sheet"></div><div class="sheet-card" role="dialog" aria-modal="true">${html}</div>`;
  s.hidden = false;
  requestAnimationFrame(() => s.classList.add('open'));
  if (!sheetOpen) { history.pushState({ sheet: true }, ''); sheetOpen = true; }
  bindTicketInputs();
}
function hideSheet() {
  const s = $('#sheet');
  s.classList.remove('open');
  setTimeout(() => { if (!sheetOpen) { s.hidden = true; s.innerHTML = ''; } }, 230);
}
function closeSheet(fromPop) {
  if (!sheetOpen) return;
  sheetOpen = false;
  T = null;
  hideSheet();
  if (fromPop !== true) history.back();
}
function leaveSheetTo(hash) {
  if (sheetOpen) { sheetOpen = false; T = null; hideSheet(); location.replace(hash); } else location.hash = hash;
}
window.addEventListener('popstate', () => { if (sheetOpen) closeSheet(true); });

function toast(msg, kind = '') {
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = msg;
  $('#toast').appendChild(el);
  requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add('show')));
  setTimeout(() => { el.classList.remove('show'); setTimeout(() => el.remove(), 300); }, kind === 'bad' ? 6500 : 4200);
}
function applyTheme() {
  if (S.theme === 'system') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = S.theme;
  const dark = S.theme === 'dark' || (S.theme === 'system' && matchMedia('(prefers-color-scheme: dark)').matches);
  $('meta[name="theme-color"]').setAttribute('content', dark ? '#0f1218' : '#f4f5f7');
  if (route().name === 'stock' && D.bars[route().arg]) drawPriceChart(route().arg);
  if (route().name === 'portfolio') drawCompare();
}
matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', applyTheme);

/* ---------------------------------------------------------------- actions */
const ACTIONS = {
  refresh: () => { loadAll(true); if (Date.now() - UP.at > 60e3) checkUpdate(); },
  checkupdate: () => checkUpdate(true),
  applyupdate: () => location.reload(),
  seenversion: () => { LS.set('seenVersion', APP_VERSION); render(true); },
  back: () => { if (history.length > 1) history.back(); else location.hash = '#/today'; },
  rv: el => { UI.rv = el.dataset.v; UI.rvi = 0; render(); },
  rvm: el => { UI.rvm = el.dataset.v; render(true); },
  mv: el => { UI.mv[el.dataset.k] = el.dataset.v; UI.mv.open = null; render(true); },
  mvopen: el => { UI.mv.open = UI.mv.open === el.dataset.v ? null : el.dataset.v; render(true); },
  rvi: el => { UI.rvi = Math.max(0, UI.rvi + +el.dataset.v); render(); },
  day: el => { const n = (D.daily?.days || []).length; UI.day = Math.max(0, Math.min(n - 1, UI.day + +el.dataset.v)); render(); },
  wl: el => { UI.wl = el.dataset.v; LS.set('wl', UI.wl); render(); },
  acct: el => { UI.acct = el.dataset.v; UI.otab = null; LS.set('acct', UI.acct); if (el.dataset.go) location.hash = '#/portfolio'; else render(); },
  otab: el => { UI.otab = el.dataset.v; render(); },
  range: el => { UI.range = el.dataset.v; LS.set('range', UI.range); $$('[data-act="range"]').forEach(b => b.classList.toggle('on', b === el)); drawPriceChart(route().arg); },
  ticket: () => {},   // manual trading was removed in 2.0
  cancel: el => cancelOrder(el.dataset.id),
  'close-sheet': () => closeSheet(),
  gosettings: () => leaveSheetTo('#/settings'),
  'tk-side': el => {
    if (el.dataset.v === T.side) return;
    const held = POS('mine', T.sym)?.qty || 0;
    if (el.dataset.v === 'SELL' && !held) { toast(`You don't hold ${T.sym}.`, 'bad'); return; }
    T.side = el.dataset.v; T.err = '';
    T.qty = T.side === 'SELL' ? held : Math.max(1, Math.floor(10000 / (Q(T.sym)?.ltp || 1)));
    refreshTicket(true);
  },
  'tk-type': el => { T.type = el.dataset.v; if (T.type === 'LIMIT' && !T.limit) T.limit = Q(T.sym)?.ltp ?? ''; T.err = ''; refreshTicket(true); },
  'tk-step': el => { T.qty = Math.max(1, Math.floor(+T.qty || 0) + +el.dataset.v); $('#tk-qty').value = T.qty; refreshTicket(false); },
  'tk-amt': el => {
    const c = ticketCalc(), px = c.price || Q(T.sym)?.ltp || 0;
    if (!px) return;
    const amt = el.dataset.v === 'max' ? c.avail / (1 + c.cost) : +el.dataset.v;
    T.qty = Math.max(1, Math.floor(amt / px)); $('#tk-qty').value = T.qty; refreshTicket(false);
  },
  'tk-all': () => { T.qty = POS('mine', T.sym)?.qty || 0; $('#tk-qty').value = T.qty; refreshTicket(false); },
  'tk-atr': el => { T.stop = el.dataset.v; $('#tk-stop').value = T.stop; refreshTicket(false); },
  'tk-go': () => submitTicket(),
  install: async () => { if (!installEvt) return; installEvt.prompt(); try { await installEvt.userChoice; } catch { /* dismissed */ } installEvt = null; render(); },
  noinstall: () => { LS.set('noInstall', true); render(); },
  savetok: () => {
    const v = $('#tok').value.trim();
    if (!v) return toast('Paste the token first.');
    if (!/^(github_pat_|ghp_)[A-Za-z0-9_]{20,}$/.test(v)) return toast('That does not look like a GitHub token (it starts with github_pat_).', 'bad');
    S.token = v; saveSettings(); $('#tok').value = '';
    toast('Token saved on this phone.', 'ok');
    render(); ACTIONS.testtok();
  },
  deltok: () => { if (!confirm('Remove the token from this phone?')) return; S.token = ''; saveSettings(); render(); toast('Token removed.'); },
  testtok: async () => {
    const msg = $('#tokmsg');
    const say = (t, kind) => { if (msg) msg.textContent = t; toast(t, kind); };
    if (!S.token) { if (msg) msg.textContent = 'Save a token first.'; return; }
    if (msg) msg.textContent = 'Testing…';
    try {
      const h = ghHeaders({ Accept: 'application/vnd.github+json', 'Content-Type': 'application/json' });
      const r = await fetch(`${apiBase()}/contents/orders/inbox?ref=${enc(S.branch)}`, { headers: h, cache: 'no-store' });
      if (!r.ok) return say(ghError(r.status, ''), 'bad');
      // A write with a deliberately wrong file version: GitHub refuses it either way and nothing changes,
      // but the reason shows whether the token may write (409/422) or not (403).
      const w = await fetch(`${apiBase()}/contents/orders/inbox/.gitkeep`, {
        method: 'PUT', headers: h, cache: 'no-store',
        body: JSON.stringify({ message: 'token test', content: '', sha: '0'.repeat(40), branch: S.branch }),
      });
      if ([200, 201, 409, 422].includes(w.status)) return say(`Works: this token can send orders to ${S.repo}.`, 'ok');
      say(ghError(w.status, ''), 'bad');
    } catch { if (msg) msg.textContent = 'No connection to GitHub.'; }
  },
  saverepo: () => {
    S.owner = $('#own').value.trim() || S.owner; S.repo = $('#rep').value.trim() || S.repo; S.branch = $('#brn').value.trim() || S.branch;
    saveSettings(); toast('Saved.'); loadAll(true);
  },
};
document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (!el) return;
  const fn = ACTIONS[el.dataset.act];
  if (!fn) return;
  e.preventDefault();
  fn(el, e);
});

/* ---------------------------------------------------------------- router */
function route() {
  const h = location.hash.replace(/^#\/?/, '');
  const i = h.indexOf('/');
  const name = (i < 0 ? h : h.slice(0, i)) || 'today';
  return { name, arg: i < 0 ? '' : decodeURIComponent(h.slice(i + 1)) };
}
let lastHash = null;
function render(soft) {
  const r = route(), v = V[r.name] || V.today;
  const detail = !!v.detail;
  document.body.classList.toggle('detail', detail);
  $('#back').classList.toggle('hide', !detail);
  $('#morebtn').classList.toggle('hide', detail || r.name === 'more');
  const title = typeof v.title === 'function' ? v.title(r.arg) : v.title;
  $('#title').innerHTML = esc(title) + (r.name === 'watchlist' && D.quotes?.updated ? `<small>${when(D.quotes.updated)}</small>` : '');
  $$('#tabs a').forEach(a => a.classList.toggle('on', a.dataset.tab === r.name));
  const open = marketOpenNow();
  $('#mkt').classList.toggle('open', open);
  $('#mkt span').textContent = open ? 'Market open' : 'Closed';
  const nb = new Set((D.signals?.buy || []).map(b => b.symbol)).size;
  $('#sigdot').textContent = nb; $('#sigdot').classList.toggle('hide', !nb);
  const np = PKEYS.reduce((n, k) => n + (D.acc[k]?.orders || []).filter(o => o.status === 'open').length, 0);
  $('#orddot').textContent = np; $('#orddot').classList.toggle('hide', !np);
  if (soft && v.soft && location.hash === lastHash && v.soft()) return;
  const keepY = soft && location.hash === lastHash ? scrollY : null;
  const opened = keepY != null ? $$('#view details').map(d => d.open) : [];
  $('#view').innerHTML = v.html(r.arg);
  const folds = $$('#view details');
  if (folds.length === opened.length) folds.forEach((d, i) => { d.open = opened[i]; });
  if (v.mount) v.mount(r.arg);
  if (keepY != null) scrollTo(0, keepY);
  lastHash = location.hash;
  if (sheetOpen && T) refreshTicket(false);
}
window.addEventListener('hashchange', () => {
  if (lastHash != null) UI.scroll[lastHash] = scrollY;
  if (sheetOpen) { sheetOpen = false; T = null; hideSheet(); }
  render();
  scrollTo(0, UI.scroll[location.hash] || 0);
});
let resizeT = null;
window.addEventListener('resize', () => {
  clearTimeout(resizeT);
  resizeT = setTimeout(() => { const r = route(); if (r.name === 'stock' && D.bars[r.arg]) drawPriceChart(r.arg); if (r.name === 'portfolio' || r.name === 'today') drawCompare(); }, 150);
});

/* ---------------------------------------------------------------- start */
applyTheme();
if (!location.hash) history.replaceState(null, '', '#/today');
render();
loadAll(true);
if (!APK && 'serviceWorker' in navigator) window.addEventListener('load', () => navigator.serviceWorker.register('sw.js').catch(() => {}));
checkUpdate();
