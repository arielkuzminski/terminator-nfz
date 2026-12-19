"""Szukanie i pilnowanie terminów w regionie: kolejki z API NFZ i wolne terminy online z lekarzebezkolejki.pl.

Dwa źródła z osobnym rytmem w jednej pętli:
- API NFZ (prognoza czasu oczekiwania, cały region) – domyślnie co 60 minut, NFZ odświeża dane rzadko;
- wyszukiwarka lekarzebezkolejki.pl (konkretne godziny, tylko placówki z rejestracją online) – co kilka minut.
"""

import html
import json
import time
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import requests

from . import config
from .clinic import ClinicError
from .client import make_session
from .config import ConfigError, tomllib
from .lbk_search import fetch_results, resolve_search, wanted_slots
from .nfz_api import (
    AGES, PROVINCES, SOURCE_NOTE, NfzApiError, as_of_text, fetch_queues, for_children, filter_queues, resolve_province, short_provider,
)
from .specialties import resolve_specialty, slugify
from .state import State
from .watch import describe_error, format_slots, now_local, slot_key, update_health

MIN_NFZ_INTERVAL_MIN = 30
MIN_LBK_INTERVAL_S = 60
LBK_REFRESH_MINUTES = 60  # jak często odczytywać na nowo stronę miasta (współrzędne, id lokalizacji)
TOP = 5  # ile kolejek pokazywać w jednej wiadomości
NFZ_SEARCH_KEY = "nfz@search"
NFZ_AS_OF_KEY = "nfz@as_of"


@dataclass
class SearchConfig:
    spec: str
    benefit: str = ""  # własna nazwa świadczenia NFZ (zamiast tej z listy specjalności)
    province: str = ""  # kod NFZ 01–16 (w pliku można też wpisać nazwę)
    county: str = ""
    locality: str = ""
    urgent: bool = False
    age: str = "all"  # all / adults / children
    max_days: int = 0  # 0 = powiadamiaj o każdej kolejce krótszej od dotychczas najkrótszej
    nfz_interval_minutes: float = 60
    online_search: bool = True  # szukać też wolnych terminów w lekarzebezkolejki.pl
    lbk_city: str = ""  # slug miasta albo adres strony wyszukiwania; puste = z `locality`
    lbk_radius_km: int = 25
    lbk_interval_seconds: float = 180
    include_followups: bool = False  # także wizyty kontrolne NFZ (domyślnie tylko pierwsze)
    active: bool = True  # okienkowa wersja: po starcie wznów pilnowanie regionu

    @property
    def specialty(self):
        return resolve_specialty(self.spec, self.benefit or None)[0]

    @property
    def nfz_benefit(self):
        return resolve_specialty(self.spec, self.benefit or None)[2]

    @property
    def lbk_spec(self):
        return resolve_specialty(self.spec, self.benefit or None)[1]

    @property
    def lbk_city_input(self):
        return self.lbk_city or slugify(self.locality)

    @property
    def nfz_enabled(self):
        return bool(self.province and self.nfz_benefit)

    @property
    def lbk_enabled(self):
        return bool(self.online_search and self.lbk_spec and self.lbk_city_input)

    @property
    def area(self):
        parts = [PROVINCES.get(self.province, self.province)]
        if self.county:
            parts.append(f"powiat {self.county.lower()}")
        if self.locality:
            parts.append(self.locality)
        return ", ".join(p for p in parts if p)

    @property
    def title(self):
        return f"{self.specialty.label.lower()} – {self.area or self.lbk_city_input}"

    @property
    def online_title(self):
        return f"{self.specialty.label.lower()} – {self.lbk_city_input} +{self.lbk_radius_km} km"

    @property
    def nfz_fingerprint(self):
        return "|".join([self.nfz_benefit or "", self.province, self.county.lower(), self.locality.lower(),
                         str(self.urgent), self.age])


def validate_search_config(cfg):
    if not cfg.spec.strip():
        raise ConfigError("Podaj specjalność (spec), np. ortopeda")
    if cfg.province:
        try:
            cfg.province = resolve_province(cfg.province)
        except NfzApiError as exc:
            raise ConfigError(str(exc)) from exc
    if cfg.age not in AGES:
        raise ConfigError(f"age może mieć wartość: {', '.join(AGES)}")
    if not isinstance(cfg.max_days, int) or cfg.max_days < 0:
        raise ConfigError("max_days musi być liczbą dni (0 = bez progu)")
    if cfg.nfz_interval_minutes < MIN_NFZ_INTERVAL_MIN:
        raise ConfigError(f"nfz_interval_minutes musi wynosić co najmniej {MIN_NFZ_INTERVAL_MIN}")
    if cfg.lbk_interval_seconds < MIN_LBK_INTERVAL_S:
        raise ConfigError(f"lbk_interval_seconds musi wynosić co najmniej {MIN_LBK_INTERVAL_S}")
    if not 1 <= cfg.lbk_radius_km <= 200:
        raise ConfigError("lbk_radius_km musi być między 1 a 200")
    if not cfg.nfz_enabled and not cfg.lbk_enabled:
        if not cfg.nfz_benefit:
            raise ConfigError(
                f"NFZ nie publikuje kolejek dla „{cfg.spec}” (np. kardiologia jest w centralnej e-rejestracji). "
                "Podaj miasto, żeby szukać wolnych terminów online."
            )
        raise ConfigError("Podaj województwo (kolejki NFZ) albo miasto (wolne terminy online).")
    return cfg


def load_search_config(path):
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"Brak pliku {path}. Zapisz wyszukiwanie: terminator-nfz search … --save")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Błąd składni TOML w {path}: {exc}") from exc
    known = {f.name: f for f in fields(SearchConfig)}
    unknown = set(data) - set(known)
    if unknown:
        raise ConfigError(f"Nieznane pola w {path}: {', '.join(sorted(unknown))}")
    for name, value in data.items():
        default = known[name].default
        if isinstance(default, bool) and not isinstance(value, bool):
            raise ConfigError(f"{name} musi mieć wartość true albo false")
        if isinstance(default, str) and not isinstance(value, str):
            raise ConfigError(f"{name} musi być tekstem w cudzysłowie")
        if isinstance(default, (int, float)) and not isinstance(default, bool) and (
            isinstance(value, bool) or not isinstance(value, (int, float))
        ):
            raise ConfigError(f"{name} musi być liczbą")
    if "spec" not in data:
        raise ConfigError(f"Brak spec w {path}")
    return validate_search_config(SearchConfig(**data))


def _toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(int(value)) if float(value).is_integer() else str(value)
    return json.dumps(value, ensure_ascii=False)  # cudzysłowy i ucieczki zgodne z TOML


def write_search_config(path, cfg):
    lines = ["# Szukanie w regionie. Wygenerowane przez Terminator NFZ. Opis pól: search.example.toml", ""]
    lines += [f"{f.name} = {_toml_value(getattr(cfg, f.name))}" for f in fields(SearchConfig)]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def set_search_active(path, active):
    """Okienkowa wersja: zaznacza, czy po starcie wznowić pilnowanie regionu (zostawia resztę ustawień)."""
    try:
        cfg = load_search_config(path)
    except ConfigError:
        return
    if cfg.active != active:
        cfg.active = active
        write_search_config(path, cfg)


# --- wiadomości ---------------------------------------------------------------------------------------------------

def format_queues(queues, headline):
    lines = [f"🏥 <b>{html.escape(headline)}</b>", ""]
    for q in queues[:TOP]:
        lines.append(f"<b>{html.escape(q.wait_text or 'brak prognozy')}</b> – {html.escape(short_provider(q.provider))}"
                     + (" (dla dzieci)" if for_children(q) else ""))
        lines.append(f"📍 {html.escape(q.address.title())}, {html.escape(q.locality.title())}")
        if q.phone:
            lines.append(f"☎️ {html.escape(q.phone)}")
        lines.append("")
    stamp = as_of_text(queues[:TOP])
    stamp = f"{stamp}. " if stamp else ""
    lines.append(f"<i>Prognoza czasu oczekiwania, {stamp}Wizytę umawia się telefonicznie. {SOURCE_NOTE}</i>")
    return "\n".join(lines)


def _wait_of(value):
    wait = (value or "").split("|", 1)[0]
    return int(wait) if wait.isdigit() else None


def run_nfz_round(queues, state, send, cfg, now, log=lambda _msg: None):
    """Porównuje kolejki z zapamiętanymi i wysyła powiadomienie o krótszych. Zwraca True, gdy stan się zmienił."""
    changed = False
    baseline = state.seen.get(NFZ_SEARCH_KEY) != cfg.nfz_fingerprint
    if baseline:  # pierwsze sprawdzenie albo inne wyszukiwanie – zaczynamy od nowa
        for key in [k for k in state.seen if k.startswith("nfz|") or k == NFZ_AS_OF_KEY]:
            del state.seen[key]
        state.seen[NFZ_SEARCH_KEY] = cfg.nfz_fingerprint
        changed = True

    previous = {k[4:]: _wait_of(v) for k, v in state.seen.items() if k.startswith("nfz|")}
    known = [q for q in queues if q.wait_days is not None]
    as_of = max((q.as_of for q in queues), default="")

    better = []
    if baseline:
        if known:
            send(format_queues(known, f"Pilnuję kolejek NFZ – {cfg.title}. Najkrótsze teraz:"))
        else:
            send(f"🏥 <b>Pilnuję kolejek NFZ – {html.escape(cfg.title)}</b>\n\nNa razie NFZ nie podaje tu żadnej "
                 f"kolejki z prognozą. Dam znać, gdy się pojawi.\n<i>{SOURCE_NOTE}</i>")
    else:
        best = min((w for w in previous.values() if w is not None), default=None)
        for q in known:
            before = previous.get(q.id)
            if before is not None and q.wait_days >= before:
                continue  # bez zmiany albo dłużej
            if cfg.max_days:
                if q.wait_days <= cfg.max_days:
                    better.append(q)
            elif best is None or q.wait_days < best:
                better.append(q)
        if better:
            send(format_queues(better, f"Krótsza kolejka NFZ – {cfg.title}"))

    old_as_of = state.seen.get(NFZ_AS_OF_KEY)
    if as_of and as_of != old_as_of:
        if old_as_of:
            log(f"NFZ opublikował nowe dane (najnowsze ze stanem na {as_of})")
        state.seen[NFZ_AS_OF_KEY] = as_of
        changed = True

    current = {f"nfz|{q.id}": f"{'' if q.wait_days is None else q.wait_days}|{q.as_of}" for q in queues}
    for key in [k for k in state.seen if k.startswith("nfz|") and k not in current]:
        del state.seen[key]
        changed = True
    for key, value in current.items():
        if state.seen.get(key) != value:
            state.seen[key] = value
            changed = True

    shortest = f", najkrótsza {known[0].wait_text}" if known else ""
    log(f"{now:%Y-%m-%d %H:%M:%S} NFZ: {len(queues)} poradni{shortest}" + (f" | NOWE: {len(better)}" if better else ""))
    return changed


def _named(doctor):
    """Lekarz do format_slots: z placówką w nazwie, bo w regionie nazwisko nie wystarcza."""
    name = f"{doctor.name} – {doctor.clinic}" if doctor.clinic and doctor.clinic != doctor.name else doctor.name
    return SimpleNamespace(name=name, url=doctor.url, key=doctor.key)


def run_lbk_round(results, state, send, cfg, now, log=lambda _msg: None):
    """Nowe wolne terminy NFZ z wyszukiwarki online. Zwraca True, gdy stan się zmienił."""
    changed = False
    found, free = [], 0
    for doctor, status in results:
        for slot in wanted_slots(status, cfg.include_followups):
            if slot.when < now:
                continue
            free += 1
            if slot_key(doctor, slot) not in state.seen:
                found.append((doctor, slot))

    if found:
        send(format_slots([(_named(d), s) for d, s in found], now, cfg.online_title))
        for doctor, slot in found:
            state.seen[slot_key(doctor, slot)] = slot.when.isoformat(timespec="minutes")
        changed = True

    for key, when in list(state.seen.items()):
        if key.startswith("lbk-") and datetime.fromisoformat(when) < now:
            del state.seen[key]
            changed = True

    online = sum(1 for d, _ in results if not d.phone_only)
    log(f"{now:%Y-%m-%d %H:%M:%S} ONLINE: {online} lekarzy, {free} wolnych terminów NFZ"
        + (f" | NOWE: {len(found)}" if found else ""))
    return changed


# --- pętla --------------------------------------------------------------------------------------------------------

def search_nfz_region(session, cfg, sleep=time.sleep):
    """Kolejki z całego województwa (bez filtra powiatu i miasta), bez oddziałów szpitalnych."""
    queues = fetch_queues(session, cfg.nfz_benefit, cfg.province, cfg.urgent, cfg.age, sleep=sleep)
    return filter_queues(queues, include_wards="ODDZIAŁ" in (cfg.nfz_benefit or "").upper())


def search_nfz(session, cfg, sleep=time.sleep):
    return filter_queues(search_nfz_region(session, cfg, sleep), cfg.county, cfg.locality, include_wards=True)


def search_online(session, cfg, search=None, sleep=time.sleep):
    search = search or resolve_search(session, cfg.lbk_spec, cfg.lbk_city_input)
    return search, fetch_results(session, search, cfg.lbk_radius_km, cfg.urgent, sleep=sleep)


def describe_sources(cfg):
    parts = []
    if cfg.nfz_enabled:
        parts.append(f"kolejki NFZ co {cfg.nfz_interval_minutes:g} min")
    if cfg.lbk_enabled:
        parts.append(f"terminy online co {cfg.lbk_interval_seconds / 60:g} min")
    return ", ".join(parts)


def region_watch(cfg, state_path, send, minutes=None, once=False, verbose=False, out=None, stop=None, wake=None,
                 session=None):
    """Pętla pilnowania regionu. Zwraca kod wyjścia procesu. stop/wake działają jak w watch.watch."""
    out = out or partial(print, flush=True)
    session = session or make_session()
    state = State.load(state_path)

    def log(msg):
        if verbose or not msg.startswith("  "):
            out(msg)

    def stopped():
        return stop is not None and stop.is_set()

    def short_pause(seconds):
        if stop is None:
            time.sleep(seconds)
        else:
            stop.wait(seconds)

    search = None
    search_at = 0.0
    if cfg.lbk_enabled:
        try:
            search = resolve_search(session, cfg.lbk_spec, cfg.lbk_city_input)
            search_at = time.monotonic()
        except requests.RequestException as exc:  # spróbujemy w pierwszej rundzie
            out(f"Nie udało się otworzyć lekarzebezkolejki.pl: {describe_error(exc)}")

    out(f"{cfg.title}: pilnuję w regionie ({describe_sources(cfg)})")

    deadline = None if minutes is None else time.monotonic() + minutes * 60
    next_nfz = next_lbk = time.monotonic()
    while True:
        problems, ran = [], False
        try:
            if cfg.nfz_enabled and time.monotonic() >= next_nfz:
                next_nfz = time.monotonic() + cfg.nfz_interval_minutes * 60
                ran = True
                try:
                    queues = search_nfz(session, cfg, sleep=short_pause)
                except (requests.RequestException, NfzApiError) as exc:
                    problems.append(f"API NFZ: {describe_error(exc) if isinstance(exc, requests.RequestException) else exc}")
                    log(f"  API NFZ: {exc!r}")
                else:
                    if run_nfz_round(queues, state, send, cfg, now_local(), log):
                        state.save(state_path, now_local())

            if cfg.lbk_enabled and time.monotonic() >= next_lbk and not stopped():
                next_lbk = time.monotonic() + cfg.lbk_interval_seconds
                ran = True
                try:
                    if search is None or time.monotonic() - search_at > LBK_REFRESH_MINUTES * 60:
                        search = resolve_search(session, cfg.lbk_spec, cfg.lbk_city_input)
                        search_at = time.monotonic()
                    results = fetch_results(session, search, cfg.lbk_radius_km, cfg.urgent, sleep=short_pause)
                except requests.RequestException as exc:
                    problems.append(f"lekarzebezkolejki.pl: {describe_error(exc)}")
                    log(f"  lekarzebezkolejki.pl: {exc!r}")
                except ClinicError as exc:  # np. zmieniona strona – przy starcie taki błąd kończy pilnowanie
                    problems.append(f"lekarzebezkolejki.pl: {exc}")
                else:
                    if run_lbk_round(results, state, send, cfg, now_local(), log):
                        state.save(state_path, now_local())

            if ran and update_health(state, problems, send):
                state.save(state_path, now_local())
        except Exception as exc:  # np. Telegram chwilowo niedostępny – spróbujemy w następnej rundzie
            out(f"Błąd rundy: {exc!r}")

        if once or stopped():
            break
        upcoming = [t for t, on in ((next_nfz, cfg.nfz_enabled), (next_lbk, cfg.lbk_enabled)) if on]
        wait = max(1.0, min(upcoming) - time.monotonic())
        if deadline is not None and time.monotonic() + wait > deadline:
            break
        event = wake or stop
        if event is None:
            time.sleep(wait)
        elif event.wait(wait) and event is wake:
            wake.clear()
            next_nfz = next_lbk = time.monotonic()  # „Sprawdź teraz”: oba źródła od razu
        if stopped():
            break

    if state.saved_at is None or now_local() - state.saved_at > timedelta(days=config.KEEPALIVE_DAYS):
        state.save(state_path, now_local())
    return 0
