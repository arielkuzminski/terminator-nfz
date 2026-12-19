"""Polecenia: setup, doctors, run, search, search-watch, test-notify, telegram-chats."""

import argparse
import os
import sys
import time
from pathlib import Path

import requests

from . import __version__, config
from .clinic import ClinicError
from .client import fetch_clinic, fetch_tile, make_session
from .config import Config, ConfigError, load_config, normalize_clinic_url
from .lbk_search import online_summary, wanted_slots
from .nfz_api import (
    PROVINCES, SOURCE_NOTE, NfzApiError, as_of_text, county_hint, filter_queues, list_counties, search_benefits,
)
from .notify import find_chats, print_sender, telegram_sender
from .region_watch import (
    SearchConfig, describe_sources, load_search_config, region_watch, search_nfz_region, search_online,
    validate_search_config, write_search_config,
)
from .specialties import SPECIALTIES
from .watch import WEEKDAYS, describe_error, watch
from .wizard import LEGEND, listing_order, run_setup, status_summary


def load_dotenv(path=".env"):
    """Wczytuje KEY=VALUE z pliku .env; nie nadpisuje zmiennych już ustawionych w środowisku."""
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def cmd_doctors(args):
    if args.url:
        cfg = Config(clinic_url=normalize_clinic_url(args.url))
    else:
        cfg = load_config(args.config)
    session = make_session()
    clinic = fetch_clinic(session, cfg.clinic_url)
    print(f"{clinic.name} – {clinic.url}\n")
    unit = None
    for doctor in listing_order(clinic.doctors):
        if (doctor.unit, doctor.specialty_id) != unit:
            unit = (doctor.unit, doctor.specialty_id)
            print(f"\n{doctor.unit or 'Bez nazwy poradni'}  (specialties: {doctor.specialty_id})")
        watched = "✓" if doctor.id in cfg.doctors else " "
        line = f" {watched} {doctor.id:>8}  {doctor.name:32} {doctor.description}"
        if args.status:
            time.sleep(config.DELAY_BETWEEN_DOCTORS_S)
            line += f"  [{status_summary(fetch_tile(session, doctor))}]"
        print(line)
    if args.status:
        print("\n" + LEGEND)
    print("\nWpisz wybrane numery do config.toml, np. doctors = [1234567, 2345678]")


def cmd_setup(args):
    run_setup(config_path=args.config, env_path=args.env)


def cmd_run(args):
    cfg = load_config(args.config)
    if args.interval is not None:
        if args.interval < config.MIN_INTERVAL_S:
            raise ConfigError(f"--interval musi wynosić co najmniej {config.MIN_INTERVAL_S}")
        cfg.interval_seconds = args.interval
    send = print_sender if args.dry_run else telegram_sender()
    return watch(cfg, args.state, send, minutes=args.minutes, once=args.once, verbose=args.once or args.dry_run)


def search_config_from_args(args):
    return validate_search_config(SearchConfig(
        spec=args.spec,
        benefit=args.benefit or "",
        province=args.province or "",
        county=args.county or "",
        locality=args.city or "",
        urgent=args.urgent,
        age=args.age,
        max_days=args.max_days,
        online_search=args.source in ("all", "online"),
        lbk_city=args.online_city or "",
        lbk_radius_km=args.radius,
        include_followups=args.followups,
    ))


def print_queues(cfg, region_queues, limit):
    queues = filter_queues(region_queues, cfg.county, cfg.locality, include_wards=True)
    known = [q for q in queues if q.wait_days is not None]
    print(f"\n=== Kolejki NFZ – {cfg.title} ===")
    if not queues:
        if region_queues:
            print(f"W tym powiecie/mieście NFZ nie podaje poradni. Poradnie są w powiatach: {county_hint(region_queues)}.")
        else:
            print("NFZ nie podaje w województwie żadnej poradni dla tej specjalności. Spróbuj innej nazwy (--benefit).")
        return
    print(f"{len(queues)} poradni, od najkrótszej prognozy czasu oczekiwania:\n")
    for q in (known + [q for q in queues if q.wait_days is None])[:limit]:
        extra = []
        if q.avg_days:
            extra.append(f"średnio {q.avg_days} dni")
        if q.awaiting:
            extra.append(f"czeka {q.awaiting} osób")
        if q.in_cer:
            extra.append("centralna e-rejestracja (IKP)")
        print(f"  {q.wait_text or 'brak prognozy':16} {q.place}")
        print(f"  {'':16} {q.provider}")
        phone = f" · tel. {q.phone}" if q.phone else ""
        print(f"  {'':16} {q.address}, {q.locality}{phone}" + (f"  [{', '.join(extra)}]" if extra else ""))
    if len(queues) > limit:
        print(f"  … i {len(queues) - limit} kolejnych (więcej: --limit {len(queues)})")
    stamp = as_of_text(queues)
    print("\nPrognoza NFZ" + (f", {stamp}" if stamp else "") + f". Wizytę umawia się telefonicznie. {SOURCE_NOTE}")


def print_online(cfg, search, results, limit):
    print(f"\n=== Wolne terminy online – {cfg.online_title} (lekarzebezkolejki.pl) ===")
    found = sorted(
        ((slot, doctor) for doctor, status in results for slot in wanted_slots(status, cfg.include_followups)),
        key=lambda pair: pair[0].when,
    )
    for slot, doctor in found[:limit]:
        where = ", ".join(x for x in (doctor.clinic, doctor.address) if x)
        distance = f" ({doctor.distance_km:g} km)" if doctor.distance_km is not None else ""
        print(f"  {WEEKDAYS[slot.when.weekday()]} {slot.when:%d.%m %H:%M}  {slot.label}: {doctor.name}")
        print(f"  {'':18}{where}{distance}")
        print(f"  {'':18}{config.BASE_URL + slot.booking_path if slot.booking_path else doctor.url}")
    if not found:
        print("  " + online_summary(results, cfg.include_followups))
    print(f"  Wyniki na stronie: {search.url}")

def cmd_search(args):
    if args.list_specs:
        for s in SPECIALTIES:
            sources = ", ".join(x for x, on in (("NFZ", s.nfz_benefit), ("online", s.lbk_slug)) if on)
            print(f"  {s.key:16} {s.label:18} [{sources}]")
        return
    session = make_session()
    if args.list_benefits:
        for name in search_benefits(session, args.list_benefits):
            print(f"  {name}")
        print("\nUżyj: --benefit \"<fragment nazwy>\"")
        return
    if args.list_counties:
        if not args.province:
            raise ConfigError("Podaj --province, np. --province małopolskie")
        for name in list_counties(session, args.province):
            print(f"  {name}")
        return
    if not args.spec:
        raise ConfigError("Podaj --spec, np. --spec ortopeda (lista: --list-specs)")
    cfg = search_config_from_args(args)
    if args.save:
        write_search_config(args.search_config, cfg)
        print(f"Zapisano {args.search_config} ({describe_sources(cfg)}). Pilnowanie: terminator-nfz search-watch")
    if cfg.lbk_enabled:
        search, results = search_online(session, cfg)
        print_online(cfg, search, results, args.limit)
    elif args.source != "nfz":
        print("\n(Wolne terminy online: podaj --city, żeby szukać w lekarzebezkolejki.pl.)")
    if cfg.nfz_enabled:
        print_queues(cfg, search_nfz_region(session, cfg), args.limit)
    elif args.source != "online":
        if not cfg.nfz_benefit:
            print(f"\n(Kolejki NFZ: NFZ nie publikuje ich dla „{cfg.spec}” – np. kardiologia jest w centralnej e-rejestracji.)")
        else:
            print("\n(Kolejki NFZ: podaj --province, żeby zobaczyć poradnie z całego regionu.)")


def cmd_search_watch(args):
    cfg = load_search_config(args.search_config)
    send = print_sender if args.dry_run else telegram_sender()
    return region_watch(cfg, args.state, send, minutes=args.minutes, once=args.once, verbose=args.once or args.dry_run)


def cmd_test_notify(_args):
    telegram_sender()("✅ Test: Terminator NFZ działa i może wysyłać powiadomienia.")
    print("Wysłano wiadomość testową.")


def cmd_telegram_chats(args):
    token = args.token or os.environ.get("TELEGRAM_TOKEN")
    if not token:
        raise SystemExit("Podaj token: terminator-nfz telegram-chats <TOKEN> albo ustaw TELEGRAM_TOKEN w .env")
    chats = find_chats(token)
    if not chats:
        print("Brak rozmów. Napisz cokolwiek do swojego bota na Telegramie i uruchom polecenie ponownie.")
        return
    for chat_id, label in chats:
        print(f"TELEGRAM_CHAT_ID={chat_id}    # {label}")


def build_parser():
    p = argparse.ArgumentParser(
        prog="terminator-nfz",
        description="Powiadomienia o wolnych terminach z lekarzebezkolejki.pl i kolejkach NFZ w regionie",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("setup", help="kreator: wybór przychodni i lekarzy, konfiguracja Telegrama")
    s.add_argument("--config", default="config.toml")
    s.add_argument("--env", default=".env")
    s.set_defaults(func=cmd_setup)

    d = sub.add_parser("doctors", help="pokaż lekarzy placówki i ich numery (id)")
    d.add_argument("--config", default="config.toml")
    d.add_argument("--url", help="adres placówki (zamiast clinic_url z config.toml)")
    d.add_argument("--status", action="store_true", help="sprawdź też aktualne terminy każdego lekarza")
    d.set_defaults(func=cmd_doctors)

    r = sub.add_parser("run", help="sprawdzaj terminy i wysyłaj powiadomienia")
    r.add_argument("--config", default="config.toml")
    r.add_argument("--state", default="state.json", help="plik z zapamiętanymi terminami")
    r.add_argument("--once", action="store_true", help="jedna runda i koniec")
    r.add_argument("--minutes", type=float, help="zakończ po tylu minutach (domyślnie: bez końca)")
    r.add_argument("--interval", type=float, help="sekundy między rundami (nadpisuje config.toml)")
    r.add_argument("--dry-run", action="store_true", help="nie wysyłaj na Telegram, tylko wypisz")
    r.set_defaults(func=cmd_run)

    provinces = ", ".join(PROVINCES.values())
    q = sub.add_parser(
        "search", help="szukaj terminów u specjalisty w województwie/powiecie/mieście (API NFZ i lekarzebezkolejki.pl)",
        description="Kolejki NFZ (prognoza czasu oczekiwania z oficjalnego API, cały region) oraz wolne terminy "
                    "online (konkretne godziny z lekarzebezkolejki.pl, w promieniu od miasta).",
    )
    q.add_argument("--spec", help="specjalność, np. ortopeda (lista: --list-specs)")
    q.add_argument("--benefit", help="własna nazwa świadczenia NFZ (fragment; podpowiedzi: --list-benefits)")
    q.add_argument("--province", "--woj", help=f"województwo: {provinces} (albo kod NFZ 01–16)")
    q.add_argument("--county", "--powiat", help="powiat, np. krakowski albo Kraków (lista: --list-counties)")
    q.add_argument("--city", "--miasto", help="miasto, np. Kraków")
    q.add_argument("--online-city", help="adres lekarzebezkolejki.pl/<spec>/<miasto>, gdy samo miasto nie wystarcza")
    q.add_argument("--radius", type=int, default=25, help="promień wyszukiwania online w km (domyślnie 25)")
    q.add_argument("--urgent", action="store_true", help="skierowanie pilne (przypadek pilny)")
    age = q.add_mutually_exclusive_group()
    age.add_argument("--adults", dest="age", action="store_const", const="adults", help="tylko poradnie dla dorosłych")
    age.add_argument("--children", dest="age", action="store_const", const="children", help="tylko dla dzieci")
    q.set_defaults(age="all")
    q.add_argument("--followups", action="store_true", help="online także wizyty kontrolne NFZ")
    q.add_argument("--source", choices=["all", "nfz", "online"], default="all", help="które źródło (domyślnie oba)")
    q.add_argument("--limit", type=int, default=15, help="ile pozycji pokazać (domyślnie 15)")
    q.add_argument("--max-days", type=int, default=0, help="przy pilnowaniu: powiadom o kolejce ≤ tylu dni")
    q.add_argument("--save", action="store_true", help="zapisz wyszukiwanie do pilnowania (search-watch)")
    q.add_argument("--search-config", default="search.toml")
    q.add_argument("--list-specs", action="store_true", help="pokaż specjalności z listy")
    q.add_argument("--list-benefits", metavar="TEKST", help="pokaż nazwy świadczeń NFZ pasujące do tekstu")
    q.add_argument("--list-counties", action="store_true", help="pokaż powiaty województwa (z --province)")
    q.set_defaults(func=cmd_search)

    w = sub.add_parser("search-watch", help="pilnuj regionu zapisanego w search.toml i wysyłaj powiadomienia")
    w.add_argument("--search-config", default="search.toml")
    w.add_argument("--state", default="search_state.json", help="plik z zapamiętanymi kolejkami i terminami")
    w.add_argument("--once", action="store_true", help="jedna runda i koniec")
    w.add_argument("--minutes", type=float, help="zakończ po tylu minutach (domyślnie: bez końca)")
    w.add_argument("--dry-run", action="store_true", help="nie wysyłaj na Telegram, tylko wypisz")
    w.set_defaults(func=cmd_search_watch)

    t = sub.add_parser("test-notify", help="wyślij wiadomość testową na Telegram")
    t.set_defaults(func=cmd_test_notify)

    c = sub.add_parser("telegram-chats", help="pokaż TELEGRAM_CHAT_ID rozmów z botem")
    c.add_argument("token", nargs="?")
    c.set_defaults(func=cmd_telegram_chats)
    return p


def main(argv=None):
    # Na Windowsie wyjście przekierowane do pliku/potoku ma stronę kodową bez „✓” i emoji – nie wywracaj się na nich.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        code = args.func(args)
    except (ConfigError, ClinicError, NfzApiError) as exc:
        print(f"Błąd: {exc}", file=sys.stderr)
        code = 2
    except requests.RequestException as exc:
        print(f"Błąd połączenia: {describe_error(exc)}", file=sys.stderr)
        code = 1
    except KeyboardInterrupt:
        code = 130
    sys.exit(code or 0)
