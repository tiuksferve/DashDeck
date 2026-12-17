// DashDeck Web: desenha no navegador as telas que o dashd manda ao DashDeck³ (protocolo: docs/deck3/protocolo.md).
// Os modelos (menu, list, kv, plot, text, log, input, clock...) e os extras (sliders, gráficos, botões) seguem o
// firmware do cubo (firmware/deck3-s3/main/ui.c e plot.c), mas o corpo ocupa o tamanho da janela: o dashd recebe
// o tamanho no hello e ao mudar ("size") e os providers desenham os mapas e os céus para ele.
'use strict';

const $ = (id) => document.getElementById(id);
const C = { bg: 0x000000, card: 0x10151C, line: 0x1E2630, text: 0xE8F0FF, sub: 0x8A97A8, accent: 0x3EC6FF,
            ok: 0x4BE38A, warn: 0xFFB23E, err: 0xFF5470, plotBg: 0x05070A, bar: 0x111821, grid: 0x26313E };
const PAL_BADGE = [0x3EC6FF, 0x4BE38A, 0xFFB23E, 0xFF5470, 0xB48CFF, 0x67E8F9];
const hex = (n) => '#' + (n & 0xFFFFFF).toString(16).padStart(6, '0');

function colorN(s, def) {
  if (!s) return def;
  if (typeof s === 'number') return s;
  if (s[0] === '#') { const v = parseInt(s.slice(1, 7), 16); return isNaN(v) ? def : v; }
  return { ok: C.ok, warn: C.warn, err: C.err, sub: C.sub, accent: C.accent }[s] ?? def;
}
const color = (s, def) => hex(colorN(s, def));
const el = (tag, cls, txt) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (txt !== undefined && txt !== null) e.textContent = txt;
  return e;
};

// ------------------------------------------------------------------------------------------------ ligação
let ws = null, wsTimer = null, backoff = 500, taken = false;
let scr = null, curId = '', curPage = -1;
let dragging = false, pending = false;
const drafts = {};

function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }

function size() {
  const b = $('body');
  return { w: b.clientWidth, h: b.clientHeight };
}

function connect() {
  clearTimeout(wsTimer);
  taken = false;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/web/ws`);
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => { backoff = 500; $('dot').classList.add('on'); };
  ws.onmessage = (ev) => {
    if (typeof ev.data !== 'string') {   // binários: só áudio ("A" + PCM)
      if (ev.data.byteLength > 1 && new Uint8Array(ev.data, 0, 1)[0] === 0x41) Snd.pcm(ev.data);
      return;
    }
    let m;
    try { m = JSON.parse(ev.data); } catch { return; }
    onMsg(m);
  };
  ws.onclose = () => {
    $('dot').classList.remove('on');
    Snd.stream(false);
    ws = null;
    if (taken) return;
    fetch('auth', { cache: 'no-store' }).then((r) => {
      if (r.status === 401) showLogin();
      else wsTimer = setTimeout(connect, backoff);
    }).catch(() => { wsTimer = setTimeout(connect, backoff); });
    backoff = Math.min(backoff * 2, 8000);
  };
}

function onMsg(m) {
  switch (m.t) {
    case 'hello?': send({ t: 'hello', dev: 'web', fw: 'web', ...size() }); break;
    case 'screen': showScreen(m); break;
    case 'update': updateScreen(m); break;
    case 'toast': toast(m.text, m.level); break;
    case 'status': $('stxt').textContent = m.text || ''; break;
    case 'notify': Notif.show(m); break;
    case 'bg': bgChunk(m); break;
    case 'jpg': jpgChunk(m); break;
    case 'stream': Snd.stream(!!m.on, m.ms); break;
    case 'radio': Rad.apply(m); break;
    case 'pomo': if (m.show) Pomo.open(); else if (m.show === false) Pomo.close(); break;
    case 'tones': Snd.tones(m.seq); break;
    case 'taken':
      taken = true;
      $('ctext').textContent = 'O DashDeck Web foi aberto noutro separador ou aparelho.';
      $('cover').hidden = false;
      break;
    default: break;   // ping, bl, about, idle, time...: do cubo
  }
}

// ------------------------------------------------------------------------------------------------ telas
function setHeader(s) {
  const t = s.title || '';
  const i = t.indexOf(' · ');
  const head = i >= 0 ? t.slice(0, i) : t;
  $('thead').textContent = head;
  $('thead').classList.toggle('small', head.length > 22);
  $('tsub').textContent = i >= 0 ? t.slice(i + 3) : '';
  $('back').hidden = s.back === false;
  $('tlogo').hidden = !(s.back === false && !(s.page > 0));   // o logótipo só na tela inicial
  document.title = head ? `${head} · DashDeck` : 'DashDeck';
  const n = Math.min(s.pages || 1, 9), pg = s.page || 0, dots = $('dots');
  dots.textContent = '';
  $('pager').hidden = n < 2;
  for (let k = 0; k < n; k++) {
    const d = el('i', k === pg ? 'on' : '');
    d.onclick = () => { if (k !== pg) send({ t: 'swipe', id: curId, dir: k > pg ? 'left' : 'right' }); };
    dots.append(d);
  }
  $('prev').style.visibility = pg > 0 ? 'visible' : 'hidden';
  $('next').style.visibility = pg < n - 1 ? 'visible' : 'hidden';
}

function showScreen(m) {
  const same = m.id === curId;
  const page = m.page || 0;
  const dir = same && page !== curPage ? (page > curPage ? 1 : -1) : 0;
  if (!same || page !== curPage) live.id = '';   // tela nova: a imagem da câmara antiga não fica
  scr = m;
  curId = m.id || '';
  curPage = page;
  pending = false;
  if (m.tpl !== 'clock') Clk.close();
  setHeader(m);
  const b = $('body');
  build();
  b.scrollTop = 0;
  b.classList.remove('fade');
  void b.offsetWidth;
  b.style.setProperty('--dx', `${dir * 40}px`);
  b.classList.add('fade');
}

function updateScreen(m) {
  if (!scr || m.id !== curId) return;
  for (const [k, v] of Object.entries(m)) {
    if (k === 't' || k === 'id' || k === 'append') continue;
    scr[k] = v;
  }
  if (Array.isArray(m.append)) {
    scr.lines = (scr.lines || []).concat(m.append).slice(-120);
  }
  if ('title' in m || 'pages' in m || 'page' in m) setHeader(scr);
  if (scr.tpl === 'clock' && Clk.on) { if (m.clock) Clk.apply(scr.clock); return; }
  if (dragging || editing()) { pending = true; return; }
  rebuild();
}

function editing() {
  const a = document.activeElement;
  return a && (a.tagName === 'TEXTAREA' || (a.tagName === 'INPUT' && a.type !== 'range')) && $('body').contains(a);
}

function rebuild() {
  pending = false;
  const b = $('body'), y = b.scrollTop;
  build();
  b.scrollTop = y;
}

function tap(kind, id, confirm) {
  const go = () => send(kind === 'b' ? { t: 'btn', id: curId, btn: id } : { t: 'tap', id: curId, item: id });
  if (confirm) ask(confirm, go);
  else go();
}

let btnsDone = false;
function build() {
  const b = $('body');
  b.textContent = '';
  const tpl = scr.tpl || 'text';
  b.className = tpl === 'menu' ? 'menu' : '';
  btnsDone = false;
  buildSliders(b);
  buildCharts(b);
  const f = { menu: buildMenu, list: buildList, kv: buildKv, text: buildText, log: buildLog, plot: buildPlot,
              input: buildInput, clock: buildClock, image: buildImage, panel: () => {} }[tpl];
  if (f) f(b);
  else b.append(el('div', 'text', `O modelo "${tpl}" ainda não existe na web`));
  if (!btnsDone) buildButtons(b);
}

// ---- menu (boxes)
function buildMenu(b) {
  const isz = Math.max(24, Math.min(84, scr.icon_size || 84));
  (scr.items || []).forEach((it, i) => {
    const t = el('div', 'tile');
    if (it.bg) t.style.background = color(it.bg, C.card);
    t.onclick = () => tap('i', it.id, it.confirm);
    const ic = el('div', 'ic');
    if (it.img) {
      const im = el('img');
      im.src = it.img;
      im.alt = '';
      im.style.width = im.style.height = `${(isz / 84) * 100}%`;
      im.onerror = () => { ic.textContent = ''; ic.append(badgeIcon(it, i)); };
      ic.append(im);
    } else {
      ic.append(badgeIcon(it, i));
    }
    t.append(ic);
    t.append(el('div', 'tl', it.label));
    if (it.value) {
      const v = el('div', 'tv', it.value);
      v.style.color = color(it.value_color, C.accent);
      t.append(v);
    }
    if (it.sub) {
      const s = el('div', 'ts', it.sub);
      s.title = it.sub;
      if (it.sub_color) s.style.color = color(it.sub_color, C.sub);
      t.append(s);
    }
    let bd = it.badge;
    if (typeof bd === 'number') bd = bd > 0 ? (bd > 99 ? '99' : String(bd)) : '';
    else if (typeof bd === 'string') bd = bd && bd !== '0' ? (parseInt(bd, 10) > 99 ? '99+' : bd) : '';
    if (bd) t.append(el('div', 'bdg', bd));
    if (it.mark === 'up' || it.mark === 'down') {
      const mk = el('div', 'mark', it.mark === 'up' ? '↑' : '↓');
      mk.style.color = color(it.mark_color, it.mark === 'up' ? C.ok : C.err);
      t.append(mk);
    }
    if (it.dot) {
      const d = el('div', 'tdot');
      d.style.background = color(it.dot, C.ok);
      t.append(d);
    }
    b.append(t);
  });
}

function badgeIcon(it, i) {
  const d = el('div', 'badgeic', (it.label || '?').trim().charAt(0).toUpperCase());
  d.style.background = color(it.color, PAL_BADGE[i % 6]);
  return d;
}

// ---- list
function listCard(it) {
  const c = el('div', 'card');
  if (it.bg) c.style.background = color(it.bg, C.card);
  if (it.border) c.style.borderColor = color(it.border, C.line);
  if (it.id) { c.classList.add('click'); c.onclick = () => tap('i', it.id, it.confirm); }
  const t = el('div', 'ct');
  const l = el('div', 'cl', it.label);
  l.style.color = color(it.color, C.text);
  t.append(l);
  if (it.sub) t.append(el('div', 'cs', it.sub));
  c.append(t);
  if (it.right || it.tag) {
    const r = el('div', 'cr' + (it.tag ? ' tagged' : ''));
    if (it.tag) {
      const tg = el('span', 'tag', it.tag);
      tg.style.background = color(it.tagc, C.ok);
      r.append(tg);
    }
    if (it.right) {
      const rv = el('span', '', it.right);
      rv.style.color = color(it.rcolor, C.sub);
      r.append(rv);
    }
    c.append(r);
  }
  if (typeof it.bar === 'number') {
    c.classList.add('hasbar');
    const bar = el('div', 'bar'), f = el('i');
    f.style.width = `${Math.max(0, Math.min(100, it.bar))}%`;
    f.style.background = color(it.barc, C.ok);
    bar.append(f);
    c.append(bar);
  }
  return c;
}

function buildList(b) {
  const items = scr.items || [];
  if (!items.length) { b.append(el('div', 'empty', scr.empty || 'Vazio')); return; }
  items.forEach((it) => b.append(listCard(it)));
}

// ---- kv
function kvCard(rows, narrow) {
  const c = el('div', 'kv' + (narrow ? ' narrow' : ''));
  for (const r of rows || []) {
    const row = el('div', 'r');
    row.append(el('span', 'k', r[0]));
    const v = el('span', 'v', r[1]);
    v.style.color = color(r[2], C.text);
    row.append(v);
    c.append(row);
  }
  return c;
}

function buildKv(b) { if ((scr.rows || []).length) b.append(kvCard(scr.rows, false)); }
function buildText(b) { b.append(el('div', 'text', scr.text || '')); }
function buildLog(b) {
  const c = el('div', 'log', (scr.lines || []).join('\n'));
  b.append(c);
  requestAnimationFrame(() => { b.scrollTop = b.scrollHeight; });
}

function buildImage(b) {
  b.append(el('div', 'empty', 'Imagem do cartão do cubo (ainda não existe na web)'));
  if (scr.caption) b.append(el('div', 'text', scr.caption));
}

// ---- botões
function buildButtons(b) {
  const btns = scr.buttons || [];
  if (!btns.length) return;
  const row = el('div', 'btns');
  for (const bt of btns) {
    const o = el('button', 'btn', bt.label);
    o.style.background = color(bt.color, C.accent);
    o.onclick = () => tap('b', bt.id, bt.confirm);
    row.append(o);
  }
  b.append(row);
}

// ---- sliders
function buildSliders(b) {
  const arr = scr.sliders || [];
  if (!arr.length) return;
  const c = el('div', 'sliders');
  for (const s of arr) {
    const box = el('div', 'sl'), h = el('div', 'h');
    const unit = s.unit || '';
    const val = el('b', '', `${s.v ?? s.min ?? 0}${unit}`);
    h.append(el('span', '', s.label), val);
    const r = el('input');
    r.type = 'range';
    r.min = s.min ?? 0; r.max = s.max ?? 100; r.step = s.step || 1; r.value = s.v ?? r.min;
    r.style.accentColor = color(s.color, C.accent);
    r.oninput = () => { dragging = true; val.textContent = `${r.value}${unit}`; };
    r.onchange = () => {
      dragging = false;
      send({ t: 'slider', id: curId, item: s.id, v: parseInt(r.value, 10) });
      if (pending) rebuild();
    };
    box.append(h, r);
    c.append(box);
  }
  b.append(c);
}

// ---- gráficos
function buildCharts(b) {
  let ch = scr.chart;
  if (!ch) return;
  if (!Array.isArray(ch)) ch = [ch];
  for (const c of ch) {
    const card = el('div', 'chart'), h = el('div', 'h');
    h.append(el('span', '', c.title || ''));
    if (c.value) { const v = el('span', '', c.value); v.style.color = color(c.value_color, C.text); h.append(v); }
    const cv = el('canvas');
    const H = c.h || 150;
    card.append(h, cv);
    if (Array.isArray(c.labels) && c.labels.length >= 2) {
      const xl = el('div', 'xl');
      xl.append(el('span', '', c.labels[0]), el('span', '', c.labels[c.labels.length - 1]));
      card.append(xl);
    }
    b.append(card);
    requestAnimationFrame(() => drawChart(cv, c, H));
  }
}

function drawChart(cv, c, H) {
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth || 300;
  cv.width = W * dpr; cv.height = H * dpr; cv.style.height = `${H}px`;
  const g = cv.getContext('2d');
  g.scale(dpr, dpr);
  const mn = c.min ?? 0, mx = c.max ?? 100, x0 = 44, pw = W - x0 - 4, ph = H - 8;
  g.font = '15px system-ui'; g.fillStyle = hex(C.sub); g.textBaseline = 'top';
  g.fillText(String(mx), 0, 0); g.textBaseline = 'bottom'; g.fillText(String(mn), 0, H);
  g.fillStyle = '#000'; g.beginPath(); g.roundRect(x0, 0, pw + 4, H, 8); g.fill();
  g.strokeStyle = hex(C.line); g.lineWidth = 1;
  for (let k = 1; k < 5; k++) { const y = 4 + (ph * k) / 5; g.beginPath(); g.moveTo(x0 + 4, y); g.lineTo(x0 + pw, y); g.stroke(); }
  const series = c.series || [];
  const n = Math.max(2, ...series.map((s) => (s.points || []).length));
  for (const s of series) {
    const pts = s.points || [];
    g.strokeStyle = color(s.color, C.accent); g.lineWidth = 3; g.lineJoin = 'round'; g.beginPath();
    let started = false;
    pts.forEach((v, i) => {
      if (typeof v !== 'number') { started = false; return; }
      const x = x0 + 2 + ((n - pts.length + i) / (n - 1)) * (pw - 2);
      const y = 4 + ph - ((Math.max(mn, Math.min(mx, v)) - mn) / (mx - mn || 1)) * ph;
      if (started) g.lineTo(x, y); else { g.moveTo(x, y); started = true; }
    });
    g.stroke();
  }
}

// ---- input (Meshtastic: escrever)
function buildInput(b) {
  const box = el('div', 'input');
  if (scr.to) {
    box.append(listCard({ id: 'dest', label: scr.to, sub: scr.to_sub, right: 'Mudar', color: '#58A6FF' }));
  }
  const max = scr.max || 200;
  const ta = el(scr.password ? 'input' : 'textarea');
  if (scr.password) ta.type = 'password';
  ta.placeholder = scr.placeholder || '';
  ta.maxLength = max;
  ta.value = drafts[curId] ?? scr.text ?? '';
  const cnt = el('span', '', '');
  const upd = () => { cnt.textContent = `${[...ta.value].length}/${max}`; drafts[curId] = ta.value; };
  ta.oninput = upd;
  const ok = el('button', 'btn', 'Enviar ✓');
  ok.style.background = hex(C.accent);
  ok.style.flex = '0 0 auto';
  const go = () => {
    if (!ta.value.trim()) return;
    send({ t: 'input', id: curId, text: ta.value });
    drafts[curId] = '';
    ta.blur();
  };
  ok.onclick = go;
  ta.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); go(); } };
  ta.onblur = () => { if (pending) setTimeout(() => { if (!editing()) rebuild(); }, 0); };
  const row = el('div', 'ir');
  row.append(cnt, ok);
  box.append(ta, row);
  b.append(box);
  upd();
}

// ---- relógio (o do cubo em pixel art chega com as animações; por agora a hora e a data)
let clockTimer = null;
function buildClock(b) {
  if (Clk.open(scr.clock)) return;   // faces em pixel art (deck.wasm); sem ele, só a hora e a data
  const c = el('div', 'clockfb'), t = el('div', 't'), d = el('div', 'd');
  const tick = () => {
    if (!c.isConnected) { clearInterval(clockTimer); return; }
    const now = new Date();
    t.textContent = now.toLocaleTimeString('pt-PT', { hour: '2-digit', minute: '2-digit' });
    d.textContent = now.toLocaleDateString('pt-PT', { weekday: 'long', day: 'numeric', month: 'long' });
  };
  c.append(t, d, el('div', 'n', Deck.failed ? 'As faces em pixel art não carregaram (deck.wasm).' : 'A carregar as faces...'));
  if (!Deck.failed) setTimeout(() => { if (scr && scr.tpl === 'clock' && Deck.ready) rebuild(); }, 800);
  b.append(c);
  tick();
  clearInterval(clockTimer);
  clockTimer = setInterval(tick, 1000);
}

// ------------------------------------------------------------------------------------------------ plot
const bgCache = new Map();   // fundos (tiles dos mapas) por chave
const bgRaw = new Map();     // os de 8 bpp em bruto (a paisagem do relógio, para o deck.wasm)
let bgRx = null;
const live = { id: '', bmp: null };   // imagem da câmara/cascata da tela atual
let jpgRx = null;

function bgChunk(m) {
  if (m.off === 0) bgRx = { key: m.key, w: m.w, h: m.h, pal: m.pal || [], bpp: m.bpp || 4, parts: [] };
  const ok = !!bgRx && bgRx.key === m.key;
  if (ok) bgRx.parts.push(Uint8Array.from(atob(m.d || ''), (ch) => ch.charCodeAt(0)));
  send({ t: 'bgack', off: m.off, ok });
  if (ok && m.last) {
    const r = bgRx;
    bgRx = null;
    const len = r.parts.reduce((a, p) => a + p.length, 0), data = new Uint8Array(len);
    let o = 0;
    for (const p of r.parts) { data.set(p, o); o += p.length; }
    const pal = r.pal.map((c) => colorN(c, 0));
    if (r.bpp === 8) {
      bgRaw.set(r.key, { w: r.w, h: r.h, bpp: 8, pal, data });
      while (bgRaw.size > 2) bgRaw.delete(bgRaw.keys().next().value);
      if (Clk.on && Clk.bgKey === r.key) Clk.loadScene();
    }
    const cv = document.createElement('canvas');
    cv.width = r.w; cv.height = r.h;
    const g = cv.getContext('2d'), im = g.createImageData(r.w, r.h), px = im.data;
    for (let i = 0; i < r.w * r.h; i++) {
      const v = r.bpp === 8 ? data[i] : (i & 1 ? data[i >> 1] & 15 : data[i >> 1] >> 4);
      const c = pal[v] ?? 0;
      px[i * 4] = c >> 16; px[i * 4 + 1] = (c >> 8) & 255; px[i * 4 + 2] = c & 255; px[i * 4 + 3] = 255;
    }
    g.putImageData(im, 0, 0);
    bgCache.set(r.key, cv);
    while (bgCache.size > 6) bgCache.delete(bgCache.keys().next().value);
  }
}

function jpgChunk(m) {
  if (m.off === 0) jpgRx = { id: m.id, size: m.size, parts: [] };
  if (!jpgRx) return;
  jpgRx.parts.push(m.d || '');
  if (!m.last) return;
  const r = jpgRx;
  jpgRx = null;
  const t0 = performance.now();
  const bytes = Uint8Array.from(atob(r.parts.join('')), (ch) => ch.charCodeAt(0));
  createImageBitmap(new Blob([bytes], { type: 'image/jpeg' })).then((bmp) => {
    const ok = r.id === curId;
    if (ok) {
      live.id = curId;
      live.bmp = bmp;
      const cv = document.querySelector('.plotwrap canvas');
      if (cv) drawLive(cv.getContext('2d'), cv.width, cv.height);
    }
    send({ t: 'jpgack', ok, ms: Math.round(performance.now() - t0) });
  }).catch(() => send({ t: 'jpgack', ok: false, ms: 0 }));
}

function drawLive(g, w, h) {
  g.fillStyle = '#000';
  g.fillRect(0, 0, w, h);
  if (live.bmp) g.drawImage(live.bmp, Math.round((w - live.bmp.width) / 2), Math.round((h - live.bmp.height) / 2));
}

function buildPlot(b) {
  const p = scr.plot || {};
  const pw = Math.max(16, p.w || 160), ph = Math.max(16, p.h || 160);
  const bodyW = b.clientWidth - 24;
  const rows = scr.rows || [];
  const rest = bodyW - pw - 10;
  const beside = rest >= 130 && rows.length > 0;
  const wrap = plotCanvas(p, pw, ph, beside ? pw : Math.min(pw, bodyW));
  if (beside) {
    const row = el('div', 'plotrow');
    const col = el('div', 'plotcol');
    col.append(kvCard(rows, rest < 300));
    for (const g of p.legend || []) col.append(legendCard(g));
    row.append(wrap, col);
    b.append(row);
  } else {
    wrap.style.alignSelf = 'center';
    b.append(wrap);
    if (rows.length) b.append(kvCard(rows, false));
  }
  const items = scr.items || [];
  if (!beside && items.length) {
    buildButtons(b);
    btnsDone = true;
    items.forEach((it) => b.append(listCard(it)));
  }
}

function legendCard(g) {
  const c = el('div', 'legend');
  c.append(el('div', 'lt', g.t || ''));
  const holder = g.row ? el('div', 'lrow') : c;
  for (const it of g.items || []) {
    const r = el('div', 'li'), d = el('span', 'ld');
    const cc = color(it[0], C.text), fill = it[2] === undefined || it[2] === true || it[2] === 1;
    d.style.background = fill ? cc : 'transparent';
    d.style.border = fill ? '0' : `2px solid ${cc}`;
    r.append(d, el('span', '', it[1]));
    holder.append(r);
  }
  if (holder !== c) c.append(holder);
  return c;
}

function plotCanvas(p, w, h, cssW) {
  const wrap = el('div', 'plotwrap');
  wrap.style.width = `${cssW}px`;
  const cv = el('canvas');
  cv.width = w; cv.height = h;
  wrap.append(cv);
  const g = cv.getContext('2d');
  if (p.live && live.id === curId && live.bmp) drawLive(g, w, h);
  else if (p.sky) drawSky(g, p, w, h);
  else drawPlot(g, p, w, h);
  const scale = () => w / (wrap.clientWidth || w);
  for (const c of p.ctrl || []) wrap.append(ctrlBtn(c));
  if (p.drag) mapGestures(wrap, cv, scale);
  return wrap;
}

function ctrlBtn(c) {
  const [id, pos, lbl, col] = c;
  const sym = { l: '‹', r: '›', t: '↑', b: '↓' }[pos] || '';
  const text = lbl || sym;
  const big = !!lbl && [...lbl].length <= 3;
  const o = el('button', 'ctrl' + (big ? ' big' : ''), text);
  if (col) o.style.background = color(col, C.bar);
  const s = o.style;
  const m = '4px';
  if (pos === 'tl' || !pos) { s.left = m; s.top = m; }
  else if (pos === 'tr') { s.right = m; s.top = m; }
  else if (pos === 'bl') { s.left = m; s.bottom = m; }
  else if (pos === 'br') { s.right = m; s.bottom = m; }
  else if (pos === 'l') { s.left = m; s.top = '50%'; s.transform = 'translateY(-50%)'; }
  else if (pos === 'r') { s.right = m; s.top = '50%'; s.transform = 'translateY(-50%)'; }
  else if (pos === 't') { s.left = '50%'; s.top = m; s.transform = 'translateX(-50%)'; }
  else if (pos === 'b') { s.left = '50%'; s.bottom = m; s.transform = 'translateX(-50%)'; }
  o.onclick = (e) => { e.stopPropagation(); send({ t: 'btn', id: curId, btn: id }); };
  o.onpointerdown = (e) => e.stopPropagation();
  return o;
}

// arrastar o mapa (pan:dx,dy), toque (tap:x,y), duplo toque (mapinfo); da borda: muda de página
function mapGestures(wrap, cv, scale) {
  wrap.classList.add('drag');
  let st = null, lastTap = 0, lastPt = null, tapTimer = null;
  wrap.addEventListener('pointerdown', (e) => {
    if (e.button > 0) return;
    const r = wrap.getBoundingClientRect();
    st = { x: e.clientX, y: e.clientY, moved: false, edge: e.clientX - r.left < 30 || r.right - e.clientX < 30, r };
    dragging = true;
    wrap.setPointerCapture(e.pointerId);
  });
  wrap.addEventListener('pointermove', (e) => {
    if (!st) return;
    const dx = e.clientX - st.x, dy = e.clientY - st.y;
    if (!st.moved && Math.hypot(dx, dy) > 8) st.moved = true;
    if (st.moved && !st.edge) cv.style.transform = `translate(${dx}px, ${dy}px)`;
  });
  const end = (e, cancel) => {
    if (!st) return;
    const s = st, dx = e.clientX - s.x, dy = e.clientY - s.y, k = scale();
    st = null;
    dragging = false;
    if (cancel) { cv.style.transform = ''; return; }
    if (s.moved) {
      lastTap = 0;
      if (s.edge) {
        cv.style.transform = '';
        if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) send({ t: 'swipe', id: curId, dir: dx < 0 ? 'left' : 'right' });
      } else {
        send({ t: 'btn', id: curId, btn: `pan:${Math.round(dx * k)},${Math.round(dy * k)}` });
      }
      if (pending) setTimeout(rebuild, 0);
      return;
    }
    const x = Math.round((e.clientX - s.r.left) * k), y = Math.round((e.clientY - s.r.top) * k);
    const now = performance.now();
    if (lastTap && now - lastTap < 400 && lastPt && Math.abs(x - lastPt[0]) < 40 && Math.abs(y - lastPt[1]) < 40) {
      lastTap = 0;
      clearTimeout(tapTimer);
      send({ t: 'btn', id: curId, btn: 'mapinfo' });
    } else {
      lastTap = now;
      lastPt = [x, y];
      const id = curId;
      clearTimeout(tapTimer);
      tapTimer = setTimeout(() => { if (id === curId) send({ t: 'btn', id: curId, btn: `tap:${x},${y}` }); }, 400);
    }
    if (pending) setTimeout(rebuild, 0);
  };
  wrap.addEventListener('pointerup', (e) => end(e, false));
  wrap.addEventListener('pointercancel', (e) => end(e, true));
  wrap.addEventListener('wheel', (e) => {   // roda do rato: os botões de zoom do mapa, se houver
    const want = e.deltaY < 0 ? ['zoom+', '+'] : ['zoom-', '−', '-'];
    const c = (scr.plot.ctrl || []).find((q) => want.includes(q[0]) || want.includes(q[2]));
    if (c) { e.preventDefault(); send({ t: 'btn', id: curId, btn: c[0] }); }
  }, { passive: false });
}

// ---- desenho (como o plot.c)
const FONT = '16px system-ui, sans-serif';
function txt(g, s, x, y, w, col, al) {
  g.font = FONT;
  g.fillStyle = col;
  g.textBaseline = 'middle';
  g.textAlign = al === 'c' ? 'center' : al === 'r' ? 'right' : 'left';
  g.fillText(String(s), x, y + 0.5, w || undefined);
}
function line(g, x1, y1, x2, y2, col, w) {
  g.strokeStyle = col; g.lineWidth = w || 1; g.lineCap = 'round';
  g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.stroke();
}
function circle(g, x, y, r, fill, stroke, bw) {
  g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2);
  if (fill) { g.fillStyle = fill; g.fill(); }
  if (stroke) { g.strokeStyle = stroke; g.lineWidth = bw || 1; g.stroke(); }
}
function roundBox(g, x, y, w, h, r, fill, stroke) {
  g.beginPath(); g.roundRect(x, y, w, h, r);
  if (fill) { g.fillStyle = fill; g.fill(); }
  if (stroke) { g.strokeStyle = stroke; g.lineWidth = 1; g.stroke(); }
}

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
function drawTracks(g, tracks) {
  for (const t of tracks || []) {
    const d = t[2];
    if (typeof d !== 'string') continue;
    g.strokeStyle = color(t[0], C.sub); g.lineWidth = (typeof t[1] === 'number' ? t[1] : 1) + 1;
    g.lineJoin = 'round'; g.beginPath();
    for (let i = 0; i + 4 <= d.length; i += 4) {
      const a = B64.indexOf(d[i]), b = B64.indexOf(d[i + 1]), e = B64.indexOf(d[i + 2]), f = B64.indexOf(d[i + 3]);
      if (a < 0 || b < 0 || e < 0 || f < 0) break;
      const x = ((a << 6) | b) - 1024, y = ((e << 6) | f) - 1024;
      if (i) g.lineTo(x + 0.5, y + 0.5); else g.moveTo(x + 0.5, y + 0.5);
    }
    g.stroke();
  }
}

const ICON = {
  plane: [[0, -16, -3, -9, 3, -9], [-3, -9, 3, -9, 3, 10], [-3, -9, 3, 10, -3, 10], [0, -7, -17, 5, 17, 5], [0, 5, -8, 14, 8, 14]],
  ship: [[0, -18, -7, -6, 7, -6], [-7, -6, 7, -6, 6, 15], [-7, -6, 6, 15, -6, 15]],
  // APRS (as mesmas do plot.c do cubo)
  car: [[-4, -14, 4, -14, 7, -10], [-4, -14, 7, -10, 7, 12], [-4, -14, 7, 12, -7, 12], [-4, -14, -7, 12, -7, -10]],
  house: [[0, -15, -13, -2, 13, -2], [-9, -2, 9, -2, 9, 12], [-9, -2, 9, 12, -9, 12]],
  digi: [[0, -15, -13, 7, 13, 7], [0, 15, -13, -7, 13, -7]],
  gate: [[0, -14, -12, 0, 12, 0], [-12, 0, 12, 0, 0, 14]],
  person: [[0, -4, -10, 14, 10, 14]],
};
const ICON_TURN = new Set(['plane', 'ship', 'car']);   // os que têm frente rodam com o rumo
function drawIcon(g, shape, x, y, hd, col) {
  const dark = hex(C.plotBg);
  if (shape === 'balloon') {
    for (const pass of [0, 1]) {
      const cc = pass ? col : dark, e = pass ? 0 : 1.5;
      circle(g, x, y - 16, 8 + e, cc);
      g.fillStyle = cc;
      g.beginPath(); g.moveTo(x - 6 - e, y - 18); g.lineTo(x + 6 + e, y - 18); g.lineTo(x, y - 9 + e); g.fill();
      g.fillRect(x - 1 - e, y - 8 - e, 2 + 2 * e, 6 + 2 * e);
      g.fillRect(x - 3 - e, y - 2 - e, 6 + 2 * e, 5 + 2 * e);
    }
    return;
  }
  if (shape === 'wx') {   // nuvem
    for (const pass of [0, 1]) {
      const cc = pass ? col : dark, e = pass ? 0 : 1.5;
      circle(g, x - 5, y + 1, 4 + e, cc); circle(g, x + 1, y - 3, 6 + e, cc); circle(g, x + 6, y + 2, 4 + e, cc);
      g.fillStyle = cc; g.fillRect(x - 6 - e, y + 1 - e, 14 + 2 * e, 6 + 2 * e);
    }
    return;
  }
  const tris = ICON[ICON[shape] ? shape : 'plane'];
  const turn = ICON_TURN.has(shape) || !ICON[shape];
  const rad = ((turn && typeof hd === 'number' ? hd : 0) * Math.PI) / 180, sn = Math.sin(rad), cs = Math.cos(rad), K = 0.75;
  const path = () => {
    g.beginPath();
    for (const t of tris) {
      for (let k = 0; k < 6; k += 2) {
        const px = x + (t[k] * cs - t[k + 1] * sn) * K, py = y + (t[k] * sn + t[k + 1] * cs) * K;
        if (k) g.lineTo(px, py); else g.moveTo(px, py);
      }
      g.closePath();
    }
  };
  path(); g.strokeStyle = dark; g.lineWidth = 3; g.lineJoin = 'round'; g.stroke();
  path(); g.fillStyle = col; g.fill();
  if (shape === 'person') { circle(g, x, y - 8, 5.5, dark); circle(g, x, y - 8, 4, col); }
}

function drawTag(g, tag, w, h) {
  const [x, y, c, t] = tag;
  if (typeof x !== 'number' || typeof y !== 'number' || typeof t !== 'string') return;
  const col = color(c, C.text), lines = t.split('\n').slice(0, 4);
  g.font = FONT;
  const tw = Math.max(...lines.map((s) => g.measureText(s).width));
  let bw = Math.min(tw + 14, w - 4);
  const bh = lines.length * 20 + 8;
  const cand = [[x + 14, y - 14 - bh], [x - 14 - bw, y - 14 - bh], [x + 14, y - bh / 2], [x - 14 - bw, y - bh / 2],
                [x + 14, y + 14], [x - 14 - bw, y + 14]];
  let bx = cand[0][0], by = cand[0][1], ok = false;
  for (const [cx, cy] of cand) {
    if (cx < 2 || cy < 2 || cx + bw > w - 2 || cy + bh > h - 2) continue;
    bx = cx; by = cy; ok = true; break;
  }
  if (!ok) {
    if (bx + bw > w - 2) bx = x - 14 - bw;
    if (bx < 2) bx = 2;
    if (by < 2) by = y + 14;
    if (by + bh > h - 2) by = h - 2 - bh;
  }
  line(g, x, y, bx > x ? bx : bx + bw, by > y ? by : by + bh, col, 1);
  roundBox(g, bx, by, bw, bh, 6, 'rgba(17,24,33,.8)', col);
  lines.forEach((s, i) => txt(g, s, bx + 7, by + 4 + 10 + i * 20, bw - 10, i ? hex(C.text) : col, 'l'));
}

function drawMsg(g, msg, w, cy) {
  roundBox(g, 10, cy - 26, w - 20, 52, 8, 'rgba(17,24,33,.85)');
  g.font = FONT;
  g.fillStyle = hex(C.warn); g.textAlign = 'center'; g.textBaseline = 'middle';
  const lines = wrapText(g, msg, w - 40);
  lines.slice(0, 2).forEach((s, i) => g.fillText(s, w / 2, cy + (i - (Math.min(2, lines.length) - 1) / 2) * 20));
}

function wrapText(g, s, maxW) {
  const out = [];
  for (const para of String(s).split('\n')) {
    let cur = '';
    for (const word of para.split(' ')) {
      const t = cur ? `${cur} ${word}` : word;
      if (g.measureText(t).width > maxW && cur) { out.push(cur); cur = word; } else cur = t;
    }
    out.push(cur);
  }
  return out;
}

function drawTexts(g, texts) {
  for (const t of texts || []) {
    if (typeof t[0] !== 'number' || typeof t[1] !== 'number' || typeof t[3] !== 'string') continue;
    const al = typeof t[4] === 'string' ? t[4][0] : 'l';
    txt(g, t[3], t[0], t[1], 0, color(t[2], C.sub), al);
  }
}

function drawPlot(g, p, w, h) {
  const cx = p.cx ?? w / 2, cy = p.cy ?? h / 2, R = p.R ?? Math.min(w, h) / 2 - 3;
  g.fillStyle = hex(C.plotBg);
  g.fillRect(0, 0, w, h);
  const bg = p.bg && bgCache.get(p.bg);
  if (bg) g.drawImage(bg, 0, 0);
  drawTracks(g, p.tracks);
  const pts = (p.pts || []).slice(0, 200);
  for (const pt of pts) {
    if (typeof pt[6] === 'string' && typeof pt[0] === 'number') drawIcon(g, pt[6], pt[0], pt[1], pt[4], color(pt[2], C.text));
  }
  const grid = hex(C.grid), sub = hex(C.sub);
  (p.rings || []).forEach((r, i) => {
    if (typeof r !== 'number' || r <= 0) return;
    circle(g, cx, cy, r, null, grid, 1);
    const lab = (p.rlabels || [])[i];
    if (lab) { const d = r * 0.7071; txt(g, lab, cx + d + 2, cy + d - 8, 0, sub, 'l'); }
  });
  if (p.cross !== false) { line(g, cx, cy - R, cx, cy + R, grid, 1); line(g, cx - R, cy, cx + R, cy, grid, 1); }
  if (p.cardinal) {
    txt(g, 'N', cx + 4, cy - R + 11, 0, hex(C.err), 'l');
    txt(g, 'S', cx + 4, cy + R - 11, 0, sub, 'l');
    txt(g, 'E', cx + R - 2, cy - 11, 0, sub, 'r');
    txt(g, 'W', cx - R + 2, cy - 11, 0, sub, 'l');
  }
  if (p.center) { const a = hex(C.accent); line(g, cx - 6, cy, cx + 6, cy, a, 2); line(g, cx, cy - 6, cx, cy + 6, a, 2); }
  for (const pt of pts) {
    const [px, py, c, lbl, hd, fl, icon] = pt;
    if (typeof px !== 'number' || typeof py !== 'number') continue;
    const col = color(c, C.text);
    if (typeof icon !== 'string') {
      if (typeof hd === 'number') {
        const rad = (hd * Math.PI) / 180;
        line(g, px, py, px + 14 * Math.sin(rad), py - 14 * Math.cos(rad), col, 2);
      }
      const fill = typeof fl !== 'number' || fl;
      circle(g, px, py, 5, fill ? col : null, fill ? null : col, 2);
    }
    if (lbl) {
      const off = typeof icon === 'string' ? 14 : 8, left = px > w - 70;
      txt(g, lbl, left ? px - off : px + off, py - 10, 0, col, left ? 'r' : 'l');
    }
  }
  drawTexts(g, p.texts);
  if (Array.isArray(p.tag)) drawTag(g, p.tag, w, h);
  if (p.msg) drawMsg(g, p.msg, w, cy);
}

const snrCol = (s) => (s >= 30 ? 0x3FB950 : s >= 20 ? 0xD29922 : 0xF85149);

function drawSky(g, p, w, h) {
  const tall = h >= w + 40;
  const cx = w / 2, cy = tall ? w / 2 : h / 2, R = (tall || w < h ? w : h) / 2 - 4;
  g.fillStyle = tall ? '#000' : hex(C.plotBg);
  g.fillRect(0, 0, w, h);
  const grd = g.createRadialGradient(cx, cy, 0, cx, cy, R);
  grd.addColorStop(0, 'rgb(8,16,28)');
  grd.addColorStop(1, 'rgb(18,32,52)');
  circle(g, cx, cy, R, grd);
  const gridc = '#24384C', rim = '#3A5A78', sub = hex(C.sub);
  circle(g, cx, cy, R / 3, null, gridc, 1);
  circle(g, cx, cy, (2 * R) / 3, null, gridc, 1);
  circle(g, cx, cy, R, null, rim, 2);
  line(g, cx, cy - R + 26, cx, cy + R - 26, gridc, 1);
  line(g, cx - R + 26, cy, cx + R - 26, cy, gridc, 1);
  for (let deg = 30; deg < 360; deg += 30) {
    if (deg % 90 === 0) continue;
    const r = (deg * Math.PI) / 180, sn = Math.sin(r), cs = Math.cos(r);
    line(g, cx + (R - 8) * sn, cy - (R - 8) * cs, cx + R * sn, cy - R * cs, rim, 2);
  }
  const dim = '#4E6378';
  txt(g, '60°', cx - R / 3, cy + 11, 0, dim, 'c');
  txt(g, '30°', cx - (2 * R) / 3, cy + 11, 0, dim, 'c');
  txt(g, 'N', cx, cy - R + 14, 0, hex(C.err), 'c');
  txt(g, 'S', cx, cy + R - 13, 0, sub, 'c');
  txt(g, 'E', cx + R - 13, cy, 0, sub, 'c');
  txt(g, 'W', cx - R + 14, cy, 0, sub, 'c');
  const xy = (az, el) => {
    const e = Math.max(0, Math.min(90, el)), a = (az * Math.PI) / 180, rr = ((90 - e) / 90) * (R - 14);
    return [cx + rr * Math.sin(a), cy - rr * Math.cos(a)];
  };
  const arrows = (pts, fr, L, col, wdt) => {
    const n = pts.length;
    if (n <= 8) return;
    for (const q of fr) {
      const i = Math.floor(n * q);
      const a = pts[i - 2], b = pts[Math.min(i + 2, n - 1)];
      let dx = b[0] - a[0], dy = b[1] - a[1];
      const d = Math.hypot(dx, dy);
      if (d < 1) continue;
      dx /= d; dy /= d;
      for (const sgn of [-1, 1]) {
        const ex = dx * -0.866 - sgn * dy * 0.5, ey = sgn * dx * 0.5 + dy * -0.866;
        line(g, pts[i][0], pts[i][1], pts[i][0] + L * ex, pts[i][1] + L * ey, col, wdt);
      }
    }
  };
  const poly = (pts, col, wdt) => {
    if (pts.length < 2) return;
    g.strokeStyle = col; g.lineWidth = wdt; g.lineJoin = 'round'; g.lineCap = 'round';
    g.beginPath(); pts.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y))); g.stroke();
  };
  // "dots": [az, el, cor, az, el, cor, ...] com "dotc": [cores]: muitos pontos pequenos (Starlink), por baixo do resto
  if (Array.isArray(p.dots)) {
    const pal = (p.dotc || []).map((c) => color(c, C.text));
    const rd = Math.max(2, Math.round(R / 110));
    for (let k = 0; k + 2 < p.dots.length; k += 3) {
      const a = p.dots[k], e = p.dots[k + 1];
      if (typeof a !== 'number' || typeof e !== 'number') continue;
      const [x, y] = xy(a, e);
      circle(g, x, y, rd, pal[p.dots[k + 2]] || hex(C.text));
    }
  }
  for (const pg of p.paths || []) {
    const col = color(pg[0], C.sub);
    const pts = (pg[1] || []).filter((v) => typeof v[0] === 'number' && typeof v[1] === 'number').map((v) => xy(v[0], v[1]));
    poly(pts, col, 2);
    arrows(pts, [1 / 3, 2 / 3], 8, col, 2);
  }
  if (Array.isArray(p.path)) {
    const pc = color(p.pathcol, C.accent);
    const pts = p.path.filter((v) => typeof v[0] === 'number' && typeof v[1] === 'number').map((v) => xy(v[0], v[1]));
    poly(pts, pc, 3);
    arrows(pts, [1 / 4, 1 / 2, 3 / 4], 11, pc, 3);
    if (pts.length > 1) {
      circle(g, pts[0][0], pts[0][1], 6, '#0B1622', pc, 2);
      circle(g, pts[pts.length - 1][0], pts[pts.length - 1][1], 6, pc);
    }
  }
  // satélites: posições, rótulos que se evitam, depois o desenho (os usados por cima)
  const sats = (p.sats || []).slice(0, 60);
  const sp = sats.map((s) => (typeof s[0] === 'number' && typeof s[1] === 'number' ? { xy: xy(s[0], s[1]) } : null));
  const CAND = [[0, 19], [0, -19], [26, 0], [-26, 0]];
  sp.forEach((a, i) => {
    if (!a) return;
    let best = 0, bestHits = 1e9;
    for (let c = 0; c < 4 && bestHits; c++) {
      const lx = a.xy[0] + CAND[c][0], ly = a.xy[1] + CAND[c][1];
      let hits = 0;
      sp.forEach((b, j) => {
        if (j === i || !b) return;
        if (Math.abs(b.xy[0] - lx) < 22 && Math.abs(b.xy[1] - ly) < 16) hits += 2;
        if (j < i && b.l && Math.abs(b.l[0] - lx) < 36 && Math.abs(b.l[1] - ly) < 18) hits += 3;
      });
      if (lx < 18 || lx > w - 18 || ly < 10 || ly > h - 10) hits += 1;
      if (hits < bestHits) { bestHits = hits; best = c; }
    }
    a.l = [a.xy[0] + CAND[best][0], a.xy[1] + CAND[best][1]];
  });
  for (const pass of [0, 1]) {
    sats.forEach((s, i) => {
      const a = sp[i];
      if (!a) return;
      const used = s[4] === true || (typeof s[4] === 'number' && s[4] !== 0);
      if (used !== (pass === 1)) return;
      const col = typeof s[5] === 'string' ? color(s[5], C.text) : hex(snrCol(typeof s[2] === 'number' ? s[2] : 0));
      if (used) { circle(g, a.xy[0], a.xy[1], 10, '#0B1622'); circle(g, a.xy[0], a.xy[1], 8, col); }
      else circle(g, a.xy[0], a.xy[1], 7, '#0B1622', col, 2);
      if (s[3]) txt(g, s[3], a.l[0], a.l[1], 0, used ? hex(C.text) : sub, 'c');
    });
  }
  const info = (p.info || []).slice(0, 3);
  if (tall && info.length) {
    const y0 = 2 * R + 14, ch = Math.min(h - y0 - 2, 96), colw = (w - 16) / info.length;
    roundBox(g, 0, y0, w, ch, 16, '#10151C');
    info.forEach((e, i) => {
      const x = 14 + i * colw;
      if (e[0]) txt(g, e[0], x, y0 + 20, colw - 6, sub, 'l');
      if (e[1]) txt(g, e[1], x, y0 + ch - 22, colw - 6, color(e[2], C.text), 'l');
    });
  }
  if (!tall && !p.noleg) {
    [[0x3FB950, '30+'], [0xD29922, '20+'], [0xF85149, '<20']].forEach(([c, t], i) => {
      const y = h - 12 - (2 - i) * 22;
      circle(g, 8, y, 5, hex(c));
      txt(g, t, 18, y, 0, sub, 'l');
    });
    txt(g, 'dB', 4, h - 12 - 3 * 22, 0, sub, 'l');
    circle(g, w - 44, h - 34, 6, hex(C.text)); txt(g, 'uso', w - 34, h - 34, 0, sub, 'l');
    circle(g, w - 44, h - 12, 5, null, sub, 2); txt(g, 'sem', w - 34, h - 12, 0, sub, 'l');
  }
  drawTexts(g, p.texts);
  if (p.msg) {
    const y0 = cy + R / 3 + 4;
    roundBox(g, cx - R + 30, y0, 2 * R - 60, 30, 14, 'rgba(17,24,33,.9)', rim);
    txt(g, p.msg, cx, y0 + 15, 2 * R - 70, hex(C.warn), 'c');
  }
}

// ------------------------------------------------------------------------------------------------ avisos
function toast(text, level) {
  if (!text) return;
  if ([...$('toasts').children].some((t) => t.textContent === text)) return;
  const t = el('div', `toast ${level || 'info'}`, text);
  $('toasts').append(t);
  const ms = Math.max(2500, Math.min(7000, 1500 + text.length * 60));
  setTimeout(() => t.remove(), ms);
  while ($('toasts').children.length > 3) $('toasts').firstChild.remove();
}

let notifyTimer = null;
function notifyText(m) {   // sem o deck.wasm: o aviso só com texto
  const n = $('notify');
  n.className = m.kind || '';
  n.textContent = '';
  n.append(el('div', 'nf', m.title || m.from || 'Aviso'));
  const body = [m.title && m.from ? m.from : '', m.text || ''].filter(Boolean).join('\n');
  n.append(el('div', 'nt', body));
  n.hidden = false;
  clearTimeout(notifyTimer);
  const dur = m.dur ? m.dur * 1000 : Math.max(6000, Math.min(20000, 3000 + (m.text || '').length * 80));
  notifyTimer = setTimeout(() => { n.hidden = true; }, dur);
  n.onclick = () => { n.hidden = true; send({ t: 'notify', act: 'open' }); };
}

let askCb = null;
function ask(text, cb) {
  $('mtext').textContent = text;
  askCb = cb;
  $('modal').hidden = false;
}
$('myes').onclick = () => { $('modal').hidden = true; if (askCb) askCb(); askCb = null; };
$('mno').onclick = () => { $('modal').hidden = true; askCb = null; };

// ------------------------------------------------------------------------------------------------ navegação
$('back').onclick = () => send({ t: 'back', id: curId });
$('home').onclick = () => send({ t: 'home' });
$('prev').onclick = () => send({ t: 'swipe', id: curId, dir: 'right' });
$('next').onclick = () => send({ t: 'swipe', id: curId, dir: 'left' });
$('snd').onclick = () => Snd.toggle();
$('cbtn').onclick = () => { $('cover').hidden = true; connect(); };

document.addEventListener('keydown', (e) => {
  if (editing() || !$('modal').hidden) return;
  if (e.key === 'ArrowLeft') send({ t: 'swipe', id: curId, dir: 'right' });
  else if (e.key === 'ArrowRight') send({ t: 'swipe', id: curId, dir: 'left' });
  else if (e.key === 'Escape' || e.key === 'Backspace') { e.preventDefault(); send({ t: 'back', id: curId }); }
  else if (e.key === 'Home') send({ t: 'home' });
});

// swipe lateral no corpo (fora dos mapas e dos sliders): páginas; direita na 1.ª página volta
let sw = null;
$('body').addEventListener('touchstart', (e) => {
  const t = e.target;
  if (e.touches.length !== 1 || t.closest('.plotwrap.drag, input, textarea')) { sw = null; return; }
  sw = { x: e.touches[0].clientX, y: e.touches[0].clientY, t: performance.now() };
}, { passive: true });
$('body').addEventListener('touchend', (e) => {
  if (!sw) return;
  const t = e.changedTouches[0], dx = t.clientX - sw.x, dy = t.clientY - sw.y;
  const quick = performance.now() - sw.t < 700;
  sw = null;
  if (quick && Math.abs(dx) > 70 && Math.abs(dx) > 1.6 * Math.abs(dy)) send({ t: 'swipe', id: curId, dir: dx < 0 ? 'left' : 'right' });
}, { passive: true });

let rsz = null, lastSize = '';
window.addEventListener('resize', () => {
  clearTimeout(rsz);
  rsz = setTimeout(() => {
    const s = size(), k = `${s.w}x${s.h}`;
    if (k === lastSize) return;
    lastSize = k;
    send({ t: 'size', ...s });
  }, 350);
});

// ------------------------------------------------------------------------------------------------ entrada
function showLogin() {
  $('login').hidden = false;
  $('ltok').focus();
}
$('lform').onsubmit = (e) => {
  e.preventDefault();
  fetch('login', { method: 'POST', body: $('ltok').value.trim() }).then((r) => {
    if (r.ok) { $('login').hidden = true; $('lerr').textContent = ''; connect(); }
    else $('lerr').textContent = 'Token errado';
  }).catch(() => { $('lerr').textContent = 'Sem ligação ao uConsole'; });
};

fetch('auth', { cache: 'no-store' }).then((r) => {
  if (r.status === 401) showLogin();
  else connect();
}).catch(() => connect());
