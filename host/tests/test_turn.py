"""Giro do cubo (Config › Girar): o que o dashd abre e para onde volta."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deck  # noqa: E402
import deckproviders  # noqa: E402

M = deck.DeckMixin


class Fake:
    TURN_NO = M.TURN_NO
    turn_choice = M.turn_choice
    turn_event = M.turn_event
    send_turns = M.send_turns
    turn_targets = M.turn_targets

    def __init__(self):
        sat = {"id": "satelites", "type": "submenu", "label": "Satélites",
               "items": [{"id": "starlink", "type": "provider", "label": "Starlink"}]}
        self.root = {"id": "home", "type": "submenu", "items": [
            {"id": "config", "type": "provider", "label": "Config"},
            {"id": "pomodoro", "type": "pomodoro", "label": "Pomodoro"},
            {"id": "varanda", "type": "varanda", "label": "Varanda"},
            {"id": "jogos", "type": "submenu", "label": "Jogos", "items": [{"id": "maze", "type": "game"}]}, sat]}
        self.stack = [self.root, self.root["items"][0]]
        self.session = SimpleNamespace(dev=SimpleNamespace(id="cubo"))
        self.sent, self.shown = [], 0
        self.link = SimpleNamespace(send=self.sent.append)

    def menu_items(self, node):
        return node.get("items", [])

    def activate(self, node):
        if node.get("type") == "varanda":
            self.sent.append({"t": "varanda", "show": True})
        else:
            self.stack.append(node)

    def show(self):
        self.shown += 1


@pytest.fixture
def app(monkeypatch):
    st = {"devices": {"cubo": {"turn_l": "starlink"}}}
    monkeypatch.setattr(deckproviders, "load_state", lambda: st)
    return Fake()


def test_turn_opens_and_returns(app):
    before = list(app.stack)
    app.turn_event("left")
    assert [n["id"] for n in app.stack] == ["home", "satelites", "starlink"]
    app.turn_event("up")
    assert app.stack == before and app.shown == 1


def test_turn_pomodoro_is_the_cubes(app):
    before = list(app.stack)
    app.turn_event("right")              # direita: Pomodoro por omissão, aberto pelo próprio cubo
    assert app.stack == before
    app.send_turns()
    assert app.sent[-1] == {"t": "turns", "r": 1, "l": 2}


def test_turn_only_from_upright(app):
    app.turn_event("right")
    before = list(app.stack)
    app.turn_event("left")               # de um lado para o outro sem passar por em pé: nada
    assert app.stack == before


def test_turn_overlay_closes(app, monkeypatch):
    monkeypatch.setattr(deckproviders, "load_state", lambda: {"devices": {"cubo": {"turn_l": "varanda"}}})
    app.turn_event("left")
    app.turn_event("up")
    assert app.sent == [{"t": "varanda", "show": True}, {"t": "varanda", "show": False}]


def test_turn_targets_skip_games_and_config(app):
    names = [name for _, name in app.turn_targets()]
    assert names == ["Pomodoro", "Varanda", "Satélites", "Satélites · Starlink"]
