"""Tracker de satélites do DashDeck³ (box Satélites › Tracker).

Dados: os TLE do CelesTrak (grupos "stations" e "amateur"; os que faltam vêm do SatNOGS) e os transmissores da base
do SatNOGS (frequências, modo, o que emitem), juntos em ~/.config/dashd/sats.json pelo botão "Atualizar dados" (e na
primeira abertura). Só saem do uConsole os pedidos HTTP a esses dois serviços; a posição fica cá.

Satélites, por esta ordem de atenção: 1 estações espaciais (ISS, Tiangong), 2 rádio amador (repetidores FM,
transponders, digipeaters), 3 balizas e telemetria em CW. As passagens (próximas 24 h, a partir da posição do GPS)
calculam-se com o sgp4 numa thread.

Páginas: Lista (por ordem de passagem) · Céu (trajeto da passagem, horas a que aparece e se põe) · Mapa (posição,
trajeto e área de alcance) · Espectro (cascata e, ao rolar, um cartão por frequência: tocar ouve-a) · Satélite (dados).
Ouvir arranca o satrxd.py (o seu próprio rtl_sdr; não usa a box Rádio), que corrige o Doppler ao longo da passagem;
o áudio vai em quadros binários "A" para a coluna do cubo e a cascata em JPEG para o canvas "live".
"""
from __future__ import annotations

import base64
import io
import json
import logging
import math
import re
import struct
import subprocess
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

import maptiles
import paths
import providers
from providers import Provider, enc_px

log = logging.getLogger("dashd.sattrack")

DB = paths.CONFIG / "sats.json"
CAL = paths.CONFIG / "sattrack.json"     # calibração do oscilador do RTL-SDR
# estações FM fortes em Lisboa (referências da calibração; a mediana tira as que estão desviadas)
CAL_FREQS = [89.5e6, 93.2e6, 95.7e6, 97.4e6, 100.3e6, 103.4e6, 104.3e6]
SATRXD = Path(__file__).with_name("satrxd.py")
UA = "DashDeck-dashd/0.3 (satellite tracker)"
CELESTRAK = "https://celestrak.org/NORAD/elements/gp.php?GROUP={}&FORMAT=tle"
SATNOGS = "https://db.satnogs.org/api/{}/?format=json"
STATIONS = {25544: "ISS", 48274: "Tiangong"}
STOP = "#E07A7A"   # vermelho menos vivo, mas que se destaca no fundo escuro
CATS = [("Estação espacial", "#FFB000"), ("Rádio amador", "#3FB950"), ("CW", "#5EC8FF")]
C = 299_792_458.0
RE = 6371.0
VOICE = {"FM", "FMN", "USB", "LSB", "SSB", "CW", "AFSK", "SSTV"}
OLD_DAYS = 7


# ------------------------------------------------------------------ dados

def _get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _tles(text: str) -> dict[int, tuple[str, str, str]]:
    out, lines = {}, [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    for i in range(len(lines) - 2):
        if lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            try:
                out[int(lines[i + 1][2:7])] = (lines[i].strip(), lines[i + 1], lines[i + 2])
            except ValueError:
                pass
    return out


def play_mode(mode: str | None) -> str:
    """Modo do satrxd para o modo do SatNOGS: voz e AFSK/SSTV em NFM; SSB; CW; o resto (dados) em USB (ouvem-se os tons)."""
    m = (mode or "").upper()
    if m in ("FM", "FMN", "AFSK", "SSTV", "AFSK1K2", "APRS", "DUV"):
        return "nfm"
    if m == "LSB":
        return "lsb"
    if m == "CW":
        return "cw"
    return "usb"


def describe(t: dict) -> str:
    """O que o transmissor emite, em poucas palavras."""
    m, ty, d = (t.get("mode") or "").upper(), t.get("type", ""), (t.get("description") or "").lower()
    if m in ("FM", "FMN"):
        if "aprs" in d or "digi" in d:
            return "Digipeater (FM)"
        if "crew" in d:
            return "Voz da tripulação (FM)"
        if ty in ("Transceiver", "Transponder") or "repeater" in d or "voice" in d:
            return "Repetidor FM de voz"
        return "FM (voz ou telemetria)"
    if m in ("USB", "LSB", "SSB"):
        return "Transponder linear SSB/CW" if ty == "Transponder" else f"{m} (voz)"
    if m == "CW":
        return "Transponder CW" if ty == "Transponder" else "Baliza CW (telemetria)"
    if m == "AFSK":
        return "APRS / packet (AFSK 1200)" if ("aprs" in d or "digi" in d or ty == "Transceiver") else "Telemetria AFSK"
    if m == "SSTV":
        return "SSTV (imagens)"
    baud = t.get("baud")
    rate = f" {baud / 1000:g}k" if baud else ""
    return f"Telemetria {t.get('mode') or '?'}{rate}"


HAM = ((28e6, 29.7e6), (144e6, 146e6), (430e6, 440e6), (1240e6, 1300e6))
OSCAR = re.compile(r"^[A-Z]{2}-\d{1,3}$")   # designação OSCAR (AO-91, SO-50, PO-101...)


def is_ham(f: float) -> bool:
    return any(a <= f <= b for a, b in HAM)


def sat_name(n: int, st: dict, tle_name: str) -> str:
    """Nome a mostrar: o do SatNOGS, com a designação OSCAR à frente quando existe (é por ela que os radioamadores os
    conhecem: SO-50, AO-91, RS-44...)."""
    name = STATIONS.get(n) or st.get("name") or tle_name
    if n not in STATIONS:
        osc = next((x for x in (y.strip() for y in (st.get("names") or "").split(",")) if OSCAR.match(x)), None)
        if osc and osc not in name:
            name = f"{osc} {name}"
    return name[:20]


def update_db() -> tuple[int, str]:
    """Descarrega e junta os dados; devolve (nº de satélites, erro)."""
    try:
        tles = {}
        for grp in ("stations", "amateur"):
            tles.update(_tles(_get(CELESTRAK.format(grp)).decode("utf-8", "replace")))
        txs = json.loads(_get(SATNOGS.format("transmitters")))
        sats = {s["norad_cat_id"]: s for s in json.loads(_get(SATNOGS.format("satellites")))}
        sn_tle = {t["norad_cat_id"]: (t["tle0"].removeprefix("0 "), t["tle1"], t["tle2"])
                  for t in json.loads(_get(SATNOGS.format("tle")))}
    except Exception as e:
        log.warning("tracker: atualizar: %s", e)
        return 0, str(e)[:60]
    now = time.time()
    out = build_db(tles, txs, sats, sn_tle, now)
    try:
        DB.parent.mkdir(parents=True, exist_ok=True)
        DB.write_text(json.dumps({"t": now, "sats": out}))
    except OSError as e:
        return 0, str(e)[:60]
    log.info("tracker: %d satélites (%d estações, %d rádio amador, %d CW)", len(out),
             *(sum(1 for s in out if s["cat"] == c) for c in range(3)))
    return len(out), ""


def build_db(tles: dict, txs: list, sats: dict, sn_tle: dict, now: float) -> list[dict]:
    """Escolhe os satélites que se podem ouvir e os seus transmissores. Conta como de amador o transmissor com serviço
    "Amateur" ou, nas bandas de amador, "Unknown" (no SatNOGS mais de metade dos de amador, incluindo o SO-50 e o
    FO-29, não têm o serviço preenchido)."""
    by: dict[int, list] = {}
    for t in txs:
        n, f = t.get("norad_cat_id"), t.get("downlink_low")
        if not (t.get("alive") and t.get("status") == "active" and f and 24e6 <= f <= 1.7e9):
            continue
        st = sats.get(n)
        if not st or st.get("status") != "in orbit":
            continue
        svc, ham = t.get("service"), is_ham(f)
        if not (ham if n in STATIONS else svc == "Amateur" or (svc == "Unknown" and ham)):   # estações: só as bandas de amador
            continue
        by.setdefault(n, []).append(t)
    out = []
    for n, tl in by.items():
        if n in STATIONS:
            cat = 0
        elif any(t.get("type") in ("Transceiver", "Transponder") or
                 ((t.get("mode") or "").upper() in ("FM", "FMN", "USB", "LSB") and
                  any(k in (t.get("description") or "").lower() for k in ("voice", "repeater", "transponder")))
                 for t in tl):
            cat = 1
        elif any((t.get("mode") or "").upper() == "CW" for t in tl):
            cat = 2
        elif n in tles:   # do grupo "amateur" do CelesTrak, só com telemetria de dados
            cat = 1
        else:
            continue
        tle = tles.get(n) or sn_tle.get(n)
        if not tle:
            continue
        try:   # época do TLE: mais de 30 dias = provavelmente reentrou ou deixou de ser seguido
            yy, doy = int(tle[1][18:20]), float(tle[1][20:32])
            ep = time.mktime(time.strptime(f"{2000 + yy if yy < 57 else 1900 + yy}", "%Y")) + (doy - 1) * 86400
            if now - ep > 30 * 86400:
                continue
        except ValueError:
            pass

        def rank(t):
            m, d = (t.get("mode") or "").upper(), (t.get("description") or "").lower()
            voice = t.get("type") != "Transmitter" or "voice" in d or "crew" in d
            return (0 if m in ("FM", "FMN", "USB", "LSB") and voice else
                    1 if m == "CW" else 2 if m in VOICE else 3, t.get("downlink_low") or 0)
        tl = sorted(tl, key=rank)
        seen, tx = set(), []
        for t in tl:
            key = (t["downlink_low"], (t.get("mode") or "").upper())
            if key in seen:
                continue
            seen.add(key)
            tx.append({"f": t["downlink_low"], "hi": t.get("downlink_high") if t.get("downlink_high") != t["downlink_low"] else None,
                       "up": t.get("uplink_low"), "mode": t.get("mode") or "?", "desc": (t.get("description") or "")[:60],
                       "what": describe(t), "play": play_mode(t.get("mode")), "type": t.get("type", "")})
        out.append({"id": n, "name": sat_name(n, sats[n], tle[0]), "cat": cat, "tle": [tle[1], tle[2]], "tx": tx[:8]})
    out.sort(key=lambda s: (s["cat"], s["name"]))
    return out


def load_db() -> dict:
    try:
        return json.loads(DB.read_text())
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ formato

def fmt_f(hz: float) -> str:
    return f"{hz / 1e6:.3f}".replace(".", ",")


def hhmm(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


def mins(sec: float) -> str:
    sec = max(0, int(sec))
    if sec < 3600:
        return f"{sec // 60} min" if sec >= 60 else f"{sec} s"
    return f"{sec // 3600} h {sec % 3600 // 60:02d}"


def compass(az: float) -> str:
    return ["N", "NE", "E", "SE", "S", "SO", "O", "NO"][int((az % 360) / 45 + 0.5) % 8]


# ------------------------------------------------------------------ órbitas (sgp4 em vetor; TEME -> ECEF pelo GMST)

WGS_A, WGS_F = 6378.137, 1 / 298.257223563
WGS_E2 = WGS_F * (2 - WGS_F)
OMEGA_E = 7.2921158553e-5


def _jd(t):
    """unix -> (dia juliano inteiro + 0,5, fração), em vetor."""
    import numpy as np
    d = np.asarray(t, dtype=float) / 86400.0 + 2440587.5
    jd = np.floor(d - 0.5) + 0.5
    return jd, d - jd


def _gmst(jd, fr):
    import numpy as np
    tu = (jd - 2451545.0 + fr) / 36525.0
    g = 67310.54841 + (876600.0 * 3600 + 8640184.812866) * tu + 0.093104 * tu ** 2 - 6.2e-6 * tu ** 3
    return np.radians((g % 86400) / 240.0)


def _obs_ecef(lat: float, lon: float, h: float = 0.0):
    import numpy as np
    la, lo = math.radians(lat), math.radians(lon)
    n = WGS_A / math.sqrt(1 - WGS_E2 * math.sin(la) ** 2)
    return np.array([(n + h) * math.cos(la) * math.cos(lo), (n + h) * math.cos(la) * math.sin(lo),
                     (n * (1 - WGS_E2) + h) * math.sin(la)])


class Orbit:
    """Um satélite (TLE) propagado em vetor de tempos: subponto, altitude, velocidade e, com observador,
    azimute, elevação, distância e velocidade radial (km/s, positiva a afastar-se)."""

    def __init__(self, l1: str, l2: str):
        from sgp4.api import Satrec
        self.s = Satrec.twoline2rv(l1, l2)

    def at(self, t, obs: tuple[float, float] | None = None) -> dict:
        import numpy as np
        t = np.atleast_1d(np.asarray(t, dtype=float))
        jd, fr = _jd(t)
        e, r, v = self.s.sgp4_array(jd, fr)
        th = _gmst(jd, fr)
        c, s_ = np.cos(th), np.sin(th)
        x = c * r[:, 0] + s_ * r[:, 1]
        y = -s_ * r[:, 0] + c * r[:, 1]
        z = r[:, 2]
        vx = c * v[:, 0] + s_ * v[:, 1] + OMEGA_E * y
        vy = -s_ * v[:, 0] + c * v[:, 1] - OMEGA_E * x
        vz = v[:, 2]
        lon = np.degrees(np.arctan2(y, x))
        p = np.hypot(x, y)
        lat = np.arctan2(z, p * (1 - WGS_E2))
        for _ in range(3):
            n = WGS_A / np.sqrt(1 - WGS_E2 * np.sin(lat) ** 2)
            h = p / np.cos(lat) - n
            lat = np.arctan2(z, p * (1 - WGS_E2 * n / (n + h)))
        out = {"t": t, "lat": np.degrees(lat), "lon": lon, "alt": h, "v": np.linalg.norm(v, axis=1), "ok": e == 0}
        if obs is not None:
            o = _obs_ecef(obs[0], obs[1])
            la, lo = math.radians(obs[0]), math.radians(obs[1])
            dx, dy, dz = x - o[0], y - o[1], z - o[2]
            east = -math.sin(lo) * dx + math.cos(lo) * dy
            north = -math.sin(la) * math.cos(lo) * dx - math.sin(la) * math.sin(lo) * dy + math.cos(la) * dz
            up = math.cos(la) * math.cos(lo) * dx + math.cos(la) * math.sin(lo) * dy + math.sin(la) * dz
            dist = np.sqrt(dx * dx + dy * dy + dz * dz)
            out.update(el=np.degrees(np.arcsin(up / dist)), az=np.degrees(np.arctan2(east, north)) % 360, dist=dist,
                       rr=(dx * vx + dy * vy + dz * vz) / dist)
        return out


# ------------------------------------------------------------------ provider

class TrackerProvider(Provider):
    P_LIST, P_SKY, P_WF, P_MAP, P_INFO = range(5)   # Lista · Céu · Espectro (e frequências) · Mapa · Satélite
    MIN_EL = 5           # passagens abaixo disto não contam
    HORIZON_H = 24       # horas de previsão
    CHUNK = 5400
    WF_W, WF_H = 444, 300

    def __init__(self, node, app):
        super().__init__(node, app)
        self.min_el = float(node.get("min_el", self.MIN_EL))
        self.gain = node.get("gain", 40)
        self.ppm_cfg = float(node.get("ppm", 0))
        self.cal_freqs = [float(f) * (1e6 if float(f) < 1e4 else 1) for f in node.get("cal_freqs", [])] or CAL_FREQS
        try:
            self.cal = json.loads(CAL.read_text())
        except (OSError, ValueError):
            self.cal = {}
        self.calibrating = False
        self.dop_on = True   # seguir o Doppler (ou ficar na frequência relatada, só na receção em curso)
        self.pos_src = ""
        self.db: dict = {}
        self.sats: dict[int, Orbit] = {}        # norad -> órbita
        self.info: dict[int, dict] = {}
        self.passes: list[dict] = []
        self.calc_t = 0.0
        self.calc_pos = None
        self.lock = threading.Lock()
        self.sel: int | None = None
        self.sel_user = False                   # escolhido na Lista (senão, a escolha é automática)
        self.updating = False
        self.upd_err = ""
        self._calc_busy = False
        self._map = None
        self._view = None                       # centro do mapa (lat, lon, z): só muda quando o satélite se afasta
        self.zoom = None
        self._sess = None
        # receção
        self.rx: dict | None = None
        self.rx_st: dict = {}
        self.wf: deque = deque(maxlen=self.WF_H)
        self.wf_hz = 125.0
        self._wf_thread = None
        self._load()

    @property
    def ppm(self) -> float:
        """Erro do oscilador: o da calibração ou, sem ela, o do config."""
        return float(self.cal.get("ppm", self.ppm_cfg))

    # ---- calibração
    def _cal_item(self) -> dict:
        if self.calibrating:
            return {"id": "cal", "label": "A calibrar o SDR...", "sub": "A medir estações FM (uns 35 s)",
                    "color": "#58A6FF"}
        c = self.cal
        if not c.get("t"):
            sub = f"Sem calibração (ppm {self.ppm_cfg:+g} do config) · toque para medir"
        else:
            age = (time.time() - c["t"]) / 86400
            when = "hoje" if age < 1 else f"há {int(age)} d"
            sub = f"Oscilador {c['ppm']:+.1f} ppm (±{c.get('spread', 0):.1f}) · {when}".replace(".", ",")
        conf = self._busy_confirm()
        it = {"id": "cal", "label": "Calibrar o SDR", "sub": sub, "right": "Calibrar", "color": "#8B98A5"}
        if conf:
            it["confirm"] = conf.replace("Parar e ouvir?", "Parar e calibrar?")
        return it

    def calibrate(self) -> None:
        """Mede o desvio de várias estações FM e guarda a mediana em ppm (corrigida no satrxd, sem ressintonizar)."""
        import statistics
        if self.calibrating:
            return
        self.calibrating = True
        self.app.events.put(("refresh", None))
        try:
            self.stop_rx(quiet=True)
            if self._busy_confirm():
                self._free_sdr()
            r = subprocess.run(["/usr/bin/python3", str(SATRXD), "--f", "0", "--gain", "20",
                                "--cal", ",".join(str(int(f)) for f in self.cal_freqs)],
                               capture_output=True, timeout=120)
            data = r.stdout
            res = json.loads(data[5:]).get("cal", []) if len(data) > 5 else []
            good = [(f, o / f * 1e6) for f, p, o in res if p > -30]
            if len(good) < 3:
                self.app.events.put(("toast", ("Calibração: poucas estações FM com sinal", "err")))
                return
            vals = [v for _, v in good]
            med = statistics.median(vals)
            spread = statistics.median([abs(v - med) for v in vals])
            self.cal.update(ppm=round(med, 2), spread=round(spread, 2), n=len(good), t=time.time())
            self._save_cal()
            log.info("tracker: calibração %+.2f ppm (±%.2f, %d estações)", med, spread, len(good))
            f437 = 437e6 * med / 1e6
            self.app.events.put(("toast", (f"SDR: {med:+.1f} ppm ({f437 / 1000:+.2f} kHz a 437 MHz)".replace(".", ","),
                                           "ok")))
        except Exception as e:
            log.warning("tracker: calibração: %s", e)
            self.app.events.put(("toast", (f"Calibração falhou: {str(e)[:40]}", "err")))
        finally:
            self.calibrating = False
            self.app.events.put(("refresh", None))

    # ---- dados e passagens
    def _load(self) -> None:
        db = load_db()
        sats, info = {}, {}
        for s in db.get("sats", []):
            try:
                sats[s["id"]] = Orbit(s["tle"][0], s["tle"][1])
                info[s["id"]] = s
            except Exception:
                continue
        with self.lock:
            self.db, self.sats, self.info = db, sats, info
            self.calc_t = 0.0

    def _update(self) -> None:
        self.updating, self.upd_err = True, ""
        self.app.events.put(("refresh", None))
        n, err = update_db()
        self.updating, self.upd_err = False, err
        if n:
            self._load()
            self.app.events.put(("toast", (f"Tracker: {n} satélites atualizados", "ok")))
        else:
            self.app.events.put(("toast", (f"Tracker: falhou ({err})", "err")))
        self.app.events.put(("refresh", None))

    def _gps(self):
        return providers.gps_provider(self.app)   # o mesmo GPS (e as mesmas regras) do DashDeck

    def position(self) -> tuple[float, float] | None:
        """Posição para as passagens: a do config; o GPS; o nó Meshtastic; a do Relógio; por fim a última conhecida
        (guardada em sattrack.json, arredondada a 0,01°: para os satélites chega e não fica a posição exata)."""
        p, src = None, ""
        if self.node.get("lat") is not None and self.node.get("lon") is not None:
            p, src = (float(self.node["lat"]), float(self.node["lon"])), "config"
        if p is None:
            gps = self._gps()
            try:
                q = gps.position() if gps else None
            except Exception:
                q = None
            if q:
                p, src = (q[0], q[1]), "GPS"
        if p is None:
            try:
                import meshbridge
                q = meshbridge.shared().position()
                if q:
                    p, src = (q[0], q[1]), "Meshtastic"
            except Exception:
                pass
        if p is None:
            for prov in self.app.providers.values():
                if isinstance(prov, providers.ClockProvider):
                    q = prov._position()
                    if q:
                        p, src = (q[0], q[1]), "Relógio"
                        break
        if p is not None:
            r = [round(p[0], 2), round(p[1], 2)]
            if self.cal.get("pos") != r:
                self.cal["pos"] = r
                self._save_cal()
        else:
            gps = self._gps()
            lf = gps.last_fix() if gps else None
            if lf:
                p, src = (lf[0], lf[1]), "última conhecida"
            elif self.cal.get("pos"):
                p, src = tuple(self.cal["pos"]), "última conhecida"
        self.pos_src = src
        return p

    def _save_cal(self) -> None:
        try:
            CAL.parent.mkdir(parents=True, exist_ok=True)
            CAL.write_text(json.dumps(self.cal))
        except OSError:
            pass

    def _need_calc(self) -> bool:
        if self._calc_busy or not self.sats:
            return False
        p = self.position()
        if not p:
            return False
        if self.calc_pos is None or abs(p[0] - self.calc_pos[0]) + abs(p[1] - self.calc_pos[1]) > 0.05:
            return True
        if time.time() - self.calc_t > 600:
            return True
        return any(ps["set"] < time.time() for ps in self.passes[:3])   # uma passagem acabou: a seguinte

    def _calc(self) -> None:
        """Passagens das próximas 24 h: elevação de 30 em 30 s, e as horas de nascer, máximo e pôr afinadas a 1 s."""
        import numpy as np
        self._calc_busy = True
        try:
            pos = self.position()
            now = time.time()
            # começa 30 min atrás: uma passagem já a decorrer fica com o nascer e o máximo verdadeiros
            grid = np.arange(now - 1800, now + self.HORIZON_H * 3600, 30.0)
            out = []
            with self.lock:
                sats = dict(self.sats)
            t_start = time.monotonic()
            for sid, orb in sats.items():
                try:
                    out += self._passes(sid, orb, pos, grid, now)
                except Exception as e:
                    log.debug("tracker: %s: %s", sid, e)
            out.sort(key=lambda p: p["rise"])
            log.info("tracker: %d passagens de %d satélites em %.1f s", len(out), len(sats), time.monotonic() - t_start)
            with self.lock:
                self.passes, self.calc_t, self.calc_pos = out, now, pos
        finally:
            self._calc_busy = False
            self.app.events.put(("refresh", None))

    def _passes(self, sid, orb, pos, grid, now) -> list[dict]:
        import numpy as np
        el = orb.at(grid, pos)["el"]
        up = el > 0
        out = []
        i, n = 0, len(grid)
        while i < n and len(out) < 3:
            if not up[i]:
                i += 1
                continue
            j = i
            while j < n and up[j]:
                j += 1
            # nascer: entre grid[i-1] e grid[i]; pôr: entre grid[j-1] e grid[j]
            rise = grid[0] if i == 0 else self._cross(orb, pos, grid[i - 1], grid[i])
            sett = grid[-1] if j >= n else self._cross(orb, pos, grid[j - 1], grid[j])
            if sett <= now:      # já acabou
                i = j
                continue
            k = i + int(np.argmax(el[i:j]))
            fine = np.arange(grid[max(0, k - 1)], grid[min(n - 1, k + 1)] + 0.5, 1.0)
            fe = orb.at(fine, pos)["el"]
            mx = float(fe.max())
            if mx >= self.min_el:
                ends = orb.at([rise, sett], pos)
                out.append({"id": sid, "rise": float(rise), "set": float(sett), "max": mx,
                            "tmax": float(fine[int(np.argmax(fe))]),
                            "rise_az": float(ends["az"][0]), "set_az": float(ends["az"][1])})
            i = j
        return out

    @staticmethod
    def _cross(orb, pos, ta: float, tb: float) -> float:
        """Hora (1 s) em que a elevação passa por 0 entre ta e tb."""
        import numpy as np
        tt = np.arange(ta, tb + 0.5, 1.0)
        el = orb.at(tt, pos)["el"]
        k = int(np.argmax((el[:-1] <= 0) != (el[1:] <= 0))) if len(el) > 1 else 0
        return float(tt[k + 1] if len(tt) > k + 1 else tt[-1])

    def next_pass(self, sid: int) -> dict | None:
        now = time.time()
        return next((p for p in self.passes if p["id"] == sid and p["set"] > now), None)

    def upcoming(self) -> list[dict]:
        """Uma linha por satélite: a passagem atual ou a próxima, por ordem de início."""
        now, seen, out = time.time(), set(), []
        for p in self.passes:
            if p["set"] <= now or p["id"] in seen:
                continue
            seen.add(p["id"])
            out.append(p)
        return out

    def state(self, sid: int, when: float | None = None) -> dict | None:
        """Agora (ou em `when`): subponto, altitude, velocidade, azimute, elevação, distância e velocidade radial."""
        orb = self.sats.get(sid)
        if not orb:
            return None
        r = orb.at([when or time.time()], self.position())
        if not r["ok"][0]:
            return None
        return {k: float(v[0]) for k, v in r.items() if k not in ("t", "ok")}

    def _series(self, sid: int, t0: float, t1: float, step: float) -> dict:
        """Em vetor (trajetos, céu, Doppler): t, lat, lon, alt e, com posição, az, el, dist, rr."""
        import numpy as np
        return self.sats[sid].at(np.arange(t0, t1 + step / 2, step), self.position())

    # ---- textos
    def summary(self) -> str:
        if not self.sats:
            return "sem dados: toque para atualizar"
        if self._need_calc():
            threading.Thread(target=self._calc, daemon=True, name="tracker").start()
        if self.rx:
            return f"a ouvir {self.info[self.rx['sid']]['name']}"
        up = self.upcoming()
        if not up:
            return "a calcular..." if self._calc_busy or not self.calc_t else "sem passagens"
        p, now = up[0], time.time()
        name = self.info[p["id"]]["name"]
        if p["rise"] <= now:
            st = self.state(p["id"])
            return f"{name} no céu {st['el']:.0f}°" if st and "el" in st else f"{name} no céu"
        return f"{name} em {mins(p['rise'] - now)}"

    def pages(self) -> int:
        return 5

    def render(self, page: int = 0) -> dict:
        self._sess = getattr(self.app, "session", None)
        if not self.sats and not self.updating and not self.upd_err:
            threading.Thread(target=self._update, daemon=True, name="tracker-upd").start()
        if self._need_calc():
            threading.Thread(target=self._calc, daemon=True, name="tracker").start()
        if not self.sel_user or self.sel not in self.info:
            self.sel = self._auto_sel()
        if page == self.P_INFO:
            return self.render_info()
        if page == self.P_MAP:
            return self.render_map()
        if page == self.P_SKY:
            return self.render_sky()
        if page == self.P_WF:
            return self.render_wf()
        return self.render_list()

    def _data_item(self) -> dict:
        t = self.db.get("t")
        if self.updating:
            return {"id": "upd", "label": "A atualizar os dados...", "sub": "CelesTrak e SatNOGS", "color": "#58A6FF"}
        if not t:
            return {"id": "upd", "label": "Sem dados de satélites", "sub": "Toque para descarregar (CelesTrak, SatNOGS)",
                    "right": "Atualizar", "color": "#FFB000", "bg": "#2A1F16"}
        age = (time.time() - t) / 86400
        old = age > OLD_DAYS
        when = "hoje" if age < 1 else f"há {int(age)} dia{'s' if int(age) != 1 else ''}"
        sub = f"{len(self.info)} satélites · dados de {when}" + (" (antigos)" if old else "")
        if self.upd_err:
            sub = f"Falhou: {self.upd_err}"
        return {"id": "upd", "label": "Atualizar dados", "sub": sub, "right": "Atualizar",
                "color": "#FFB000" if old or self.upd_err else "#8B98A5", "bg": "#2A1F16" if old else None}

    def render_list(self) -> dict:
        items = [self._data_item(), self._cal_item()]
        now = time.time()
        if not self.position():
            items.append({"id": "nopos", "label": "Sem posição", "sub": "Sem fix do GPS nem posição do Meshtastic",
                          "color": "#F85149"})
        elif self.pos_src == "última conhecida":
            items.append({"id": "nopos", "label": "GPS sem fix", "sub": "Passagens calculadas na última posição conhecida",
                          "color": "#FFB000"})
        up_all = self.upcoming()
        sky = [p for p in up_all if p["rise"] <= now]
        later = [p for p in up_all if p["rise"] > now]
        seen = {p["id"] for p in up_all}
        # todos os satélites: no céu (o que se põe primeiro à frente), depois os próximos, depois os sem passagem
        for p in sorted(sky, key=lambda p: p["set"]) + later:
            if p["id"] in self.info:
                items.append(self._sat_item(self.info[p["id"]], p, now))
        rest = sorted((s for sid, s in self.info.items() if sid not in seen), key=lambda s: (s["cat"], s["name"]))
        for s in rest:
            items.append(self._sat_item(s, None, now))
        empty = "A calcular as passagens..." if self._calc_busy else "Sem satélites"
        return {"tpl": "list", "title": "Tracker", "items": items, "empty": empty}

    SKY = "#3FB950"      # verde de "no céu"
    SEL = "#58A6FF"      # contorno do escolhido

    def _sat_item(self, s: dict, p: dict | None, now: float) -> dict:
        """Cartão de um satélite na Lista. No céu: etiqueta NO CÉU, elevação com seta (a subir ou a descer), hora do
        pôr e barra do tempo de passagem já decorrido."""
        cname, ccol = CATS[s["cat"]]
        tx = s["tx"][0] if s["tx"] else None
        freq = f" · {fmt_f(tx['f'])[:-1]} {tx['mode'][:4]}" if tx else ""
        playing = bool(self.rx and self.rx["sid"] == s["id"])
        it = {"id": f"s{s['id']}", "label": ("\uf028 " if playing else "") + s["name"], "color": ccol}
        if p and p["rise"] <= now:
            st = self.state(s["id"]) or {}
            el = st.get("el")
            arrow = "\u2191" if now < p["tmax"] else "\u2193"
            it.update(tag="NO CÉU", tagc=self.SKY, rcolor=self.SKY, bg="#12261A", border="#2EA043",
                      right=f"{arrow} {el:.0f}°" if el is not None else "agora",
                      bar=int(100 * (now - p["rise"]) / max(1.0, p["set"] - p["rise"])), barc=self.SKY)
            where = f" · {compass(st['az'])}" if "az" in st else ""
            it["sub"] = f"Põe-se {hhmm(p['set'])} (faltam {mins(p['set'] - now)}){where} · máx {p['max']:.0f}°{freq}"
        elif p:
            it["right"] = hhmm(p["rise"])
            it["sub"] = f"Em {mins(p['rise'] - now)} · máx {p['max']:.0f}°{freq}"
        else:
            sub = "A calcular as passagens..." if not self.calc_t else \
                f"Sem passagens acima de {self.min_el:.0f}° em {self.HORIZON_H} h"
            it.update(right="\u2014", sub=sub + freq)
        if s["id"] == self.sel:
            it["border"] = self.SEL
            if "bg" not in it:
                it["bg"] = "#172638"
        return it

    def render_info(self) -> dict:
        s = self.info.get(self.sel) if self.sel is not None else None
        out = {"tpl": "kv", "title": "Tracker · Satélite"}
        if not s:
            out["rows"] = [["Satélite", "nenhum escolhido", "sub"]]
            return out
        out["title"] = f"Tracker · {s['name']}"
        cname, ccol = CATS[s["cat"]]
        rows = [["Nome", s["name"], ccol], ["Tipo", cname], ["NORAD", str(s["id"]), "sub"]]
        st = self.state(s["id"])
        if st:
            rows.append(["Altitude", f"{st['alt']:.0f} km"])
            rows.append(["Velocidade", f"{st['v']:.2f} km/s".replace(".", ",")])
            if "el" in st:
                if st["el"] > 0:
                    rows.append(["No céu", f"{compass(st['az'])} {st['az']:.0f}° · elev. {st['el']:.0f}°", "ok"])
                else:
                    rows.append(["Agora", "abaixo do horizonte", "sub"])
                rows.append(["Distância", f"{st['dist']:,.0f} km".replace(",", " ")])
        p = self.next_pass(s["id"])
        if p:
            now = time.time()
            rows.append(["Passagem", f"{hhmm(max(p['rise'], now))}–{hhmm(p['set'])} · máx {p['max']:.0f}°"])
            if p["rise"] > now:
                rows.append(["Começa", f"em {mins(p['rise'] - now)}", "sub"])
        if s["tx"]:
            rows.append(["Frequências", f"{len(s['tx'])} (na página Espectro)", "sub"])
        out["rows"] = [r if r[-1] is not None else r[:-1] for r in rows]
        return out

    # ---- mapa
    def _tiles(self):
        if self._map is None:
            self._map = maptiles.TileMap(self.node.get("map_style", maptiles.DEFAULT_STYLE),
                                         url=self.node.get("map_url"),
                                         on_ready=lambda: self.app.events.put(("refresh", None)))
        return self._map

    @staticmethod
    def footprint(lat: float, lon: float, alt_km: float, n: int = 72) -> list[tuple[float, float]]:
        """Área de alcance (elevação 0°): círculo de raio angular acos(R/(R+h)) à volta do subponto."""
        lam = math.acos(RE / (RE + alt_km))
        la, lo = math.radians(lat), math.radians(lon)
        pts = []
        for i in range(n + 1):
            b = 2 * math.pi * i / n
            la2 = math.asin(math.sin(la) * math.cos(lam) + math.cos(la) * math.sin(lam) * math.cos(b))
            lo2 = lo + math.atan2(math.sin(b) * math.sin(lam) * math.cos(la), math.cos(lam) - math.sin(la) * math.sin(la2))
            pts.append((math.degrees(la2), math.degrees(lo2)))
        return pts

    def render_map(self) -> dict:
        W, H = self.app.map_area()
        plot = {"w": W, "h": H, "center": False, "cross": False, "pts": []}
        out = {"tpl": "plot", "title": "Tracker · Mapa", "plot": plot}
        s = self.info.get(self.sel) if self.sel is not None else None
        st = self.state(s["id"]) if s else None
        if not st:
            plot["msg"] = "Sem satélite escolhido"
            return out
        out["title"] = f"Tracker · {s['name']} · Mapa"
        fp = self.footprint(st["lat"], st["lon"], st["alt"])
        # zoom: o maior em que a área de alcance cabe
        z = self.zoom
        if z is None:
            z = 1
            for zz in range(5, 0, -1):
                xs = [maptiles.world_px(la, st["lon"] + _wrap(lo - st["lon"]), zz) for la, lo in fp]
                if max(x for x, _ in xs) - min(x for x, _ in xs) < W * 0.92 and \
                        max(y for _, y in xs) - min(y for _, y in xs) < H * 0.92:
                    z = zz
                    break
        if self._view and self._view[2] == z:
            vx, vy = maptiles.world_px(self._view[0], self._view[1], z)
            sx, sy = maptiles.world_px(st["lat"], self._view[1] + _wrap(st["lon"] - self._view[1]), z)
            if abs(sx - vx) > W * 0.22 or abs(sy - vy) > H * 0.22:
                self._view = None
        if not self._view or self._view[2] != z:
            self._view = (round(max(-70, min(70, st["lat"])), 1), round(st["lon"], 1), z)
        lat0, lon0 = self._view[0], self._view[1]
        cx, cy = maptiles.world_px(lat0, lon0, z)

        def px(la, lo):
            x, y = maptiles.world_px(la, lon0 + _wrap(lo - lon0), z)
            return x - cx + W / 2, y - cy + H / 2

        tiles = self._tiles()
        bg = tiles.render(lat0, lon0, z, W, H)
        if bg:
            plot["bg"] = bg[0]
            out["_bg"] = (bg[0], W, H, bg[1], bg[2])
        tracks = []
        # trajeto: 15 min para trás (discreto) e 45 min para a frente
        try:
            now = time.time()
            ser = self._series(s["id"], now - 900, now + 2700, 30)
            past, fut = [], []
            for t, la, lo in zip(ser["t"], ser["lat"], ser["lon"]):
                (past if t <= now else fut).append(px(la, lo))
            for seg, col, wd in ((past + fut[:1], "#6E7681", 1), (fut, "#FFD64D", 2)):
                for part in _split(seg, W):
                    if len(part) > 1:
                        tracks.append([col, wd, "".join(enc_px(x, y) for x, y in part)])
            # setas do sentido ao longo do trajeto futuro (de 5 em 5 min)
            for k in range(10, len(fut) - 1, 10):
                (x0, y0), (x1, y1) = fut[k - 1], fut[k + 1]
                if abs(x1 - x0) > W / 2 or not (0 <= fut[k][0] < W and 0 <= fut[k][1] < H):
                    continue
                tracks.append(["#FFD64D", 2, _chevron(fut[k], math.atan2(y1 - y0, x1 - x0), 9)])
        except Exception as e:
            log.debug("tracker: trajeto: %s", e)
        ccol = CATS[s["cat"]][1]
        for part in _split([px(la, lo) for la, lo in fp], W):
            if len(part) > 1:
                tracks.append([ccol, 1, "".join(enc_px(x, y) for x, y in part)])
        plot["tracks"] = tracks
        sx, sy = px(st["lat"], st["lon"])
        plot["pts"].append([round(sx), round(sy), ccol, s["name"][:10], None, 1])
        me = self.position()
        if me:
            mx, my = px(*me)
            visible = st.get("el", -1) > 0
            near = math.hypot(mx - sx, my - sy) < 70      # perto do satélite: só o ponto (os rótulos sobrepunham-se)
            plot["pts"].append([round(mx), round(my), "#3FB950" if visible else "#F85149", "" if near else "Eu", None, 0])
        plot["ctrl"] = [["zout", "tl", "−"], ["zin", "tr", "+"]]
        info = f"{st['alt']:.0f} km" + (f" · {st['el']:.0f}°" if st.get("el", -1) > 0 else "")
        plot["texts"] = [[W // 2, H - 22, "#E6EDF3", info, "c"]]
        return out

    # ---- céu
    def render_sky(self) -> dict:
        # o disco a toda a largura e ao centro; os dados ficam por baixo (rolar para cima)
        W, H = self.app.map_area()
        if H >= W + 40:   # ecrã alto (web no telemóvel): quadrado, senão o disco subia e as horas ficavam fora dele
            H = W
        plot = {"w": W, "h": H, "sky": True, "noleg": True, "sats": []}
        out = {"tpl": "plot", "title": "Tracker · Céu", "plot": plot}
        s = self.info.get(self.sel) if self.sel is not None else None
        if not s:
            plot["msg"] = "Sem satélite escolhido"
            return out
        out["title"] = f"Tracker · {s['name']} · Céu"
        ccol = CATS[s["cat"]][1]
        p = self.next_pass(s["id"])
        rows = []
        if not p:
            plot["msg"] = ("Sem posição (GPS sem fix)" if not self.position() else
                           "A calcular as passagens..." if self._calc_busy or not self.calc_t else
                           "Sem passagens nas próximas 24 h")
        else:
            try:
                ser = self._series(s["id"], p["rise"], p["set"], max(5.0, (p["set"] - p["rise"]) / 90))
                plot["path"] = [[round(a, 1), round(max(0.0, e), 1)] for a, e in zip(ser["az"], ser["el"])]
                plot["pathcol"] = ccol
                # horas junto às pontas do trajeto, puxadas para dentro do disco (não ficam por cima uma da outra)
                R = min(W, H) / 2 - 4
                cx, cy = W / 2, H / 2

                def xy(az, el):
                    rr = (90 - max(0.0, min(90.0, el))) / 90 * (R - 14)
                    return cx + rr * math.sin(math.radians(az)), cy - rr * math.cos(math.radians(az))
                texts = []
                ends = ((plot["path"][0], p["rise"], "#3FB950"), (plot["path"][-1], p["set"], "#FFB000"))
                for (az, el), tt, col in ends:
                    x, y = xy(az, el)
                    dx, dy = cx - x, cy - y
                    d = math.hypot(dx, dy) or 1
                    texts.append([round(x + dx / d * 26), round(y + dy / d * 22), col, hhmm(tt), "c"])
                plot["texts"] = texts
            except Exception as e:
                log.debug("tracker: céu: %s", e)
            rows.append(["Aparece", f"{hhmm(p['rise'])} · {compass(p['rise_az'])} {p['rise_az']:.0f}°", "ok"])
            rows.append(["Máximo", f"{hhmm(p['tmax'])} · elev. {p['max']:.0f}°"])
            rows.append(["Põe-se", f"{hhmm(p['set'])} · {compass(p['set_az'])} {p['set_az']:.0f}°", "warn"])
            rows.append(["Sentido", f"de {compass(p['rise_az'])} para {compass(p['set_az'])}"])
            rows.append(["Duração", mins(p["set"] - p["rise"])])
        # os outros satélites no céu agora: a rota da passagem a cinzento e o ponto vazio; o escolhido por cima, cheio
        now = time.time()
        others = []
        for q in self.upcoming():
            if q["id"] == s["id"] or q["rise"] > now:
                continue
            o = self.state(q["id"])
            if not o or o.get("el", -1) <= 0:
                continue
            plot["sats"].append([round(o["az"], 1), round(o["el"], 1), 0, self.info[q["id"]]["name"][:6], 0,
                                 "#6E7681"])
            if len(others) < 6:
                try:
                    ser = self._series(q["id"], q["rise"], q["set"], max(5.0, (q["set"] - q["rise"]) / 60))
                    others.append(["#4A5563", [[round(a, 1), round(max(0.0, e), 1)] for a, e in zip(ser["az"], ser["el"])]])
                except Exception as e:
                    log.debug("tracker: céu (outros): %s", e)
        if others:
            plot["paths"] = others
        st = self.state(s["id"])
        if st and st.get("el", -1) > 0:
            plot["sats"].append([round(st["az"], 1), round(st["el"], 1), 40, s["name"][:6], 1, ccol])
        elif p:
            plot["msg"] = f"Aparece em {mins(p['rise'] - now)}"
        out["rows"] = rows
        return out

    # ---- receção
    def _busy_confirm(self) -> str:
        users = {pid: n for pid, n in providers.sdr_users().items() if n not in ("rtl_sdr", "satrxd.py")}
        if self.rx:
            users = {}
        if not users:
            return ""
        names = sorted({providers.user_unit(p).removesuffix(".service") or n for p, n in users.items()})
        return f"O SDR está em uso por {', '.join(names)[:40]}. Parar e ouvir?"

    def _free_sdr(self) -> None:
        for pid, name in providers.sdr_users().items():
            if name in ("satrxd.py",):
                continue
            uu = providers.user_unit(pid)
            unit = providers.sdr_unit(pid) if hasattr(providers, "sdr_unit") else ""
            self.app.events.put(("toast", (f"A fechar {uu or unit or name}", "warn")))
            if uu:
                subprocess.run(["systemctl", "--user", "stop", uu], capture_output=True, timeout=15)
            elif unit:
                self.app.service_action("stop", unit)
            else:
                subprocess.run(["sudo", "-n", "kill", str(pid)], capture_output=True, timeout=5)
        time.sleep(1.5)

    def _link(self):
        return (self._sess or self.app).link

    def listen(self, sid: int, i: int) -> None:
        self.stop_rx(quiet=True)
        s = self.info[sid]
        tx = s["tx"][i]
        mode = tx["play"]
        f = tx["f"] if not tx.get("hi") else (tx["f"] + tx["hi"]) / 2   # transponder: o meio da banda
        span = 60_000 if f < 300e6 else 100_000
        if tx.get("hi"):
            span = max(span, int((tx["hi"] - tx["f"]) * 1.3) + 30_000)
        if self._busy_confirm():
            self._free_sdr()
        args = ["/usr/bin/python3", str(SATRXD), "--f", str(int(f)), "--mode", mode, "--span", str(min(span, 200_000)),
                "--gain", str(self.gain), "--ppm", f"{self.ppm:.2f}"]
        try:
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.app.events.put(("toast", (f"Tracker: {e}", "err")))
            return
        # o som vai para o ecrã que tocou em Ouvir (com o cubo e a web no Tracker, o _sess muda a cada desenho)
        self.rx = {"sid": sid, "i": i, "f": f, "mode": mode, "proc": proc, "off": 0, "dop_t": 0.0,
                   "link": self._link()}
        self.dop_on = True   # cada receção nova segue o Doppler (a frequência fixa é uma escolha só desta receção)
        self.rx_st, self.wf_hz = {}, 125.0
        self.wf.clear()
        self.rx["link"].send({"t": "stream", "on": True, "ms": 600}, raw=True)   # fila de 600 ms: folga para o Wi-Fi
        self._send_dop()
        threading.Thread(target=self._read, args=(proc,), daemon=True, name="satrx").start()
        threading.Thread(target=self._keep, args=(proc,), daemon=True, name="satrx-dop").start()
        log.info("tracker: a ouvir %s %s %s", s["name"], fmt_f(f), mode)

    def _cmd(self, c: dict) -> None:
        rx = self.rx
        if not rx:
            return
        try:
            rx["proc"].stdin.write((json.dumps(c) + "\n").encode())
            rx["proc"].stdin.flush()
        except (OSError, ValueError):
            pass

    def _send_dop(self) -> None:
        """Curva do Doppler (de 2 em 2 s, 20 min para a frente) para o satrxd interpolar."""
        rx = self.rx
        if not rx:
            return
        now = time.time()
        if not self.dop_on:   # frequência fixa: a relatada, sem correção
            self._cmd({"dop": []})
            rx["dop_t"] = now
            return
        if "rr" not in (self.state(rx["sid"]) or {}):
            return
        try:
            ser = self._series(rx["sid"], now - 4, now + 1200, 2)
        except Exception as e:
            log.debug("tracker: doppler: %s", e)
            return
        f = rx["f"] + rx.get("off", 0)   # a frequência que se está a ouvir (com o desvio manual)
        dop = [[round(float(t), 1), round(float(-f * r * 1000 / C), 1)] for t, r in zip(ser["t"], ser["rr"])]
        self._cmd({"dop": dop})
        rx["dop_t"] = now

    def _keep(self, proc) -> None:
        """Renova a curva do Doppler a cada minuto; pára sozinho 2 min depois de o satélite se pôr."""
        while self.rx and self.rx["proc"] is proc:
            time.sleep(5)
            rx = self.rx
            if not rx or rx["proc"] is not proc:
                return
            if time.time() - rx["dop_t"] > 60:
                self._send_dop()
            p = self.next_pass(rx["sid"])
            st = self.state(rx["sid"])
            if st and st.get("el", 0) < -2 and (not p or p["rise"] - time.time() > 300) and \
                    time.time() - rx.get("t0", time.time()) > 120:
                self.app.events.put(("toast", (f"{self.info[rx['sid']]['name']} pôs-se: receção parada", "info")))
                self.stop_rx(quiet=True)
                return
            rx.setdefault("t0", time.time())

    def _read(self, proc) -> None:
        out = proc.stdout
        link = self.rx["link"] if self.rx and self.rx["proc"] is proc else self._link()
        last_ok = time.monotonic()
        while True:
            h = out.read(5)
            if len(h) < 5:
                break
            kind, n = h[:1], struct.unpack(">I", h[1:])[0]
            data = out.read(n)
            if kind == b"A":
                if link.send_bin(b"A" + data):
                    last_ok = time.monotonic()
                elif time.monotonic() - last_ok > 15 and self.rx and self.rx["proc"] is proc:
                    log.info("tracker: o ecrã que ouvia desligou-se")   # ex.: o separador da web fechou
                    threading.Thread(target=self.stop_rx, kwargs={"quiet": False}, daemon=True).start()
                    last_ok = time.monotonic()
            elif kind == b"W":
                self.wf_hz = struct.unpack("<f", data[:4])[0]
                self.wf.append(data[4:])
            elif kind == b"S":
                try:
                    m = json.loads(data)
                except ValueError:
                    continue
                if m.get("err"):
                    self.app.events.put(("toast", (f"Tracker: {m['err']}", "err")))
                    continue
                self.rx_st = m
        if self.rx and self.rx["proc"] is proc:
            self.rx = None
            link.send({"t": "stream", "on": False}, raw=True)
            self.app.events.put(("refresh", None))

    def stop_rx(self, quiet: bool = False) -> None:
        rx, self.rx = self.rx, None
        if not rx:
            return
        proc = rx["proc"]
        try:
            proc.stdin.write(b'{"quit": true}\n')
            proc.stdin.flush()
            proc.wait(4)
        except Exception:
            proc.kill()
        rx.get("link", self._link()).send({"t": "stream", "on": False}, raw=True)
        log.info("tracker: receção parada")
        if not quiet:
            self.app.events.put(("refresh", None))

    def on_leave(self) -> None:
        self.stop_rx(quiet=True)
        self.sel_user = False   # ao voltar ao Tracker, a escolha volta a ser automática

    def _auto_sel(self) -> int | None:
        """Sem escolha na Lista: o satélite no céu com mais tempo até se pôr; sem nenhum no céu, o que aparece primeiro."""
        now = time.time()
        up = self.upcoming()
        sky = [p for p in up if p["rise"] <= now < p["set"]]
        if sky:
            return max(sky, key=lambda p: p["set"])["id"]
        if up:
            return min(up, key=lambda p: p["rise"])["id"]
        return self.sel if self.sel in self.info else next(iter(self.info), None)

    # ---- cascata
    def render_wf(self) -> dict:
        """Cascata por cima e, ao rolar para cima, um cartão por frequência (tocar ouve-a; na que se ouve, pára)."""
        W, H = self.app.canvas_area()
        plot = {"w": W, "h": self.WF_H, "center": False, "cross": False, "pts": []}
        out = {"tpl": "plot", "title": "Tracker · Espectro", "plot": plot}
        rx = self.rx
        sid = rx["sid"] if rx else self.sel
        s = self.info.get(sid) if sid is not None else None
        if not s:
            plot["msg"] = "Escolha um satélite na Lista"
            return out
        out["title"] = f"Tracker · {s['name']} · Espectro"
        if rx:
            plot["live"] = True
            plot["ctrl"] = [["off-", "bl", "\u22121k"], ["off+", "br", "+1k"],
                            ["fin-", "l", "\u2212100"], ["fin+", "r", "+100"], ["off0", "b", "0"]]
            self._ensure_wf()
            out["buttons"] = [{"id": "dop", "label": "Doppler" if self.dop_on else "Freq. fixa",
                               "color": "#7EE2B8" if self.dop_on else "#B9A4FF"},
                              {"id": "vol-", "label": "Vol \u2212", "color": "#8CC8FF"},
                              {"id": "vol+", "label": "Vol +", "color": "#8CC8FF"},
                              {"id": "stop", "label": "Parar", "color": STOP}]
        else:
            plot["msg"] = "Deslize para cima e toque numa frequência"
        out["items"] = self._tx_cards(s)
        return out

    def _tx_cards(self, s: dict) -> list[dict]:
        st = self.state(s["id"])
        dop_k = -st["rr"] / C * 1000 if st and "rr" in st and st.get("el", -1) > -5 else None   # Doppler relativo (Hz por Hz)
        conf = "" if self.rx else self._busy_confirm()
        cards = []
        for i, tx in enumerate(s["tx"]):
            f = fmt_f(tx["f"]) + (f"–{fmt_f(tx['hi'])[-3:]}" if tx.get("hi") else "")
            playing = bool(self.rx and self.rx["sid"] == s["id"] and self.rx["i"] == i)
            sub = tx["what"]
            if tx.get("up"):
                sub += f" · subida {fmt_f(tx['up'])}"
            if dop_k is not None:
                sub += f" · Doppler {tx['f'] * dop_k / 1000:+.1f} kHz".replace(".", ",")
            voice = tx["mode"].upper() in VOICE
            c = {"id": f"tx:{i}", "label": f"{f} MHz · {tx['mode']}", "sub": sub,
                 "right": "A ouvir" if playing else "Ouvir",
                 "color": "#58A6FF" if playing else ("#E6EDF3" if voice else "#8B98A5")}
            if playing:
                c["bg"] = "#172638"
            elif conf:
                c["confirm"] = conf
            cards.append(c)
        return cards

    def _page_shown(self) -> int | None:
        a = self._sess or self.app
        if not getattr(a, "esp_ready", True) or not a.stack or a.stack[-1].get("id") != self.node["id"]:
            return None
        return a.page.get(self.node["id"], 0)

    def _ensure_wf(self) -> None:
        if self._wf_thread and self._wf_thread.is_alive():
            return
        self._wf_thread = threading.Thread(target=self._wf_loop, daemon=True, name="satrx-wf")
        self._wf_thread.start()

    def _wf_loop(self) -> None:
        away = 0
        while True:
            if self._page_shown() != self.P_WF or not self.rx:
                away += 1
                if away > 15:
                    return
                time.sleep(0.2)
                continue
            away = 0
            t0 = time.monotonic()
            try:
                data = self._wf_jpeg()
                if data:
                    self._send_jpg(data)
            except Exception:
                log.exception("tracker: cascata")
                time.sleep(1)
            time.sleep(max(0.05, 0.5 - (time.monotonic() - t0)))   # 2 quadros/s: menos trabalho no cubo (o áudio vai primeiro)

    def _wf_jpeg(self) -> bytes | None:
        import numpy as np
        from PIL import Image, ImageDraw
        rx = self.rx
        rows = list(self.wf)
        if not rx or not rows:
            return None
        W, H, AX = self.WF_W, self.WF_H, 22
        n = len(rows[-1])
        arr = np.zeros((H - AX, W), dtype=np.uint8)
        idx = np.clip((np.arange(W) * n / W).astype(int), 0, n - 1)
        for k, r in enumerate(reversed(rows[-((H - AX) // 2):])):   # 2 px por linha (5 linhas/s: ~28 s no ecrã)
            if len(r) == n:
                arr[2 * k:2 * k + 2] = np.frombuffer(r, dtype=np.uint8)[idx]
        img = Image.fromarray(_CMAP[arr], "RGB")
        canvas = Image.new("RGB", (W, H), (5, 7, 10))
        canvas.paste(img, (0, AX))
        d = ImageDraw.Draw(canvas)
        hz = self.wf_hz
        span = n * hz
        font = _font(12)
        step = 10_000 if span <= 80_000 else 20_000 if span <= 160_000 else 50_000
        k0 = -int(span / 2 // step)
        for k in range(k0, -k0 + 1):
            x = W / 2 + k * step / span * W
            if 0 <= x < W:
                d.line((x, AX - 5, x, AX - 1), fill=(90, 110, 130))
                lab = f"{k * step / 1000:+g}k" if k else fmt_f(rx["f"])
                tw = d.textlength(lab, font=font)
                d.text((min(W - tw - 2, max(2, x - tw / 2)), 2), lab, font=font,
                       fill=(230, 237, 243) if not k else (255, 214, 77))
        # frequência ouvida (nominal + Doppler + desvio) e nominal
        x0 = W / 2
        d.line((x0, AX, x0, H), fill=(120, 120, 120))
        dop = self.rx_st.get("dop", 0) + rx.get("off", 0)
        x = W / 2 + dop / span * W
        bw = {"nfm": 12_000, "usb": 2_800, "lsb": 2_800, "cw": 500}.get(rx["mode"], 3000) / span * W
        xa, xb = (x, x + bw) if rx["mode"] == "usb" else (x - bw, x) if rx["mode"] == "lsb" else (x - bw / 2, x + bw / 2)
        d.rectangle((xa, AX, xb, AX + 6), fill=(255, 176, 0))
        d.line((x, AX, x, H), fill=(255, 176, 0))
        exp = None
        if not self.dop_on:   # frequência fixa: tracejado verde onde o sinal deve estar (nominal + Doppler previsto)
            st = self.state(rx["sid"]) or {}
            if "rr" in st:
                exp = -(rx["f"]) * st["rr"] * 1000 / C
                xe = W / 2 + exp / span * W
                if 0 <= xe < W:
                    for y in range(AX + 32, H, 10):
                        d.line((xe, y, xe, y + 5), fill=(63, 185, 80), width=2)
        lvl, nf = self.rx_st.get("lvl"), self.rx_st.get("nf")
        txt = (f"{rx['mode'].upper()}  Doppler {self.rx_st.get('dop', 0) / 1000:+.2f} kHz" if self.dop_on else
               f"{rx['mode'].upper()}  fixa · sinal previsto a {exp / 1000:+.1f} kHz".replace(".", ",") if exp is not None
               else f"{rx['mode'].upper()}  frequência fixa (sem Doppler)")
        if rx.get("off"):
            txt += f"  desvio {rx['off']:+d} Hz"
        if lvl is not None:
            txt += f"  canal {lvl:.0f} dB"
        tw = d.textlength(txt, font=font)
        d.rounded_rectangle((W / 2 - tw / 2 - 6, AX + 10, W / 2 + tw / 2 + 6, AX + 28), 6, fill=(0, 0, 0))
        d.text((W / 2 - tw / 2, AX + 12), txt, font=font, fill=(230, 237, 243))
        buf = io.BytesIO()
        canvas.save(buf, "JPEG", quality=60)
        return buf.getvalue()

    def _send_jpg(self, data: bytes) -> bool:
        link, nid = self._link(), self.node["id"]
        q = link.jpg_acks
        while not q.empty():
            q.get_nowait()
        for off in range(0, len(data), self.CHUNK):
            msg = {"t": "jpg", "id": nid, "off": off, "d": base64.b64encode(data[off:off + self.CHUNK]).decode()}
            if off == 0:
                msg["size"] = len(data)
            if off + self.CHUNK >= len(data):
                msg["last"] = True
            link.send(msg, raw=True)
        try:
            q.get(timeout=2)
            return True
        except Exception:
            return False

    # ---- toques
    def on_tap(self, item_id: str):
        if item_id.startswith("tx:"):
            sid = self.rx["sid"] if self.rx else self.sel
            s = self.info.get(sid) if sid is not None else None
            i = int(item_id[3:])
            if not s or i >= len(s["tx"]):
                return None
            if self.rx and self.rx["sid"] == sid and self.rx["i"] == i:
                self.app.run_bg(self.stop_rx)
                return ("Receção parada", "info")
            self.app.run_bg(lambda: (self.listen(sid, i), self.app.events.put(("refresh", None))))
            tx = s["tx"][i]
            return (f"A ouvir {s['name']} {fmt_f(tx['f'])} {tx['mode']}", "ok")
        if item_id == "cal":
            if self.calibrating:
                return ("Já a calibrar...", "info")
            self.app.run_bg(self.calibrate)
            return ("A calibrar o SDR (uns 35 s)...", "info")
        if item_id == "upd":
            if self.updating:
                return ("Já a atualizar...", "info")
            threading.Thread(target=self._update, daemon=True, name="tracker-upd").start()
            return ("A atualizar os dados dos satélites...", "info")
        if item_id.startswith("s") and item_id[1:].isdigit():
            sid = int(item_id[1:])
            if sid in self.info:
                self.sel, self._view, self.zoom = sid, None, None
                self.sel_user = True
                self.app.page[self.node["id"]] = self.P_SKY
                self.app.show()
        return None

    def on_button(self, btn_id: str):
        if btn_id.startswith("play:") and self.sel is not None:
            i = int(btn_id[5:])
            s = self.info.get(self.sel)
            if not s or i >= len(s["tx"]):
                return None
            sid = self.sel
            self.app.run_bg(lambda: (self.listen(sid, i), self.app.events.put(("refresh", None))))
            tx = s["tx"][i]
            return (f"A ouvir {s['name']} {fmt_f(tx['f'])} {tx['mode']}", "ok")
        if btn_id == "stop":
            self.app.run_bg(self.stop_rx)
            return ("Receção parada", "info")
        if btn_id in ("off-", "off+", "fin-", "fin+", "off0") and self.rx:
            step = {"off-": -1000, "off+": 1000, "fin-": -100, "fin+": 100}.get(btn_id)
            self.rx["off"] = 0 if step is None else self.rx["off"] + step
            self._cmd({"off": self.rx["off"]})
            self.app.run_bg(self._send_dop)   # o Doppler depende da frequência ouvida
            return (f"Desvio {self.rx['off']:+d} Hz" if self.rx["off"] else "Sem desvio", "info")
        if btn_id == "dop":
            self.dop_on = not self.dop_on
            self.app.run_bg(self._send_dop)
            return ("A seguir o Doppler" if self.dop_on else "Frequência fixa: a relatada, sem Doppler", "info")
        if btn_id in ("vol-", "vol+"):
            self._link().send({"t": "vol", "d": 10 if btn_id == "vol+" else -10}, raw=True)
            return None
        if btn_id in ("zin", "zout"):
            cur = self.zoom if self.zoom is not None else (self._view[2] if self._view else 2)
            nxt = cur + (1 if btn_id == "zin" else -1)
            if not 1 <= nxt <= 8:
                self.zoom = None
                return ("Zoom automático", "info")
            self.zoom, self._view = nxt, None
            return (f"Zoom {nxt}", "info")
        return None


# ------------------------------------------------------------------ auxiliares

def _utc(t: float):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, tz=timezone.utc)


def _wrap(d: float) -> float:
    return (d + 540) % 360 - 180


def _split(pts: list[tuple[float, float]], W: float) -> list[list[tuple[float, float]]]:
    """Parte uma linha onde salta mais de meio ecrã (volta ao mundo)."""
    out, cur = [], []
    for p in pts:
        if cur and abs(p[0] - cur[-1][0]) > W / 2:
            out.append(cur)
            cur = []
        cur.append(p)
    if cur:
        out.append(cur)
    return out


def _chevron(p: tuple[float, float], ang: float, size: float) -> str:
    """Seta (duas pernas) em p, a apontar no ângulo ang (radianos, eixo y do ecrã para baixo)."""
    x, y = p
    a1, a2 = ang + math.radians(150), ang - math.radians(150)
    return "".join(enc_px(*q) for q in ((x + size * math.cos(a1), y + size * math.sin(a1)), (x, y),
                                        (x + size * math.cos(a2), y + size * math.sin(a2))))


def _cmap():
    import numpy as np
    stops = [(0, (5, 7, 10)), (60, (8, 22, 52)), (110, (20, 90, 170)), (160, (60, 210, 210)),
             (210, (250, 225, 80)), (255, (255, 80, 60))]
    lut = np.zeros((256, 3), dtype=np.uint8)
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        for v in range(a, b + 1):
            k = (v - a) / max(1, b - a)
            lut[v] = [round(ca[i] + (cb[i] - ca[i]) * k) for i in range(3)]
    return lut


_CMAP = _cmap()
_FONTS: dict = {}


def _font(px: int):
    from PIL import ImageFont
    if px not in _FONTS:
        try:
            _FONTS[px] = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", px)
        except OSError:
            _FONTS[px] = ImageFont.load_default()
    return _FONTS[px]
