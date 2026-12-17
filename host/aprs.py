"""Box APRS (DashDeck³ e web): estações no mapa com trajetos, lista, mensagens trocadas na rede e pacotes.

Duas fontes, que se juntam:
  • Internet (APRS-IS): ligação só de leitura a um servidor aprs2.net com o filtro "r/<lat>/<lon>/<km>" à volta da
    posição (a do Tracker: config, GPS, Meshtastic ou a do Relógio). Não usa o SDR e está sempre ligada (is = false
    no config desliga-a). Sem indicativo configurado entra com um nome genérico de receção; com `callsign`, também
    recebe as mensagens para esse indicativo, venham de onde vierem. Nunca envia nada para a rede.
  • Rádio (RF): o serviço --user dashd-aprs (host/aprsrx.py: rtl_fm + direwolf) no RTL-SDR, partilhado com o
    ADS-B, o AIS e as Sondas; liga-se na página Controlo e desliga-se ao sair da box (keep_running = true mantém-no).
    Frequências: 144,800 MHz (APRS na Europa) e 145,825 MHz (ISS e satélites).

As estações, as mensagens e os trajetos ficam em ~/.cache/dashd/aprs/state.json (sobrevivem a um reinício).
Cores no mapa e na lista: verde = ouvida por rádio diretamente, laranja = por rádio através de um digipeater,
lilás = só pela internet, cinza = sem notícias há mais de 30 min. Vermelho = emergência (Mic-E).

Páginas: Controlo · Lista · Mapa · Mensagens · Pacotes.
"""
from __future__ import annotations

import collections
import json
import logging
import re
import socket
import subprocess
import threading
import time
import tomllib
import unicodedata

import aprsparse
import paths
from aprsparse import symbol_name
from providers import (TargetMapProvider, Tracker, fmt_ago, haversine_km, bearing_deg, user_unit, unit_active)

log = logging.getLogger("dashd.aprs")

DIR = paths.CACHE / "aprs"
STATE = DIR / "state.json"
RF_LOG = DIR / "rf.jsonl"
RF_STATUS = DIR / "rf-status.json"
ENV = paths.CONFIG / "aprs.env"
LOCAL = paths.CONFIG / "aprs.toml"    # indicativo e envio: fora do repositório (o config.toml é público)
TOCALL = "APZDDK"                     # destino dos pacotes enviados (APZ = experimental, sem número atribuído)
MSG_MAX = 67                          # caracteres de uma mensagem APRS
RETRY = [0, 30, 60, 120, 240]         # s desde o 1.º envio de cada tentativa, até chegar o ack
ISS_ID = 25544
CALL_RE = re.compile(r"^[A-Z0-9]{3,7}(-[0-9A-Z]{1,2})?$")

GREEN, ORANGE, LILAC, GREY, RED, BLUE, AMBER, WHITE = ("#3FB950", "#F0883E", "#B392F0", "#8B98A5", "#F85149",
                                                       "#58A6FF", "#FFB000", "#E6EDF3")
FRESH = 1800            # s: depois disto a estação fica cinza
MSG_KEEP = 300
PKT_KEEP = 150
DUP_S = 30              # o mesmo pacote outra vez (digipeaters, RF + internet) dentro disto não conta
TYPE_NAMES = {"pos": "posição", "wx": "meteo", "object": "objeto", "msg": "mensagem", "bulletin": "boletim",
              "ack": "confirmação", "rej": "recusa", "status": "estado", "telemetry": "telemetria",
              "capabilities": "capacidades", "query": "pergunta", "other": "outro", "invalid": "inválido"}
COMPASS = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]


def compass(deg: float) -> str:
    return COMPASS[round(deg / 45) % 8]


def kmh(v: float) -> str:
    return f"{v:.0f} km/h"


def km(v: float) -> str:
    return (f"{v:.1f}" if v < 10 else f"{v:.0f}").replace(".", ",") + " km"


def passcode(call: str) -> int:
    """Passcode do APRS-IS de um indicativo (o algoritmo público, sem o SSID)."""
    c = call.upper().split("-")[0]
    h = 0x73E2
    for i, ch in enumerate(c):
        h ^= ord(ch) << 8 if i % 2 == 0 else ord(ch)
    return h & 0x7FFF


def ascii_text(text: str, n: int = MSG_MAX) -> str:
    """Texto que todos os rádios mostram: sem acentos, só ASCII imprimível, sem os caracteres reservados | ~ {."""
    t = unicodedata.normalize("NFKD", text)
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = "".join(ch for ch in t if 32 <= ord(ch) < 127 and ch not in "|~{")
    return " ".join(t.split())[:n]


def local_cfg() -> dict:
    """~/.config/dashd/aprs.toml: callsign, tx (e o resto das opções da box, se se quiser)."""
    try:
        return tomllib.loads(LOCAL.read_text())
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ arquivo (partilhado por todas as sessões)

class AprsStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.stations: dict[str, dict] = {}
        self.msgs: list[dict] = []                 # da mais antiga para a mais nova
        self.pkts: collections.deque = collections.deque(maxlen=PKT_KEEP)   # da mais nova para a mais antiga
        self.tracks = Tracker(max_age=6 * 3600, max_pts=600)
        self.count = {"rf": 0, "is": 0}
        self.rf_t = 0.0                            # último pacote RF lido do rf.jsonl
        self._seen: dict[tuple, float] = {}
        self.dirty = False
        self.mycall = ""
        self.settings: dict = {"iss_auto": True}
        self.msgno = 0
        self.hook = None                          # chamado pelo RfReader a cada 20 s (ISS automática)
        self._load()

    # ---- persistência
    def _load(self) -> None:
        try:
            d = json.loads(STATE.read_text())
        except (OSError, ValueError):
            return
        cut = time.time() - 24 * 3600
        self.stations = {k: v for k, v in d.get("stations", {}).items() if v.get("last", 0) >= cut}
        self.msgs = d.get("msgs", [])[-MSG_KEEP:]
        self.rf_t = d.get("rf_t", 0.0)
        self.settings.update(d.get("settings", {}))
        self.msgno = int(d.get("msgno", 0))
        for k, tr in d.get("tracks", {}).items():
            self.tracks.tracks[k] = [tuple(p) for p in tr]
        self.tracks.prune()

    def save(self) -> None:
        with self.lock:
            if not self.dirty:
                return
            self.dirty = False
            cut = time.time() - 24 * 3600
            d = {"stations": {k: v for k, v in self.stations.items() if v.get("last", 0) >= cut},
                 "msgs": self.msgs[-MSG_KEEP:], "rf_t": self.rf_t, "settings": self.settings, "msgno": self.msgno,
                 "tracks": {k: [list(p) for p in v] for k, v in self.tracks.tracks.items()}}
        try:
            DIR.mkdir(parents=True, exist_ok=True)
            tmp = STATE.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")))
            tmp.replace(STATE)
        except OSError as e:
            log.warning("aprs: não gravou o estado: %s", e)

    # ---- pacotes
    def ingest(self, raw: str, src: str, t: float | None = None) -> dict | None:
        """Um pacote em texto TNC2, de "rf" ou "is". Devolve o pacote descodificado (ou None se ignorado)."""
        t = time.time() if t is None else t
        p = aprsparse.parse(raw)
        if not p:
            return None
        mode, who = aprsparse.via(p) if src == "rf" else ("is", aprsparse.via(p)[1])
        if src == "rf" and p.get("third_party"):
            mode, who = "digi", p.get("gate", "")
        with self.lock:
            self.count[src] += 1
            self.pkts.appendleft({"t": t, "src": src, "call": p["src"], "type": p["type"],
                                  "raw": raw.strip()[:200], "via": mode})
            key = (p["src"], p["info"])
            prev = self._seen.get(key)
            self._seen[key] = t
            if len(self._seen) > 4000:
                self._seen = {k: v for k, v in self._seen.items() if t - v < DUP_S}
            dup = prev is not None and t - prev < DUP_S
            sid = p["name"] if p["type"] == "object" else p["src"]
            st = self.stations.get(sid)
            if dup and st:
                if src == "rf":                     # o mesmo pacote ouvido diretamente vale mais
                    if mode == "direto" or not st.get("rf_t") or t - st["rf_t"] > DUP_S:
                        st["rf_via"] = "direto" if mode == "direto" else f"digi:{who}"
                    st["rf_t"] = t
                return p
            if p["type"] in ("msg", "bulletin"):
                self._message(p, src, t)
            elif p["type"] in ("ack", "rej"):
                for m in reversed(self.msgs):
                    if m["src"] == p["to"] and m["to"] == p["src"] and m.get("msgno") == p["msgno"]:
                        m["acked"] = p["type"]
                        break
            if not st:
                if p["type"] in ("msg", "bulletin", "ack", "rej", "telemetry", "query"):
                    self.dirty = True
                    return p                         # só mensagens: não é uma estação para a lista
                st = self.stations[sid] = {"id": sid, "call": sid, "first": t, "n": 0}
            st["last"] = t
            st["n"] += 1
            if p["type"] == "object":
                st["kind"], st["owner"], st["killed"] = "object", p["src"], p.get("killed", False)
            if src == "rf":
                st["rf_t"] = t
                st["rf_via"] = "direto" if mode == "direto" else f"digi:{who}"
            else:
                st["is_t"] = t
                st["igate"] = who
            if p["type"] not in ("msg", "bulletin", "ack", "rej", "telemetry", "query"):
                st["path"] = ",".join(p["path"])[:80]
                if p["info"][:1] not in "`'\x1c\x1d":      # no Mic-E o destino é a latitude
                    dv = aprsparse.device(p["dest"])
                    if dv:
                        st["device"] = dv
            if "lat" in p:
                moved = st.get("lat") is not None and haversine_km((st["lat"], st["lon"]), (p["lat"], p["lon"])) > 0.02
                for k in ("lat", "lon", "sym", "alt", "comment", "wx", "mice", "ambiguity"):
                    if k in p:
                        st[k] = p[k]
                for k in ("course", "speed"):
                    if k in p:
                        st[k] = p[k]
                    else:
                        st.pop(k, None)
                st["pos_t"] = t
                last = self.tracks.last(sid)
                if moved or last is None or haversine_km((last[1], last[2]), (p["lat"], p["lon"])) > 0.02:
                    self.tracks.add(sid, p["lat"], p["lon"], t)
                elif last and t - last[0] > 600:   # parado: só o último ponto anda no tempo
                    with self.tracks.lock:
                        tr = self.tracks.tracks.get(sid)
                        if tr:
                            tr[-1] = (t, tr[-1][1], tr[-1][2])
            elif p["type"] == "wx" and "wx" in p:
                st["wx"] = p["wx"]
            if p["type"] == "status":
                st["status"] = p["status"]
            self.dirty = True
        return p

    def _message(self, p: dict, src: str, t: float) -> None:
        for m in reversed(self.msgs):
            if t - m["t"] > 3600:
                break
            if m["src"] == p["src"] and m["to"] == p["to"] and m["text"] == p["text"] and m.get("msgno") == p["msgno"]:
                m["n"] += 1                         # repetição (o emissor tenta até receber o ack)
                m["rf"] = m.get("rf") or src == "rf"
                return
        self.msgs.append({"t": t, "src": p["src"], "to": p["to"], "text": p["text"], "msgno": p["msgno"],
                          "kind": p["type"], "rf": src == "rf", "n": 1})
        if len(self.msgs) > MSG_KEEP:
            del self.msgs[: len(self.msgs) - MSG_KEEP]

    def add_outgoing(self, src: str, to: str, text: str) -> dict:
        with self.lock:
            self.msgno = self.msgno % 999 + 1
            m = {"t": time.time(), "src": src, "to": to, "text": text, "msgno": str(self.msgno), "kind": "msg",
                 "rf": False, "n": 1, "out": True, "tries": 0}
            self.msgs.append(m)
            if len(self.msgs) > MSG_KEEP:
                del self.msgs[: len(self.msgs) - MSG_KEEP]
            self.dirty = True
            return m

    def prune(self, max_age: float) -> None:
        cut = time.time() - max(max_age, 24 * 3600)
        with self.lock:
            for k in [k for k, v in self.stations.items() if v.get("last", 0) < cut]:
                del self.stations[k]
        self.tracks.prune()


# ------------------------------------------------------------------ fontes

class IsClient(threading.Thread):
    """Ligação ao APRS-IS (porta 14580, filtro à volta da posição). Só de leitura, a não ser com indicativo e
    tx = true: aí entra com o passcode e pode enviar mensagens (com novas tentativas até ao ack) e confirma as
    mensagens que chegam para o indicativo. Nunca manda a posição."""

    def __init__(self, store: AprsStore, cfg: dict, center):
        super().__init__(daemon=True, name="aprs-is")
        self.store, self.center = store, center
        self.host = cfg.get("is_server", "rotate.aprs2.net")
        self.port = int(cfg.get("is_port", 14580))
        self.range_km = int(cfg.get("range_km", 150))
        self.login = (cfg.get("callsign") or "").upper().strip()
        self.tx = bool(cfg.get("tx", False)) and bool(CALL_RE.match(self.login))
        self.verified = False
        self.enabled = cfg.get("is", True) is not False
        self._wlock = threading.Lock()
        self._acked: dict[tuple, float] = {}
        self.state, self.server, self.error = "desligada", "", ""
        self.since = 0.0
        self._sock = None
        self._filter_at: tuple[float, float] | None = None

    def filter(self, c) -> str:
        f = f"r/{c[0]:.2f}/{c[1]:.2f}/{self.range_km}"
        if self.login:
            f += f" g/{self.login.split('-')[0]}*"      # mensagens para o indicativo, de qualquer lado
        return f

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        if not on:
            self._close()

    def _close(self) -> None:
        s, self._sock = self._sock, None
        if s:
            try:
                s.close()
            except OSError:
                pass

    def run(self) -> None:
        backoff = 10
        while True:
            if not self.enabled:
                self.state = "desligada"
                time.sleep(2)
                continue
            c = self.center()
            if not c:
                self.state, self.error = "sem posição", "Sem posição para o filtro"
                time.sleep(15)
                continue
            try:
                self.state, self.error = "a ligar", ""
                self._session(c)
                backoff = 10
            except (OSError, ValueError) as e:
                self.error = str(e)[:60]
                log.info("aprs-is: %s", e)
            self._close()
            if self.enabled:
                self.state = "a religar"
                time.sleep(backoff)
                backoff = min(300, backoff * 2)

    def _session(self, c) -> None:
        s = socket.create_connection((self.host, self.port), timeout=20)
        self._sock = s
        s.settimeout(90)                    # o servidor manda um comentário "#" a cada ~20 s
        f = s.makefile("rb")
        f.readline()                        # "# aprsc 2.1..."
        login = self.login or "RXONLY"      # sem passcode (-1): só leitura
        pw = passcode(login) if self.tx else -1
        self.verified = False
        s.sendall(f"user {login} pass {pw} vers aprs-rx 1.0 filter {self.filter(c)}\r\n".encode())
        self._filter_at = c
        self.since = time.time()
        last_chk = time.monotonic()
        for line in f:
            if not self.enabled:
                return
            if line.startswith(b"#"):
                if b"logresp" in line:
                    parts = line.decode(errors="replace").split()
                    self.server = parts[-1] if "server" in parts else ""
                    self.verified = "verified," in parts or "verified" in parts
                    self.state = "ligada"
                self.pump()
                continue
            self.state = "ligada"
            try:
                p = self.store.ingest(line.decode("utf-8", "replace"), "is")
                if p:
                    self._auto_ack(p)
            except Exception as e:          # um pacote estranho não pode deitar a ligação abaixo
                log.debug("aprs-is: pacote %r: %s", line[:80], e)
            self.pump()
            if time.monotonic() - last_chk > 60:
                last_chk = time.monotonic()
                n = self.center()
                if n and self._filter_at and haversine_km(n, self._filter_at) > self.range_km / 4:
                    s.sendall(f"#filter {self.filter(n)}\r\n".encode())
                    self._filter_at = n
        raise OSError("o servidor fechou a ligação")

    # ---- envio
    def can_send(self) -> tuple[bool, str]:
        if not self.login:
            return False, "Sem indicativo (callsign em ~/.config/dashd/aprs.toml)"
        if not self.tx:
            return False, "Envio desligado (tx = true em ~/.config/dashd/aprs.toml)"
        if self.state != "ligada" or not self._sock:
            return False, "Internet desligada"
        if not self.verified:
            return False, "O servidor não aceitou o passcode"
        return True, ""

    def _send_line(self, line: str) -> bool:
        s = self._sock
        if not s:
            return False
        try:
            with self._wlock:
                s.sendall((line + "\r\n").encode("ascii", "replace"))
            return True
        except OSError as e:
            log.info("aprs-is: envio falhou: %s", e)
            return False

    def send_msg(self, to: str, text: str) -> tuple[bool, str]:
        ok, why = self.can_send()
        if not ok:
            return False, why
        text = ascii_text(text)
        if not text:
            return False, "Mensagem vazia"
        self.store.add_outgoing(self.login, to.upper(), text)
        self.pump()
        return True, ""

    def pump(self) -> None:
        """Envia as mensagens por confirmar cuja vez chegou (novas tentativas: RETRY)."""
        if not self.tx or not self.verified:
            return
        now = time.time()
        with self.store.lock:
            due = [m for m in self.store.msgs if m.get("out") and not m.get("acked") and m["tries"] < len(RETRY)
                   and now - m["t"] >= RETRY[m["tries"]]]
            late = [m for m in self.store.msgs if m.get("out") and not m.get("acked") and m["tries"] >= len(RETRY)
                    and now - m["t"] > RETRY[-1] + 120]
            for m in late:
                m["acked"] = "timeout"
        for m in due:
            line = f"{m['src']}>{TOCALL},TCPIP*::{m['to']:<9}:{m['text']}{{{m['msgno']}"
            if self._send_line(line):
                m["tries"] += 1
                self.store.dirty = True

    def _auto_ack(self, p: dict) -> None:
        """Mensagem para o indicativo (com número): confirma, como o protocolo pede, a cada cópia (no máx. 1 por 15 s)."""
        if p.get("type") != "msg" or not p.get("msgno") or not self.tx or not self.verified:
            return
        if p.get("to", "").upper() != self.login:
            return
        key = (p["src"], p["msgno"])
        now = time.time()
        if now - self._acked.get(key, 0) < 15:
            return
        self._acked[key] = now
        self._send_line(f"{self.login}>{TOCALL},TCPIP*::{p['src']:<9}:ack{p['msgno']}")


class RfReader(threading.Thread):
    """Lê os pacotes novos do rf.jsonl (escrito pelo aprsrx.py) e grava o arquivo de vez em quando."""

    def __init__(self, store: AprsStore):
        super().__init__(daemon=True, name="aprs-rf")
        self.store = store
        self.pos = 0

    def run(self) -> None:
        last_save = last_hook = time.monotonic()
        while True:
            try:
                size = RF_LOG.stat().st_size
                if size < self.pos:
                    self.pos = 0                    # recomeçou (aprsrx cortou o ficheiro)
                if size > self.pos:
                    with RF_LOG.open("rb") as f:
                        f.seek(self.pos)
                        data = f.read()
                    end = data.rfind(b"\n") + 1
                    self.pos += end
                    for ln in data[:end].splitlines():
                        try:
                            d = json.loads(ln)
                        except ValueError:
                            continue
                        if d.get("t", 0) <= self.store.rf_t:
                            continue                 # já lido antes de um reinício
                        self.store.rf_t = d["t"]
                        self.store.ingest(d.get("raw", ""), "rf", d["t"])
            except OSError:
                pass
            except Exception as e:
                log.warning("aprs-rf: %s", e)
            if self.store.hook and time.monotonic() - last_hook > 20:
                last_hook = time.monotonic()
                try:
                    self.store.hook()
                except Exception as e:
                    log.warning("aprs: %s", e)
            if time.monotonic() - last_save > 60:
                last_save = time.monotonic()
                self.store.prune(0)
                self.store.save()
            time.sleep(1)


_shared: dict = {}
_shared_lock = threading.Lock()


def shared(cfg: dict, center) -> tuple[AprsStore, IsClient]:
    """O arquivo e as ligações são um só por processo, mesmo com o cubo e a web abertos ao mesmo tempo."""
    cfg = {**cfg, **local_cfg()}
    with _shared_lock:
        if not _shared:
            st = AprsStore()
            st.mycall = (cfg.get("callsign") or "").upper().split("-")[0]
            isc = IsClient(st, cfg, center)
            isc.start()
            RfReader(st).start()
            _shared.update(store=st, isc=isc)
        return _shared["store"], _shared["isc"]


# ------------------------------------------------------------------ box

class AprsProvider(TargetMapProvider):
    NOUN, NOUN_PL = "estação", "estações"
    UNIT_DEFAULT = "dashd-aprs"
    UNIT, UNIT_PER_NM = "km", 1.852
    NICE = [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500]
    FOLLOW_ZOOM, IDLE_ZOOM, ZMAX = 13, 9, 16
    CTRL_PAGE, LIST_PAGE, MAP_PAGE, MSG_PAGE, PKT_PAGE = 0, 1, 2, 3, 4
    LEGEND = "verde RF direto · laranja RF por digi · lilás internet · cinza antigo"
    STATION_LABEL = "posição"
    CUBE_PAGE = 40
    FILTERS = [("all", "todas"), ("mobile", "em movimento"), ("rf", "ouvidas por rádio"), ("wx", "meteo"),
               ("object", "objetos")]

    def __init__(self, node, app):
        super().__init__(node, app)
        self.freqs = [dict(f) for f in node.get("freqs", [{"mhz": 144.800, "name": "APRS na Europa"},
                                                          {"mhz": 145.825, "name": "ISS e satélites"}])]
        self.max_age = float(node.get("max_age", 120)) * 60
        self.store, self.isc = shared(node, self.position)
        if self.store.hook is None:            # um só (o primeiro) trata da ISS automática
            self.store.hook = self._iss_tick
        self.dest = ""                          # destino da mensagem a escrever
        self.filt = "all"
        self.list_off = 0
        self.sel: str | None = None        # estação aberta no detalhe
        self.conv: tuple[str, str] | None = None
        self._msg_ids: dict[str, dict] = {}
        self._loaded = 0.0

    # ---- posição (a do Tracker, como os Starlink)
    def position(self) -> tuple[float, float] | None:
        if self.node.get("lat") is not None and self.node.get("lon") is not None:
            return float(self.node["lat"]), float(self.node["lon"])

        def walk(items):
            for n in items:
                if n.get("provider") == "sattrack":
                    return n
                r = walk(n.get("items", []))
                if r:
                    return r
        node = walk(self.app.cfg.get("menu", []))
        if node:
            try:
                return self.app.provider(node).position()
            except Exception as e:
                log.debug("aprs: posição: %s", e)
        return None

    def station(self):
        return self.position()

    # ---- receptor de rádio (serviço do utilizador, como o das Sondas)
    def active(self) -> bool:
        t, v = self._active
        if time.monotonic() - t > 3:
            try:
                v = subprocess.run(["systemctl", "--user", "is-active", "--quiet", self.unit],
                                   timeout=3).returncode == 0
            except subprocess.TimeoutExpired:
                v = False
            self._active = (time.monotonic(), v)
        return self._active[1]

    def rf_status(self) -> dict:
        try:
            return json.loads(RF_STATUS.read_text())
        except (OSError, ValueError):
            return {}

    def freq(self) -> float:
        try:
            for line in ENV.read_text().splitlines():
                if line.startswith("APRS_FREQ="):
                    return float(line.split("=", 1)[1])
        except (OSError, ValueError):
            pass
        return float(self.freqs[0]["mhz"])

    def freq_name(self, mhz: float) -> str:
        return next((f["name"] for f in self.freqs if abs(f["mhz"] - mhz) < 0.0005), "")

    def ppm(self) -> float:
        """Erro do oscilador: o do config ou, sem ele, o da calibração do Tracker (card "Calibrar o SDR")."""
        if self.node.get("ppm") is not None:
            return float(self.node["ppm"])
        try:
            import sattrack
            return float(json.loads(sattrack.CAL.read_text()).get("ppm", 0))
        except (OSError, ValueError, ImportError):
            return 0.0

    def _foreign_users(self) -> dict[int, str]:
        return {p: n for p, n in super()._foreign_users().items() if user_unit(p) != f"{self.unit}.service"}

    def _start_confirm_now(self) -> str:
        users = self._foreign_users()
        busy = [u for u in self.app.service_groups().get(self.group, []) if unit_active(u)]
        names = sorted(set(users.values()) | set(busy))
        return f"O SDR está em uso por {', '.join(names)[:40]}. Fechar e ouvir o APRS?" if names else ""

    def _start(self, mhz: float | None = None) -> None:
        mhz = self.freq() if mhz is None else mhz
        ENV.parent.mkdir(parents=True, exist_ok=True)
        env = {"APRS_FREQ": f"{mhz:.4f}", "APRS_GAIN": self.node.get("gain", 40), "APRS_PPM": round(self.ppm())}
        ENV.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True, timeout=15)
        for other in self.app.service_groups().get(self.group, []):
            if unit_active(other):
                self.app.events.put(("toast", (f"Parando {other}", "warn")))
                subprocess.run(["sudo", "-n", "systemctl", "stop", other], capture_output=True, timeout=30)
        users = self._foreign_users()
        for pid, name in users.items():
            self.app.events.put(("toast", (f"Fechando {name}", "warn")))
            uu = user_unit(pid)
            if uu:
                subprocess.run(["systemctl", "--user", "stop", uu], capture_output=True, timeout=15)
            else:
                subprocess.run(["sudo", "-n", "kill", str(pid)], capture_output=True, timeout=5)
        if users:
            time.sleep(1.5)
        r = subprocess.run(["systemctl", "--user", "start", self.unit], capture_output=True, text=True, timeout=15)
        self._active = (0.0, False)
        self.started_here = r.returncode == 0
        self.app.events.put(("toast", (f"APRS: a ouvir {mhz:.3f} MHz".replace(".", ",") if r.returncode == 0
                                       else f"Falhou: {r.stderr.strip()[:60]}", "ok" if r.returncode == 0 else "err")))
        self.app.events.put(("refresh", None))

    def _stop(self) -> None:
        subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True, timeout=15)
        self._active = (0.0, False)
        self.started_here = False
        self.app.events.put(("toast", ("APRS: rádio desligado, SDR livre", "ok")))
        self.app.events.put(("refresh", None))

    def on_leave(self) -> None:
        self.sel = None
        if not self.started_here or self.node.get("keep_running", False):
            return
        if self._varanda_holds():
            return
        self.started_here = False
        self.app.run_bg(self._stop)

    # ---- dados
    def load(self, force: bool = False) -> bool:
        if force or time.monotonic() - self._loaded > 1:
            self._loaded = time.monotonic()
            now = time.time()
            out = []
            with self.store.lock:
                sts = [dict(s) for s in self.store.stations.values() if now - s.get("last", 0) < self.max_age
                       and not s.get("killed")]
            for s in sorted(sts, key=lambda s: -s["last"]):
                moving = (s.get("speed") or 0) >= 3
                out.append({"id": s["id"], "name": s["call"], "lat": s.get("lat"), "lon": s.get("lon"),
                            "heading": s.get("course") if moving else None,
                            "label": moving or self._rf_fresh(s) or len(self.store.tracks.get(s["id"])) > 1,
                            "raw": s})
            self.targets = out
        return bool(self.targets) or self.isc.enabled or self.active()

    def _rf_fresh(self, s: dict) -> bool:
        return bool(s.get("rf_t")) and time.time() - s["rf_t"] < FRESH

    def track(self, tid):
        return self.store.tracks.get(tid)

    def color(self, t):
        s = t["raw"]
        if s.get("mice") == "Emergência":
            return RED
        if time.time() - s.get("last", 0) > FRESH:
            return GREY
        if self._rf_fresh(s):
            return GREEN if s.get("rf_via") == "direto" else ORANGE
        return LILAC

    SHAPES = {"'": "plane", "^": "plane", "g": "plane", "X": "plane", "s": "ship", "Y": "ship", "C": "ship",
              "O": "balloon", ">": "car", "k": "car", "u": "car", "v": "car", "j": "car", "R": "car", "U": "car",
              "<": "car", "b": "car", "a": "car", "f": "car", "-": "house", "y": "house", "H": "house", "K": "house",
              "h": "house", "#": "digi", "&": "gate", "I": "gate", "r": "gate", "m": "gate", "n": "gate", "`": "gate",
              "_": "wx", "W": "wx", "[": "person", "e": "person"}

    def shape(self, t):
        """Ícone no mapa pelo símbolo APRS (carro, casa, digipeater, gateway, meteo, pessoa, avião, barco, balão);
        os outros ficam ponto."""
        if self._eff_zoom < 11 and t["id"] != self.follow:
            return None                         # de longe os ícones juntam-se num borrão: pontos
        s = t["raw"]
        code = (s.get("sym") or "  ")[1]
        if s.get("wx") and code not in self.SHAPES:
            return "wx"
        return self.SHAPES.get(code)

    def kind_name(self, s: dict) -> str:
        sym = s.get("sym") or ""
        name = symbol_name(sym[0], sym[1]) if len(sym) == 2 else ""
        if s.get("kind") == "object":
            name = (name + " · objeto") if name else "Objeto"
        return name or ("Meteo" if s.get("wx") else "Estação")

    def via_text(self, s: dict) -> str:
        if self._rf_fresh(s):
            v = s.get("rf_via", "")
            return "RF direto" if v == "direto" else f"RF via {v[5:] or 'digipeater'}"
        if s.get("is_t"):
            return "internet" + (f" ({s['igate']})" if s.get("igate") else "")
        return "RF" if s.get("rf_t") else "?"

    def dist(self, s: dict) -> tuple[float, float] | None:
        me = self.position()
        if not me or s.get("lat") is None:
            return None
        return haversine_km(me, (s["lat"], s["lon"])), bearing_deg(me, (s["lat"], s["lon"]))

    def _filtered(self) -> list[dict]:
        f = self.filt
        if f == "all":
            return self.targets
        keep = {"mobile": lambda s: (s.get("speed") or 0) >= 3 or len(self.store.tracks.get(s["id"])) > 1,
                "rf": lambda s: bool(s.get("rf_t")), "wx": lambda s: bool(s.get("wx")),
                "object": lambda s: s.get("kind") == "object"}[f]
        return [t for t in self.targets if keep(t["raw"])]

    def list_item(self, t: dict) -> dict:
        s = t["raw"]
        parts = [self.kind_name(s)]
        if (s.get("speed") or 0) >= 3:
            parts.append(kmh(s["speed"]))
        if s.get("wx", {}).get("temp") is not None:
            parts.append(f"{s['wx']['temp']:.0f} °C")
        d = self.dist(s)
        if d:
            parts.append(f"{km(d[0])} {compass(d[1])}")
        parts.append(self.via_text(s))
        it = {"id": t["id"], "label": t["name"], "sub": " · ".join(parts), "right": fmt_ago(time.time() - s["last"]),
              "color": self.color(t)}
        if t["id"] == self.follow:
            it["border"] = BLUE
        if s.get("mice") == "Emergência":
            it["bg"] = "#3A1518"
        return it

    def summary(self) -> str:
        self.load()
        if not self.targets:
            return "internet a ligar" if self.isc.enabled and self.isc.state != "ligada" else "sem estações"
        mov = sum(1 for t in self.targets if (t["raw"].get("speed") or 0) >= 3)
        rf = sum(1 for t in self.targets if self._rf_fresh(t["raw"]))
        out = f"{len(self.targets)} estações"
        if mov:
            out += f" · {mov} a andar"
        if rf:
            out += f" · {rf} RF"
        return out

    def pages(self) -> int:
        return 5

    def render(self, page: int = 0) -> dict:
        label = self.node.get("label", "APRS")
        if page == self.MSG_PAGE:
            return {"title": f"{label} · Mensagens", **self.render_msgs()}
        if page == self.PKT_PAGE:
            return {"title": f"{label} · Pacotes", **self.render_pkts()}
        if page == self.LIST_PAGE:
            self.load()
            n = len(self._filtered())
            return {"title": f"{label} · Lista ({n})", **self.render_list()}
        return super().render(page)

    # ---- Controlo
    def render_ctrl(self) -> dict:
        self.load()
        items = []
        isc = self.isc
        if isc.enabled:
            sub = {"ligada": f"{isc.server or isc.host} · {isc.range_km} km à volta · {self.store.count['is']} pacotes",
                   "sem posição": "Sem posição (GPS, Meshtastic ou lat/lon no config)"}.get(
                isc.state, isc.error or "a ligar...")
            items.append({"id": "is", "label": f"Internet: {isc.state}", "sub": sub, "right": "Desligar",
                          "color": LILAC if isc.state == "ligada" else GREY,
                          "bg": "#221A33" if isc.state == "ligada" else None})
        else:
            items.append({"id": "is", "label": "Internet desligada", "sub": "Toque para receber pelo APRS-IS",
                          "right": "Ligar", "color": GREY})
        on = self.active()
        cur = self.freq()
        st = self.rf_status()
        if on:
            n = st.get("packets", 0)
            last = f" · último há {fmt_ago(time.time() - st['last'])}" if st.get("last") else ""
            items.append({"id": "svc", "label": f"Rádio: a ouvir {cur:.3f} MHz".replace(".", ","),
                          "sub": f"{n} pacote{'s' if n != 1 else ''}{last} · toque para desligar e libertar o SDR",
                          "right": "Desligar", "color": GREEN, "bg": "#16271F",
                          "confirm": "Desligar o rádio? O SDR fica livre."})
        else:
            sub = "Escolha uma frequência para ouvir (usa o SDR)"
            if st.get("state") == "erro" and st.get("error"):
                sub = st["error"]
            items.append({"id": "wait", "label": "Rádio desligado", "sub": sub, "color": GREY,
                          "bg": "#3D0808" if st.get("state") == "erro" else "#2A1F16"})
        conf = self._start_confirm() if not on else ""
        for f in self.freqs:
            mhz = float(f["mhz"])
            sel = on and abs(mhz - cur) < 0.0005
            it = {"id": f"f:{mhz:.4f}", "label": f"{mhz:.3f} MHz".replace(".", ","), "sub": f["name"],
                  "right": "A ouvir" if sel else "Ouvir", "color": GREEN if sel else WHITE}
            if abs(mhz - 145.825) < 0.0005:
                iss = self.iss_text()
                if iss:
                    it["sub"] += f" · {iss}"
            if sel:
                it["bg"] = "#16271F"
                it["confirm"] = "Desligar o rádio? O SDR fica livre."
            elif conf:
                it["confirm"] = conf
            items.append(it)
        auto = self.store.settings.get("iss_auto", True)
        items.append({"id": "iss_auto", "label": f"ISS: {'automático' if auto else 'manual'}",
                      "sub": ("Com o rádio em 144,800, muda para 145,825 durante as passagens da ISS e volta no fim"
                              if auto else "O rádio fica na frequência escolhida"), "right": "Mudar",
                      "color": AMBER if auto else GREY})
        t = self.find(self.follow)
        if t:
            items.append({"id": "unfollow", "label": f"Seguindo {t['name']}", "sub": "Toque para deixar de seguir",
                          "right": "Soltar", "color": BLUE, "bg": "#172638"})
        n = len(self.targets)
        pos = sum(1 for x in self.targets if x.get("lat") is not None)
        rf = sum(1 for x in self.targets if self._rf_fresh(x["raw"]))
        items.append({"id": "go_list", "label": f"{n} {'estação' if n == 1 else 'estações'}",
                      "sub": f"{rf} por rádio · nos últimos {self.max_age / 60:.0f} min", "right": "Lista", "color": WHITE})
        items.append({"id": "go_map", "label": f"{pos} com posição", "sub": "Toque para ver o mapa", "right": "Mapa",
                      "color": WHITE})
        with self.store.lock:
            nm = sum(1 for m in self.store.msgs if m["kind"] == "msg")
            nb = len(self.store.msgs) - nm
        items.append({"id": "go_msg", "label": f"{nm} mensage{'m' if nm == 1 else 'ns'}"
                                               + (f" · {nb} boletins" if nb else ""),
                      "sub": "Trocadas na rede (rádio e internet)", "right": "Ver", "color": WHITE})
        items.append({"id": "go_pkt", "label": f"{self.store.count['rf'] + self.store.count['is']} pacotes",
                      "sub": f"{self.store.count['rf']} por rádio · {self.store.count['is']} pela internet",
                      "right": "Ver", "color": WHITE})
        return {"tpl": "list", "items": items}

    # ---- Lista
    def render_list(self) -> dict:
        self.load()
        rows = self._filtered()
        fname = dict(self.FILTERS)[self.filt]
        items = [{"id": "filt", "label": f"Mostrar: {fname}", "sub": "Toque para mudar o filtro", "right": "Filtro",
                  "color": BLUE}]
        n = len(rows)
        page = self.CUBE_PAGE if getattr(getattr(self.app, "session", None), "kind", "") == "deck3" else 200
        self.list_off = min(self.list_off, max(0, (n - 1) // page * page))
        a, b = self.list_off, min(n, self.list_off + page)
        if a > 0:
            items.append({"id": "prev", "label": "↑ Anteriores", "sub": f"Estações {max(1, a - page + 1)}–{a} de {n}",
                          "color": GREY})
        items += [self.list_item(t) for t in rows[a:b]]
        if b < n:
            items.append({"id": "next", "label": "↓ Seguintes", "sub": f"Estações {b + 1}–{min(n, b + page)} de {n}",
                          "color": GREY})
        empty = "Nenhuma estação com este filtro" if self.targets else (
            "A aguardar pacotes..." if self.isc.enabled or self.active() else "Ligue a internet ou o rádio no Controlo")
        if not rows:
            items.append({"id": "none", "label": empty, "color": GREY})
        return {"tpl": "list", "items": items}

    # ---- Mapa (o da base; o centro é a posição)
    def no_data(self, out: dict, plot: dict) -> dict:
        plot["msg"] = "Sem estações\nligue a internet ou o rádio"
        return out

    # ---- detalhe de uma estação
    def detail_rows(self, s: dict) -> list:
        now = time.time()
        rows = [["Tipo", self.kind_name(s)]]
        if s.get("kind") == "object" and s.get("owner"):
            rows.append(["Criado por", s["owner"]])
        if s.get("mice"):
            rows.append(["Estado", s["mice"], "err" if s["mice"] == "Emergência" else None])
        if s.get("lat") is not None:
            rows.append(["Posição", f"{s['lat']:.5f}, {s['lon']:.5f}"
                         + (" (aproximada)" if s.get("ambiguity") else "")])
            d = self.dist(s)
            if d:
                rows.append(["Distância", f"{km(d[0])} · {compass(d[1])} ({d[1]:.0f}°)"])
        if s.get("speed") is not None:
            rows.append(["Velocidade", kmh(s["speed"])])
        if s.get("course") is not None and (s.get("speed") or 0) >= 1:
            rows.append(["Rumo", f"{s['course']:.0f}° {compass(s['course'])}"])
        if s.get("alt") is not None:
            rows.append(["Altitude", f"{s['alt']:.0f} m"])
        w = s.get("wx") or {}
        if w.get("temp") is not None:
            rows.append(["Temperatura", f"{w['temp']:.1f} °C".replace(".", ",")])
        if w.get("hum") is not None:
            rows.append(["Humidade", f"{w['hum']} %"])
        if w.get("press"):
            rows.append(["Pressão", f"{w['press']:.1f} hPa".replace(".", ",")])
        if w.get("wind") is not None:
            wd = f"{compass(w['wind_dir'])} " if w.get("wind_dir") is not None else ""
            rows.append(["Vento", f"{wd}{kmh(w['wind'])}" + (f" (rajada {w['gust']})" if w.get("gust") else "")])
        if w.get("rain_1h") or w.get("rain_24h"):
            rows.append(["Chuva", f"{w.get('rain_1h', 0):.1f} mm 1 h · {w.get('rain_24h', 0):.1f} mm 24 h"
                         .replace(".", ",")])
        if s.get("comment"):
            rows.append(["Comentário", s["comment"]])
        if s.get("status"):
            rows.append(["Mensagem de estado", s["status"]])
        rows.append(["Via", self.via_text(s)])
        rows.append(["Ouvida", f"há {fmt_ago(now - s['last'])}".replace("há agora", "agora")
                     + f" · {s['n']} pacote{'s' if s['n'] != 1 else ''}"])
        rows.append(["Primeira vez", f"há {fmt_ago(now - s['first'])}".replace("há agora", "agora")])
        tr = self.store.tracks.get(s["id"])
        if len(tr) > 1:
            dist = sum(haversine_km(tr[i], tr[i + 1]) for i in range(len(tr) - 1))
            rows.append(["Trajeto", f"{len(tr)} pontos · {km(dist)}"])
        if s.get("device"):
            rows.append(["Aparelho", s["device"]])
        if s.get("path"):
            rows.append(["Caminho", s["path"], "sub"])
        return [r if r[-1] is not None else r[:-1] for r in rows]

    def render_detail(self, kind: str) -> dict:
        if kind == "conv":
            return self._conversation()
        if kind == "write":
            return self._write_screen()
        if kind == "pick":
            return self._pick_screen()
        if kind == "call":
            return {"tpl": "input", "placeholder": "Indicativo (ex.: CT1ABC-9)", "max": 9}
        with self.store.lock:
            s = dict(self.store.stations.get(self.sel or "", {}))
        if not s:
            return {"tpl": "text", "text": "Esta estação já não está no arquivo."}
        following = self.follow == s["id"]
        btns = [{"id": "unfollow", "label": "Deixar de seguir", "color": "#30363D"} if following else
                {"id": f"follow:{s['id']}", "label": "Seguir no mapa", "color": "accent"}]
        if s.get("lat") is None:
            btns = []
        if any(s["id"] in (m["src"], m["to"]) for m in self.store.msgs):
            btns.append({"id": f"conv:{s['id']}", "label": "Mensagens", "color": "#1F6FEB"})
        if self.isc.tx and s.get("kind") != "object":
            btns.append({"id": f"write:{s['id']}", "label": "Escrever", "color": "#1F6FEB"})
        return {"tpl": "kv", "rows": self.detail_rows(s), "buttons": btns}

    def open_station(self, sid: str) -> dict:
        self.sel = sid
        return {"id": "aprs_sta", "label": sid, "dynamic": "sta", "owner": self.node["id"],
                **self.render_detail("sta")}

    # ---- Mensagens
    def _msg_item(self, m: dict, now: float, mid: str) -> dict:
        to = "todos" if m["kind"] == "bulletin" else m["to"]
        right = fmt_ago(now - m["t"])
        if m.get("acked") == "ack":
            right += " · ok"
        elif m.get("acked") == "rej":
            right += " · recusada"
        elif m.get("acked") == "timeout":
            right += " · sem resposta"
        elif m.get("out"):
            right += f" · envio {m.get('tries', 0)}"
        it = {"id": mid, "label": f"{m['src']} → {to}", "sub": m["text"] or "(vazia)", "right": right,
              "color": AMBER if m["kind"] == "bulletin" else (GREEN if m.get("rf") else WHITE)}
        if m.get("out"):
            it["color"], it["border"] = BLUE, BLUE
        elif self.store.mycall and m["to"].split("-")[0] == self.store.mycall:
            it["bg"], it["color"] = "#172638", BLUE
        return it

    def _write_card(self) -> dict | None:
        """Primeiro cartão das Mensagens: escrever uma nova (ou porque não se pode)."""
        if not self.isc.tx:
            return None
        ok, why = self.isc.can_send()
        return {"id": "new", "label": "Nova mensagem", "sub": f"Como {self.isc.login} pela internet (APRS-IS)"
                if ok else why, "right": "Escrever" if ok else "", "color": BLUE if ok else GREY,
                "bg": "#172638" if ok else None}

    def render_msgs(self) -> dict:
        now = time.time()
        with self.store.lock:
            msgs = list(reversed(self.store.msgs))
        self._msg_ids = {}
        items = [c for c in [self._write_card()] if c]
        for i, m in enumerate(msgs[:60]):
            mid = f"msg:{i}"
            self._msg_ids[mid] = m
            items.append(self._msg_item(m, now, mid))
        if len(items) <= 1 and not msgs:
            items.append({"id": "none", "label": "Sem mensagens por agora",
                          "sub": "As mensagens e boletins trocados na rede aparecem aqui", "color": GREY})
        return {"tpl": "list", "items": items}

    def _conversation(self) -> dict:
        a, b = self.conv or ("", "")
        now = time.time()
        with self.store.lock:
            if b == "*":                                   # boletins de uma estação / todos os de uma estação
                msgs = [m for m in self.store.msgs if a in (m["src"], m["to"])]
            else:
                msgs = [m for m in self.store.msgs if {m["src"], m["to"]} == {a, b}
                        or m["kind"] == "bulletin" and m["src"] == a and b == "BLN"]
        self._msg_ids = {}
        items = []
        if self.isc.tx:
            me = self.isc.login.split("-")[0]
            for c in (a, b):
                if c and c not in ("*", "BLN") and c.split("-")[0] != me:
                    items.append({"id": f"write:{c}", "label": f"Escrever para {c}", "sub": "Pela internet (APRS-IS)",
                                  "right": "Escrever", "color": BLUE, "bg": "#172638"})
        n0 = len(items)
        for i, m in enumerate(reversed(msgs)):
            mid = f"cm:{i}"
            self._msg_ids[mid] = m
            items.append(self._msg_item(m, now, mid))
        if len(items) == n0:
            items.append({"id": "none", "label": "Sem mensagens", "color": GREY})
        btns = [{"id": f"sta:{c}", "label": f"Ver {c}", "color": "#30363D"} for c in (a, b)
                if c in self.store.stations][:2]
        return {"tpl": "list", "items": items, "buttons": btns}

    def open_conv(self, a: str, b: str) -> dict:
        self.conv = (a, b)
        label = f"{a} · {b}" if b not in ("*", "BLN") else (f"Boletins de {a}" if b == "BLN" else f"Mensagens de {a}")
        return {"id": "aprs_conv", "label": label, "dynamic": "conv", "owner": self.node["id"], **self._conversation()}

    # ---- escrever (teclado do cubo / caixa de texto da web)
    def _write_screen(self) -> dict:
        ok, why = self.isc.can_send()
        return {"tpl": "input", "to": f"Para: {self.dest}" if self.dest else "Para: (toque para escolher)",
                "to_sub": (f"Como {self.isc.login} · até {MSG_MAX} caracteres, sem acentos" if ok else why),
                "placeholder": "Escreva a mensagem", "max": MSG_MAX}

    def open_write(self, dest: str = "") -> dict:
        self.dest = dest
        return {"id": "aprs_write", "label": "Mensagem APRS", "dynamic": "write", "owner": self.node["id"],
                **self._write_screen()}

    def _pick_screen(self) -> dict:
        """Destinos: escrever o indicativo, as conversas recentes e as estações ouvidas (rádio primeiro)."""
        me = self.isc.login.split("-")[0]
        seen, items = set(), [{"id": "call", "label": "Escrever o indicativo", "sub": "Com o teclado",
                               "right": "Teclado", "color": BLUE}]
        with self.store.lock:
            recent = [m["to"] if m["src"].split("-")[0] == me else m["src"] for m in reversed(self.store.msgs)
                      if m["kind"] == "msg"]
        for c in recent:
            if c not in seen and c.split("-")[0] != me:
                seen.add(c)
                items.append({"id": f"to:{c}", "label": c, "sub": "Conversa recente", "color": WHITE})
        self.load()
        ts = sorted((t for t in self.targets if t["raw"].get("kind") != "object"),
                    key=lambda t: (not self._rf_fresh(t["raw"]), -t["raw"]["last"]))
        for t in ts:
            if len(items) >= 40:
                break
            if t["id"] not in seen:
                seen.add(t["id"])
                items.append({"id": f"to:{t['id']}", "label": t["id"], "sub": f"{self.kind_name(t['raw'])} · "
                              f"{self.via_text(t['raw'])}", "color": self.color(t)})
        return {"tpl": "list", "items": items}

    def on_input(self, text: str):
        mode = (self.app.node() or {}).get("dynamic")
        text = text.strip()
        if mode == "call":
            call = text.upper().replace(" ", "")
            if not CALL_RE.match(call):
                return (f"Indicativo inválido: {call[:12]}", "err")
            self.dest = call
            stack = getattr(self.app, "stack", None)
            if stack and len(stack) > 2 and stack[-2].get("dynamic") == "pick":
                del stack[-2]                   # tira o seletor: o "back" fecha o teclado e volta à mensagem
            return ("back", f"Para {call}")
        if mode != "write" or not text:
            return None
        if not self.dest:
            return ("Escolha primeiro o destino (toque em Para)", "warn")
        ok, why = self.isc.send_msg(self.dest, text)
        if not ok:
            return (f"Não enviada: {why}", "err")
        return ("back", f"Enviada para {self.dest}; à espera da confirmação")

    # ---- ISS (passagens do Tracker)
    def _tracker(self):
        def walk(items):
            for n in items:
                if n.get("provider") == "sattrack":
                    return n
                r = walk(n.get("items", []))
                if r:
                    return r
        node = walk(self.app.cfg.get("menu", []))
        try:
            return self.app.provider(node) if node else None
        except Exception as e:
            log.debug("aprs: tracker: %s", e)
            return None

    def iss_pass(self) -> dict | None:
        tr = self._tracker()
        if not tr or not hasattr(tr, "next_pass"):
            return None
        try:
            tr.summary()                         # faz o Tracker calcular as passagens, se ainda não as tem
            return tr.next_pass(ISS_ID)
        except Exception as e:
            log.debug("aprs: passagem da ISS: %s", e)
            return None

    def iss_text(self) -> str:
        p = self.iss_pass()
        if not p:
            return ""
        now = time.time()
        if p["rise"] <= now:
            return f"ISS no céu até às {time.strftime('%H:%M', time.localtime(p['set']))}"
        day = "" if time.localtime(p["rise"]).tm_yday == time.localtime(now).tm_yday else "amanhã "
        return f"ISS {day}às {time.strftime('%H:%M', time.localtime(p['rise']))} (máx. {p['max']:.0f}°)"

    def _iss_tick(self) -> None:
        """A cada 20 s (RfReader): com o automático e o rádio ligado, 145,825 durante a passagem e 144,800 depois."""
        st = self.store.settings
        if not st.get("iss_auto", True) or not self.active():
            st.pop("iss_on", None)
            return
        p = self.iss_pass()
        now = time.time()
        inside = bool(p) and p["rise"] - 30 <= now <= p["set"] + 30
        cur = self.freq()
        if inside and abs(cur - 144.8) < 0.0005 and not st.get("iss_on"):
            st["iss_on"] = True
            self.app.events.put(("toast", ("APRS: a ISS está a passar, rádio em 145,825", "info")))
            self._start(145.825)
        elif not inside and st.get("iss_on"):
            st.pop("iss_on", None)
            if abs(cur - 145.825) < 0.0005:
                self.app.events.put(("toast", ("APRS: a ISS já passou, rádio de volta a 144,800", "info")))
                self._start(144.8)

    # ---- Pacotes
    def render_pkts(self) -> dict:
        now = time.time()
        with self.store.lock:
            pk = list(self.store.pkts)[:60]
        items = []
        for i, p in enumerate(pk):
            raw = p["raw"]
            info = raw.split(":", 1)[1] if ":" in raw else raw
            src = "RF" if p["src"] == "rf" else "IS"
            items.append({"id": f"pk:{p['call']}", "label": f"{p['call']} · {TYPE_NAMES.get(p['type'], p['type'])}",
                          "sub": info[:90], "right": f"{src} {fmt_ago(now - p['t'])}",
                          "color": (GREEN if p["via"] == "direto" else ORANGE) if p["src"] == "rf" else LILAC})
        if not items:
            items.append({"id": "none", "label": "Ainda sem pacotes", "color": GREY})
        return {"tpl": "list", "items": items}

    # ---- toques
    def on_tap(self, item_id: str):
        if item_id == "is":
            on = not self.isc.enabled
            self.isc.set_enabled(on)
            return ("Internet ligada" if on else "Internet desligada: só o rádio", "info")
        if item_id == "svc":
            self.app.run_bg(self._stop)
            return ("Desligando o rádio...", "info")
        if item_id.startswith("f:"):
            mhz = float(item_id[2:])
            if self.active() and abs(mhz - self.freq()) < 0.0005:
                self.app.run_bg(self._stop)
                return ("Desligando o rádio...", "info")
            self.store.settings.pop("iss_on", None)   # escolha à mão: o automático não volta atrás
            self.app.run_bg(lambda: self._start(mhz))
            return (f"A ligar {mhz:.3f}".replace(".", ",") + " MHz...", "info")
        if item_id == "iss_auto":
            st = self.store.settings
            st["iss_auto"] = not st.get("iss_auto", True)
            self.store.dirty = True
            return ("ISS automática" if st["iss_auto"] else "ISS manual", "info")
        if item_id == "new":
            ok, why = self.isc.can_send()
            return self.open_write() if ok else (why, "warn")
        if item_id.startswith("write:"):
            return self.open_write(item_id[6:])
        if item_id == "dest":
            return {"id": "aprs_pick", "label": "Para quem?", "dynamic": "pick", "owner": self.node["id"],
                    **self._pick_screen()}
        if item_id == "call":
            return {"id": "aprs_call", "label": "Indicativo", "dynamic": "call", "owner": self.node["id"],
                    **self.render_detail("call")}
        if item_id.startswith("to:"):
            self.dest = item_id[3:]
            return ("back", f"Para {self.dest}")
        if item_id == "go_msg":
            return self._goto(self.MSG_PAGE)
        if item_id == "go_pkt":
            return self._goto(self.PKT_PAGE)
        if item_id == "filt":
            keys = [k for k, _ in self.FILTERS]
            self.filt = keys[(keys.index(self.filt) + 1) % len(keys)]
            self.list_off = 0
            return None
        if item_id in ("prev", "next"):
            self.list_off = max(0, self.list_off + (self.CUBE_PAGE if item_id == "next" else -self.CUBE_PAGE))
            self.app.show()
            return None
        if item_id in ("none", "wait"):
            return None
        if item_id.startswith(("msg:", "cm:")):
            m = self._msg_ids.get(item_id)
            if not m:
                return None
            if m["kind"] == "bulletin":
                return self.open_conv(m["src"], "BLN")
            return self.open_conv(m["src"], m["to"])
        if item_id.startswith("pk:"):
            sid = item_id[3:]
            return self.open_station(sid) if sid in self.store.stations else None
        if item_id in ("unfollow", "go_list", "go_map"):
            return super().on_tap(item_id)
        if item_id in self.store.stations:
            return self.open_station(item_id)
        return None

    def on_button(self, btn_id: str):
        if btn_id.startswith("write:"):
            return self.open_write(btn_id[6:])
        if btn_id.startswith("conv:"):
            return self.open_conv(btn_id[5:], "*")
        if btn_id.startswith("sta:"):
            return self.open_station(btn_id[4:])
        return super().on_button(btn_id)
