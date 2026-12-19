"""Oficjalne API NFZ „Terminy leczenia” v1.4: kolejki do poradni w województwie, powiecie i mieście.

API nie podaje konkretnych godzin. Od lipca 2026 r. zwraca prognozowany czas oczekiwania („7 dni”,
„1 mies. 2 tyg.”), który NFZ odświeża mniej więcej raz w miesiącu. Regulamin: najwyżej 10 zapytań
na sekundę i obowiązek podania źródła danych (SOURCE_NOTE).
"""

import re
import time
from dataclasses import dataclass

from . import config
from .specialties import fold

API_BASE = "https://apinfz.nfz.gov.pl/app-itl-api-pcus"
API_VERSION = "1.4"
PAGE_LIMIT = 25  # więcej API nie przyjmuje
PAGE_DELAY_S = 0.3
MAX_PAGES = 40
SOURCE_NOTE = "Dane: NFZ (api.nfz.gov.pl)"

# Kody województw w API NFZ: 01–16 alfabetycznie (to nie są kody TERYT).
PROVINCES = {
    "01": "dolnośląskie", "02": "kujawsko-pomorskie", "03": "lubelskie", "04": "lubuskie",
    "05": "łódzkie", "06": "małopolskie", "07": "mazowieckie", "08": "opolskie",
    "09": "podkarpackie", "10": "podlaskie", "11": "pomorskie", "12": "śląskie",
    "13": "świętokrzyskie", "14": "warmińsko-mazurskie", "15": "wielkopolskie", "16": "zachodniopomorskie",
}
AGES = {"all": 1, "adults": 2, "children": 3}  # benefitForAdultsChildren
# Początek jednostki w prognozie -> dni: „dni/dzień”, „tydz./tyg.”, „mies.”, „rok/r.”, „lat”.
WAIT_UNITS = {"d": 1, "ty": 7, "m": 30, "r": 365, "l": 365}


class NfzApiError(Exception):
    pass


@dataclass(frozen=True)
class Queue:
    id: str
    benefit: str
    provider: str
    place: str  # poradnia, np. „PORADNIA CHIRURGII URAZOWO-ORTOPEDYCZNEJ”
    address: str
    locality: str
    county: str
    phone: str
    wait_text: str  # prognoza z API, np. „1 mies. 2 tyg.”
    wait_days: int | None
    as_of: str  # data aktualizacji prognozy, np. „2026-12-03”
    avg_days: int | None  # średni czas oczekiwania z ostatniego miesiąca (dane świadczeniodawcy)
    awaiting: int | None  # liczba oczekujących
    in_cer: bool  # kolejka w centralnej e-rejestracji (pacjent.gov.pl / IKP)


def resolve_province(text):
    """„06”, „6”, „małopolskie”, „Malopolskie” -> „06”."""
    text = str(text).strip()
    if text.isdigit() and f"{int(text):02d}" in PROVINCES:
        return f"{int(text):02d}"
    wanted = fold(text).removeprefix("woj.").removeprefix("wojewodztwo").strip()
    for code, name in PROVINCES.items():
        if fold(name) == wanted:
            return code
    raise NfzApiError(f"Nieznane województwo: {text}. Wpisz nazwę (np. małopolskie) albo kod NFZ 01–16.")


def parse_wait(text):
    """„7 dni” -> 7, „1 mies. 2 tyg.” -> 44, „2 mies.” -> 60; None, gdy tekstu nie da się odczytać."""
    parts = re.findall(r"(\d+)\s*([^\d\s.,]+)", text or "")
    if not parts:
        return None
    total = 0
    for number, unit in parts:
        factor = next((v for k, v in WAIT_UNITS.items() if fold(unit).startswith(k)), None)
        if factor is None:
            return None
        total += int(number) * factor
    return total


LEGAL_FORMS = [  # długie formy prawne z rejestru NFZ -> skróty, żeby nazwa placówki mieściła się w tabeli
    ("SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ", "sp. z o.o."), ("SPÓŁKA AKCYJNA", "S.A."), ("SPÓŁKA JAWNA", "sp.j."),
    ("SPÓŁKA PARTNERSKA", "sp.p."), ("SPÓŁKA KOMANDYTOWA", "sp.k."),
    ("SAMODZIELNY PUBLICZNY ZAKŁAD OPIEKI ZDROWOTNEJ", "SPZOZ"), ("NIEPUBLICZNY ZAKŁAD OPIEKI ZDROWOTNEJ", "NZOZ"),
]


ACRONYMS_RE = re.compile(r"\b(Nzoz|Spzoz|Zoz|Spsk|Szpzoz|Sp Zoz)\b")
SMALL_WORDS_RE = re.compile(r"(?<=\s)(W|Z|Ze|I|Na|Do|Im\.)(?=\s)")


def short_provider(name):
    """„CENTRUM MEDYCZNE X SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ” -> „Centrum Medyczne X sp. z o.o.”."""
    text = " ".join(name.split()).upper()
    for long, short in LEGAL_FORMS:
        text = text.replace(long, f"\0{short}\0")
    # Nieparzyste kawałki to skróty form prawnych – zostają jak są; resztę zapisujemy jak nazwę własną.
    parts = [p if i % 2 else SMALL_WORDS_RE.sub(lambda m: m.group(0).lower(), p.title())
             for i, p in enumerate(text.split("\0"))]
    return ACRONYMS_RE.sub(lambda m: m.group(0).upper(), " ".join(" ".join(parts).split()))


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_queue(item):
    a = item.get("attributes") or {}
    dates = a.get("dates") or {}
    stats = (a.get("statistics") or {}).get("provider-data") or {}
    wait_text = (dates.get("pcus") or "").strip() if dates.get("applicable") else ""
    return Queue(
        id=str(item.get("id", "")),
        benefit=a.get("benefit") or "",
        provider=" ".join((a.get("provider") or "").split()),
        place=" ".join((a.get("place") or "").split()),
        address=" ".join((a.get("address") or "").split()),
        locality=a.get("locality") or "",
        county=a.get("county") or "",
        phone=(a.get("registration-phone") or a.get("phone") or "").strip(),
        wait_text=wait_text,
        wait_days=parse_wait(wait_text),
        as_of=dates.get("date-situation-as-at") or "",
        avg_days=_int(stats.get("average-period")),
        awaiting=_int(stats.get("awaiting")),
        in_cer=a.get("queue-in-cer") == "Y",
    )


def get_json(session, path, params):
    params = {**params, "format": "json", "api-version": API_VERSION}
    resp = session.get(API_BASE + path, params=params, headers={"Accept": "application/json"}, timeout=config.TIMEOUT_S)
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError as exc:
        raise NfzApiError("API NFZ zwróciło nieczytelną odpowiedź") from exc
    if not isinstance(data, dict) or not isinstance(data.get("data", []), list):
        raise NfzApiError("API NFZ zwróciło odpowiedź w nieznanym formacie")
    return data


def get_all(session, path, params, sleep=time.sleep):
    """Wszystkie strony wyniku. Linki `next` z API gubią część filtrów, więc numer strony podajemy sami."""
    items = []
    for page in range(1, MAX_PAGES + 1):
        if page > 1:
            sleep(PAGE_DELAY_S)
        data = get_json(session, path, {**params, "page": page, "limit": PAGE_LIMIT})
        items.extend(data.get("data") or [])
        if not data.get("data") or not (data.get("links") or {}).get("next"):
            break
    return items


def for_children(queue):
    return "DLA DZIECI" in f"{queue.place} {queue.benefit}".upper()


def as_of_text(queues):
    """„stan na 2026-12-03” albo zakres, bo każda poradnia ma własną datę aktualizacji prognozy."""
    dates = sorted({q.as_of for q in queues if q.as_of})
    if not dates:
        return ""
    return f"stan na {dates[0]}" if len(dates) == 1 else f"stan na {dates[0]} – {dates[-1]} (zależnie od poradni)"


def sort_key(queue):
    return (queue.wait_days is None, queue.wait_days or 0, queue.locality, queue.address)


def fetch_queues(session, benefit, province, urgent=False, age="all", sleep=time.sleep):
    """Wszystkie kolejki świadczenia w województwie, od najkrótszej prognozy.

    Powiat i miasto filtruje filter_queues lokalnie: wpisane bez polskich znaków też pasują,
    a jedno pobranie województwa wystarcza na dowolny filtr w okienku.
    """
    params = {"benefit": benefit, "province": resolve_province(province), "case": 2 if urgent else 1}
    if AGES.get(age, 1) != 1:
        params["benefitForAdultsChildren"] = AGES[age]
    queues = [parse_queue(item) for item in get_all(session, "/queues", params, sleep)]
    return sorted(queues, key=sort_key)


def locality_matches(locality, wanted):
    """„KRAKÓW-PODGÓRZE” pasuje do „kraków”, „KRAKÓWEK” – nie."""
    have, want = fold(locality), fold(wanted)
    return have == want or have.startswith(want + "-")


def filter_queues(queues, county="", locality="", include_wards=False):
    """Filtr powiatu i miejscowości (bez względu na wielkość liter i polskie znaki) oraz oddziałów szpitalnych."""
    result = []
    for q in queues:
        if county and fold(q.county) != fold(county):
            continue
        if locality and not locality_matches(q.locality, locality):
            continue
        if not include_wards and q.benefit.upper().startswith("ODDZIAŁ"):
            continue
        result.append(q)
    return result


def county_hint(queues, limit=8):
    """Podpowiedź, gdy filtr powiatu/miasta nic nie zostawił: powiaty z poradniami, od najliczniejszych."""
    counts = {}
    for q in queues:
        if q.county:
            counts[q.county] = counts.get(q.county, 0) + 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], fold(kv[0])))[:limit]
    return ", ".join(f"{name.title()} ({count})" for name, count in top)


def list_counties(session, province, sleep=time.sleep):
    """Powiaty województwa (miasta na prawach powiatu też są „powiatami”, np. KRAKÓW)."""
    items = get_all(session, "/dictionaries/counties", {"province": resolve_province(province)}, sleep)
    return sorted({i["name"] for i in items if isinstance(i, dict) and i.get("name")}, key=fold)


def search_benefits(session, name):
    """Nazwy świadczeń z API pasujące do wpisanego tekstu (wyszukiwanie NFZ jest dość luźne)."""
    return [b for b in get_json(session, "/benefits", {"name": name, "page": 1, "limit": PAGE_LIMIT}).get("data") or []
            if isinstance(b, str)]
