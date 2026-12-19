import json
from pathlib import Path

import pytest

from terminator_nfz.nfz_api import (
    NfzApiError, as_of_text, county_hint, fetch_queues, filter_queues, list_counties, locality_matches, parse_queue, parse_wait,
    resolve_province,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self.data


class FakeSession:
    """Odpowiada zapisanymi stronami API; zapamiętuje zapytania."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, dict(params)))
        return FakeResponse(self.pages[params["page"]])


@pytest.mark.parametrize("text, days", [
    ("7 dni", 7), ("0 dni", 0), ("1 dzień", 1), ("1 mies. 2 tyg.", 44), ("1 mies. 1 tydz.", 37),
    ("2 mies.", 60), ("1 rok", 365), ("", None), ("brak", None), ("7 parsek", None),
])
def test_parse_wait(text, days):
    assert parse_wait(text) == days


@pytest.mark.parametrize("text", ["06", "6", "małopolskie", "Malopolskie", "MAŁOPOLSKIE ", "woj. małopolskie"])
def test_resolve_province(text):
    assert resolve_province(text) == "06"


def test_resolve_province_rejects_unknown():
    with pytest.raises(NfzApiError):
        resolve_province("mazury")
    with pytest.raises(NfzApiError):
        resolve_province("17")


def test_parse_queue_from_real_response():
    q = parse_queue(load("nfz_queues_krakow_p1.json")["data"][0])

    assert q.wait_text == "7 dni" and q.wait_days == 7
    assert q.as_of == "2026-12-03"
    assert q.place == "PORADNIA CHIRURGII URAZOWO-ORTOPEDYCZNEJ"
    assert q.address == "ALEJA POKOJU 4"  # podwójna spacja z API zredukowana
    assert q.locality == "KRAKÓW" and q.county == "KRAKÓW"
    assert q.phone == "+48 780 123 060"
    assert q.in_cer is False


def test_parse_queue_without_forecast():
    q = parse_queue({"id": "x", "attributes": {"benefit": "B", "dates": None, "statistics": None}})
    assert q.wait_days is None and q.wait_text == "" and q.avg_days is None


def test_fetch_queues_pages_itself_and_sorts():
    session = FakeSession({1: load("nfz_queues_krakow_p1.json"), 2: load("nfz_queues_krakow_p2.json")})
    sleeps = []

    queues = fetch_queues(session, "ORTOPED", "małopolskie", sleep=sleeps.append)

    assert len(queues) == 49
    assert [c[1]["page"] for c in session.calls] == [1, 2]
    assert all(c[1]["province"] == "06" and c[1]["case"] == 1 for c in session.calls)
    assert "benefitForAdultsChildren" not in session.calls[0][1]
    assert len(sleeps) == 1  # przerwa między stronami
    waits = [q.wait_days for q in queues if q.wait_days is not None]
    assert waits == sorted(waits)


def test_fetch_queues_urgent_and_children():
    session = FakeSession({1: {"data": [], "links": {"next": None}}})
    fetch_queues(session, "ORTOPED", "06", urgent=True, age="children", sleep=lambda _s: None)
    assert session.calls[0][1]["case"] == 2
    assert session.calls[0][1]["benefitForAdultsChildren"] == 3


def test_fetch_queues_rejects_unexpected_response():
    session = FakeSession({1: ["to nie jest obiekt"]})
    with pytest.raises(NfzApiError):
        fetch_queues(session, "ORTOPED", "06", sleep=lambda _s: None)


def test_filter_drops_hospital_wards_by_default():
    queues = [parse_queue(i) for i in load("nfz_queues_krakow_p1.json")["data"]]
    assert any(q.benefit.startswith("ODDZIAŁ") for q in queues)

    clinics = filter_queues(queues)

    assert clinics and not any(q.benefit.startswith("ODDZIAŁ") for q in clinics)
    assert len(filter_queues(queues, include_wards=True)) == len(queues)


def test_filter_by_locality_and_county_ignores_case_and_diacritics():
    queues = [parse_queue(i) for i in load("nfz_queues_krakow_p1.json")["data"]]

    in_city = filter_queues(queues, locality="krakow")

    assert in_city and {q.locality.split("-")[0] for q in in_city} == {"KRAKÓW"}
    assert filter_queues(queues, county="kraków") == filter_queues(queues, county="KRAKÓW")
    assert filter_queues(queues, county="wielicki") == []


def test_locality_matches_districts_but_not_other_towns():
    assert locality_matches("KRAKÓW-PODGÓRZE", "Kraków")
    assert locality_matches("KRAKÓW", "krakow")
    assert not locality_matches("KRAKÓWEK", "kraków")


def test_list_counties():
    session = FakeSession({1: load("nfz_counties_06.json")})
    counties = list_counties(session, "06")
    assert len(counties) == 23
    assert "KRAKÓW" in counties and "WIELICKI" in counties


def test_as_of_text():
    def q(as_of):
        return parse_queue({"id": as_of, "attributes": {"dates": {"applicable": True, "pcus": "7 dni",
                                                                   "date-situation-as-at": as_of}}})

    assert as_of_text([q("2026-12-03"), q("2026-12-03")]) == "stan na 2026-12-03"
    assert as_of_text([q("2026-12-19"), q("2026-12-03")]) == "stan na 2026-12-03 – 2026-12-19 (zależnie od poradni)"
    assert as_of_text([]) == ""


def test_county_hint_lists_counties_with_most_clinics_first():
    def q(id, county):
        return parse_queue({"id": id, "attributes": {"county": county}})

    queues = [q("1", "GDYNIA"), q("2", "GDAŃSK"), q("3", "GDAŃSK"), q("4", "SOPOT")]
    assert county_hint(queues) == "Gdańsk (2), Gdynia (1), Sopot (1)"
    assert county_hint(queues, limit=1) == "Gdańsk (2)"
