"""Specjalności do szukania w regionie: nazwa w lekarzebezkolejki.pl i nazwa świadczenia w API NFZ."""

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Specialty:
    key: str  # to, co wpisuje użytkownik, np. "ortopeda"
    label: str
    lbk_slug: str | None  # część adresu lekarzebezkolejki.pl/<slug>/<miasto>; None = brak w serwisie
    nfz_benefit: str | None  # fragment nazwy świadczenia w API NFZ; None = NFZ nie publikuje kolejek


# Nazwy świadczeń sprawdzone w API NFZ (12.2026). Parametr `benefit` szuka fragmentu nazwy,
# dlatego pełne nazwy: „UROLOGII” znalazłoby też „NEUROLOGII”.
SPECIALTIES = [
    Specialty("ortopeda", "Ortopeda", "ortopeda", "ŚWIADCZENIA Z ZAKRESU ORTOPEDII I TRAUMATOLOGII NARZĄDU RUCHU"),
    Specialty("neurolog", "Neurolog", "neurolog", "ŚWIADCZENIA Z ZAKRESU NEUROLOGII"),
    Specialty("okulista", "Okulista", "okulista", "ŚWIADCZENIA Z ZAKRESU OKULISTYKI"),
    Specialty("endokrynolog", "Endokrynolog", "endokrynolog", "ŚWIADCZENIA Z ZAKRESU ENDOKRYNOLOGII"),
    Specialty("reumatolog", "Reumatolog", "reumatolog", "PORADNIA REUMATOLOGICZNA"),
    Specialty("urolog", "Urolog", "urolog", "ŚWIADCZENIA Z ZAKRESU UROLOGII"),
    Specialty("ginekolog", "Ginekolog", "ginekolog", "GINEKOLOGICZNA"),
    Specialty("laryngolog", "Laryngolog", "laryngolog", "ŚWIADCZENIA Z ZAKRESU OTOLARYNGOLOGII"),
    Specialty("dermatolog", "Dermatolog", "dermatolog-wenerolog", "PORADNIA DERMATOLOGICZNA"),
    Specialty("alergolog", "Alergolog", "alergolog", "PORADNIA ALERGOLOGICZNA"),
    Specialty("gastroenterolog", "Gastroenterolog", "gastroenterolog", "ŚWIADCZENIA Z ZAKRESU GASTROENTEROLOGII"),
    Specialty("diabetolog", "Diabetolog", "diabetolog", "ŚWIADCZENIA Z ZAKRESU DIABETOLOGII"),
    Specialty("nefrolog", "Nefrolog", "nefrolog", "ŚWIADCZENIA Z ZAKRESU NEFROLOGII"),
    Specialty("hematolog", "Hematolog", "hematolog", "PORADNIA HEMATOLOGICZNA"),
    Specialty("neurochirurg", "Neurochirurg", "neurochirurg", "PORADNIA NEUROCHIRURGICZNA"),
    Specialty("chirurg", "Chirurg ogólny", "chirurg-ogolny", "PORADNIA CHIRURGII OGÓLNEJ"),
    Specialty("onkolog", "Onkolog", "onkolog-kliniczny", "ŚWIADCZENIA Z ZAKRESU ONKOLOGII"),
    Specialty("psychiatra", "Psychiatra", "psychiatra", "PORADNIA ZDROWIA PSYCHICZNEGO"),
    Specialty("pulmonolog", "Pulmonolog", None, "ŚWIADCZENIA Z ZAKRESU GRUŹLICY I CHORÓB PŁUC"),
    Specialty("geriatra", "Geriatra", "geriatra", "PORADNIA GERIATRYCZNA"),
    # Kardiologia ambulatoryjna przeszła do centralnej e-rejestracji – API NFZ nie pokazuje jej kolejek.
    Specialty("kardiolog", "Kardiolog", "kardiolog", None),
]
BY_KEY = {s.key: s for s in SPECIALTIES}

_EXTRA = str.maketrans({"ł": "l", "Ł": "L"})  # „ł” nie rozkłada się w NFKD


def fold(text):
    """Do porównań: małe litery, bez polskich znaków i zbędnych spacji."""
    text = unicodedata.normalize("NFKD", (text or "").translate(_EXTRA))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).lower().split())


def slugify(text):
    """„Nowy Sącz” -> „nowy-sacz” (tak wyglądają adresy w lekarzebezkolejki.pl)."""
    return re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")


def resolve_specialty(spec, benefit=None):
    """Specjalność z listy albo własna: zwraca (Specialty, slug LBK, fragment świadczenia NFZ)."""
    preset = BY_KEY.get(fold(spec))
    if preset:
        return preset, preset.lbk_slug, (benefit or preset.nfz_benefit)
    custom = Specialty(slugify(spec), spec.strip(), slugify(spec) or None, benefit or spec.strip().upper() or None)
    return custom, custom.lbk_slug, custom.nfz_benefit
