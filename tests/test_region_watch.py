from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
import requests

from terminator_nfz import region_watch as rw
from terminator_nfz.config import ConfigError
from terminator_nfz.lbk_search import CitySearch, parse_results
from terminator_nfz.nfz_api import Queue
from terminator_nfz.region_watch import (
    SearchConfig, load_search_config, run_lbk_round, run_nfz_round, validate_search_config, write_search_config,
)
from terminator_nfz.state import State

FIXTURES = Path(__file__).parent / "fixtures"
FREE_RESULTS = parse_results((FIXTURES / "lbk_search_free.html").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 19, 16, 0)


def cfg(**kw):
    base = dict(spec="ortopeda", province="06", locality="Kraków")
    return validate_search_config(SearchConfig(**{**base, **kw}))


def queue(id, wait, as_of="2026-12-03"):
    return Queue(id=id, benefit="ŚWIADCZENIA Z ZAKRESU ORTOPEDII", provider=f"Przychodnia {id}", place="PORADNIA",
                 address=f"Ulica {id}", locality="KRAKÓW", county="KRAKÓW", phone="12 345 67 89",
                 wait_text=f"{wait} dni", wait_days=wait, as_of=as_of, avg_days=None, awaiting=None, in_cer=False)


class Outbox:
    def __init__(self):
        self.messages = []

    def __call__(self, text):
        self.messages.append(text)


# --- konfiguracja


def test_config_roundtrip(tmp_path):
    path = tmp_path / "search.toml"
    original = cfg(county="krakowski", urgent=True, max_days=30, lbk_radius_km=10, age="adults")

    write_search_config(path, original)

    assert load_search_config(path) == original


def test_config_accepts_province_name(tmp_path):
    path = tmp_path / "search.toml"
    path.write_text('spec = "ortopeda"\nprovince = "Małopolskie"\n', encoding="utf-8")
    assert load_search_config(path).province == "06"


@pytest.mark.parametrize("body, fragment", [
    ('spec = "ortopeda"\nprovince = "06"\nfoo = 1\n', "Nieznane pola"),
    ('province = "06"\n', "Brak spec"),
    ('spec = "ortopeda"\nprovince = "mazury"\n', "Nieznane województwo"),
    ('spec = "ortopeda"\nprovince = "06"\nnfz_interval_minutes = 5\n', "nfz_interval_minutes"),
    ('spec = "ortopeda"\nprovince = "06"\nlbk_interval_seconds = 10\n', "lbk_interval_seconds"),
    ('spec = "ortopeda"\nprovince = "06"\nurgent = "tak"\n', "true albo false"),
    ('spec = "ortopeda"\n', "województwo"),
    ('spec = "kardiolog"\nprovince = "06"\n', "nie publikuje kolejek"),
])
def test_config_errors(tmp_path, body, fragment):
    path = tmp_path / "search.toml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=fragment):
        load_search_config(path)


def test_sources_enabled():
    both = cfg()
    assert both.nfz_enabled and both.lbk_enabled and both.lbk_city_input == "krakow"
    assert not cfg(locality="").lbk_enabled
    assert not cfg(online_search=False).lbk_enabled
    cardio = cfg(spec="kardiolog")
    assert cardio.lbk_enabled and not cardio.nfz_enabled


# --- kolejki NFZ


def test_first_nfz_round_sends_baseline_once():
    state, out, logs = State(), Outbox(), []
    c = cfg()

    assert run_nfz_round([queue("a", 30), queue("b", 7)], state, out, c, NOW, logs.append) is True
    assert len(out.messages) == 1 and "Najkrótsze teraz" in out.messages[0]
    assert "Dane: NFZ" in out.messages[0]
    assert "NFZ: 2 poradni, najkrótsza 30 dni" in logs[-1]  # kolejność z API (sortuje fetch_queues)

    out.messages.clear()
    assert run_nfz_round([queue("a", 30), queue("b", 7)], state, out, c, NOW, logs.append) is False
    assert out.messages == []


def test_nfz_notifies_only_when_shorter_than_best():
    state, out = State(), Outbox()
    c = cfg()
    run_nfz_round([queue("a", 7), queue("b", 30)], state, out, c, NOW)
    out.messages.clear()

    run_nfz_round([queue("a", 7), queue("b", 20)], state, out, c, NOW)  # krótsza, ale nie od najlepszej
    assert out.messages == []

    run_nfz_round([queue("a", 7), queue("b", 20), queue("c", 5)], state, out, c, NOW)
    assert len(out.messages) == 1
    assert "Krótsza kolejka NFZ" in out.messages[0] and "Przychodnia C" in out.messages[0]


def test_nfz_max_days_threshold():
    state, out = State(), Outbox()
    c = cfg(max_days=14)
    run_nfz_round([queue("a", 7), queue("b", 30)], state, out, c, NOW)
    out.messages.clear()

    run_nfz_round([queue("a", 7), queue("b", 12), queue("c", 20)], state, out, c, NOW)

    assert len(out.messages) == 1
    assert "Przychodnia B" in out.messages[0] and "Przychodnia C" not in out.messages[0]
    assert "Przychodnia A" not in out.messages[0]  # bez zmiany – już zgłoszona


def test_nfz_new_search_starts_from_scratch():
    state, out = State(), Outbox()
    run_nfz_round([queue("a", 7)], state, out, cfg(), NOW)
    out.messages.clear()

    run_nfz_round([queue("z", 40)], state, out, cfg(county="wielicki"), NOW)

    assert len(out.messages) == 1 and "Najkrótsze teraz" in out.messages[0]
    assert "nfz|a" not in state.seen


def test_nfz_logs_new_data_and_forgets_closed_queues():
    state, out, logs = State(), Outbox(), []
    c = cfg()
    run_nfz_round([queue("a", 7), queue("b", 9)], state, out, c, NOW, logs.append)

    run_nfz_round([queue("a", 8, as_of="2027-01-05")], state, out, c, NOW, logs.append)

    assert "NFZ opublikował nowe dane (najnowsze ze stanem na 2027-01-05)" in logs
    assert "nfz|b" not in state.seen


def test_nfz_baseline_without_queues():
    state, out = State(), Outbox()
    run_nfz_round([], state, out, cfg(), NOW)
    assert "nie podaje tu żadnej kolejki" in out.messages[0]


# --- terminy online


def test_new_online_slot_announced_once_and_expires():
    state, out, logs = State(), Outbox(), []
    c = cfg()

    assert run_lbk_round(FREE_RESULTS, state, out, c, NOW, logs.append) is True
    assert len(out.messages) == 1
    msg = out.messages[0]
    assert "Wolny termin – ortopeda – krakow +25 km" in msg
    assert "Małgorzata Górska – NZOZ CENTRALNA PRZYCHODNIA" in msg
    assert "Pierwsza wizyta NFZ" in msg and "Wizyta kontrolna" not in msg
    assert "https://lekarzebezkolejki.pl/logowanie/" in msg
    assert "ONLINE: 2 lekarzy, 1 wolnych terminów NFZ | NOWE: 1" in logs[-1]

    out.messages.clear()
    assert run_lbk_round(FREE_RESULTS, state, out, c, NOW, logs.append) is False
    assert out.messages == []

    later = datetime(2027, 3, 1)
    assert run_lbk_round([], state, out, c, later) is True  # termin minął – zapomniany
    assert not any(k.startswith("lbk-") for k in state.seen)


def test_followups_when_wanted():
    state, out = State(), Outbox()
    run_lbk_round(FREE_RESULTS, state, out, cfg(include_followups=True), NOW)
    assert "Wizyta kontrolna NFZ" in out.messages[0]


# --- pętla


@pytest.fixture
def fake_sources(monkeypatch):
    calls = {"nfz": 0, "online": 0, "nfz_error": None}

    def search_nfz(session, c, sleep=None):
        calls["nfz"] += 1
        if calls["nfz_error"]:
            raise calls["nfz_error"]
        return [queue("a", 7)]

    def fetch_results(session, search, radius, urgent, sleep=None):
        calls["online"] += 1
        return FREE_RESULTS

    monkeypatch.setattr(rw, "search_nfz", search_nfz)
    monkeypatch.setattr(rw, "fetch_results", fetch_results)
    monkeypatch.setattr(rw, "resolve_search", lambda *a: CitySearch("ortopeda", "krakow", "1", "0", "0"))
    monkeypatch.setattr(rw, "now_local", lambda: NOW)
    return calls


def test_region_watch_once_checks_both_sources(tmp_path, fake_sources):
    out, lines = Outbox(), []
    state_path = tmp_path / "search_state.json"

    assert rw.region_watch(cfg(), state_path, out, once=True, out=lines.append, session=object()) == 0

    assert fake_sources["nfz"] == 1 and fake_sources["online"] == 1
    assert len(out.messages) == 2  # stan bazowy NFZ + nowy termin online
    assert lines[0].endswith("pilnuję w regionie (kolejki NFZ co 60 min, terminy online co 3 min)")
    saved = State.load(state_path)
    assert "nfz|a" in saved.seen and any(k.startswith("lbk-") for k in saved.seen)


def test_region_watch_alerts_after_repeated_failures(tmp_path, fake_sources):
    out = Outbox()
    state_path = tmp_path / "search_state.json"
    fake_sources["nfz_error"] = requests.ConnectionError("x")
    c = replace(cfg(), online_search=False)

    for _ in range(3):
        rw.region_watch(c, state_path, out, once=True, out=lambda _m: None, session=object())

    assert len(out.messages) == 1 and "nie może sprawdzić" in out.messages[0]
    assert "API NFZ: brak połączenia" in out.messages[0]
