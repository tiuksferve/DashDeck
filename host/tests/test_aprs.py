"""Testes da box APRS: o descodificador (host/aprsparse.py), o arquivo e as páginas (host/aprs.py).

Os valores de referência do Mic-E e das posições comprimidas vêm do decode_aprs do direwolf.
Correm sem o dashd nem rede: /usr/bin/python3 -m pytest host/tests
"""
import queue
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aprs  # noqa: E402
import aprsparse as P  # noqa: E402


def test_uncompressed_course_speed_alt():
    p = P.parse("CT1ABC-9>APDR16,WIDE1-1:=3843.12N/00909.12W>090/045/A=000150 Teste")
    assert p["type"] == "pos" and p["sym"] == "/>"
    assert p["lat"] == pytest.approx(38.718667) and p["lon"] == pytest.approx(-9.152)
    assert p["course"] == 90 and p["speed"] == pytest.approx(83.3, abs=0.1)
    assert p["alt"] == 46 and p["comment"] == "Teste"
    assert P.device(p["dest"]) == "APRSdroid"


def test_compressed():
    p = P.parse("CT1X>APRS:!/5L!!<*e7>7P[")
    assert p["lat"] == pytest.approx(49.5) and p["lon"] == pytest.approx(-72.75, abs=1e-4)
    assert p["course"] == 88 and p["sym"] == "/>"


def test_mice():
    p = P.parse("EA7XYZ-9>SX3P6V,WIDE1-1*:``]l \"Rk/`\"6J}TMD710_\"")
    assert p["lat"] == pytest.approx(38.511) and p["lon"] == pytest.approx(-68.096667, abs=1e-5)
    assert p["speed"] == pytest.approx(74.1, abs=0.2) and p["course"] == 254
    assert p["alt"] == 233 and p["sym"] == "/k" and p["mice"] == "Em viagem"
    assert p["comment"] == "TMD710"


def test_object_item_status():
    o = P.parse("CT1X>APRS:;LEADER   *092345z4903.50N/07201.75W>088/036")
    assert o["type"] == "object" and o["name"] == "LEADER" and not o["killed"]
    i = P.parse("CT1X>APRS:)AID #2!4903.50N/07201.75WA")
    assert i["type"] == "object" and i["name"] == "AID #2"
    s = P.parse("CT1X>APRS:>Na estrada")
    assert s["type"] == "status" and s["status"] == "Na estrada"


def test_messages():
    m = P.parse("CT2XYZ>APRS,WIDE2-1::CT1ABC-9 :Ola tudo bem?{12")
    assert (m["type"], m["to"], m["text"], m["msgno"]) == ("msg", "CT1ABC-9", "Ola tudo bem?", "12")
    a = P.parse("CT1ABC-9>APRS::CT2XYZ   :ack12")
    assert (a["type"], a["to"], a["msgno"]) == ("ack", "CT2XYZ", "12")
    b = P.parse("CT1X>APRS::BLN1     :Reuniao sabado")
    assert b["type"] == "bulletin" and b["msgno"] is None
    t = P.parse("CT1X>APRS::CT1X     :PARM.Bat,Temp")
    assert t["type"] == "telemetry"
    r = P.parse("CT2XYZ>APRS::CT1ABC   :Resposta{AB}12")
    assert r["msgno"] == "AB" and r["text"] == "Resposta"


def test_weather():
    w = P.parse("CT2W>APRS:=3842.50N/00910.20W_270/010g015t064r000p000P000h85b10132Station")
    assert w["type"] == "wx" and "course" not in w
    assert w["wx"]["temp"] == pytest.approx(17.8) and w["wx"]["hum"] == 85 and w["wx"]["press"] == 1013.2
    assert w["wx"]["wind_dir"] == 270 and w["comment"] == "Station"
    pl = P.parse("CT2W>APRS:_10090556c220s004g005t077r000p000P000h50b09900wRSW")
    assert pl["type"] == "wx" and pl["wx"]["temp"] == 25.0 and pl["wx"]["wind_dir"] == 220


def test_third_party_and_via():
    p = P.parse("CT1GATE>APRS,WIDE1-1:}CT2XYZ>APRS,TCPIP,CT1GATE*::CT1ABC   :ola{3")
    assert p["src"] == "CT2XYZ" and p["third_party"] and p["gate"] == "CT1GATE" and p["type"] == "msg"
    assert P.via(P.parse("A>APRS,CQ0PSI-3*,WIDE2-1:>x")) == ("digi", "CQ0PSI-3")
    assert P.via(P.parse("A>APRS,CQ0PSI-3,WIDE1*,WIDE2-1:>x")) == ("digi", "CQ0PSI-3")
    assert P.via(P.parse("A>APRS,WIDE1-1:>x")) == ("direto", "")
    assert P.via(P.parse("A>APRS,TCPIP*,qAC,T2SPAIN:>x")) == ("is", "T2SPAIN")


def test_bad_lines():
    assert P.parse("lixo") is None
    assert P.parse("A>APRS:!9999.99N/99999.99W>")["type"] == "invalid"
    assert P.parse("A>B:`x")["type"] == "invalid"


# ------------------------------------------------------------------ arquivo
@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(aprs, "STATE", tmp_path / "state.json")
    return aprs.AprsStore()


def test_store_dedupe_and_rf_upgrade(store):
    raw = "CT1ABC-9>APDR16,WIDE1-1:=3843.12N/00909.12W>090/045"
    store.ingest(raw.replace("WIDE1-1", "WIDE1-1,qAR,CT1GATE"), "is", 100)
    store.ingest(raw, "rf", 105)                      # o mesmo pacote, agora por rádio
    st = store.stations["CT1ABC-9"]
    assert st["n"] == 1 and st["rf_via"] == "direto" and st["rf_t"] == 105 and st["igate"] == "CT1GATE"


def test_store_tracks_messages_ack(store):
    for i in range(3):
        store.ingest(f"CT1ABC-9>APDR16:=384{3 + i}.12N/00909.12W>090/045", "is", 100 + i * 60)
    assert len(store.tracks.get("CT1ABC-9")) == 3
    store.ingest("CT1FIX>APRS:=3843.12N/00909.12W-", "is", 100)
    store.ingest("CT1FIX>APRS:=3843.12N/00909.12W-", "is", 900)
    assert len(store.tracks.get("CT1FIX")) == 1        # parado: um só ponto
    store.ingest("CT2XYZ>APRS::CT1ABC-9 :Ola{12", "rf", 200)
    store.ingest("CT2XYZ>APRS::CT1ABC-9 :Ola{12", "is", 260)   # repetição: a mesma mensagem
    store.ingest("CT1ABC-9>APRS::CT2XYZ   :ack12", "is", 270)
    assert len(store.msgs) == 1 and store.msgs[0]["n"] == 2 and store.msgs[0]["acked"] == "ack"
    assert store.msgs[0]["rf"]


def test_store_persists(store, tmp_path):
    store.ingest("CT1ABC-9>APDR16:=3843.12N/00909.12W>090/045", "is")
    store.ingest("CT2XYZ>APRS::CT1ABC-9 :Ola{12", "is")
    store.save()
    again = aprs.AprsStore()
    assert "CT1ABC-9" in again.stations and again.msgs[0]["text"] == "Ola"
    assert again.tracks.get("CT1ABC-9")


# ------------------------------------------------------------------ páginas
class FakeIs:
    enabled, state, server, host, range_km, error = True, "ligada", "T2TEST", "x", 150, ""
    tx, login = False, ""

    def can_send(self):
        return False, "sem envio"


class FakeApp:
    def __init__(self):
        self.cfg = {"menu": []}
        self.events = queue.Queue()
        self.page = {}
        self.session = type("S", (), {"kind": "deck3"})()
        self.shown = 0
        self.stack = []

    def show(self):
        self.shown += 1

    def run_bg(self, fn):
        pass

    def service_groups(self):
        return {}

    def map_area(self):
        return (468, 400)

    def canvas_area(self):
        return (468, 400)

    def node(self):
        return self.stack[-1] if self.stack else {"type": "provider"}


@pytest.fixture
def prov(store, monkeypatch):
    monkeypatch.setattr(aprs, "_shared", {"store": store, "isc": FakeIs()})
    p = aprs.AprsProvider({"id": "aprs", "label": "APRS", "lat": 38.7, "lon": -9.1, "map": False}, FakeApp())
    monkeypatch.setattr(p, "active", lambda: False)
    monkeypatch.setattr(p, "_start_confirm", lambda: "")
    now = time.time()
    store.ingest("CT1ABC-9>APDR16,WIDE1-1:=3843.12N/00909.12W>090/045", "rf", now - 120)
    store.ingest("CT1ABC-9>APDR16,WIDE1-1:=3844.12N/00909.12W>090/045", "rf", now - 60)
    store.ingest("CT2W>APRS,TCPIP*,qAC,T2X:=3842.50N/00910.20W_270/010t064h85b10132", "is", now - 30)
    store.ingest("CT2XYZ>APRS,TCPIP*,qAC,T2X::CT1ABC-9 :Ola{12", "is", now - 10)
    return p


def test_pages_render(prov):
    assert prov.pages() == 5
    ctrl = prov.render(0)
    ids = [i["id"] for i in ctrl["items"]]
    assert ids[:2] == ["is", "wait"] and "f:144.8000" in ids and "go_msg" in ids
    lst = prov.render(1)
    calls = [i["label"] for i in lst["items"][1:]]
    assert calls == ["CT2W", "CT1ABC-9"]
    assert lst["items"][2]["color"] == aprs.GREEN                       # ouvida por rádio, direto
    assert "Carro" in lst["items"][2]["sub"] and "km/h" in lst["items"][2]["sub"]
    m = prov.render(2)
    assert m["tpl"] == "plot" and len(m["plot"]["pts"]) == 2 and m["plot"].get("tracks")
    msgs = prov.render(3)
    assert msgs["items"][0]["label"] == "CT2XYZ → CT1ABC-9" and msgs["items"][0]["sub"] == "Ola"
    pk = prov.render(4)
    assert len(pk["items"]) == 4
    assert prov.summary().startswith("2 estações")


def test_filter_detail_conversation(prov):
    prov.on_tap("filt")                                  # em movimento
    assert [i["label"] for i in prov.render(1)["items"][1:]] == ["CT1ABC-9"]
    d = prov.on_tap("CT1ABC-9")
    assert d["dynamic"] == "sta" and d["tpl"] == "kv"
    rows = dict((r[0], r[1]) for r in d["rows"])
    assert rows["Via"] == "RF direto" and rows["Tipo"] == "Carro" and "Trajeto" in rows
    assert [b["id"] for b in d["buttons"]] == ["follow:CT1ABC-9", "conv:CT1ABC-9"]
    c = prov.on_button("conv:CT1ABC-9")
    assert c["dynamic"] == "conv" and c["items"][0]["sub"] == "Ola"
    prov.render(3)
    c2 = prov.on_tap("msg:0")
    assert c2["label"] == "CT2XYZ · CT1ABC-9"


# ------------------------------------------------------------------ envio (socket falso: nada sai para a rede)
class FakeSock:
    def __init__(self):
        self.lines = []

    def sendall(self, b):
        self.lines.append(b.decode().strip())


def test_passcode_and_ascii():
    assert aprs.passcode("N0CALL") == 13023 and aprs.passcode("n0call-9") == 13023
    assert aprs.ascii_text("Olá, está tudo bem? {x} | ~") == "Ola, esta tudo bem? x}"
    assert len(aprs.ascii_text("a" * 100)) == 67


@pytest.fixture
def isc(store):
    c = aprs.IsClient(store, {"callsign": "CT9ZZZ", "tx": True}, lambda: (38.7, -9.1))
    c._sock, c.state, c.verified = FakeSock(), "ligada", True
    return c


def test_send_retry_ack(isc, store, monkeypatch):
    ok, _ = isc.send_msg("ct1abc-9", "Olá")
    assert ok and isc._sock.lines == ["CT9ZZZ>APZDDK,TCPIP*::CT1ABC-9 :Ola{1"]
    isc.pump()
    assert len(isc._sock.lines) == 1                         # a 2.ª tentativa só aos 30 s
    m = store.msgs[-1]
    m["t"] -= 31
    isc.pump()
    assert len(isc._sock.lines) == 2 and m["tries"] == 2
    store.ingest("CT1ABC-9>APRS,TCPIP*,qAC,T2X::CT9ZZZ   :ack1", "is")
    m["t"] -= 100
    isc.pump()
    assert m["acked"] == "ack" and len(isc._sock.lines) == 2


def test_auto_ack_only_for_me(isc, store):
    for raw in ("CT1ABC-9>APRS,TCPIP*,qAC,T2X::CT9ZZZ   :ola{7", "CT1ABC-9>APRS,TCPIP*,qAC,T2X::CT9ZZZ   :ola{7",
                "CT1ABC-9>APRS,TCPIP*,qAC,T2X::CT2OTHER :ola{8", "CT1ABC-9>APRS,TCPIP*,qAC,T2X::CT9ZZZ   :sem numero"):
        isc._auto_ack(store.ingest(raw, "is"))
    assert isc._sock.lines == ["CT9ZZZ>APZDDK,TCPIP*::CT1ABC-9 :ack7"]   # a repetição dentro de 15 s não volta


def test_no_send_without_tx(store):
    c = aprs.IsClient(store, {"callsign": "CT9ZZZ"}, lambda: None)
    c._sock, c.state, c.verified = FakeSock(), "ligada", True
    assert c.send_msg("CT1ABC", "x") == (False, "Envio desligado (tx = true em ~/.config/dashd/aprs.toml)")
    c._auto_ack(store.ingest("CT1ABC>APRS::CT9ZZZ   :ola{7", "is"))
    assert c._sock.lines == []


def test_write_flow_and_shapes(prov, isc, monkeypatch):
    prov.isc = isc
    w = prov.on_button("write:CT1ABC-9")
    assert w["dynamic"] == "write" and w["to"] == "Para: CT1ABC-9" and w["max"] == 67
    prov.app.stack = [{"type": "provider"}, {"type": "detail", **w}]
    pick = prov.on_tap("dest")
    assert pick["items"][0]["id"] == "call" and any(i["id"] == "to:CT2XYZ" for i in pick["items"])
    prov.app.stack.append({"type": "detail", **pick})
    call = prov.on_tap("call")
    prov.app.stack.append({"type": "detail", **call})
    assert prov.on_input("ct2xyz")[0] == "back" and prov.dest == "CT2XYZ"
    assert [n.get("dynamic") for n in prov.app.stack] == [None, "write", "call"]   # o seletor saiu
    prov.app.stack.pop()
    assert prov.on_input("Bom dia")[0] == "back"
    assert isc._sock.lines[-1] == "CT9ZZZ>APZDDK,TCPIP*::CT2XYZ   :Bom dia{1"
    assert prov.render(3)["items"][0]["id"] == "new"
    prov.load(force=True)
    prov._eff_zoom = 13
    shapes = {t["id"]: prov.shape(t) for t in prov.targets}
    assert shapes == {"CT1ABC-9": "car", "CT2W": "wx"}


def test_user_unit_never_dashd(monkeypatch, tmp_path):
    import providers
    cg = tmp_path / "cg"
    cg.write_text("0::/user.slice/user-1000.slice/user@1000.service/app.slice/dashd.service\n")
    real = providers.Path
    monkeypatch.setattr(providers, "Path", lambda p: cg if str(p).startswith("/proc/") else real(p))
    assert providers.user_unit(123) == ""
    cg.write_text("0::/user.slice/user-1000.slice/user@1000.service/app.slice/dashd-sonde.service\n")
    assert providers.user_unit(123) == "dashd-sonde.service"
