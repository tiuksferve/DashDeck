"""Testes da escolha dos satélites do Tracker (host/sattrack.py: build_db, sat_name).

Correm sem o dashd nem rede: /usr/bin/python3 -m pytest host/tests
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sattrack  # noqa: E402

L1 = "1 07530U 74089B   26341.30587021 -.00000029  00000+0  10616-3 0  9993"
L2 = "2 07530 101.9854 356.3247 0012332 160.1031 270.0925 12.53700933382212"
NOW = time.mktime(time.strptime("2026", "%Y")) + 341 * 86400   # um dia depois da época do TLE


def tx(n, f, mode="FM", ty="Transmitter", service="Amateur", desc="", alive=True, status="active"):
    return {"norad_cat_id": n, "downlink_low": f, "mode": mode, "type": ty, "service": service,
            "description": desc, "alive": alive, "status": status}


def sat(n, name, names="", status="in orbit"):
    return {"norad_cat_id": n, "name": name, "names": names, "status": status}


def build(txs, sats, now=NOW):
    tles = {s["norad_cat_id"]: (s["name"], L1, L2) for s in sats}
    return {s["id"]: s for s in sattrack.build_db(tles, txs, {s["norad_cat_id"]: s for s in sats}, {}, now)}


def test_unknown_service_in_ham_band_counts():
    # o SO-50 e o FO-29 têm o serviço "Unknown" no SatNOGS
    out = build([tx(1, 436.795e6, "FM", "Transceiver", "Unknown"),
                 tx(2, 435.800e6, "USB", "Transponder", "Unknown")],
                [sat(1, "SAUDISAT 1C", "SO-50"), sat(2, "JAS-2", "FO-29")])
    assert set(out) == {1, 2}
    assert out[1]["name"] == "SO-50 SAUDISAT 1C" and out[1]["cat"] == 1
    assert out[2]["tx"][0]["what"] == "Transponder linear SSB/CW"


def test_unknown_service_outside_ham_band_is_dropped():
    out = build([tx(1, 137.1e6, "APT", service="Unknown"), tx(2, 400.5e6, "CW", service="Unknown")],
                [sat(1, "NOAA X"), sat(2, "OTHER")])
    assert out == {}


def test_other_services_are_dropped_even_in_ham_band():
    out = build([tx(1, 435.5e6, "CW", service="Space Operation")], [sat(1, "X")])
    assert out == {}


def test_station_keeps_only_ham_band():
    out = build([tx(25544, 145.800e6, "FM", service="Unknown", desc="crew voice"),
                 tx(25544, 2265e6, "FM", service="Space Operation"),
                 tx(25544, 400e6, "FM", service="Space Operation")],
                [sat(25544, "ISS", "ZARYA, RS0ISS")])
    assert out[25544]["name"] == "ISS" and out[25544]["cat"] == 0
    assert [t["f"] for t in out[25544]["tx"]] == [145.800e6]


def test_dead_or_reentered_are_dropped():
    out = build([tx(1, 435.5e6, "CW", alive=False), tx(2, 435.5e6, "CW", status="inactive"), tx(3, 435.5e6, "CW")],
                [sat(1, "A"), sat(2, "B"), sat(3, "C", status="re-entered")])
    assert out == {}


def test_stale_tle_is_dropped():
    out = build([tx(1, 435.5e6, "CW")], [sat(1, "A")], now=NOW + 40 * 86400)
    assert out == {}


def test_sat_name_oscar():
    assert sattrack.sat_name(43017, {"name": "FOX-1B", "names": "AO-91, RADFXSAT"}, "") == "AO-91 FOX-1B"
    assert sattrack.sat_name(44881, {"name": "CAS-6 (TO-108)", "names": "TO-108"}, "") == "CAS-6 (TO-108)"
    assert sattrack.sat_name(1, {"name": "LILACSAT 2", "names": "CAS-3H, XW-2H"}, "") == "LILACSAT 2"
    assert sattrack.sat_name(25544, {"name": "ISS", "names": "ZARYA"}, "") == "ISS"
    assert len(sattrack.sat_name(1, {"name": "CUTE-1.7+APD II", "names": "CO-65"}, "")) == 20
