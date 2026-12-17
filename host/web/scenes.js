// DashDeck Web: as cenas em pixel art do cubo, desenhadas pelo mesmo código C do firmware (anim.c e radio.c,
// compilados para deck.wasm por firmware/deck3-s3/wasm/build.sh): avisos, faces do relógio, Pomodoro e Rádio.
// O Pomodoro, o temporizador e o alarme são do navegador (guardados no localStorage), independentes dos do cubo.
'use strict';

// ------------------------------------------------------------------------------------------------ WebAssembly
const Deck = {
  ex: null,
  ready: false,
  failed: false,

  async load() {
    const self = this;
    const mem = () => new DataView(self.ex.memory.buffer);
    // o mínimo do WASI que a wasi-libc pede (relógio, printf para a consola, sem ficheiros nem ambiente)
    const wasi = {
      // a hora local contada como UTC: na WebAssembly não há fuso e o localtime() do radio.c dá UTC
      clock_time_get(id, prec, out) {
        const ms = Date.now() - new Date().getTimezoneOffset() * 60000;
        mem().setBigUint64(out, BigInt(ms) * 1000000n, true);
        return 0;
      },
      fd_write(fd, iovs, n, out) {
        const dv = mem();
        let len = 0, s = '';
        for (let i = 0; i < n; i++) {
          const p = dv.getUint32(iovs + i * 8, true), l = dv.getUint32(iovs + i * 8 + 4, true);
          s += new TextDecoder().decode(new Uint8Array(self.ex.memory.buffer, p, l));
          len += l;
        }
        if (s.trim()) console.log('[deck.wasm]', s.trim());
        dv.setUint32(out, len, true);
        return 0;
      },
      environ_sizes_get(a, b) { mem().setUint32(a, 0, true); mem().setUint32(b, 0, true); return 0; },
      args_sizes_get(a, b) { mem().setUint32(a, 0, true); mem().setUint32(b, 0, true); return 0; },
      environ_get() { return 0; },
      args_get() { return 0; },
      random_get(p, n) { crypto.getRandomValues(new Uint8Array(self.ex.memory.buffer, p, n)); return 0; },
      proc_exit(c) { throw new Error(`deck.wasm saiu (${c})`); },
    };
    const imports = { wasi_snapshot_preview1: new Proxy(wasi, { get: (o, k) => o[k] || (() => 52) }) };   // 52 = ENOSYS
    try {
      const r = await WebAssembly.instantiateStreaming(fetch('deck.wasm'), imports);
      this.ex = r.instance.exports;
      if (this.ex._initialize) this.ex._initialize();
      this.ex.dd_init();
      this.ready = true;
    } catch (e) {
      this.failed = true;
      console.warn('deck.wasm:', e);
    }
  },

  str(s) {   // cadeia para o s_str do web.c
    const b = new TextEncoder().encode(s || '');
    const p = this.ex.dd_str(b.length);
    new Uint8Array(this.ex.memory.buffer, p, b.length).set(b);
  },

  read(len) {
    const p = this.ex.dd_str(len);
    return new TextDecoder().decode(new Uint8Array(this.ex.memory.buffer, p, len).slice());
  },

  blit(ptr, w, h, g) {
    if (!ptr) return;
    const px = new Uint8ClampedArray(this.ex.memory.buffer, ptr, w * h * 4);
    g.putImageData(new ImageData(px.slice(), w, h), 0, 0);
  },
};
Deck.load();

// ------------------------------------------------------------------------------------------------ palco
// #scene cobre a janela; #stage é um quadro de 480x480 (o ecrã do cubo) ampliado para caber.
const Stage = {
  owner: '',   // 'clock' | 'pomo' | 'radio'
  open(owner) {
    this.owner = owner;
    $('scene').hidden = false;
    $('sbar').textContent = '';
    $('sbar').hidden = true;
    $('sname').hidden = true;
    this.fit();
    return $('scv').getContext('2d');
  },
  close(owner) {
    if (owner && this.owner !== owner) return;
    this.owner = '';
    $('scene').hidden = true;
  },
  fit() {
    const k = Math.max(0.5, Math.min(window.innerWidth / 480, window.innerHeight / 480));
    $('stage').style.transform = `translate(-50%, -50%) scale(${k})`;
  },
  // ponto do rato/dedo -> coordenadas do canvas
  at(e) {
    const cv = $('scv'), r = cv.getBoundingClientRect();
    return { x: Math.round((e.clientX - r.left) * cv.width / r.width), y: Math.round((e.clientY - r.top) * cv.height / r.height) };
  },
  size(w, h) {
    const cv = $('scv');
    if (cv.width !== w) cv.width = w;
    if (cv.height !== h) cv.height = h;
  },
};
window.addEventListener('resize', () => Stage.fit());

const pad2 = (n) => String(n).padStart(2, '0');
const hhmm = (d) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
// epoch "local" (a hora local contada como UTC), como o local_now do ui.c
const localNow = () => Math.floor(Date.now() / 1000) - new Date().getTimezoneOffset() * 60;
const store = {
  get(k, def) { try { return { ...def, ...JSON.parse(localStorage.getItem(k) || '{}') }; } catch { return { ...def }; } },
  set(k, v) { localStorage.setItem(k, JSON.stringify(v)); },
};

// ------------------------------------------------------------------------------------------------ avisos
// Como o notify do cubo: o fundo escurece, o sprite de 8 bits cai e o nome escreve-se letra a letra; depois sobe a
// faixa com o texto. Um toque fecha (e, nos que vêm do dashd, abre a conversa).
const Notif = {
  q: [], cur: null, raf: 0,

  show(m) {
    if (!Deck.ready) { notifyText(m); return; }
    if (this.cur) { this.q.push(m); if (this.q.length > 4) this.q.shift(); return; }
    this.start(m);
  },

  start(m) {
    const ex = Deck.ex;
    const kind = m.kind === 'alarm' ? 1 : m.kind === 'squawk' ? 2 : 0;
    Deck.str(m.sprite || '');
    const spr = m.sprite ? ex.dd_sprite_id() : -1;
    Deck.str(m.from || m.title || '');
    ex.dd_notify_start(kind, spr);
    const n = $('notify');
    n.className = 'px';
    n.textContent = '';
    const cv = el('canvas');
    cv.width = 360; cv.height = 320;
    const band = el('div', 'band');
    const light = hex(ex.dd_notify_color(kind, 1)), main = hex(ex.dd_notify_color(kind, 0));
    band.style.borderTopColor = main;
    const title = m.title || `${['Mensagem de', 'Alarme', 'Emergência'][kind]} ${m.from || ''}`.trim();
    const t1 = el('div', 'nf', title);
    t1.style.color = light;
    band.append(t1, el('div', 'nt', m.text || ''));
    n.append(cv, band);
    n.hidden = false;
    const chars = [...(m.text || '')].length;
    const total = m.dur > 0 && m.dur <= 300 ? m.dur : Math.max(6, Math.min(20, 1.7 + 2.5 + chars * 0.07));
    this.cur = { m, kind, cv, band, t0: performance.now(), total, ringNext: 0 };
    n.onpointerdown = (e) => {
      e.preventDefault();
      if (!m.local) send({ t: 'notify', act: 'open' });
      this.close();
    };
    if (m.sound !== false) {
      Snd.tones(kind === 1 ? [[988, 120], [0, 80], [988, 120], [0, 400], [988, 120], [0, 80], [988, 120], [0, 400], [988, 120], [0, 80], [988, 120]]
        : kind === 2 ? [[660, 180], [440, 260]] : [[1047, 70], [0, 30], [1568, 110]]);
    }
    cancelAnimationFrame(this.raf);
    this.tick();
  },

  tick() {
    const c = this.cur;
    if (!c) return;
    const el_ = (performance.now() - c.t0) / 1000;
    if (el_ > c.total) { this.close(); return; }
    const fade = el_ < 0.3 ? el_ / 0.3 : el_ > c.total - 0.3 ? (c.total - el_) / 0.3 : 1;
    $('notify').style.background = `rgba(0,0,0,${(0.84 * fade).toFixed(3)})`;
    Deck.blit(Deck.ex.dd_notify(360, 320, el_), 360, 320, c.cv.getContext('2d'));
    if (el_ > 1.7) {
      const p = Math.min(1, (el_ - 1.7) / 0.35);
      c.band.style.transform = `translateY(${(1 - (1 - (1 - p) ** 3)) * 100}%)`;
    }
    if (c.m.local && c.m.ring && el_ >= c.ringNext) {   // alarme do navegador: toca até ao fim ou a um toque
      c.ringNext = el_ + 2;
      Snd.tones([[988, 120], [0, 80], [988, 120], [0, 80], [1319, 160]]);
    }
    this.raf = requestAnimationFrame(() => this.tick());
  },

  close() {
    cancelAnimationFrame(this.raf);
    this.cur = null;
    $('notify').hidden = true;
    const next = this.q.shift();
    if (next) this.start(next);
  },
};

// ------------------------------------------------------------------------------------------------ relógio
const DOW = ['DOM', 'SEG', 'TER', 'QUA', 'QUI', 'SEX', 'SAB'];
const MON = ['JAN', 'FEV', 'MAR', 'ABR', 'MAI', 'JUN', 'JUL', 'AGO', 'SET', 'OUT', 'NOV', 'DEZ'];
const CZ = { NONE: 0, TMIN_UP: 1, TMIN_DN: 2, TSEC_UP: 3, TSEC_DN: 4, TGO: 5, TRESET: 6, AH_UP: 7, AH_DN: 8, AM_UP: 9, AM_DN: 10, AON: 11 };
const CLK_FACE_TIMER = 3, CLK_FACE_RETRO = 4;

const Clk = {
  on: false, face: 0, t0: 0, raf: 0, last: 0, bgKey: '', sceneKey: '', nameUntil: 0,
  st: store.get('dd_clk', { tset: 300, tend: 0, tleft: 0, alh: 7, alm: 30, alon: false }),
  lastAl: -1,

  save() { store.set('dd_clk', this.st); },

  open(data) {
    if (!Deck.ready) return false;
    if (!this.on) {
      this.on = true;
      this.face = (+localStorage.getItem('dd_clkface') || 0) % Deck.ex.dd_clock_faces();
      this.pal = +localStorage.getItem('dd_clkpal') || 0;
      Deck.ex.dd_clock_pal(this.pal);
      Stage.open('clock');
      Stage.size(480, 480);
      this.t0 = performance.now();
      this.showName();
      this.tick();
    }
    this.apply(data);
    return true;
  },

  apply(data) {
    if (!data) return;
    Deck.str(JSON.stringify(data));
    Deck.ex.dd_clock_apply();
    this.bgKey = data.bg || '';
    this.loadScene();
  },

  loadScene() {   // a paisagem (bg de 8 bpp) já recebida para a chave do relógio
    if (!this.bgKey || this.sceneKey === this.bgKey) return;
    const r = bgRaw.get(this.bgKey);
    if (!r) { Deck.ex.dd_scene_ok(0); return; }
    const ex = Deck.ex;
    const p = ex.dd_scene(r.w, r.h, r.bpp);
    new Uint8Array(ex.memory.buffer, p, r.data.length).set(r.data);
    new Uint32Array(ex.memory.buffer, ex.dd_scene_pal(), 256).set(r.pal.slice(0, 256));
    ex.dd_scene_ok(1);
    this.sceneKey = this.bgKey;
  },

  close() {
    if (!this.on) return;
    this.on = false;
    cancelAnimationFrame(this.raf);
    Stage.close('clock');
  },

  showName() {
    let n = Deck.read(Deck.ex.dd_clock_name(this.face));
    if (this.face === CLK_FACE_RETRO) n += ' · ' + Deck.read(Deck.ex.dd_clock_pal_name(this.pal));
    $('sname').textContent = n;
    $('sname').hidden = false;
    this.nameUntil = performance.now() + 1500;
  },

  setPal(d) {   // face retro: cor dos píxeis (toque longo)
    const n = Deck.ex.dd_clock_pals();
    this.pal = ((this.pal || 0) + d + n) % n;
    localStorage.setItem('dd_clkpal', this.pal);
    Deck.ex.dd_clock_pal(this.pal);
    this.showName();
  },

  setFace(d) {
    const n = Deck.ex.dd_clock_faces();
    this.face = (this.face + d + n) % n;
    localStorage.setItem('dd_clkface', this.face);
    this.showName();
  },

  tick() {
    if (!this.on) return;
    this.raf = requestAnimationFrame(() => this.tick());
    const now = performance.now();
    if (now - this.last < 40) return;   // até 25 qps, como no cubo
    this.last = now;
    if (now > this.nameUntil) $('sname').hidden = true;
    const d = new Date(), s = this.st;
    Deck.str(`${hhmm(d)}\t${DOW[d.getDay()]} ${d.getDate()} ${MON[d.getMonth()]}`);
    const ln = localNow();
    const ptr = Deck.ex.dd_clock(this.face, 480, 480, (now - this.t0) / 1000, Math.floor(ln / 60) % 9, ln,
      s.tset, s.tleft, s.tend, s.alh, s.alm, s.alon ? 1 : 0);
    Deck.blit(ptr, 480, 480, $('scv').getContext('2d'));
  },

  zone(z) {
    const s = this.st, now = localNow();
    const run = s.tend > 0, paused = !run && s.tleft > 0;
    switch (z) {
      case CZ.TMIN_UP: case CZ.TMIN_DN: case CZ.TSEC_UP: case CZ.TSEC_DN:
        if (run || paused) return;
        s.tset += z === CZ.TMIN_UP ? 60 : z === CZ.TMIN_DN ? -60 : z === CZ.TSEC_UP ? 10 : -10;
        s.tset = Math.max(0, Math.min(99 * 60 + 59, s.tset));
        break;
      case CZ.TGO:
        if (run) { s.tleft = s.tend - now; s.tend = 0; }
        else {
          const left = paused ? s.tleft : s.tset;
          if (left <= 0) return;
          s.tend = now + left;
          s.tleft = 0;
        }
        break;
      case CZ.TRESET: s.tend = 0; s.tleft = 0; break;
      case CZ.AH_UP: s.alh = (s.alh + 1) % 24; break;
      case CZ.AH_DN: s.alh = (s.alh + 23) % 24; break;
      case CZ.AM_UP: s.alm = (s.alm + 1) % 60; break;
      case CZ.AM_DN: s.alm = (s.alm + 59) % 60; break;
      case CZ.AON: s.alon = !s.alon; break;
      default: return;
    }
    this.save();
  },

  ring(alarm) {
    const s = this.st;
    let text = 'Toque para parar';
    if (!alarm) {
      const mn = Math.floor(s.tset / 60), sc = s.tset % 60;
      text = `${mn && sc ? `${mn} min ${sc} s` : mn ? `${mn} min` : `${sc} s`} · toque para parar`;
    }
    Notif.show({ kind: 'alarm', from: alarm ? `ALARME ${pad2(s.alh)}:${pad2(s.alm)}` : 'TEMPO!',
      title: alarm ? `Alarme das ${pad2(s.alh)}:${pad2(s.alm)}` : 'Temporizador terminado',
      text, dur: 60, sound: false, local: true, ring: true });
  },

  // a cada segundo, com ou sem o relógio aberto: fim do temporizador e hora do alarme
  check() {
    const s = this.st, now = localNow();
    if (s.tend && now >= s.tend) {
      s.tend = 0;
      s.tleft = 0;
      this.save();
      this.ring(false);
    }
    const d = new Date();
    const stamp = Math.floor(now / 60);
    if (s.alon && d.getHours() === s.alh && d.getMinutes() === s.alm && stamp !== this.lastAl) {
      this.lastAl = stamp;
      this.ring(true);
    }
  },
};

// ------------------------------------------------------------------------------------------------ Pomodoro
const POMO_LEN = [25 * 60, 5 * 60, 15 * 60];
const PZ = { NONE: 0, GO: 1, RESET: 2, SKIP: 3 };
const Pomo = {
  on: false, t0: 0, raf: 0, last: 0,
  s: store.get('dd_pomo', { phase: 0, done: 0, today: 0, day: '', left: POMO_LEN[0], run: false, end: 0 }),

  save() { store.set('dd_pomo', this.s); },
  left() { return this.s.run ? Math.max(0, Math.ceil((this.s.end - Date.now()) / 1000)) : this.s.left; },
  dayKey() { const d = new Date(); return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`; },

  open() {
    if (!Deck.ready) { toast(Deck.failed ? 'As animações não carregaram' : 'A carregar as animações...', 'warn'); return; }
    this.on = true;
    Stage.open('pomo');
    Stage.size(480, 480);
    this.t0 = performance.now();
    this.tick();
  },

  close() {
    if (!this.on) return;
    this.on = false;
    cancelAnimationFrame(this.raf);
    Stage.close('pomo');
  },

  tick() {
    if (!this.on) return;
    this.raf = requestAnimationFrame(() => this.tick());
    const now = performance.now();
    if (now - this.last < 100) return;
    this.last = now;
    const s = this.s;
    if (s.day !== this.dayKey()) { s.today = 0; s.day = this.dayKey(); this.save(); }
    Deck.str(hhmm(new Date()));
    const ptr = Deck.ex.dd_pomo(480, 480, (now - this.t0) / 1000, s.phase, POMO_LEN[s.phase], this.left(),
      s.run ? 1 : 0, s.done, s.today, 1, 1);
    Deck.blit(ptr, 480, 480, $('scv').getContext('2d'));
  },

  next(natural) {
    const s = this.s;
    if (s.phase === 0) {
      if (natural) {
        s.done++;
        if (s.day !== this.dayKey()) { s.today = 0; s.day = this.dayKey(); }
        s.today++;
      }
      s.phase = s.done >= 4 ? 2 : 1;
      s.run = natural;
    } else {
      if (s.phase === 2) s.done = 0;
      s.phase = 0;
      s.run = false;   // o foco seguinte começa com um toque
    }
    s.left = POMO_LEN[s.phase];
    if (s.run) s.end = Date.now() + s.left * 1000;
  },

  zone(z) {
    const s = this.s;
    if (z === PZ.GO) {
      if (s.run) { s.left = this.left(); s.run = false; }
      else {
        if (s.left <= 0) s.left = POMO_LEN[s.phase];
        s.end = Date.now() + s.left * 1000;
        s.run = true;
        Snd.tones([[1047, 60]]);
      }
    } else if (z === PZ.RESET) {
      if (!s.run && s.left === POMO_LEN[s.phase]) { s.phase = 0; s.done = 0; }   // já no início: recomeça o ciclo
      s.run = false;
      s.left = POMO_LEN[s.phase];
    } else if (z === PZ.SKIP) {
      const was = s.run;
      this.next(false);
      if (was && s.phase !== 0) { s.run = true; s.end = Date.now() + s.left * 1000; }
    } else return;
    this.save();
  },

  check() {
    const s = this.s;
    if (!s.run || Date.now() < s.end) return;
    const wasFocus = s.phase === 0;
    this.next(true);
    this.save();
    const a = wasFocus ? 784 : 1319, b = wasFocus ? 1319 : 784;
    Snd.tones([[a, 150], [988, 150], [b, 280], [0, 250], [a, 150], [988, 150], [b, 280]]);
    if (this.on) return;
    Notif.show({ kind: 'alarm', from: wasFocus ? 'POMODORO' : 'AO TRABALHO',
      title: wasFocus ? 'Pomodoro concluído' : 'Fim da pausa',
      text: wasFocus ? (s.phase === 2 ? 'Pausa longa de 15 min' : 'Pausa de 5 min') : 'Abra o Pomodoro para o foco',
      sound: false, local: true });
  },
};

// ------------------------------------------------------------------------------------------------ Rádio
// Box Rádio: o dashd manda o estado ({"t":"radio",...}) e o som (quadros "A"); o radio.c desenha as páginas
// Rádio, Estações e Sinal (480x424) e a barra de baixo é HTML. Os gestos são os do radio_ev do ui.c.
const RADIO_H = 424, DIAL_Y0 = 200, DIAL_Y1 = 290, VOL_Y0 = 376, LIST_ROW = 50;
const Rad = {
  on: false, page: 0, t0: 0, raf: 0, last: 0, sent: -1, sentT: 0, armedT: 0, scroll: 0, drag: null, tabs: [],

  open() {
    if (!Deck.ready) { toast(Deck.failed ? 'As animações não carregaram' : 'A carregar as animações...', 'warn'); return; }
    if (this.on) return;
    this.on = true;
    Deck.ex.dd_radio_reset();
    Deck.ex.dd_vol(+(localStorage.getItem('dd_vol') ?? 80));
    Stage.open('radio');
    Stage.size(480, RADIO_H);
    const bar = $('sbar');
    bar.hidden = false;
    const btn = (txt, w, cb) => { const b = el('button', 'rb', txt); b.style.width = `${w}px`; b.onclick = cb; bar.append(b); return b; };
    btn('✕', 52, () => this.close(true));
    this.tabs = ['Rádio', 'Estações', 'Sinal'].map((n, i) => btn(n, [90, 110, 80][i], () => this.setPage(i)));
    btn('⏮', 42, () => this.tune(Deck.ex.dd_radio_seek(-1), true));
    btn('⏭', 42, () => this.tune(Deck.ex.dd_radio_seek(1), true));
    this.setPage(0);
    this.sent = -1;
    this.armedT = 0;
    this.scroll = 0;
    this.drag = null;
    this.t0 = performance.now();
    this.applyVol();
    Snd.unlock();
    send({ t: 'radio', open: '1' });
    this.tick();
  },

  close(tell) {
    if (!this.on) return;
    this.on = false;
    cancelAnimationFrame(this.raf);
    Stage.close('radio');
    if (tell) send({ t: 'radio', open: '0' });
  },

  apply(m) {
    if (m.show === true) this.open();
    if (m.show === false) { this.close(false); return; }
    if (!this.on) return;
    Deck.str(JSON.stringify(m));
    Deck.ex.dd_radio_apply();
  },

  setPage(p) {
    this.page = p;
    this.tabs.forEach((b, i) => b.classList.toggle('on', i === p));
  },

  applyVol() {
    const v = Deck.ex.dd_vol(-1);
    localStorage.setItem('dd_vol', v);
    Snd.volume(v / 100);
  },

  tune(f10, force) {
    const now = performance.now();
    if (!force && (f10 === this.sent || now - this.sentT < 250)) return;   // a arrastar: no máximo 4/s
    send({ t: 'radio', tune: String(f10) });
    this.sent = f10;
    this.sentT = now;
  },

  tick() {
    if (!this.on) return;
    this.raf = requestAnimationFrame(() => this.tick());
    const now = performance.now();
    if (now - this.last < 40) return;
    this.last = now;
    const ex = Deck.ex;
    ex.dd_stream(Snd.queueMs(), Snd.takeBytes());
    Deck.blit(ex.dd_radio(this.page, (now - this.t0) / 1000), 480, RADIO_H, $('scv').getContext('2d'));
    if (this.drag && this.drag.moved) this.tune(ex.dd_radio_target(), false);
    if (this.armedT && now - this.armedT > 3000) { this.armedT = 0; ex.dd_radio_free_armed(0); }
  },

  down(p) {
    this.drag = { x0: p.x, y0: p.y, f0: Deck.ex.dd_radio_target(), s0: this.scroll, moved: false };
  },

  move(p) {
    const d = this.drag, ex = Deck.ex;
    if (!d) return;
    const dx = p.x - d.x0, dy = p.y - d.y0;
    if (Math.abs(dx) + Math.abs(dy) > 8) d.moved = true;
    if (!d.moved) return;
    if (this.page === 0 && d.y0 >= DIAL_Y0 - 20 && d.y0 < DIAL_Y1 + 70) {
      ex.dd_radio_dragging(1);
      ex.dd_radio_set_target(d.f0 - Math.round(dx * 10 / 64));   // 64 px por MHz, passos de 100 kHz
      this.tune(ex.dd_radio_target(), false);
    } else if (this.page === 1) {
      const mx = ex.dd_radio_list_count() - (RADIO_H - 10) / LIST_ROW;
      this.scroll = Math.max(0, Math.min(mx, d.s0 - dy / LIST_ROW));
      ex.dd_radio_list_scroll(this.scroll);
    }
  },

  up() {
    const d = this.drag, ex = Deck.ex;
    this.drag = null;
    if (!d) return;
    ex.dd_radio_dragging(0);
    if (d.moved) { if (this.page === 0) this.tune(ex.dd_radio_target(), true); return; }
    const x = d.x0, y = d.y0;
    if (this.page === 0) {
      if (ex.dd_radio_busy() && y >= 140 && y < 182) {   // libertar o SDR: dois toques (confirmação)
        if (this.armedT) { this.armedT = 0; ex.dd_radio_free_armed(0); send({ t: 'radio', free: '1' }); }
        else { this.armedT = performance.now(); ex.dd_radio_free_armed(1); }
      } else if (y >= VOL_Y0 - 6) {   // volume (o do navegador)
        const v = ex.dd_vol(-1);
        ex.dd_vol(x < 76 ? v - 5 : x > 404 ? v + 5 : Math.round((x - 80) * 100 / 320));
        this.applyVol();
      }
    } else if (this.page === 1) {
      const nf = ex.dd_radio_list_at(y, this.scroll);
      if (nf > 0) { ex.dd_radio_set_target(nf); this.tune(nf, true); }
    }
  },
};

// ------------------------------------------------------------------------------------------------ gestos no palco
(() => {
  const cv = $('scv');
  let g = null, rep = null;
  const stopRep = () => { clearTimeout(rep); clearInterval(rep); rep = null; };
  cv.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    cv.setPointerCapture(e.pointerId);
    const p = Stage.at(e);
    g = { x: p.x, y: p.y, t: performance.now() };
    if (Stage.owner === 'radio') Rad.down(p);
    if (Stage.owner === 'clock' && Clk.face === CLK_FACE_RETRO) {   // toque longo: muda a cor
      rep = setTimeout(() => { Clk.setPal(1); g.rep = true; }, 600);
    }
    if (Stage.owner === 'clock' && Clk.face === CLK_FACE_TIMER) {   // manter o dedo numa seta repete
      const z = Deck.ex.dd_clock_zone(Clk.face, p.x, p.y);
      if (z && z !== CZ.TGO && z !== CZ.TRESET && z !== CZ.AON) {
        rep = setTimeout(() => { rep = setInterval(() => Clk.zone(z), 120); g.rep = true; }, 450);
      }
    }
  });
  cv.addEventListener('pointermove', (e) => {
    if (!g) return;
    const p = Stage.at(e);
    if (Math.abs(p.x - g.x) + Math.abs(p.y - g.y) > 12) stopRep();
    if (Stage.owner === 'radio') Rad.move(p);
  });
  const end = (e) => {
    if (!g) return;
    const p = Stage.at(e), dx = p.x - g.x, dy = p.y - g.y, s = g;
    g = null;
    stopRep();
    if (Stage.owner === 'radio') { Rad.up(); return; }
    const swipe = Math.abs(dx) > 60 && Math.abs(dx) > 1.5 * Math.abs(dy);
    if (Stage.owner === 'clock') {
      if (swipe) { Clk.setFace(dx < 0 ? 1 : -1); return; }
      if (s.rep || Math.abs(dx) + Math.abs(dy) > 12) return;
      const z = Deck.ex.dd_clock_zone(Clk.face, s.x, s.y);
      if (z) Clk.zone(z);
      else if (Clk.face !== CLK_FACE_TIMER) send({ t: 'back', id: curId });   // na face do temporizador um toque fora não sai
    } else if (Stage.owner === 'pomo') {
      if (Math.abs(dx) + Math.abs(dy) > 12) return;
      if (s.x < 72 && s.y < 72) { Pomo.close(); return; }   // ✕
      Pomo.zone(Deck.ex.dd_pomo_zone(s.x, s.y));
    }
  };
  cv.addEventListener('pointerup', end);
  cv.addEventListener('pointercancel', () => { g = null; stopRep(); if (Stage.owner === 'radio') Rad.up(); });
  cv.addEventListener('wheel', (e) => {   // Estações: a roda do rato rola a lista
    if (Stage.owner !== 'radio' || Rad.page !== 1) return;
    e.preventDefault();
    const ex = Deck.ex, mx = ex.dd_radio_list_count() - (RADIO_H - 10) / LIST_ROW;
    Rad.scroll = Math.max(0, Math.min(mx, Rad.scroll + Math.sign(e.deltaY) * 0.6));
    ex.dd_radio_list_scroll(Rad.scroll);
  }, { passive: false });
  // teclado com uma cena aberta: setas mudam a face (relógio) ou sintonizam (rádio); Esc fecha
  document.addEventListener('keydown', (e) => {
    if (!Stage.owner) return;
    e.stopImmediatePropagation();
    if (Stage.owner === 'clock') {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') Clk.setFace(e.key === 'ArrowRight' ? 1 : -1);
      else if (e.key === 'Escape' || e.key === 'Backspace') { e.preventDefault(); send({ t: 'back', id: curId }); }
    } else if (Stage.owner === 'pomo') {
      if (e.key === 'Escape') Pomo.close();
      else if (e.key === ' ') { e.preventDefault(); Pomo.zone(PZ.GO); }
    } else if (Stage.owner === 'radio') {
      if (e.key === 'Escape') Rad.close(true);
      else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') Rad.tune(Deck.ex.dd_radio_seek(e.key === 'ArrowRight' ? 1 : -1), true);
    }
  }, { capture: true });
})();

setInterval(() => { Clk.check(); Pomo.check(); }, 1000);
