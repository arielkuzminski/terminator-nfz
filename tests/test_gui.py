from dataclasses import replace

import pytest

pytest.importorskip("tkinter")

from terminator_nfz.gui import (
    REGION_RE, WATCHING_RE, doctor_rows, friendly_status, parse_max_days, queue_rows, selection_error, short_provider,
    slot_rows, spec_key, visit_choice_index,
)

from test_region_watch import FREE_RESULTS, queue
from test_watch import doctor


def test_friendly_status():
    assert friendly_status("2026-11-02 14:30:05 FULL×2") == "14:30 – sprawdzone, na razie brak nowych terminów"
    assert friendly_status("2026-11-02 14:30:05 FREE×1, FULL×1 | NOWE: 1") == "14:30 – znaleziono wolny termin!"
    assert "nie udało się" in friendly_status("2026-11-02 14:30:05 ERROR×1, FULL×1")
    assert friendly_status("Przychodnia: pilnuję 1 lekarzy: Anna") is None


def test_watching_line():
    m = WATCHING_RE.match("Przychodnia Testowa: pilnuję 2 lekarzy: Anna Testowa, Jan Testowy")
    assert m.groups() == ("Przychodnia Testowa", "Anna Testowa, Jan Testowy")


def test_doctor_rows_grouped_by_unit():
    a, b = doctor("1", "Anna Testowa"), doctor("2", "Jan Testowy")
    c = doctor("3", "Ewa Inna")
    c = type(c)(**{**c.__dict__, "unit": "PORADNIA GINEKOLOGICZNA", "specialty_id": "3227"})

    rows = doctor_rows([b, c, a])

    assert rows == [("unit", "PORADNIA GINEKOLOGICZNA"), ("doctor", c),
                    ("unit", "PORADNIA POZ"), ("doctor", a), ("doctor", b)]


def test_selection_and_visit_choice():
    assert selection_error([]) is not None
    assert selection_error([doctor("1", "Anna Testowa")]) is None
    assert visit_choice_index(["prywatna", "nfz"]) == 2
    assert visit_choice_index(["nfz"]) == 0


def test_friendly_status_region_lines():
    assert friendly_status("2026-12-19 16:00:00 NFZ: 32 poradni, najkrótsza 7 dni") == (
        "16:00 – kolejki NFZ sprawdzone: 32 poradni, najkrótsza 7 dni"
    )
    assert friendly_status("2026-12-19 16:00:00 NFZ: 32 poradni, najkrótsza 5 dni | NOWE: 1") == (
        "16:00 – jest krótsza kolejka NFZ!"
    )
    assert friendly_status("2026-12-19 16:03:00 ONLINE: 20 lekarzy, 0 wolnych terminów NFZ") == (
        "16:03 – terminy online sprawdzone: 20 lekarzy, 0 wolnych terminów NFZ"
    )
    assert friendly_status("2026-12-19 16:03:00 ONLINE: 20 lekarzy, 1 wolnych terminów NFZ | NOWE: 1") == (
        "16:03 – znaleziono wolny termin!"
    )


def test_region_line():
    m = REGION_RE.match("ortopeda – małopolskie, Kraków: pilnuję w regionie (kolejki NFZ co 60 min, terminy online co 3 min)")
    assert m.groups() == ("ortopeda – małopolskie, Kraków", "kolejki NFZ co 60 min, terminy online co 3 min")


def test_queue_rows():
    assert queue_rows([queue("a", 7)]) == [("7 dni", "Przychodnia A", "Kraków", "Ulica A", "12 345 67 89")]
    kids = replace(queue("b", 9), place="PORADNIA CHIRURGII URAZOWO-ORTOPEDYCZNEJ DLA DZIECI")
    assert queue_rows([kids])[0][1] == "Przychodnia B – dla dzieci"


@pytest.mark.parametrize("name, short", [
    ("GABINETY SPECJALISTYCZNE ALEJA POKOJU SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ",
     "Gabinety Specjalistyczne Aleja Pokoju sp. z o.o."),
    ("SAMODZIELNY PUBLICZNY ZAKŁAD OPIEKI ZDROWOTNEJ W WIELICZCE", "SPZOZ w Wieliczce"),
    ("SZPITAL IM. LUDWIKA RYDYGIERA  SPÓŁKA AKCYJNA", "Szpital im. Ludwika Rydygiera S.A."),
    ("NZOZ CENTRUM PEDIATRYCZNO-INTERNISTYCZNE", "NZOZ Centrum Pediatryczno-Internistyczne"),
])
def test_short_provider(name, short):
    assert short_provider(name) == short


def test_slot_rows_first_visits_sorted():
    rows = slot_rows(FREE_RESULTS)
    assert len(rows) == 1
    when, kind, name, where, url = rows[0]
    assert when == "śr. 10.02 09:00" and kind == "Pierwsza wizyta NFZ" and name == "Małgorzata Górska"
    assert where.startswith("NZOZ CENTRALNA PRZYCHODNIA") and url.startswith("https://lekarzebezkolejki.pl/logowanie/")
    assert len(slot_rows(FREE_RESULTS, include_followups=True)) == 2


@pytest.mark.parametrize("text, expected", [("", (0, None)), (" 30 ", (30, None))])
def test_parse_max_days(text, expected):
    assert parse_max_days(text) == expected


@pytest.mark.parametrize("text", ["trzydzieści", "-5", "2.5", "99999"])
def test_parse_max_days_errors(text):
    days, error = parse_max_days(text)
    assert days == 0 and error


def test_spec_key():
    assert spec_key("Ortopeda") == "ortopeda"
    assert spec_key("Chirurg ogólny") == "chirurg"
    assert spec_key(" foniatra ") == "foniatra"
