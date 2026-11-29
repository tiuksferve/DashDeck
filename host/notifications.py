"""Histórico das mensagens que o sistema emite (avisos curtos, mensagens diretas, squawks, alarmes, bateria do cubo),
para a box Notificações. Guardado em ~/.local/state/dashd/notificacoes.jsonl (as últimas MAX); as não lidas contam
desde a última vez que a box foi aberta.
"""
from __future__ import annotations

import json
import threading
import time

import paths

FILE = paths.STATE / "notificacoes.jsonl"
SEEN = paths.STATE / "notificacoes.vistas"
MAX = 300
DEDUP_S = 4          # o mesmo texto repetido neste intervalo conta uma vez (ex.: um aviso para os dois ecrãs)
IGNORE = ("Brilho ",)   # avisos de interface sem interesse para o histórico

_lock = threading.Lock()
_items: list[dict] | None = None


def _load() -> list[dict]:
    global _items
    if _items is None:
        _items = []
        try:
            for line in FILE.read_text().splitlines()[-MAX:]:
                try:
                    _items.append(json.loads(line))
                except ValueError:
                    pass
        except OSError:
            pass
    return _items


def _save(items: list[dict]) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items[-MAX:]))
        tmp.replace(FILE)
    except OSError:
        pass


def add(text: str, level: str = "info", source: str = "sistema", kind: str = "aviso", title: str = "") -> None:
    """Regista uma mensagem. kind: aviso, mensagem, squawk, alarme, bateria, ..."""
    text = (text or "").strip()
    if not text or text.startswith(IGNORE):
        return
    now = time.time()
    with _lock:
        items = _load()
        if items and items[-1]["text"] == text and items[-1].get("title", "") == title and now - items[-1]["ts"] < DEDUP_S:
            return
        items.append({"ts": round(now, 1), "text": text, "level": level, "source": source, "kind": kind,
                      "title": title})
        del items[:-MAX]
        _save(items)


def all_items() -> list[dict]:
    with _lock:
        return list(_load())


def clear() -> None:
    with _lock:
        _load().clear()
        _save([])


def seen_ts() -> float:
    try:
        return float(SEEN.read_text())
    except (OSError, ValueError):
        return 0.0


def mark_seen() -> None:
    try:
        SEEN.parent.mkdir(parents=True, exist_ok=True)
        SEEN.write_text(str(time.time()))
    except OSError:
        pass


def unread() -> int:
    t = seen_ts()
    return sum(1 for i in all_items() if i["ts"] > t)
