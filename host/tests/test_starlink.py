"""Testes da box Starlink (host/starlink.py): dados, estado estimado, órbitas em vetor e comboios.

Correm sem o dashd nem rede: /usr/bin/python3 -m pytest host/tests
"""
import calendar
import copy
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import starlink as S  # noqa: E402

GP = [
    {"OBJECT_NAME": "STARLINK-1008", "OBJECT_ID": "2019-074B", "EPOCH": "2026-12-09T11:25:01.257600",
     "MEAN_MOTION": 15.72800722, "ECCENTRICITY": 0.0003896, "INCLINATION": 53.1447, "RA_OF_ASC_NODE": 293.2771,
     "ARG_OF_PERICENTER": 76.8321, "MEAN_ANOMALY": 283.3132, "NORAD_CAT_ID": 44714, "BSTAR": 0.0012133,
     "MEAN_MOTION_DOT": 0.00170277},
    {"OBJECT_NAME": "STARLINK-5382", "OBJECT_ID": "2022-177A", "EPOCH": "2026-12-09T10:16:57.601344",
     "MEAN_MOTION": 15.2757582, "ECCENTRICITY": 7.98e-05, "INCLINATION": 43.0044, "RA_OF_ASC_NODE": 24.2719,
     "ARG_OF_PERICENTER": 297.8043, "MEAN_ANOMALY": 62.2727, "NORAD_CAT_ID": 54820, "BSTAR": -1.1842e-05,
     "MEAN_MOTION_DOT": -5.88e-06},
]
SATCAT = [
    {"NORAD_CAT_ID": 44714, "LAUNCH_DATE": "2019-11-11", "OPS_STATUS_CODE": "P", "DECAY_DATE": ""},
    {"NORAD_CAT_ID": 54820, "LAUNCH_DATE": "2022-10-27", "OPS_STATUS_CODE": "+", "DECAY_DATE": ""},
]
T0 = calendar.timegm(time.strptime("2026-12-09 12:00", "%Y-%m-%d %H:%M"))
LISBOA = (38.7, -9.1)


def rows():
    return S.build_rows(GP, SATCAT)


def test_build_rows_and_decayed():
    r = rows()
    assert [x[S.F_ID] for x in r] == [44714, 54820]
    assert r[0][S.F_OPS] == "P" and r[1][S.F_LAUNCH] == "2022-10-27"
    assert abs(r[0][S.F_EPOCH] - calendar.timegm(time.strptime("2026-12-09 11:25:01", "%Y-%m-%d %H:%M:%S")) - 0.2576) < 1e-3
    sc = [dict(SATCAT[0], DECAY_DATE="2026-12-01"), SATCAT[1]]
    assert [x[S.F_ID] for x in S.build_rows(GP, sc)] == [54820]


def test_mean_alt():
    assert 340 < S.mean_alt(15.728) < 360
    assert 470 < S.mean_alt(15.2757) < 490


def mk(n, alt_mm, launch, cospar, ops="+"):
    r = list(rows()[1])
    r[S.F_ID], r[S.F_MM], r[S.F_LAUNCH], r[S.F_COSPAR], r[S.F_OPS] = n, alt_mm, launch, cospar, ops
    return r


def test_classify():
    old, new = "2023-01-01", time.strftime("%Y-%m-%d", time.gmtime(T0 - 10 * 86400))
    rs = [mk(1, 15.2757, old, "2023-001A"), mk(2, 15.2757, old, "2023-001B"), mk(3, 15.2757, old, "2023-001C"),
          mk(4, 15.75, old, "2023-001D"),                 # ~340 km, muito abaixo dos outros do lançamento
          mk(5, 16.1, old, "2023-001E"),                  # abaixo de 300 km
          mk(6, 15.2757, old, "2023-001F", ops="P"),      # não operacional no catálogo
          mk(7, 15.72, new, "2026-999A"), mk(8, 15.72, new, "2026-999B")]   # lançados há 10 dias, ~345 km
    st = S.classify(rs, {}, T0)
    assert st == [S.USO, S.USO, S.USO, S.QUEDA, S.QUEDA, S.INATIVO, S.SUBIR, S.SUBIR]
    # pela história: a descer 3 km/dia
    hist = {"2": [[T0 - 3 * 86400, 480.0], [T0, 471.0]]}
    assert S.classify(rs, hist, T0)[1] == S.QUEDA


def test_hist_and_trend():
    r = rows()
    h = S.update_hist({}, r)
    assert len(h["44714"]) == 1 and S.trend(h["44714"]) is None
    assert S.update_hist(h, r) == h                       # a mesma época: não junta
    later = copy.deepcopy(r)
    later[0][S.F_EPOCH] += 2 * 86400
    later[0][S.F_MM] = 15.80                              # desceu
    h2 = S.update_hist(h, later)
    assert len(h2["44714"]) == 2 and S.trend(h2["44714"]) < -1
    many = {"1": [[k * 86400, 400.0] for k in range(15)]}
    assert len(S.update_hist(many, [mk(1, 15.5, "", "")])["1"]) == S.HIST_N


def test_fleet_matches_sgp4():
    r = rows()
    f = S.Fleet(r)
    for dt in (0, 6 * 3600, 30 * 3600):
        xyz = f.ecef(T0 + dt)
        for i, row in enumerate(r):
            o = S.orbit(row)
            res = o.at([T0 + dt])
            # posição ECEF do SGP4 completo pela latitude, longitude e altitude
            la, lo, h = np.radians(res["lat"][0]), np.radians(res["lon"][0]), res["alt"][0]
            ref = S.sattrack._obs_ecef(np.degrees(la), np.degrees(lo), h)
            assert np.linalg.norm(xyz[i] - ref) < 60, (row[S.F_NAME], dt, np.linalg.norm(xyz[i] - ref))


def test_look_and_sun():
    # o Sol ao meio-dia solar em Lisboa em dezembro: ~28°; à meia-noite bem abaixo do horizonte
    noon = calendar.timegm(time.strptime("2026-12-09 12:36", "%Y-%m-%d %H:%M"))
    assert 25 < S.sun_el(noon, LISBOA)[0] < 31
    assert S.sun_el(noon + 12 * 3600, LISBOA)[0] < -60
    # um ponto mesmo por cima do observador
    up = S.sattrack._obs_ecef(*LISBOA, 500.0)
    az, el, dist = S.look(up[None, :], LISBOA)
    assert el[0] > 89.9 and abs(dist[0] - 500) < 1
    # ao sol: do lado do Sol sim; atrás da Terra, perto dela, não
    sun = S.sun_ecef(noon)[0]
    assert S.sunlit((sun * 7000)[None, :], sun)[0]
    assert not S.sunlit((-sun * 6900)[None, :], sun)[0]


def train(n=20, step=0.4, launch=None):
    base = rows()[0]
    out = []
    for k in range(n):
        r = list(base)
        r[S.F_ID], r[S.F_COSPAR] = 900000 + k, f"2026-999{chr(65 + k)}"
        r[S.F_LAUNCH] = launch or time.strftime("%Y-%m-%d", time.gmtime(T0 - 3 * 86400))
        r[S.F_MA] = (base[S.F_MA] + step * k) % 360
        out.append(r)
    return out


def test_train_core():
    tr = train()
    f = S.Fleet(tr)
    assert len(S.train_core(f, list(range(20)), T0)) == 20
    spread = train(step=18)                               # 20 satélites a 18° uns dos outros: espalhados
    assert S.train_core(S.Fleet(spread), list(range(20)), T0) == []


def test_train_passes():
    tr = train()
    f = S.Fleet(tr)
    ps = S.train_passes(f, np.arange(20), LISBOA, T0, hours=72)
    assert ps
    for p in ps:
        assert p["rise"] <= p["tmax"] <= p["set"] and p["max"] >= 10 and 1 <= p["n"] <= 20 and 0 <= p["top"] < 20
        if p["visible"]:   # a olho nu: Sol abaixo de -6° aqui e algum ao sol
            assert S.sun_el(p["vis_from"], LISBOA)[0] < -6 and p["vis_lit"] > 0
    assert any(p["visible"] for p in ps)                  # numa órbita de 53° há passagens ao anoitecer em 3 dias


def test_vrate():
    r = mk(1, 15.5, "2020-01-01", "2020-001A")
    r[S.F_MMDOT] = 0.0005                                 # ndot/2 > 0: o movimento médio cresce, a órbita desce
    v, measured = S.vrate(r, {})
    assert not measured and -1 < v < 0
    r[S.F_MMDOT] = 0.5                                    # ajuste sem sentido: não se mostra
    assert S.vrate(r, {}) == (None, False)
    h = {"1": [[T0 - 2 * 86400, 500.0], [T0, 496.0]]}     # história: -2 km/dia, medida
    assert S.vrate(r, h) == (-2.0, True)
    assert S.vrate_txt(-2.0, True) == "↓2,0 km/d"
    assert S.vrate_txt(-0.093, False) == "↓~93 m/d"
    assert S.vrate_txt(1.5, True) == "↑1,5 km/d" and S.vrate_txt(None, False) == ""


def test_height():
    assert abs(S.height(np.array([S.RE + 550.0, 0, 0])) - 550) < 0.01
    polo = S.RE * (1 - 1 / 298.257223563)                 # raio polar
    assert abs(S.height(np.array([0, 0, polo + 550.0])) - 550) < 0.1
