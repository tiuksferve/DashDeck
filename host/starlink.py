"""Starlink no céu (box Satélites › Starlink, DashDeck³ e web).

Dados: as órbitas (GP/OMM) e o catálogo (SATCAT: data de lançamento, estado operacional) de todos os Starlink em
órbita, do CelesTrak, em ~/.cache/dashd/starlink.json. Descarregam-se na primeira abertura, quando têm mais de 12 h e
com "Atualizar" (nunca com menos de 2 h, como pede o CelesTrak). A cada atualização guarda-se a altitude média de cada
satélite (um ponto por dia, 10 dias) em starlink-hist.json, para ver quem sobe e quem desce.

Estado (estimado, a SpaceX não o publica):
  - A subir: lançado há menos de 120 dias e ainda abaixo da camada final, ou a subir mais de 1 km/dia;
  - Em queda: abaixo de 300 km, muito abaixo dos outros do mesmo lançamento, ou a descer mais de 1 km/dia
    (a caminho da reentrada: desorbitado de propósito ou avariado);
  - Inativo: o catálogo não o dá como operacional ("P", parcial, ou "-");
  - Em uso: os outros.

Comboios ("Starlink trains"): os lançamentos dos últimos 45 dias, que ainda viajam juntos em fila. As passagens
(36 h, a partir da posição do Tracker) dizem quantos satélites passam e se se veem a olho nu (céu escuro aqui e o
comboio ainda ao sol).

As posições de todos (11 mil) calculam-se em vetor com o numpy pela parte secular do SGP4 (décimas de grau de erro
no céu); o satélite escolhido usa o SGP4 completo (passagem, céu, dados).

Páginas: Lista (comboios e todos os satélites no céu, com altitude e velocidade vertical) · Céu (todos os que estão acima do horizonte, pela cor do
estado; o escolhido com o trajeto) · Satélite (dados do escolhido).
"""
from __future__ import annotations

import calendar
import json
import logging
import math
import statistics
import threading
import time
import urllib.request

import paths
import sattrack
from providers import Provider
from sattrack import compass, hhmm, mins

log = logging.getLogger("dashd.starlink")

GP_URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=json"
SATCAT_URL = "https://celestrak.org/satcat/records.php?GROUP=starlink&FORMAT=json"
DB = paths.CACHE / "starlink.json"
HIST = paths.CACHE / "starlink-hist.json"
UA = sattrack.UA
MAX_AGE = 12 * 3600          # dados mais velhos do que isto: atualizar ao abrir
MIN_GAP = 2 * 3600           # o CelesTrak pede no máximo um pedido destes a cada 2 h
HIST_N, HIST_GAP = 10, 20 * 3600
RECENT_D, TRAIN_D = 120, 45  # dias: "a subir" / comboio

USO, SUBIR, QUEDA, INATIVO = range(4)


def count_txt(n: int, st: int) -> str:
    return f"{n} {STATUS[st][0].lower()}" + ("s" if st == INATIVO and n != 1 else "")
STATUS = [("Em uso", "#3FB950"), ("A subir", "#58A6FF"), ("Em queda", "#F85149"), ("Inativo", "#8B98A5")]
STATUS_WHY = ["Na camada de serviço", "Lançado há pouco: a caminho da órbita final",
              "A perder altitude: vai reentrar e arder na atmosfera", "O catálogo não o dá como operacional"]
TRAIN_C = "#FFB000"
ARROW_U, ARROW_D = "\u2191", "\u2193"

MU, RE = 398600.4418, 6378.137
# campos de cada satélite em starlink.json
F_ID, F_NAME, F_COSPAR, F_LAUNCH, F_OPS, F_EPOCH, F_MM, F_ECC, F_INC, F_RAAN, F_ARGP, F_MA, F_BSTAR, F_MMDOT = range(14)


# ------------------------------------------------------------------ dados

def _get(url: str, timeout: int = 90) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _epoch(s: str) -> float:
    """"2026-12-09T11:25:01.257600" (UTC) -> unix."""
    base, _, frac = s.partition(".")
    return calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S")) + (float("0." + frac) if frac else 0.0)


def mean_alt(mm: float) -> float:
    """Altitude média (km) pelo movimento médio (rev/dia)."""
    return (MU / (mm * 2 * math.pi / 86400) ** 2) ** (1 / 3) - RE


def build_rows(gp: list, satcat: list) -> list[list]:
    sc = {s.get("NORAD_CAT_ID"): s for s in satcat}
    rows = []
    for g in gp:
        s = sc.get(g.get("NORAD_CAT_ID"), {})
        if s.get("DECAY_DATE"):
            continue
        try:
            rows.append([g["NORAD_CAT_ID"], g["OBJECT_NAME"], g.get("OBJECT_ID", ""), s.get("LAUNCH_DATE") or "",
                         s.get("OPS_STATUS_CODE") or "", _epoch(g["EPOCH"]), g["MEAN_MOTION"], g["ECCENTRICITY"],
                         g["INCLINATION"], g["RA_OF_ASC_NODE"], g["ARG_OF_PERICENTER"], g["MEAN_ANOMALY"],
                         g.get("BSTAR", 0.0), g.get("MEAN_MOTION_DOT", 0.0)])
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def update_hist(hist: dict, rows: list[list]) -> dict:
    """Junta um ponto [época, altitude] por satélite se o último tiver mais de 20 h; fica com os últimos 10."""
    out = {}
    for r in rows:
        k = str(r[F_ID])
        h = list(hist.get(k, []))
        if not h or r[F_EPOCH] - h[-1][0] >= HIST_GAP:
            h.append([round(r[F_EPOCH]), round(mean_alt(r[F_MM]), 1)])
        out[k] = h[-HIST_N:]
    return out


def trend(h: list) -> float | None:
    """km/dia entre o ponto mais antigo (até ~4 dias para trás) e o último; None com menos de 20 h de história."""
    if len(h) < 2:
        return None
    last = h[-1]
    old = next((p for p in h if last[0] - p[0] <= 4.5 * 86400), h[0])
    dt = (last[0] - old[0]) / 86400
    return (last[1] - old[1]) / dt if dt >= HIST_GAP / 86400 else None


def update_db() -> tuple[int, str]:
    try:
        gp = json.loads(_get(GP_URL))
        satcat = json.loads(_get(SATCAT_URL))
    except Exception as e:
        log.warning("starlink: atualizar: %s", e)
        return 0, str(e)[:60]
    rows = build_rows(gp, satcat)
    if not rows:
        return 0, "sem dados"
    try:
        DB.parent.mkdir(parents=True, exist_ok=True)
        DB.write_text(json.dumps({"t": time.time(), "sats": rows}, separators=(",", ":")))
        try:
            hist = json.loads(HIST.read_text())
        except (OSError, ValueError):
            hist = {}
        HIST.write_text(json.dumps(update_hist(hist, rows), separators=(",", ":")))
    except OSError as e:
        return 0, str(e)[:60]
    log.info("starlink: %d satélites", len(rows))
    return len(rows), ""


def launch_age(launch: str, now: float) -> float | None:
    try:
        return (now - calendar.timegm(time.strptime(launch, "%Y-%m-%d"))) / 86400
    except ValueError:
        return None


def classify(rows: list[list], hist: dict, now: float) -> list[int]:
    """Estado de cada satélite (USO, SUBIR, QUEDA, INATIVO); ver o cabeçalho."""
    groups: dict[str, list[float]] = {}
    alts = [mean_alt(r[F_MM]) for r in rows]
    for r, a in zip(rows, alts):
        groups.setdefault(r[F_COSPAR][:8], []).append(a)
    med = {k: statistics.median(v) for k, v in groups.items()}
    out = []
    for r, a in zip(rows, alts):
        m = med[r[F_COSPAR][:8]]
        age = launch_age(r[F_LAUNCH], now)
        tr = trend(hist.get(str(r[F_ID]), []))
        recent = age is not None and age < RECENT_D
        if recent:
            st = QUEDA if (a < m - 40 or (tr is not None and tr < -2)) else SUBIR if (a < 430 or (tr or 0) > 1) else USO
        elif a < 300 or a < m - 25 or (tr is not None and tr < -1):
            st = QUEDA
        elif tr is not None and tr > 1:
            st = SUBIR
        elif r[F_OPS] and r[F_OPS] != "+":
            st = INATIVO
        else:
            st = USO
        out.append(st)
    return out


# ------------------------------------------------------------------ geometria

def sun_ecef(t):
    """Vetor unitário para o Sol (ECEF), fórmula curta do Almanaque (0,01°); t em vetor."""
    import numpy as np
    t = np.atleast_1d(np.asarray(t, dtype=float))
    jd, fr = sattrack._jd(t)
    n = jd + fr - 2451545.0
    L = np.radians((280.460 + 0.9856474 * n) % 360)
    g = np.radians((357.528 + 0.9856003 * n) % 360)
    lam = L + np.radians(1.915) * np.sin(g) + np.radians(0.020) * np.sin(2 * g)
    eps = np.radians(23.439 - 0.0000004 * n)
    x, y, z = np.cos(lam), np.cos(eps) * np.sin(lam), np.sin(eps) * np.sin(lam)
    th = sattrack._gmst(jd, fr)
    c, s = np.cos(th), np.sin(th)
    return np.stack([c * x + s * y, -s * x + c * y, z], axis=-1)


def look(xyz, obs: tuple[float, float]):
    """Azimute e elevação (graus) e distância (km) de pontos ECEF (..., 3) vistos de obs (lat, lon)."""
    import numpy as np
    o = sattrack._obs_ecef(obs[0], obs[1])
    la, lo = math.radians(obs[0]), math.radians(obs[1])
    d = xyz - o
    dx, dy, dz = d[..., 0], d[..., 1], d[..., 2]
    east = -math.sin(lo) * dx + math.cos(lo) * dy
    north = -math.sin(la) * math.cos(lo) * dx - math.sin(la) * math.sin(lo) * dy + math.cos(la) * dz
    up = math.cos(la) * math.cos(lo) * dx + math.cos(la) * math.sin(lo) * dy + math.sin(la) * dz
    dist = np.sqrt(dx * dx + dy * dy + dz * dz)
    return np.degrees(np.arctan2(east, north)) % 360, np.degrees(np.arcsin(up / dist)), dist


def height(xyz):
    """Altitude (km) acima do elipsoide (aproximação de 1.ª ordem no achatamento: < 0,1 km)."""
    import numpy as np
    r = np.linalg.norm(xyz, axis=-1)
    s2 = (xyz[..., 2] / r) ** 2
    return r - RE * (1 - s2 / 298.257223563)


def vrate(r: list, hist: dict) -> tuple[float | None, bool]:
    """Velocidade vertical média (km/dia, + a subir) e se é medida: pela história das altitudes (pelo menos 20 h)
    ou, sem ela, estimada pela derivada do movimento médio (ndot) dos elementos, que os motores baralham
    (None se der um valor sem sentido)."""
    tr = trend(hist.get(str(r[F_ID]), []))
    if tr is not None:
        return tr, True
    a = mean_alt(r[F_MM]) + RE
    v = -2 / 3 * a * 2 * r[F_MMDOT] / r[F_MM]   # MEAN_MOTION_DOT é ndot/2 (rev/dia²)
    return (v, False) if abs(v) <= 30 else (None, False)


def vrate_txt(v: float | None, measured: bool) -> str:
    if v is None:
        return ""
    arrow = "↑" if v > 0.0005 else "↓" if v < -0.0005 else "→"
    t = f"{abs(v) * 1000:.0f} m/d" if abs(v) < 1 else f"{abs(v):.1f} km/d".replace(".", ",")
    return arrow + ("" if measured else "~") + t


def sunlit(xyz, sun):
    """O satélite está ao sol (sombra cilíndrica da Terra)?"""
    import numpy as np
    p = np.sum(xyz * sun, axis=-1)
    perp = np.linalg.norm(xyz - p[..., None] * sun, axis=-1)
    return (p > 0) | (perp > RE)


def sun_el(t, obs: tuple[float, float]):
    """Elevação do Sol (graus) vista de obs."""
    import numpy as np
    s = sun_ecef(t)
    up = np.array([math.cos(math.radians(obs[0])) * math.cos(math.radians(obs[1])),
                   math.cos(math.radians(obs[0])) * math.sin(math.radians(obs[1])), math.sin(math.radians(obs[0]))])
    return np.degrees(np.arcsin(np.clip(s @ up, -1, 1)))


class Fleet:
    """Todos os satélites em vetor: a parte secular do SGP4 (J2 e arrasto, com os coeficientes que o próprio sgp4init
    calcula), sem os termos periódicos curtos (uns km). Erro no céu de décimas de grau, contra minutos de CPU do SGP4
    completo em Python puro para 11 mil satélites."""
    K = ("mo", "mdot", "argpo", "argpdot", "nodeo", "nodedot", "nodecf", "cc1", "cc4", "cc5", "bstar", "t2cof",
         "isimp", "omgcof", "eta", "xmcof", "delmo", "d2", "d3", "d4", "t3cof", "t4cof", "t5cof", "sinmao",
         "no_unkozai", "ecco", "inclo", "xke", "radiusearthkm")

    def __init__(self, rows: list[list]):
        import numpy as np
        vals = []
        for r in rows:
            sr = satrec(r)
            vals.append([getattr(sr, k) for k in self.K])
        a = np.array(vals, dtype=float).reshape(-1, len(self.K))
        for j, k in enumerate(self.K):
            setattr(self, k, a[:, j])
        self.ep = np.array([r[F_EPOCH] for r in rows], dtype=float)
        self.simple = self.isimp == 1

    def __len__(self):
        return len(self.ep)

    def _orb(self, tt, idx=None):
        """Raio (km), argumento de latitude, nodo e inclinação (rad), (N, T) cada."""
        import numpy as np
        sel = slice(None) if idx is None else idx
        g = {k: getattr(self, k)[sel, None] for k in self.K}
        simple = self.simple[sel, None]
        tm = (tt[None, :] - self.ep[sel, None]) / 60.0             # minutos desde a época
        t2 = tm * tm
        xmdf = g["mo"] + g["mdot"] * tm
        argpdf = g["argpo"] + g["argpdot"] * tm
        nodem = g["nodeo"] + g["nodedot"] * tm + g["nodecf"] * t2
        tempa = 1 - g["cc1"] * tm
        tempe = g["bstar"] * g["cc4"] * tm
        templ = g["t2cof"] * t2
        # termos de ordem superior do arrasto (isimp == 0, perigeu acima de 220 km)
        delomg = g["omgcof"] * tm
        delm = g["xmcof"] * ((1 + g["eta"] * np.cos(xmdf)) ** 3 - g["delmo"])
        temp = np.where(simple, 0.0, delomg + delm)
        mm = xmdf + temp
        argpm = argpdf - temp
        t3, t4 = t2 * tm, t2 * t2
        tempa = np.where(simple, tempa, tempa - g["d2"] * t2 - g["d3"] * t3 - g["d4"] * t4)
        tempe = np.where(simple, tempe, tempe + g["bstar"] * g["cc5"] * (np.sin(mm) - g["sinmao"]))
        templ = np.where(simple, templ, templ + g["t3cof"] * t3 + t4 * (g["t4cof"] + tm * g["t5cof"]))
        am = (g["xke"] / g["no_unkozai"]) ** (2 / 3) * tempa ** 2
        em = np.clip(g["ecco"] - tempe, 1e-6, 0.999)
        mm = mm + g["no_unkozai"] * templ
        E = mm.copy()
        for _ in range(5):
            E = mm + em * np.sin(E)
        nu = 2 * np.arctan2(np.sqrt(1 + em) * np.sin(E / 2), np.sqrt(1 - em) * np.cos(E / 2))
        r = am * (1 - em * np.cos(E)) * g["radiusearthkm"]
        return r, argpm + nu, nodem, np.broadcast_to(g["inclo"], r.shape)

    def ecef(self, t, idx=None):
        """Posições ECEF (km). t escalar -> (N, 3); t vetor (T,) -> (N, T, 3). idx: só esses satélites."""
        import numpy as np
        tt = np.atleast_1d(np.asarray(t, dtype=float))
        r, u, nodem, inc = self._orb(tt, idx)
        cu, su, cO, sO, ci, si = np.cos(u), np.sin(u), np.cos(nodem), np.sin(nodem), np.cos(inc), np.sin(inc)
        x = r * (cO * cu - sO * su * ci)
        y = r * (sO * cu + cO * su * ci)
        z = r * (su * si)
        jd, fr = sattrack._jd(tt)
        th = sattrack._gmst(jd, fr)[None, :]
        c, s = np.cos(th), np.sin(th)
        out = np.stack([c * x + s * y, -s * x + c * y, z], axis=-1)
        return out[:, 0, :] if np.ndim(t) == 0 else out

    def arglat(self, t: float, idx):
        """Argumento de latitude (graus, 0..360) de cada um em t: a posição ao longo da órbita."""
        import numpy as np
        _, u, _, _ = self._orb(np.array([float(t)]), idx)
        return np.degrees(u[:, 0]) % 360


TRAIN_SPAN = 40.0    # graus ao longo da órbita (~10 min): o comboio é o maior grupo do lançamento dentro disto
TRAIN_MIN = 6        # com menos do que isto juntos, o lançamento já se espalhou: não é comboio


def train_core(fleet: Fleet, idx: list[int], t: float) -> list[int]:
    """Os satélites do lançamento que ainda viajam juntos: a maior janela de TRAIN_SPAN graus ao longo da órbita
    (pelo argumento de latitude, de forma circular). Vazio se forem menos de TRAIN_MIN."""
    import numpy as np
    if len(idx) < TRAIN_MIN:
        return []
    u = fleet.arglat(t, np.array(idx))
    order = np.argsort(u)
    us = u[order]
    ext = np.concatenate([us, us + 360])
    best, bi = 0, 0
    j = 0
    for i in range(len(us)):
        while j < i + len(us) and ext[j] - ext[i] <= TRAIN_SPAN:
            j += 1
        if j - i > best:
            best, bi = j - i, i
    if best < TRAIN_MIN:
        return []
    return [idx[int(order[k % len(us)])] for k in range(bi, bi + best)]


def satrec(r: list):
    """Satrec do SGP4 a partir dos elementos guardados (para o satélite escolhido)."""
    from sgp4.api import Satrec, WGS72
    jd = r[F_EPOCH] / 86400 + 2440587.5
    s = Satrec()
    s.sgp4init(WGS72, "i", int(r[F_ID]) % 100000, jd - 2433281.5, r[F_BSTAR], 0.0, 0.0, r[F_ECC],
               math.radians(r[F_ARGP]), math.radians(r[F_INC]), math.radians(r[F_MA]),
               r[F_MM] * 2 * math.pi / 1440, math.radians(r[F_RAAN]))
    return s


def orbit(r: list) -> sattrack.Orbit:
    o = sattrack.Orbit.__new__(sattrack.Orbit)
    o.s = satrec(r)
    return o


def train_passes(fleet: Fleet, idx, obs, t0: float, hours: float = 36, min_el: float = 10, step: float = 30):
    """Passagens de um comboio (os satélites idx): intervalos com algum deles acima de min_el. Para cada uma:
    início, fim, máximo, hora do máximo, quantos passam, azimutes de entrada e saída e se se vê (Sol abaixo de -6°
    aqui e satélites ao sol)."""
    import numpy as np
    tt = np.arange(t0, t0 + hours * 3600, step)
    xyz = fleet.ecef(tt, idx)                       # (n, T, 3)
    az, el, _ = look(xyz, obs)
    above = el >= min_el
    anyup = above.any(axis=0)
    gap = int(300 / step)            # buracos de menos de 5 min (entre satélites do comboio) não partem a passagem
    k = 0
    while k < len(anyup):
        if not anyup[k]:
            j = k
            while j < len(anyup) and not anyup[j]:
                j += 1
            if 0 < k and j < len(anyup) and j - k <= gap:
                anyup[k:j] = True
            k = j
        else:
            k += 1
    sun = sun_ecef(tt)                              # (T, 3)
    dark = sun_el(tt, obs) < -6
    lit = sunlit(xyz, sun[None, :, :])
    vis_t = dark & (above & lit).any(axis=0)
    out, k, T = [], 0, len(tt)
    while k < T:
        if not anyup[k]:
            k += 1
            continue
        j = k
        while j < T and anyup[j]:
            j += 1
        seg = slice(k, j)
        elseg = el[:, seg]
        mx = float(elseg.max())
        imax = np.unravel_index(int(np.argmax(elseg)), elseg.shape)
        n_up = int(above[:, seg].any(axis=1).sum())
        first = np.argmax(above[:, seg], axis=1)
        sats_up = np.where(above[:, seg].any(axis=1))[0]
        lead = sats_up[np.argmin(first[sats_up])]
        last_i = j - 1
        trail = sats_up[np.argmax([np.where(above[s_, seg])[0][-1] for s_ in sats_up])]
        vis = vis_t[seg]
        out.append({"rise": float(tt[k]), "set": float(tt[last_i]), "max": mx, "tmax": float(tt[k + imax[1]]),
                    "top": int(imax[0]),
                    "n": n_up, "rise_az": float(az[lead, k]), "set_az": float(az[trail, last_i]),
                    "visible": bool(vis.any()),
                    "vis_from": float(tt[k + int(np.argmax(vis))]) if vis.any() else None,
                    "vis_lit": int((above[:, seg] & lit[:, seg]).any(axis=1).sum())})
        k = j
    return out


# ------------------------------------------------------------------ provider

class StarlinkProvider(Provider):
    P_LIST, P_SKY, P_INFO = range(3)
    SNAP_S = 30          # Lista: quem está no céu e por que ordem refaz-se de 30 em 30 s; entretanto só mudam os textos
                         # (o cubo atualiza os cartões no lugar em vez de refazer centenas)
    CUBE_PAGE = 40       # no cubo, os do céu em páginas destas (centenas de cartões de uma vez encravam-no); na web todos
    MIN_EL = 10          # comboios: passagens com algum satélite acima disto
    SEL_C = "#58A6FF"

    def __init__(self, node, app):
        super().__init__(node, app)
        self.lock = threading.Lock()
        self.rows: list[list] = []
        self.by_id: dict[int, int] = {}
        self.status: list[int] = []
        self.hist: dict = {}
        self.fleet: Fleet | None = None
        self.t_data = 0.0
        self.updating = False
        self.upd_err = ""
        self.sel: int | None = None          # NORAD do escolhido
        self.sel_user = False
        self.sel_train: str | None = None    # lançamento (COSPAR aaaa-nnn) do comboio escolhido
        self.trains: dict[str, dict] = {}    # lançamento -> {"idx", "launch", "passes"}
        self.trains_t = 0.0
        self._trains_busy = False
        self._now_cache: tuple[float, dict] | None = None
        self._sel_pass: tuple[int, float, dict | None] | None = None
        self._snap: tuple[float, tuple | None, list[int]] | None = None   # (t, posição, índices) da Lista
        self.list_off = 0                    # cubo: primeiro satélite da página da Lista
        self._load()

    # ---- dados
    def _load(self) -> None:
        try:
            db = json.loads(DB.read_text())
        except (OSError, ValueError):
            return
        try:
            hist = json.loads(HIST.read_text())
        except (OSError, ValueError):
            hist = {}
        rows = db.get("sats", [])
        now = time.time()
        try:
            fleet = Fleet(rows) if rows else None
        except Exception as e:
            log.warning("starlink: dados: %s", e)
            return
        st = classify(rows, hist, now)
        with self.lock:
            self.rows, self.hist, self.status, self.fleet = rows, hist, st, fleet
            self.by_id = {r[F_ID]: i for i, r in enumerate(rows)}
            self.t_data = db.get("t", 0.0)
            self.trains, self.trains_t, self._now_cache, self._sel_pass, self._snap = {}, 0.0, None, None, None

    def _update(self) -> None:
        self.updating, self.upd_err = True, ""
        self.app.events.put(("refresh", None))
        n, err = update_db()
        self.updating, self.upd_err = False, err
        if n:
            self._load()
            self.app.events.put(("toast", (f"Starlink: {n} satélites atualizados", "ok")))
        else:
            self.app.events.put(("toast", (f"Starlink: falhou ({err})", "err")))
        self.app.events.put(("refresh", None))

    def _maybe_update(self) -> None:
        if self.updating or self.upd_err:
            return
        if not self.rows or time.time() - self.t_data > MAX_AGE:
            threading.Thread(target=self._update, daemon=True, name="starlink-upd").start()

    def position(self) -> tuple[float, float] | None:
        """A posição do Tracker (config, GPS, Meshtastic, Relógio, última conhecida) ou a do config desta box."""
        if self.node.get("lat") is not None and self.node.get("lon") is not None:
            return float(self.node["lat"]), float(self.node["lon"])
        node = next((n for n in self._menu() if n.get("provider") == "sattrack"), None)
        if node:
            try:
                return self.app.provider(node).position()
            except Exception as e:
                log.debug("starlink: posição: %s", e)
        return None

    def _menu(self):
        out = []

        def walk(items):
            for n in items:
                out.append(n)
                walk(n.get("items", []))
        walk(self.app.cfg.get("menu", []))
        return out

    # ---- agora: todos os que estão acima do horizonte
    def now(self) -> dict:
        """{"t", "obs", "idx", "az", "el", "lit", "dark"} dos satélites acima do horizonte agora (cache de 2 s)."""
        import numpy as np
        t = time.time()
        c = self._now_cache
        if c and t - c[0] < 2:
            return c[1]
        obs = self.position()
        res = {"t": t, "obs": obs, "idx": np.zeros(0, int), "az": np.zeros(0), "el": np.zeros(0),
               "lit": np.zeros(0, bool), "dark": False}
        if obs and self.fleet is not None and len(self.fleet):
            xyz = self.fleet.ecef(t)
            az, el, _ = look(xyz, obs)
            idx = np.where(el > 0)[0]
            idx = idx[np.argsort(-el[idx])]
            sun = sun_ecef(t)[0]
            res.update(idx=idx, az=az[idx], el=el[idx], lit=sunlit(xyz[idx], sun),
                       dark=bool(sun_el(t, obs)[0] < -6))
        self._now_cache = (t, res)
        return res

    # ---- comboios
    def _need_trains(self) -> bool:
        return (not self._trains_busy and self.fleet is not None and self.position() is not None
                and time.time() - self.trains_t > 600)

    def _calc_trains(self) -> None:
        import numpy as np
        self._trains_busy = True
        try:
            obs, now = self.position(), time.time()
            groups: dict[str, list[int]] = {}
            launch: dict[str, str] = {}
            for i, r in enumerate(self.rows):
                age = launch_age(r[F_LAUNCH], now)
                if age is not None and age <= TRAIN_D:
                    k = r[F_COSPAR][:8]
                    groups.setdefault(k, []).append(i)
                    launch[k] = r[F_LAUNCH]
            out = {}
            for k, idx in groups.items():
                core = train_core(self.fleet, idx, now)
                if not core:   # já espalhado pela órbita
                    continue
                try:
                    ps = train_passes(self.fleet, np.array(core), obs, now - 900, min_el=self.MIN_EL)
                except Exception as e:
                    log.debug("starlink: comboio %s: %s", k, e)
                    ps = []
                for q in ps:
                    q["top"] = core[q["top"]]   # índice em self.rows do que passa mais alto
                out[k] = {"idx": core, "all": len(idx), "launch": launch[k], "passes": [p for p in ps if p["set"] > now]}
            with self.lock:
                self.trains, self.trains_t = out, now
            log.info("starlink: %d comboios", len(out))
        finally:
            self._trains_busy = False
            self.app.events.put(("refresh", None))

    def _train_next(self, tr: dict) -> dict | None:
        """A passagem a mostrar: a que está a decorrer, senão a próxima visível nas 36 h, senão a próxima."""
        now = time.time()
        ps = [p for p in tr["passes"] if p["set"] > now]
        if not ps:
            return None
        if ps[0]["rise"] <= now:
            return ps[0]
        return next((p for p in ps if p["visible"]), ps[0])

    # ---- textos
    def summary(self) -> str:
        if not self.rows:
            return "a descarregar..." if self.updating else "sem dados: toque para atualizar"
        if self._need_trains():
            threading.Thread(target=self._calc_trains, daemon=True, name="starlink-trains").start()
        now = time.time()
        best = None
        for k, tr in self.trains.items():
            p = self._train_next(tr)
            if p and p["visible"] and (best is None or p["rise"] < best["rise"]):
                best = p
        n = len(self.now()["idx"])
        if best:
            when = "agora" if best["rise"] <= now else hhmm(best["vis_from"] or best["rise"])
            return f"{n} no céu · comboio {when}"
        return f"{n} no céu" if self.position() else "sem posição"

    def pages(self) -> int:
        return 3

    def render(self, page: int = 0) -> dict:
        self._maybe_update()
        if self._need_trains():
            threading.Thread(target=self._calc_trains, daemon=True, name="starlink-trains").start()
        if not self.sel_user or self.sel not in self.by_id:
            nw = self.now()
            self.sel = self.rows[int(nw["idx"][0])][F_ID] if len(nw["idx"]) else None
            self.sel_train = None
        if page == self.P_SKY:
            return self.render_sky()
        if page == self.P_INFO:
            return self.render_info()
        return self.render_list()

    def _data_item(self) -> dict:
        if self.updating:
            return {"id": "upd", "label": "A atualizar os dados...", "sub": "CelesTrak (órbitas e catálogo)",
                    "color": "#58A6FF"}
        if not self.rows:
            return {"id": "upd", "label": "Sem dados dos Starlink", "sub": self.upd_err and f"Falhou: {self.upd_err}"
                    or "Toque para descarregar (CelesTrak)", "right": "Atualizar", "color": "#FFB000", "bg": "#2A1F16"}
        age = time.time() - self.t_data
        when = f"há {mins(age)}" if age < 86400 else f"há {int(age // 86400)} d"
        cnt = [0, 0, 0, 0]
        for s in self.status:
            cnt[s] += 1
        sub = (f"Dados de {when} · {cnt[USO]} em uso · {cnt[SUBIR]} a subir · {cnt[QUEDA]} em queda · "
               f"{count_txt(cnt[INATIVO], INATIVO)}")
        if self.upd_err:
            sub = f"Falhou: {self.upd_err}"
        return {"id": "upd", "label": f"{len(self.rows):,} Starlink em órbita".replace(",", " "), "sub": sub,
                "right": "Atualizar", "color": "#8B98A5"}

    def render_list(self) -> dict:
        items = [self._data_item()]
        obs = self.position()
        if not obs:
            items.append({"id": "nopos", "label": "Sem posição", "sub": "Sem GPS nem posição do Meshtastic (a do Tracker)",
                          "color": "#F85149"})
            return {"tpl": "list", "title": "Starlink", "items": items}
        now = time.time()
        nw = self.now()
        cnt = [0, 0, 0, 0]
        for i in nw["idx"]:
            cnt[self.status[i]] += 1
        lit = int(nw["lit"].sum()) if nw["dark"] else 0
        sub = " · ".join(count_txt(cnt[s], s) for s in range(4) if cnt[s])
        if nw["dark"]:
            sub += f" · {lit} ao sol (visíveis)"
        items.append({"id": "sky", "label": f"No céu agora: {len(nw['idx'])}", "sub": sub or "nenhum",
                      "right": "Céu", "color": "#E6EDF3"})
        # comboios: os que passam agora primeiro, depois pela hora da próxima passagem
        trs = []
        for k, tr in self.trains.items():
            p = self._train_next(tr)
            trs.append((p["rise"] if p else 1e18, k, tr, p))
        for _, k, tr, p in sorted(trs)[:4]:
            items.append(self._train_item(k, tr, p, now))
        if not self.trains:
            items.append({"id": "trc", "label": "Sem comboios", "color": TRAIN_C,
                          "sub": "A calcular as passagens..." if self._trains_busy or not self.trains_t else
                          f"Nenhum lançamento dos últimos {TRAIN_D} dias ainda viaja em fila"})
        # todos os que estão no céu, do mais alto para o mais baixo
        snap = self._snap
        if not snap or now - snap[0] >= self.SNAP_S or snap[1] != obs:
            snap = self._snap = (now, obs, [int(i) for i in nw["idx"]])
        sel = snap[2]
        if getattr(getattr(self.app, "session", None), "kind", "") == "deck3":
            n = len(sel)
            self.list_off = min(self.list_off, max(0, (n - 1) // self.CUBE_PAGE * self.CUBE_PAGE))
            a, b = self.list_off, min(n, self.list_off + self.CUBE_PAGE)
            sel = sel[a:b]
            if a:
                items.append({"id": "prev", "label": f"{ARROW_U} Anteriores", "color": "#58A6FF",
                              "sub": f"Satélites {max(1, a - self.CUBE_PAGE + 1)}–{a} de {n}"})
        if sel:
            import numpy as np
            idx = np.array(sel)
            xyz = self.fleet.ecef(now, idx)
            az, el, _ = look(xyz, obs)
            lit = sunlit(xyz, sun_ecef(now)[0]) & nw["dark"]
            for i, a_, e, h, li in zip(sel, az, el, height(xyz), lit):
                items.append(self._sat_item(i, float(a_), float(e), float(h), bool(li)))
        if len(sel) < len(snap[2]) and self.list_off + len(sel) < len(snap[2]):
            n, b = len(snap[2]), self.list_off + len(sel)
            items.append({"id": "next", "label": f"{ARROW_D} Seguintes", "color": "#58A6FF",
                          "sub": f"Satélites {b + 1}–{min(n, b + self.CUBE_PAGE)} de {n} (mais baixos)"})
        return {"tpl": "list", "title": "Starlink", "items": items, "empty": "Sem dados"}

    def _train_item(self, k: str, tr: dict, p: dict | None, now: float) -> dict:
        age = launch_age(tr["launch"], now) or 0
        label = f"Comboio {k} · {len(tr['idx'])} sat."
        it = {"id": f"t{k}", "label": label, "color": TRAIN_C}
        days = f"lançado há {int(age)} d" if age >= 1 else "lançado hoje"
        if not p:
            it.update(right="—", sub=f"Sem passagens acima de {self.MIN_EL}° em 36 h · {days}")
        elif p["rise"] <= now:
            it.update(tag="NO CÉU", tagc="#3FB950", right=f"{p['max']:.0f}°", rcolor="#3FB950", bg="#2A2412",
                      border=TRAIN_C, sub=f"Até {hhmm(p['set'])} · {p['n']} sat. · "
                      f"{'visível a olho nu' if p['visible'] else 'não visível (céu claro ou na sombra)'}")
        else:
            vis = f"visível a olho nu desde {hhmm(p['vis_from'])}" if p["visible"] else "não visível"
            day = "" if time.localtime(p["rise"]).tm_mday == time.localtime(now).tm_mday else "amanhã "
            it.update(right=f"{day}{hhmm(p['rise'])}", sub=f"Máx {p['max']:.0f}° · {compass(p['rise_az'])}→"
                      f"{compass(p['set_az'])} · {vis} · {days}")
            if p["visible"]:
                it["rcolor"] = TRAIN_C
        if self.sel_train == k:
            it["border"] = self.SEL_C
        return it

    def _sat_item(self, i: int, az: float, el: float, h: float, lit: bool) -> dict:
        """Cartão de um satélite no céu. Os campos fixos (cor, fundo, contorno) só dependem do estado e da escolha,
        para o cubo poder mudar só os textos entre duas listas."""
        r, st = self.rows[i], self.status[i]
        name, col = STATUS[st]
        v = vrate_txt(*vrate(r, self.hist))
        sub = " · ".join(x for x in (name, f"{h:.0f} km", v, compass(az)) if x) + (" · ao sol" if lit else "")
        if r[F_NAME].endswith("[DTC]"):
            sub += " · telemóveis"
        it = {"id": f"s{r[F_ID]}", "label": f"Starlink {r[F_NAME].removeprefix('STARLINK-')}"[:24],
              "color": col, "right": f"{el:.0f}°" if el > 0 else "pôs-se", "sub": sub}
        if st == QUEDA:   # os que estão a cair: cartão vermelho
            it.update(bg="#3A1518", border=col, rcolor=col)
        if r[F_ID] == self.sel:
            it.update(border=self.SEL_C, bg="#172638" if st != QUEDA else "#3A1518")
        return it

    # ---- céu
    def render_sky(self) -> dict:
        W, H = self.app.map_area()
        if H >= W + 40:
            H = W
        plot = {"w": W, "h": H, "sky": True, "noleg": True, "sats": []}
        out = {"tpl": "plot", "title": "Starlink · Céu", "plot": plot}
        nw = self.now()
        if not nw["obs"]:
            plot["msg"] = "Sem posição"
            return out
        if not self.rows:
            plot["msg"] = "A descarregar os dados..." if self.updating else "Sem dados"
            return out
        # todos os que estão acima do horizonte: pontos pequenos pela cor do estado; o comboio escolhido a âmbar
        train = set(self.trains.get(self.sel_train, {}).get("idx", [])) if self.sel_train else set()
        dots = []
        for i, a, e in zip(nw["idx"], nw["az"], nw["el"]):
            ci = 4 if int(i) in train else self.status[int(i)]
            dots += [round(float(a), 1), round(float(e), 1), ci]
        plot["dots"] = dots
        plot["dotc"] = [STATUS[s][1] for s in range(4)] + [TRAIN_C]
        r = self.rows[self.by_id[self.sel]] if self.sel in self.by_id else None
        if r:
            col = TRAIN_C if self.sel_train else STATUS[self.status[self.by_id[self.sel]]][1]
            p = self._pass(r)
            if p:
                try:
                    import numpy as np
                    o = orbit(r)
                    ser = o.at(np.arange(p["rise"], p["set"] + 1, max(5.0, (p["set"] - p["rise"]) / 90)), nw["obs"])
                    plot["path"] = [[round(float(a), 1), round(max(0.0, float(e)), 1)] for a, e in zip(ser["az"], ser["el"])]
                    plot["pathcol"] = col
                except Exception as e:
                    log.debug("starlink: céu: %s", e)
            st = self._state(r)
            short = r[F_NAME].removeprefix("STARLINK-")[:6]
            if st and st["el"] > 0:
                plot["sats"].append([round(st["az"], 1), round(st["el"], 1), 40, short, 1, col])
            elif p:
                plot["msg"] = f"{short} aparece às {hhmm(p['rise'])}"
            out["title"] = f"Starlink · {short} · Céu"
        # legenda: contagens por estado (cantos de baixo)
        cnt = [0] * 5
        for k in range(2, len(dots), 3):
            cnt[dots[k]] += 1
        texts, x0 = [], 6
        lines = [(count_txt(cnt[s], s), STATUS[s][1]) for s in range(4) if cnt[s]]
        if cnt[4]:
            lines.append((f"{cnt[4]} comboio", TRAIN_C))
        for k, (t, c) in enumerate(lines[:3]):
            texts.append([x0, H - 12 - (min(3, len(lines)) - 1 - k) * 20, c, t, "l"])
        for k, (t, c) in enumerate(lines[3:5]):
            texts.append([W - 6, H - 12 - (len(lines[3:5]) - 1 - k) * 20, c, t, "r"])
        plot["texts"] = texts
        if nw["dark"]:
            plot["info"] = [["Ao sol", f"{int(nw['lit'].sum())} (visíveis)", "ok"]]
        return out

    def _state(self, r: list) -> dict | None:
        o = orbit(r)
        res = o.at([time.time()], self.position())
        if not res["ok"][0]:
            return None
        return {k: float(v[0]) for k, v in res.items() if k not in ("t", "ok")}

    def _pass(self, r: list) -> dict | None:
        """Passagem atual ou próxima (24 h, acima de 0°) do escolhido, pelo SGP4; cache até acabar."""
        import numpy as np
        now = time.time()
        t_from = now - 1200
        if self.sel_train in self.trains:
            q = self._train_next(self.trains[self.sel_train])
            if q:
                t_from = max(t_from, q["rise"] - 900)
        c = self._sel_pass
        if c and c[0] == r[F_ID] and (c[2] is None and now - c[1] < 600 or c[2] is not None and c[2]["set"] > now):
            return c[2]
        obs = self.position()
        res = None
        if obs:
            o = orbit(r)
            grid = np.arange(t_from, t_from + 24 * 3600, 30.0)
            el = o.at(grid, obs)["el"]
            up = el > 0
            k = 0
            while k < len(grid):
                if not up[k]:
                    k += 1
                    continue
                j = k
                while j < len(grid) and up[j]:
                    j += 1
                if grid[j - 1] > now:
                    m = k + int(np.argmax(el[k:j]))
                    ends = o.at([grid[k], grid[j - 1]], obs)
                    res = {"rise": float(grid[k]), "set": float(grid[j - 1]), "max": float(el[m]), "tmax": float(grid[m]),
                           "rise_az": float(ends["az"][0]), "set_az": float(ends["az"][1])}
                    break
                k = j
        self._sel_pass = (r[F_ID], now, res)
        return res

    # ---- satélite escolhido
    def render_info(self) -> dict:
        out = {"tpl": "kv", "title": "Starlink · Satélite"}
        if self.sel not in self.by_id:
            out["rows"] = [["Satélite", "nenhum escolhido", "sub"]]
            return out
        i = self.by_id[self.sel]
        r, st = self.rows[i], self.status[i]
        now = time.time()
        name, col = STATUS[st]
        out["title"] = f"Starlink · {r[F_NAME].removeprefix('STARLINK-')}"
        rows = [["Nome", r[F_NAME]], ["Estado", name, col], ["", STATUS_WHY[st], "sub"]]
        age = launch_age(r[F_LAUNCH], now)
        if r[F_LAUNCH]:
            d = "/".join(reversed(r[F_LAUNCH].split("-")))
            rows.append(["Lançado", d + (f" (há {int(age)} d)" if age is not None and age < 400 else "")])
        rows.append(["NORAD", str(r[F_ID]), "sub"])
        rows.append(["COSPAR", r[F_COSPAR], "sub"])
        alt = mean_alt(r[F_MM])
        rows.append(["Órbita", f"{alt:.0f} km · {r[F_INC]:.1f}°".replace(".", ",")])
        v, measured = vrate(r, self.hist)
        if v is not None:
            rows.append(["Vel. vertical", vrate_txt(v, measured).replace("/d", "/dia") +
                         ("" if measured else " (estimada)"), "err" if v < -1 else "ok" if v > 1 else None])
        grp = [k for k, x in enumerate(self.rows) if x[F_COSPAR][:8] == r[F_COSPAR][:8]]
        if grp:
            med = statistics.median(mean_alt(self.rows[k][F_MM]) for k in grp)
            rows.append(["Lançamento", f"{len(grp)} em órbita · mediana {med:.0f} km"])
        if r[F_OPS]:
            rows.append(["Catálogo", {"+": "operacional", "P": "parcialmente operacional", "-": "não operacional",
                                      "B": "de reserva", "S": "suplente"}.get(r[F_OPS], r[F_OPS]), "sub"])
        s = self._state(r)
        if s and "el" in s:
            if s["el"] > 0:
                lit = bool(sunlit(sattrack._obs_ecef(s["lat"], s["lon"], s["alt"])[None, :], sun_ecef(now))[0])
                rows.append(["No céu", f"{compass(s['az'])} {s['az']:.0f}° · elev. {s['el']:.0f}°", "ok"])
                rows.append(["Distância", f"{s['dist']:,.0f} km".replace(",", " ") + (" · ao sol" if lit else " · na sombra")])
                rows.append(["Altitude", f"{s['alt']:.0f} km agora"])
            else:
                rows.append(["Agora", "abaixo do horizonte", "sub"])
        p = self._pass(r)
        if p:
            rows.append(["Passagem", f"{hhmm(max(p['rise'], now))}–{hhmm(p['set'])} · máx {p['max']:.0f}°"])
            if p["rise"] > now:
                rows.append(["Começa", f"em {mins(p['rise'] - now)} · {compass(p['rise_az'])}", "sub"])
        if self.sel_train and self.sel_train in self.trains:
            t = self.trains[self.sel_train]
            q = self._train_next(t)
            rows.append(["Comboio", f"{self.sel_train} · {len(t['idx'])} satélites", TRAIN_C])
            if q:
                rows.append(["Passa", f"{hhmm(q['rise'])}–{hhmm(q['set'])} · máx {q['max']:.0f}° · {q['n']} sat."])
                rows.append(["A olho nu", f"sim, desde {hhmm(q['vis_from'])} ({q['vis_lit']} ao sol)" if q["visible"]
                             else "não (céu claro ou comboio na sombra)", "ok" if q["visible"] else "sub"])
        out["rows"] = [x if x[-1] is not None else x[:-1] for x in rows]
        return out

    # ---- toques
    def on_tap(self, item_id: str):
        if item_id == "upd":
            if self.updating:
                return ("Já a atualizar...", "info")
            if self.rows and time.time() - self.t_data < MIN_GAP:
                return (f"Dados de há {mins(time.time() - self.t_data)}: o CelesTrak só atualiza de 2 em 2 h", "info")
            self.upd_err = ""
            threading.Thread(target=self._update, daemon=True, name="starlink-upd").start()
            return ("A descarregar os dados dos Starlink...", "info")
        if item_id in ("prev", "next"):
            self.list_off = max(0, self.list_off + (self.CUBE_PAGE if item_id == "next" else -self.CUBE_PAGE))
            self.app.show()
            return None
        if item_id == "sky":
            self.app.page[self.node["id"]] = self.P_SKY
            self.app.show()
            return None
        if item_id.startswith("t") and item_id[1:] in self.trains:
            k = item_id[1:]
            tr = self.trains[k]
            idx = tr["idx"]
            p = self._train_next(tr)
            lead = p["top"] if p else idx[len(idx) // 2]   # o que passa mais alto (ou o do meio do comboio)
            self.sel, self.sel_user, self.sel_train, self._sel_pass = self.rows[lead][F_ID], True, k, None
            self.app.page[self.node["id"]] = self.P_SKY
            self.app.show()
            return None
        if item_id.startswith("s") and item_id[1:].isdigit():
            sid = int(item_id[1:])
            if sid in self.by_id:
                self.sel, self.sel_user, self.sel_train, self._sel_pass = sid, True, None, None
                self.app.page[self.node["id"]] = self.P_SKY
                self.app.show()
        return None
