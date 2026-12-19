"""Wyszukiwarka lekarzebezkolejki.pl: lekarze danej specjalności w promieniu od miasta, z wolnymi terminami NFZ.

Obejmuje tylko placówki zapisujące przez rejestrację Kamsoft. Karty lekarzy mają te same boksy terminów
co kafel na stronie przychodni, więc liczy je parser.parse_tile.
"""

import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from . import config
from .clinic import ClinicError
from .parser import FULL, NOT_PUBLISHED, parse_tile
from .specialties import fold, slugify

SEARCH_PATH = "/lekarzebezkolejki/znajdzAjax"
PAGE_SIZE = 50
MAX_PAGES = 4
PAGE_DELAY_S = 1.0
REFERRALS = {False: "REF_NORMAL", True: "REF_CITO"}  # „Mam skierowanie” / „Mam skierowanie pilne”

LON_RE = re.compile(r"var longitude\s*=\s*'(-?[\d.]+)'")
LAT_RE = re.compile(r"var latitude\s*=\s*'(-?[\d.]+)'")
LOCATION_RE = re.compile(r"idLokalizacji:\s*(\d+)")


@dataclass(frozen=True)
class CitySearch:
    spec: str  # np. "ortopeda"
    city: str  # np. "krakow"
    location_id: str
    lon: str
    lat: str

    @property
    def url(self):
        return f"{config.BASE_URL}/{self.spec}/{self.city}"


@dataclass(frozen=True)
class SearchDoctor:
    id: str  # z id karty, np. "lekarz_4455_-30653_3260" albo "poradnia_1285298_1098307_3260"
    name: str
    url: str  # terminarz lekarza
    clinic: str
    address: str
    unit: str
    distance_km: float | None

    @property
    def key(self):
        return f"lbk-{self.id}"

    @property
    def phone_only(self):
        """Karta poradni, która zapisuje tylko telefonicznie (bez terminarza online)."""
        return self.id.startswith("poradnia_")


def split_search_input(spec, city_or_url):
    """Slug specjalności i miasta z nazwy miasta albo z wklejonego adresu lekarzebezkolejki.pl/<spec>/<miasto>."""
    text = (city_or_url or "").strip()
    if "lekarzebezkolejki.pl" in text or text.startswith("http"):
        parts = urlsplit(text if "://" in text else "https://" + text)
        segments = [s for s in parts.path.split("/") if s]
        if parts.netloc.removeprefix("www.") != "lekarzebezkolejki.pl" or len(segments) != 2:
            raise ClinicError(
                "Adres wyszukiwania musi wyglądać jak https://lekarzebezkolejki.pl/ortopeda/krakow"
            )
        return segments[0], segments[1]
    return spec, slugify(text)


def parse_city_page(html, spec, city):
    lon, lat, loc = LON_RE.search(html), LAT_RE.search(html), LOCATION_RE.search(html)
    if not (lon and lat and loc):
        raise ClinicError(
            f"Nie rozpoznaję strony wyszukiwania {config.BASE_URL}/{spec}/{city}. "
            "Otwórz lekarzebezkolejki.pl, wyszukaj specjalność w swoim mieście i wklej adres strony z wynikami."
        )
    return CitySearch(spec, city, loc.group(1), lon.group(1), lat.group(1))


def resolve_search(session, spec, city_or_url):
    spec, city = split_search_input(spec, city_or_url)
    if not spec or not city:
        raise ClinicError("Podaj specjalność i miasto do wyszukiwania w lekarzebezkolejki.pl")
    url = f"{config.BASE_URL}/{spec}/{city}"
    resp = session.get(url, timeout=config.TIMEOUT_S)
    if resp.status_code == 404:
        raise ClinicError(
            f"lekarzebezkolejki.pl nie ma strony {url}. Niektóre miasta mają adres z numerem (np. augustow-4): "
            "wyszukaj miasto na stronie i wklej adres z paska przeglądarki."
        )
    resp.raise_for_status()
    return parse_city_page(resp.text, spec, city)


def fetch_results_page(session, search, radius_km, urgent, page):
    data = {
        "wspDlugosc": search.lon,
        "wspSzerokosc": search.lat,
        "fraza": "",
        "linkSpecjalnosc": search.spec,
        "linkMiasto": search.city,
        "idLokalizacji": search.location_id,
        "odleglosc": str(radius_km),
        "sort": "SORT_PIERWSZY_KOL",  # „Najszybsza wizyta pierwsza NFZ”
        "skier": REFERRALS[bool(urgent)],
        "limit": str(PAGE_SIZE),
        "offset": str((page - 1) * PAGE_SIZE),
        "str": str(page),
        "czyDoczytacPierwszaZdalna": "false",
    }
    resp = session.post(
        config.BASE_URL + SEARCH_PATH, data=data, headers={"X-Requested-With": "XMLHttpRequest"},
        timeout=config.TIMEOUT_S,
    )
    resp.raise_for_status()
    return resp.text


def _text(el):
    return " ".join(el.get_text(" ").split()) if el else ""


def _distance(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_results(html):
    """Karty lekarzy z wyniku wyszukiwania: lista (SearchDoctor, TileStatus)."""
    soup = BeautifulSoup(html, "html.parser")
    results = []
    for card in soup.select("article.terminy-panel"):
        link = card.select_one(".thd-name a")
        if not link:
            continue
        address = card.select_one(".placowka-info .device-n")
        doctor = SearchDoctor(
            id=(card.get("id") or "").removeprefix("wynik_") or link.get("href", ""),
            name=_text(link),
            url=link.get("href", ""),
            clinic=_text(card.select_one(".pi-placowka")),
            address=_text(address),
            unit=_text(card.select_one(".terminy-poradnia")),
            distance_km=_distance(card.get("data-odleglosc")),
        )
        results.append((doctor, parse_tile(str(card), kinds=("nfz",))))
    return results


def is_followup(slot):
    return "kontrol" in fold(slot.label)


def wanted_slots(status, include_followups=False):
    """Wolne terminy NFZ z karty; bez include_followups tylko pierwsze wizyty (te na skierowanie)."""
    return [s for s in status.slots if include_followups or not is_followup(s)]


def fetch_results(session, search, radius_km, urgent=False, sleep=time.sleep):
    """Wszystkie karty z promienia (najwyżej MAX_PAGES stron), bez powtórzeń."""
    seen, results = set(), []
    for page in range(1, MAX_PAGES + 1):
        if page > 1:
            sleep(PAGE_DELAY_S)
        batch = parse_results(fetch_results_page(session, search, radius_km, urgent, page))
        for doctor, status in batch:
            if doctor.key not in seen:
                seen.add(doctor.key)
                results.append((doctor, status))
        if len(batch) < PAGE_SIZE:
            break
    return results


def online_summary(results, include_followups=False):
    """Zdanie dla człowieka, gdy online nie ma wolnych terminów NFZ (albo pusty tekst, gdy są)."""
    if any(wanted_slots(status, include_followups) for _, status in results):
        return ""
    online = [(d, s) for d, s in results if not d.phone_only]
    phone_only = len(results) - len(online)
    hidden = sum(1 for _, s in online if s.state == NOT_PUBLISHED)
    full = sum(1 for _, s in online if s.state == FULL)
    kind = "wizyt NFZ" if include_followups else "pierwszych wizyt NFZ"
    text = (f"Brak wolnych {kind} online. Lekarzy w promieniu: {len(online)} "
            f"(nie publikuje terminów NFZ: {hidden}, wszystko zajęte: {full}).")
    if phone_only:
        text += f" Poradnie zapisujące tylko telefonicznie: {phone_only} – ich telefony są przy kolejkach NFZ."
    return text
