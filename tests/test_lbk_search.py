from pathlib import Path

import pytest

from terminator_nfz.clinic import ClinicError
from terminator_nfz.lbk_search import (
    CitySearch, fetch_results, online_summary, parse_city_page, parse_results, split_search_input, wanted_slots,
)
from terminator_nfz.parser import FREE, NOT_PUBLISHED, UNKNOWN
from terminator_nfz.specialties import resolve_specialty, slugify

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_HTML = (FIXTURES / "lbk_search.html").read_text(encoding="utf-8")
FREE_HTML = (FIXTURES / "lbk_search_free.html").read_text(encoding="utf-8")
SEARCH = CitySearch("ortopeda", "krakow", "139820", "19.941708", "50.06051")


@pytest.mark.parametrize("text, slug", [
    ("Kraków", "krakow"), ("Nowy Sącz", "nowy-sacz"), ("Łódź", "lodz"), ("  Bielsko-Biała ", "bielsko-biala"),
])
def test_slugify(text, slug):
    assert slugify(text) == slug


def test_specialty_presets_and_custom():
    spec, lbk, benefit = resolve_specialty("Ortopeda")
    assert spec.key == "ortopeda" and lbk == "ortopeda" and "ORTOPEDII" in benefit
    assert resolve_specialty("kardiolog")[2] is None  # NFZ nie publikuje kolejek (centralna e-rejestracja)
    _, lbk, benefit = resolve_specialty("Foniatra", benefit="PORADNIA FONIATRYCZNA")
    assert lbk == "foniatra" and benefit == "PORADNIA FONIATRYCZNA"


def test_split_search_input():
    assert split_search_input("ortopeda", "Kraków") == ("ortopeda", "krakow")
    assert split_search_input("ortopeda", "https://lekarzebezkolejki.pl/okulista/augustow-4") == ("okulista", "augustow-4")
    assert split_search_input("x", "lekarzebezkolejki.pl/ortopeda/krakow/") == ("ortopeda", "krakow")
    with pytest.raises(ClinicError):
        split_search_input("ortopeda", "https://example.com/ortopeda/krakow")


def test_parse_city_page():
    html = (FIXTURES / "lbk_city_page.html").read_text(encoding="utf-8")
    assert parse_city_page(html, "ortopeda", "krakow") == SEARCH


def test_parse_city_page_unrecognised():
    with pytest.raises(ClinicError):
        parse_city_page("<html>inna strona</html>", "ortopeda", "krakow")


def test_parse_results_real_page():
    results = parse_results(SEARCH_HTML)

    assert len(results) == 48
    doctor, status = results[0]
    assert doctor.name == "Tomasz Pardała"
    assert doctor.url == "https://lekarzebezkolejki.pl/tomasz-pardala/ortopeda/krakow-14"
    assert doctor.clinic == "SCANMED SZPITAL ŚW. RAFAŁA"
    assert doctor.address == "Adama Bochenka 12, 30-693 Krakow"
    assert doctor.distance_km == 6.1
    assert not doctor.phone_only
    assert status.state == NOT_PUBLISHED  # lekarz nie publikuje terminów NFZ online

    phone_only = [(d, s) for d, s in results if d.phone_only]
    assert len(phone_only) == 28
    assert all(s.state == UNKNOWN for _, s in phone_only)  # bez boksów terminów, tylko telefon


def test_first_visits_only_unless_followups_wanted():
    (doctor, status), (_, hidden) = parse_results(FREE_HTML)

    assert status.state == FREE and hidden.state == NOT_PUBLISHED
    first = wanted_slots(status)
    assert [s.label for s in first] == ["Pierwsza wizyta NFZ"]
    assert first[0].booking_path.startswith("/logowanie/")
    assert {s.label for s in wanted_slots(status, include_followups=True)} == {"Pierwsza wizyta NFZ", "Wizyta kontrolna NFZ"}


def test_online_summary():
    assert online_summary(parse_results(FREE_HTML)) == ""
    text = online_summary(parse_results(SEARCH_HTML))
    assert "Lekarzy w promieniu: 20" in text and "nie publikuje terminów NFZ: 20" in text
    assert "tylko telefonicznie: 28" in text


class FakeResponse:
    def __init__(self, text):
        self.text, self.status_code = text, 200

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self, pages):
        self.pages, self.posts = pages, []

    def post(self, url, data=None, headers=None, timeout=None):
        self.posts.append(data)
        return FakeResponse(self.pages[int(data["str"])])


def test_fetch_results_stops_on_short_page_and_sends_referral():
    session = FakeSession({1: SEARCH_HTML})

    results = fetch_results(session, SEARCH, 25, urgent=True, sleep=lambda _s: None)

    assert len(results) == 48
    assert len(session.posts) == 1  # 48 < 50, więcej stron nie ma
    post = session.posts[0]
    assert post["skier"] == "REF_CITO" and post["odleglosc"] == "25" and post["idLokalizacji"] == "139820"
    assert post["sort"] == "SORT_PIERWSZY_KOL"
