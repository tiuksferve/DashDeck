"""Descodificador de pacotes APRS em texto TNC2 ("ORIGEM>DESTINO,CAMINHO:info"), sem dependências.

Cobre o que se ouve na prática: posições normais e comprimidas (com rumo, velocidade e altitude), Mic-E (os
rádios Kenwood e Yaesu dos carros), objetos e itens, mensagens (com ack/rej, boletins), estado, meteorologia
(com e sem posição), terceiros (pacotes do APRS-IS repetidos em RF) e telemetria (só identificada).

parse(line) devolve um dict ou None se a linha não é um pacote. Unidades: graus, km/h, metros, °C, hPa, mm.
"""
from __future__ import annotations

import re

KT_KMH, FT_M, MPH_KMH = 1.852, 0.3048, 1.609344

HEADER = re.compile(r"^([A-Za-z0-9-]{1,9})>([^,:]+)((?:,[^,:]+)*):(.*)$", re.S)

# nomes dos símbolos mais comuns (tabela primária "/"; os da alternativa "\" com o mesmo código são parecidos)
SYMBOLS = {
    "!": "Polícia", "#": "Digipeater", "$": "Telefone", "%": "DX cluster", "&": "Gateway HF", "'": "Avioneta",
    "(": "Satélite", "*": "Mota de neve", "+": "Cruz Vermelha", ",": "Escuteiros", "-": "Casa", ".": "X",
    "/": "Ponto", "0": "Círculo", ";": "Acampamento", "<": "Mota", "=": "Comboio", ">": "Carro", "?": "Servidor",
    "@": "Furacão", "A": "Posto médico", "B": "BBS", "C": "Canoa", "E": "Olho", "F": "Trator", "G": "Grelha",
    "H": "Hotel", "I": "TCP/IP", "K": "Escola", "L": "Portátil", "M": "Mac", "N": "NTS", "O": "Balão",
    "P": "Polícia", "R": "Autocaravana", "S": "Vaivém", "T": "SSTV", "U": "Autocarro", "V": "ATV",
    "W": "Serviço meteo", "X": "Helicóptero", "Y": "Veleiro", "Z": "Windows", "[": "Pessoa", "\\": "DF",
    "]": "Correio", "^": "Avião", "_": "Estação meteo", "`": "Antena", "a": "Ambulância", "b": "Bicicleta",
    "c": "Posto de comando", "d": "Bombeiros", "e": "Cavalo", "f": "Carro de bombeiros", "g": "Planador",
    "h": "Hospital", "i": "IOTA", "j": "Jipe", "k": "Camião", "l": "Portátil", "m": "Repetidor",
    "n": "Nó", "o": "Centro de operações", "p": "Cão", "q": "Grelha", "r": "Repetidor", "s": "Barco",
    "t": "Paragem de camiões", "u": "Camião", "v": "Carrinha", "w": "Água", "x": "X Windows", "y": "Casa com antena",
    "z": "Abrigo",
}
ALT_SYMBOLS = {"#": "Digipeater", "&": "Gateway", "-": "Casa", ">": "Carro", "_": "Estação meteo", "a": "ARES",
               "k": "Veículo", "u": "Camião", "v": "Carrinha", "s": "Barco", "O": "Balão", "^": "Avião",
               "n": "Triângulo", "0": "Círculo", "`": "Antena", "j": "Jipe", "W": "Serviço meteo", "L": "Farol",
               "r": "Restaurante", "h": "Loja", "z": "Abrigo", "'": "Acidente de avião", "y": "Ponto vermelho"}
# símbolos de quem se mexe (para o mapa: rumo, etiqueta e trajeto)
MOBILE = set("'<=>CFORSUXY[^abefgjkpsuv") | {"\\>", "\\k", "\\u", "\\v", "\\s", "\\j", "\\^", "\\O"}

# aparelho pelo destino (tocall); só os mais comuns, por prefixo
TOCALLS = [("APDR", "APRSdroid"), ("APK0", "Kenwood TH-D7"), ("APK1", "Kenwood TM-D700"), ("APK003", "Kenwood TH-D72"),
           ("APK004", "Kenwood TH-D74"), ("APK005", "Kenwood TH-D75"), ("APY", "Yaesu"), ("APDW", "Dire Wolf"),
           ("APMI", "SARTrack"), ("APLRG", "LoRa APRS iGate"), ("APLRT", "LoRa APRS tracker"), ("APLT", "LoRa APRS tracker"),
           ("APLG", "LoRa APRS iGate"), ("APLC", "LoRa APRS"), ("APRX", "aprx"), ("APMG", "PiGate"), ("APAT", "Anytone"),
           ("APOT", "OpenTracker"), ("APN", "Digipeater"), ("APU2", "UI-View"), ("APWW", "APRSIS32"), ("APX", "Xastir"),
           ("APJ", "JavAPRS"), ("APRS", "APRS"), ("APE", "Telemetria"), ("APBM", "BrandMeister"), ("APDG", "D-STAR"),
           ("APDPRS", "D-PRS"), ("APTT4", "TinyTrak4"), ("APTW", "WXTrak"), ("APIN", "PinPoint"), ("APHRM", "HAM radio"),
           ("APMT", "MicroTrak"), ("APOSB", "OpenSPOT"), ("APLM", "LoRa APRS"), ("APZMDM", "Kantronics"),
           ("APTPN", "TinyPacket"), ("APSK", "QtSoundModem"), ("APGO", "APRS-Go"), ("APNW", "Nino TNC"),
           ("APESP", "ESP32 APRS"), ("APIC", "iGate"), ("APSTM", "STM32 tracker"), ("APP6", "APRSphone"),
           ("APFII", "aprs.fi app"), ("APWEE", "WeeWX"), ("APCLWX", "Weather station")]

MICE_MSG = {7: "Fora de serviço", 6: "Em viagem", 5: "Em serviço", 4: "A regressar", 3: "Comprometido",
            2: "Especial", 1: "Prioridade", 0: "Emergência"}


def device(tocall: str) -> str:
    best = ""
    for p, n in TOCALLS:
        if tocall.startswith(p) and len(p) > len(best):
            best, name = p, n
    return name if best else ""


def symbol_name(table: str, code: str) -> str:
    if table == "/":
        return SYMBOLS.get(code, "")
    return ALT_SYMBOLS.get(code, SYMBOLS.get(code, ""))


def is_mobile(table: str, code: str) -> bool:
    return (code in MOBILE) if table == "/" else (f"\\{code}" in MOBILE)


def b91(s: str) -> int:
    v = 0
    for c in s:
        v = v * 91 + ord(c) - 33
    return v


def _unescape(s: str) -> str:
    """O direwolf mostra os bytes não imprimíveis como <0xNN>."""
    return re.sub(r"<0x([0-9a-fA-F]{2})>", lambda m: chr(int(m.group(1), 16)), s)


# ------------------------------------------------------------------ posição
UNCOMP = re.compile(r"^(\d{2})([\d ]{2})\.([\d ]{2})([NnSs])(.)(\d{3})([\d ]{2})\.([\d ]{2})([EeWw])(.)")


def _num(s: str) -> int:
    return int(s.replace(" ", "0") or 0)


def parse_position(s: str) -> tuple[dict, str] | None:
    """Posição no início de s (normal ou comprimida). Devolve (campos, resto) ou None."""
    m = UNCOMP.match(s)
    if m:
        la = int(m.group(1)) + float(f"{_num(m.group(2))}.{_num(m.group(3)):02d}") / 60
        lo = int(m.group(6)) + float(f"{_num(m.group(7))}.{_num(m.group(8)):02d}") / 60
        if m.group(4) in "Ss":
            la = -la
        if m.group(9) in "Ww":
            lo = -lo
        if not (-90 <= la <= 90 and -180 <= lo <= 180):
            return None
        amb = m.group(2).count(" ") + m.group(3).count(" ")
        d = {"lat": round(la, 6), "lon": round(lo, 6), "sym": m.group(5) + m.group(10)}
        if amb:
            d["ambiguity"] = amb
        rest = s[m.end():]
        cs = re.match(r"^(\d{3})/(\d{3})", rest)
        if cs and d["sym"][1] != "_":
            c, v = int(cs.group(1)), int(cs.group(2))
            if 0 < c <= 360:
                d["course"] = c % 360
            d["speed"] = round(v * KT_KMH, 1)
            rest = rest[7:]
        elif re.match(r"^PHG\d{4}", rest):
            d["phg"] = rest[3:7]
            rest = rest[7:]
        elif re.match(r"^RNG\d{4}", rest):
            d["range_km"] = round(int(rest[3:7]) * MPH_KMH, 1)
            rest = rest[7:]
        return d, rest
    if len(s) >= 13 and (s[0] in "/\\" or s[0].isupper() or "a" <= s[0] <= "j"):
        body = s[1:9]
        if all(33 <= ord(c) <= 123 for c in body):
            la = 90 - b91(s[1:5]) / 380926
            lo = -180 + b91(s[5:9]) / 190463
            if not (-90 <= la <= 90 and -180 <= lo <= 180):
                return None
            table = s[0] if s[0] in "/\\" or s[0].isupper() else str(ord(s[0]) - ord("a"))
            d = {"lat": round(la, 6), "lon": round(lo, 6), "sym": table + s[9]}
            c, sp, t = s[10], s[11], s[12]
            if c != " ":
                ti = ord(t) - 33
                if (ti & 0x18) == 0x10:
                    d["alt"] = round(1.002 ** b91(c + sp) * FT_M)
                elif c == "{":
                    d["range_km"] = round(2 * 1.08 ** (ord(sp) - 33) * MPH_KMH, 1)
                elif "!" <= c <= "z":
                    crs = (ord(c) - 33) * 4
                    if crs:
                        d["course"] = crs % 360
                    d["speed"] = round((1.08 ** (ord(sp) - 33) - 1) * KT_KMH, 1)
            return d, s[13:]
    return None


def _altitude(rest: str, d: dict) -> str:
    m = re.search(r"/A=(-?\d{5,6})", rest)
    if m:
        d.setdefault("alt", round(int(m.group(1)) * FT_M))
        rest = rest[:m.start()] + rest[m.end():]
    return rest


# ------------------------------------------------------------------ meteorologia
def parse_wx(s: str, d: dict) -> None:
    w = {}
    m = re.match(r"^(\d{3}|\.{3}| {3})/(\d{3}|\.{3}| {3})", s)
    if m:
        if m.group(1).isdigit():
            w["wind_dir"] = int(m.group(1)) % 360
        if m.group(2).isdigit():
            w["wind"] = round(int(m.group(2)) * MPH_KMH)
        s = s[7:]
    for k, v in re.findall(r"([cstgrpPhbL])(-?\d{1,5})", s):
        try:
            n = int(v)
        except ValueError:
            continue
        if k == "c":
            w["wind_dir"] = n % 360
        elif k == "s":
            w["wind"] = round(n * MPH_KMH)
        elif k == "g":
            w["gust"] = round(n * MPH_KMH)
        elif k == "t":
            w["temp"] = round((n - 32) * 5 / 9, 1)
        elif k == "r":
            w["rain_1h"] = round(n * 0.254, 1)
        elif k == "p":
            w["rain_24h"] = round(n * 0.254, 1)
        elif k == "P":
            w["rain_day"] = round(n * 0.254, 1)
        elif k == "h":
            w["hum"] = 100 if n == 0 else n
        elif k == "b":
            w["press"] = round(n / 10, 1)
    if w:
        d["wx"] = w


# ------------------------------------------------------------------ Mic-E
def parse_mice(dest: str, info: str) -> dict | None:
    dest = dest.split("-")[0]
    if len(dest) < 6 or len(info) < 9:
        return None
    digits, bits = [], []
    for c in dest[:6]:
        if "0" <= c <= "9":
            digits.append(c); bits.append(0)
        elif "A" <= c <= "J":
            digits.append(str(ord(c) - 65)); bits.append(2)
        elif "P" <= c <= "Y":
            digits.append(str(ord(c) - 80)); bits.append(1)
        elif c == "K":
            digits.append("0"); bits.append(2)
        elif c == "L":
            digits.append("0"); bits.append(0)
        elif c == "Z":
            digits.append("0"); bits.append(1)
        else:
            return None
    la = int("".join(digits[0:2])) + float("".join(digits[2:4]) + "." + "".join(digits[4:6])) / 60
    north, off100, west = (dest[3] >= "P"), (dest[4] >= "P"), (dest[5] >= "P")
    if not north:
        la = -la
    b = [ord(c) - 28 for c in info[1:7]]
    lo = b[0] + (100 if off100 else 0)
    if 180 <= lo <= 189:
        lo -= 80
    elif 190 <= lo <= 199:
        lo -= 190
    mn = b[1] - 60 if b[1] >= 60 else b[1]
    lo = lo + (mn + b[2] / 100) / 60
    if west:
        lo = -lo
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None
    spd = b[3] * 10 + b[4] // 10
    if spd >= 800:
        spd -= 800
    crs = (b[4] % 10) * 100 + b[5]
    if crs >= 400:
        crs -= 400
    d = {"lat": round(la, 6), "lon": round(lo, 6), "sym": info[8] + info[7], "speed": round(spd * KT_KMH, 1)}
    if 0 < crs <= 360:
        d["course"] = crs % 360
    if all(x == 1 for x in bits[:3]) or all(x != 2 for x in bits[:3]):
        d["mice"] = MICE_MSG[sum((1 if x else 0) << (2 - i) for i, x in enumerate(bits[:3]))]
    rest = info[9:]
    if rest[:1] in (">", "]", "`", "'"):
        rest = rest[1:]
    m = re.search(r"([!-{]{3})}", rest)
    if m:
        d["alt"] = b91(m.group(1)) - 10000
        rest = rest[:m.start()] + rest[m.end():]
    rest = re.sub(r"(_[\"#$%&')(*+]|=|\^)$", "", rest)   # sufixo do modelo do rádio
    d["comment"] = rest
    return d


# ------------------------------------------------------------------ pacote
def parse(line: str) -> dict | None:
    line = _unescape(line.rstrip("\r\n")).rstrip("\r\n")
    m = HEADER.match(line)
    if not m:
        return None
    src, dest, path_s, info = m.group(1).upper(), m.group(2), m.group(3), m.group(4)
    path = [p for p in path_s.split(",") if p]
    p = {"src": src, "dest": dest, "path": path, "info": info, "type": "other"}
    if not info:
        return p
    dti = info[0]
    try:
        _parse_info(p, dti, info, dest)
    except (ValueError, IndexError, KeyError):
        p["type"] = "invalid"
    if "comment" in p:
        p["comment"] = p["comment"].strip()[:120]
        if not p["comment"]:
            del p["comment"]
    return p


def _parse_info(p: dict, dti: str, info: str, dest: str) -> None:
    if dti in "!=/@":
        body = info[1:] if dti in "!=" else info[8:]
        r = parse_position(body)
        if not r:
            p["type"] = "invalid"
            return
        d, rest = r
        p.update(d, type="pos", msg_cap=dti in "=@")
        if d["sym"][1] == "_":
            parse_wx(rest, p)
            if "wx" in p:
                p["type"] = "wx"
                rest = re.sub(r"^[\d./ ]{7}(?:[cstgrpPhbL][-\d. ]{2,5})*", "", rest)
        p["comment"] = _altitude(rest, p)
    elif dti in "`'\x1c\x1d":
        d = parse_mice(dest, info)
        if not d:
            p["type"] = "invalid"
            return
        p.update(d, type="pos")
        p["comment"] = _altitude(p.get("comment", ""), p)
    elif dti == ";":
        name, alive, body = info[1:10].strip(), info[10], info[18:]
        r = parse_position(body)
        if not r:
            p["type"] = "invalid"
            return
        d, rest = r
        p.update(d, type="object", name=name, killed=alive == "_")
        if d["sym"][1] == "_":
            parse_wx(rest, p)
        p["comment"] = _altitude(rest, p)
    elif dti == ")":
        m = re.match(r"^\)([^!_]{3,9})([!_])", info)
        if not m:
            p["type"] = "invalid"
            return
        r = parse_position(info[m.end():])
        if not r:
            p["type"] = "invalid"
            return
        d, rest = r
        p.update(d, type="object", name=m.group(1).strip(), killed=m.group(2) == "_")
        p["comment"] = _altitude(rest, p)
    elif dti == ":":
        m = re.match(r"^:(.{9}):(.*)$", info, re.S)
        if not m:
            p["type"] = "invalid"
            return
        to, text = m.group(1).strip().upper(), m.group(2)
        ack = re.match(r"^(ack|rej)([A-Za-z0-9}]{1,5})\s*$", text)
        if ack:
            p.update(type=ack.group(1), to=to, msgno=ack.group(2).split("}")[0])
            return
        if re.match(r"^(PARM|UNIT|EQNS|BITS)\.", text):
            p.update(type="telemetry", to=to)
            return
        msgno = None
        mm = re.search(r"\{([A-Za-z0-9]{1,5})(?:\}[A-Za-z0-9]{0,5})?\s*$", text)
        if mm:
            msgno, text = mm.group(1), text[:mm.start()]
        kind = "bulletin" if to.startswith(("BLN", "NWS")) else "msg"
        p.update(type=kind, to=to, text=text.strip(), msgno=msgno)
    elif dti == ">":
        p.update(type="status", status=info[1:].strip()[:120])
    elif dti == "_":
        p["type"] = "wx"
        parse_wx(info[9:], p)
    elif dti == "T":
        p["type"] = "telemetry"
    elif dti == "}":
        inner = parse(info[1:])
        if inner:
            inner["third_party"] = True
            inner["gate"] = p["src"]
            p.clear()
            p.update(inner)
        else:
            p["type"] = "invalid"
    elif dti == "<":
        p["type"] = "capabilities"
    elif dti == "?":
        p["type"] = "query"
    else:
        i = info.find("!")
        if 0 < i < 40:          # alguns TNC antigos põem texto antes da posição
            r = parse_position(info[i + 1:])
            if r:
                d, rest = r
                p.update(d, type="pos")
                p["comment"] = _altitude(rest, p)


def via(p: dict) -> tuple[str, str]:
    """(modo, quem): "direto" (ouvido sem digipeater), "digi" (o último que repetiu) ou "is" (iGate)."""
    path = p.get("path", [])
    for i, e in enumerate(path):
        if e.startswith("qA"):
            return "is", path[i + 1] if i + 1 < len(path) else ""
    star = [i for i, e in enumerate(path) if e.endswith("*")]
    if star:                    # o "*" marca o último que repetiu; os anteriores também já repetiram
        used = [e.rstrip("*") for e in path[:star[-1] + 1]]
        last = used[-1]
        # WIDE1/WIDE2 gastos não dizem quem repetiu: o anterior com indicativo, se houver
        if re.match(r"^(WIDE|TRACE|RELAY)\d?(-\d+)?$", last):
            named = [u for u in used if not re.match(r"^(WIDE|TRACE|RELAY)", u)]
            last = named[-1] if named else "digipeater"
        return "digi", last
    return "direto", ""
