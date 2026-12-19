"""Okienkowa wersja Terminatora NFZ: przychodnia -> lekarze -> pilnowanie, z ikoną przy zegarku."""

import queue
import re
import sys
import threading
import webbrowser
from datetime import datetime

import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import requests

from . import appdata, config
from .clinic import ClinicError
from .client import fetch_clinic, fetch_tile, make_session
from .config import VISIT_TYPES, ConfigError, load_config, normalize_clinic_url
from .desktop_notify import combined_sender, show_popup
from .lbk_search import online_summary, wanted_slots
from .nfz_api import (
    PROVINCES, SOURCE_NOTE, NfzApiError, as_of_text, county_hint, filter_queues, for_children, list_counties,
    short_provider,
)
from .notify import bot_name, find_chats, telegram_sender
from .region_watch import (
    SearchConfig, describe_sources, load_search_config, region_watch, search_nfz_region, search_online, set_search_active,
    validate_search_config, write_search_config,
)
from .specialties import SPECIALTIES
from .watch import WEEKDAYS, watch
from .wizard import listing_order, read_env, status_summary, update_env, write_config

TITLE = "Terminator NFZ"
SITE_URL = config.BASE_URL
CHECKED, UNCHECKED = "☑", "☐"
VISIT_OPTIONS = [("Tylko NFZ", ["nfz"]), ("Tylko prywatne", ["prywatna"]), ("NFZ i prywatne", ["nfz", "prywatna"])]
ROUND_RE = re.compile(r"^\d{4}-\d\d-\d\d (\d\d:\d\d):\d\d (.*)$")
# Pierwsza linia z watch(): „Przychodnia X: pilnuję 2 lekarzy: Anna Kowalska, Jan Nowak”.
WATCHING_RE = re.compile(r"^(.*): pilnuję \d+ lekarzy: (.*)$")
# Pierwsza linia z region_watch(): „ortopeda – małopolskie, Kraków: pilnuję w regionie (kolejki NFZ co 60 min, …)”.
REGION_RE = re.compile(r"^(.*): pilnuję w regionie \((.*)\)$")
ALL_COUNTIES = "(cały region)"
AGE_OPTIONS = [("Wszyscy", "all"), ("Dorośli", "adults"), ("Dzieci", "children")]
RADIUS_OPTIONS = ["5", "10", "25", "50", "100"]


# --- czyste funkcje (testowane bez okien) ---------------------------------------------------------------------------

def friendly_status(msg):
    """Linia podsumowania rundy z watch() -> zdanie dla człowieka; None, gdy to nie podsumowanie rundy."""
    m = ROUND_RE.match(msg)
    if not m:
        return None
    clock, rest = m.groups()
    if rest.startswith("NFZ:"):
        if "NOWE:" in rest:
            return f"{clock} – jest krótsza kolejka NFZ!"
        return f"{clock} – kolejki NFZ sprawdzone: {rest[4:].strip()}"
    if rest.startswith("ONLINE:"):
        if "NOWE:" in rest:
            return f"{clock} – znaleziono wolny termin!"
        return f"{clock} – terminy online sprawdzone: {rest[7:].strip()}"
    if "NOWE:" in rest:
        return f"{clock} – znaleziono wolny termin!"
    if "ERROR" in rest or "UNKNOWN" in rest:
        return f"{clock} – nie udało się sprawdzić wszystkich lekarzy, spróbuję ponownie"
    return f"{clock} – sprawdzone, na razie brak nowych terminów"


def doctor_rows(doctors):
    """Lekarze pogrupowani według poradni: lista ("unit", nazwa) i ("doctor", Doctor)."""
    rows, unit = [], None
    for doctor in listing_order(doctors):
        if (doctor.unit, doctor.specialty_id) != unit:
            unit = (doctor.unit, doctor.specialty_id)
            rows.append(("unit", doctor.unit or "Bez nazwy poradni"))
        rows.append(("doctor", doctor))
    return rows


def selection_error(chosen):
    if not chosen:
        return "Zaznacz co najmniej jednego lekarza (kliknij jego nazwisko)."
    return None


def visit_choice_index(visit_types):
    for i, (_, types) in enumerate(VISIT_OPTIONS):
        if sorted(types) == sorted(visit_types):
            return i
    return 0


def queue_rows(queues):
    """Kolejki NFZ -> wiersze tabeli: (oczekiwanie, placówka, miejscowość, adres, telefon)."""
    return [
        (q.wait_text or "brak prognozy", short_provider(q.provider) + (" – dla dzieci" if for_children(q) else ""),
         q.locality.title(), q.address.title(), q.phone)
        for q in queues
    ]


def slot_rows(results, include_followups=False):
    """Wolne terminy z wyszukiwania online -> (kiedy, rodzaj, lekarz, placówka, adres rezerwacji), od najbliższego."""
    rows = []
    for doctor, status in results:
        for slot in wanted_slots(status, include_followups):
            where = ", ".join(x for x in (doctor.clinic, doctor.address) if x)
            url = config.BASE_URL + slot.booking_path if slot.booking_path else doctor.url
            rows.append((slot.when, (f"{WEEKDAYS[slot.when.weekday()]} {slot.when:%d.%m %H:%M}", slot.label, doctor.name,
                                     where, url)))
    return [row for _, row in sorted(rows, key=lambda r: r[0])]


def parse_max_days(text):
    """Pole „powiadom, gdy oczekiwanie ≤ … dni”: (liczba dni albo 0 = bez progu, komunikat błędu albo None)."""
    text = (text or "").strip()
    if not text:
        return 0, None
    if not text.isdigit() or int(text) > 3650:
        return 0, "Liczba dni musi być liczbą całkowitą (np. 30) albo zostaw pole puste."
    return int(text), None


def spec_key(label):
    """Nazwa z listy rozwijanej („Ortopeda”) -> klucz specjalności („ortopeda”); własny tekst bez zmian."""
    return next((s.key for s in SPECIALTIES if s.label == label), label.strip())


class TelegramSection:
    """Opcjonalne połączenie z Telegramem (wspólne .env); każdy widok z przyciskiem „Pilnuj” ma swoją kopię."""

    def __init__(self, app, parent):
        self.app = app
        self.before = None  # widżet, przed którym pokazać ramkę z ustawieniami
        self.open_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            parent, text="Wysyłaj też na telefon przez Telegram (opcjonalnie)", variable=self.open_var,
            command=self.toggle,
        ).pack(anchor="w", pady=(8, 0))
        self.frame = ttk.Frame(parent, padding=(24, 4, 0, 0))
        self.status = ttk.Label(self.frame, wraplength=640, justify="left")
        self.status.pack(anchor="w")
        self.help = ttk.Label(
            self.frame, style="Hint.TLabel", wraplength=640, justify="left",
            text="Na Telegramie napisz do @BotFather, wyślij mu /newbot i nadaj nazwę. "
                 "Dostaniesz długi klucz (np. 123456:ABC…) – wklej go tutaj.",
        )
        self.row = ttk.Frame(self.frame)
        self.token = tk.StringVar()
        ttk.Entry(self.row, textvariable=self.token, show="•", width=50).pack(side="left")
        self.button = ttk.Button(self.row, text="Połącz", command=self.connect)
        self.button.pack(side="left", padx=(8, 0))
        self.bot = None
        self.refresh()

    def refresh(self):
        """Stan z .env (mógł się zmienić w drugim widoku)."""
        if self.configured():
            self.open_var.set(True)
            self._connected()
        elif self.open_var.get() and not self.bot:
            self._ask_token()

    @staticmethod
    def configured():
        env = read_env(appdata.env_path())
        return bool(env.get("TELEGRAM_TOKEN") and env.get("TELEGRAM_CHAT_ID"))

    def wanted_but_missing(self):
        return self.open_var.get() and not self.configured()

    def _show_frame(self):
        if self.before is not None:
            self.frame.pack(anchor="w", fill="x", before=self.before)
        else:
            self.frame.pack(anchor="w", fill="x")

    def toggle(self):
        if self.open_var.get():
            self._show_frame()
            if not self.configured():
                self._ask_token()
        else:
            self.frame.pack_forget()
            if self.configured():
                update_env(appdata.env_path(), {"TELEGRAM_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
                self.status.configure(text="")

    def _ask_token(self):
        self.bot = None
        self.status.configure(text="", style="TLabel")
        self.help.pack(anchor="w")
        self.row.pack(anchor="w", pady=(4, 0))
        self.button.configure(text="Połącz")

    def _connected(self):
        self.help.pack_forget()
        self.row.pack_forget()
        self.status.configure(text="✓ Telegram połączony – powiadomienia przyjdą też na telefon.", style="Ok.TLabel")
        if self.open_var.get():
            self._show_frame()

    def connect(self):
        token = self.token.get().strip()
        if not token:
            self.status.configure(text="Wklej klucz od @BotFather.", style="Error.TLabel")
            return
        self.button.state(["disabled"])
        self.status.configure(text="Sprawdzam…", style="Hint.TLabel")
        self.app.run_in_thread(self._worker, token, self.bot)

    def _worker(self, token, bot):
        ui = self.app.ui
        try:
            if bot is None:
                name = bot_name(token)
                if not name:
                    ui(self._error, "Telegram nie rozpoznaje tego klucza. Skopiuj go jeszcze raz od @BotFather.")
                    return
                ui(self._wait_for_message, name)
                return
            chats = find_chats(token)
            if not chats:
                ui(self._error, f"Nie widzę jeszcze wiadomości. Napisz cokolwiek do @{bot} i kliknij ponownie.")
                return
            chat_id, _label = chats[-1]
            telegram_sender(token, chat_id)("✅ Terminator NFZ połączony. Tutaj przyjdą powiadomienia o wolnych terminach.")
            update_env(appdata.env_path(), {"TELEGRAM_TOKEN": token, "TELEGRAM_CHAT_ID": str(chat_id)})
            ui(self._connected)
        except (requests.RequestException, RuntimeError, SystemExit):
            ui(self._error, "Nie udało się połączyć z Telegramem. Sprawdź internet i spróbuj ponownie.")
        finally:
            ui(lambda: self.button.state(["!disabled"]))

    def _error(self, text):
        self.status.configure(text=text, style="Error.TLabel")

    def _wait_for_message(self, name):
        self.bot = name
        self.help.pack_forget()  # instrukcja o BotFatherze już niepotrzebna
        self.status.configure(
            text=f"✓ Bot @{name} znaleziony. Teraz otwórz go na Telegramie, napisz cokolwiek (np. „cześć”) "
                 "i kliknij „Sprawdź”.",
            style="TLabel",
        )
        self.button.configure(text="Sprawdź")


# --- aplikacja ------------------------------------------------------------------------------------------------------

class App:
    def __init__(self, root, autostart=False):
        self.root = root
        self.calls = queue.Queue()
        self.clinic = None
        self.rows = {}  # id wiersza Treeview -> Doctor
        self.checked = set()  # klucze zaznaczonych lekarzy
        self.load_generation = 0
        self.stop_event = None
        self.wake_event = None
        self.worker = None
        self.tray = None
        self.hide_hint_shown = False
        self.quitting = False

        root.title(TITLE)
        root.geometry("780x700")
        root.minsize(680, 640)
        self._set_style()
        self._set_window_icon()

        self.mode = "clinic"  # co pilnuje widok 3: "clinic" (przychodnia) albo "region"
        self.cfg = None
        self.region_cfg = None
        self.nfz_cache = {}  # (świadczenie, województwo, pilny, wiek) -> (czas, kolejki)
        self.search_generation = 0

        self.clinic_view = self._build_clinic_view()
        self.doctors_view = self._build_doctors_view()
        self.search_view = self._build_search_view()
        self.watch_view = self._build_watch_view()

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._start_tray()
        self._poll()

        cfg = self._saved_config()
        region = self._saved_region_config()
        if region and region.active:
            self.cfg = cfg
            self.start_region_watch(region)
        elif cfg:
            self.start_watch(cfg)
        else:
            self.show(self.clinic_view)
        if (region and region.active or cfg) and autostart and self.tray:
            root.withdraw()

    # --- infrastruktura

    def _set_style(self):
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        base = ("Segoe UI", 10)
        style.configure(".", font=base)
        style.configure("Title.TLabel", font=("Segoe UI", 16, "bold"))
        style.configure("Hint.TLabel", foreground="#555555")
        style.configure("Error.TLabel", foreground="#c62828")
        style.configure("Ok.TLabel", foreground="#2e7d32")
        style.configure("Status.TLabel", font=("Segoe UI", 12, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 11, "bold"))
        style.configure("Treeview", rowheight=26)

    def _set_window_icon(self):
        try:
            from PIL import ImageTk

            from .icon import make_icon_image

            self._icon_photo = ImageTk.PhotoImage(make_icon_image(64))
            self.root.iconphoto(True, self._icon_photo)
        except ImportError:  # Pillow niezainstalowany – zostaje domyślna ikona
            pass

    def ui(self, fn, *args):
        """Wywołanie fn w wątku Tk (z dowolnego wątku)."""
        self.calls.put((fn, args))

    def _poll(self):
        try:
            while True:
                fn, args = self.calls.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        self.root.after(150, self._poll)

    def run_in_thread(self, fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    def show(self, view):
        for frame in (self.clinic_view, self.doctors_view, self.search_view, self.watch_view):
            frame.pack_forget()
        view.pack(fill="both", expand=True)

    def _saved_config(self):
        try:
            return load_config(appdata.config_path()) if appdata.config_path().exists() else None
        except ConfigError:
            return None

    def _saved_region_config(self):
        path = appdata.search_config_path()
        try:
            return load_search_config(path) if path.exists() else None
        except ConfigError:
            return None

    # --- widok 1: przychodnia

    def _build_clinic_view(self):
        f = ttk.Frame(self.root, padding=24)
        ttk.Label(f, text="Szukam terminu do lekarza", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            f, style="Hint.TLabel", wraplength=680, justify="left",
            text="1. Otwórz lekarzebezkolejki.pl i znajdź swoją przychodnię.\n"
                 "2. Skopiuj adres strony przychodni z paska przeglądarki (Ctrl+C).\n"
                 "3. Wklej go poniżej (Ctrl+V) i kliknij „Dalej”.",
        ).pack(anchor="w", pady=(8, 12))
        ttk.Button(f, text="Otwórz lekarzebezkolejki.pl", command=lambda: webbrowser.open(SITE_URL)).pack(anchor="w")

        ttk.Label(f, text="Adres przychodni:").pack(anchor="w", pady=(20, 4))
        self.url_var = tk.StringVar()
        entry = ttk.Entry(f, textvariable=self.url_var, font=("Segoe UI", 11))
        entry.pack(fill="x")
        entry.bind("<Return>", lambda _e: self.load_clinic())
        ttk.Label(f, style="Hint.TLabel", text="np. https://lekarzebezkolejki.pl/placowka/NazwaPrzychodni.Miasto").pack(
            anchor="w", pady=(4, 0)
        )

        self.clinic_msg = ttk.Label(f, style="Error.TLabel", wraplength=680, justify="left")
        self.clinic_msg.pack(anchor="w", pady=(12, 0))
        self.clinic_next = ttk.Button(f, text="Dalej  →", style="Accent.TButton", command=self.load_clinic)
        self.clinic_next.pack(anchor="e", pady=(16, 0), ipadx=12, ipady=4)

        ttk.Separator(f).pack(fill="x", pady=(28, 16))
        ttk.Label(f, text="Masz skierowanie do specjalisty?", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(
            f, style="Hint.TLabel", wraplength=680, justify="left",
            text="Znajdę najkrótsze kolejki NFZ w całym województwie, powiecie albo mieście (dane NFZ) "
                 "i wolne terminy online u lekarzy w okolicy – bez wybierania przychodni.",
        ).pack(anchor="w", pady=(4, 8))
        ttk.Button(f, text="Szukaj specjalisty w regionie  →", command=self.open_search).pack(anchor="w", ipadx=8, ipady=2)
        return f

    def load_clinic(self, preselect=None):
        self.clinic_msg.configure(text="Wczytuję listę lekarzy…", style="Hint.TLabel")
        self.clinic_next.state(["disabled"])
        self.run_in_thread(self._load_clinic_worker, self.url_var.get(), preselect)

    def _load_clinic_worker(self, url, preselect):
        try:
            clinic = fetch_clinic(make_session(), normalize_clinic_url(url))
        except (ConfigError, ClinicError) as exc:
            self.ui(self._clinic_failed, str(exc))
        except requests.RequestException:
            self.ui(self._clinic_failed, "Nie udało się otworzyć strony. Sprawdź adres i połączenie z internetem.")
        else:
            self.ui(self._clinic_loaded, clinic, preselect)

    def _clinic_failed(self, text):
        self.clinic_next.state(["!disabled"])
        self.clinic_msg.configure(text=text, style="Error.TLabel")
        self.show(self.clinic_view)

    def _clinic_loaded(self, clinic, preselect):
        self.clinic_next.state(["!disabled"])
        self.clinic_msg.configure(text="")
        self.clinic = clinic
        self.clinic_name.configure(text=clinic.name)
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        selected_ids, visit_types = preselect or ([], ["nfz"])
        self.checked = {d.key for d in clinic.doctors if d.id in selected_ids}
        unit = ""
        for kind, item in doctor_rows(clinic.doctors):
            if kind == "unit":
                unit = self.tree.insert("", "end", text=item, open=True, tags=("unit",))
            else:
                row = self.tree.insert(unit, "end", values=(item.description, "sprawdzam…"))
                self.rows[row] = item
                self._draw_check(row)
        self.visit_var.set(visit_choice_index(visit_types))
        self.doctors_msg.configure(text="")
        self.show(self.doctors_view)
        self.load_generation += 1
        self.run_in_thread(self._load_statuses, self.load_generation, list(self.rows.items()))

    def _load_statuses(self, generation, rows):
        session = make_session()
        for row, doctor in rows:
            if generation != self.load_generation:
                return
            try:
                status = status_summary(fetch_tile(session, doctor))
            except requests.RequestException:
                status = "?"
            self.ui(self._set_status, generation, row, status)
            threading.Event().wait(config.DELAY_BETWEEN_DOCTORS_S)

    def _set_status(self, generation, row, status):
        if generation == self.load_generation and self.tree.exists(row):
            self.tree.set(row, "status", status)

    # --- widok 2: lekarze

    def _build_doctors_view(self):
        f = ttk.Frame(self.root, padding=24)
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Button(top, text="←  Inna przychodnia", command=lambda: self.show(self.clinic_view)).pack(side="left")
        self.clinic_name = ttk.Label(f, style="Title.TLabel", wraplength=700)
        self.clinic_name.pack(anchor="w", pady=(12, 0))
        ttk.Label(
            f, style="Hint.TLabel", wraplength=700, justify="left",
            text="Kliknij lekarza, którego mam pilnować (można kilku). „zajęte” = wszystko zajęte, warto pilnować; "
                 "„—” = ten lekarz nie zapisuje przez internet, tylko telefonicznie.",
        ).pack(anchor="w", pady=(4, 8))

        box = ttk.Frame(f)
        box.pack(fill="both", expand=True)
        # Mała wysokość startowa: lista rośnie, gdy jest miejsce, ale nie spycha poniżej okna opcji i przycisku „Zacznij”.
        self.tree = ttk.Treeview(
            box, columns=("desc", "status"), show="tree headings", selectmode="none", height=5
        )
        for col, text, width in (("#0", "Lekarz", 340), ("desc", "Specjalność", 180), ("status", "Najbliższy termin", 170)):
            self.tree.heading(col, text=text, anchor="w")
            self.tree.column(col, width=width, minwidth=60, anchor="w")
        self.check_images = self._checkbox_images()
        self.tree.tag_configure("unit", font=("Segoe UI", 10, "bold"), background="#eeeeee")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self.toggle_doctor)

        options = ttk.Frame(f)
        options.pack(fill="x", pady=(12, 0))
        ttk.Label(options, text="Jakie wizyty:").pack(side="left")
        self.visit_var = tk.IntVar(value=0)
        for i, (label, _) in enumerate(VISIT_OPTIONS):
            ttk.Radiobutton(options, text=label, variable=self.visit_var, value=i).pack(side="left", padx=(8, 0))

        self.autostart_var = tk.BooleanVar(value=appdata.autostart_enabled())
        if appdata.IS_WINDOWS:
            ttk.Checkbutton(f, text="Uruchamiaj razem z Windowsem i od razu pilnuj", variable=self.autostart_var).pack(
                anchor="w", pady=(8, 0)
            )

        self.telegram = TelegramSection(self, f)

        bottom = ttk.Frame(f)
        bottom.pack(fill="x", pady=(12, 0))
        self.telegram.before = bottom
        self.telegram.refresh()
        self.doctors_msg = ttk.Label(bottom, style="Error.TLabel")
        self.doctors_msg.pack(side="left")
        ttk.Button(bottom, text="Zacznij pilnować  →", style="Accent.TButton", command=self.save_and_start).pack(
            side="right", ipadx=12, ipady=4
        )
        return f

    def toggle_doctor(self, event):
        row = self.tree.identify_row(event.y)
        doctor = self.rows.get(row)
        if not doctor:
            return "break"
        if doctor.key in self.checked:
            self.checked.discard(doctor.key)
        else:
            self.checked.add(doctor.key)
        self._draw_check(row)
        self.doctors_msg.configure(text="")
        return "break"

    def _draw_check(self, row):
        doctor = self.rows[row]
        on = doctor.key in self.checked
        if self.check_images:
            self.tree.item(row, text=" " + doctor.name, image=self.check_images[on])
        else:
            self.tree.item(row, text=f"{CHECKED if on else UNCHECKED} {doctor.name}")

    def _checkbox_images(self):
        """Pole wyboru jako obrazek (czytelniejsze niż znak ☐); bez Pillow zostaje znak."""
        try:
            from PIL import Image, ImageDraw, ImageTk
        except ImportError:
            return None
        size = 18
        images = []
        for on in (False, True):
            img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            draw.rectangle((1, 1, size - 2, size - 2), fill="#1976d2" if on else "white", outline="#555555", width=1)
            if on:
                draw.line((4, 9, 8, 13, 14, 5), fill="white", width=2)
            images.append(ImageTk.PhotoImage(img))
        return images

    def save_and_start(self):
        chosen = [d for d in self.rows.values() if d.key in self.checked]
        error = selection_error(chosen)
        if error:
            self.doctors_msg.configure(text=error)
            return
        if self.telegram.wanted_but_missing():
            self.doctors_msg.configure(text="Dokończ łączenie z Telegramem albo odznacz tę opcję.")
            return
        visit_types = VISIT_OPTIONS[self.visit_var.get()][1]
        write_config(appdata.config_path(), self.clinic, chosen, visit_types, 90)
        try:
            appdata.set_autostart(self.autostart_var.get())
        except OSError:
            pass  # brak dostępu do rejestru nie powinien blokować pilnowania
        self.load_generation += 1  # przerywa wczytywanie statusów
        self.start_watch(load_config(appdata.config_path()))

    # --- widok 2b: szukanie w regionie

    def _build_search_view(self):
        f = ttk.Frame(self.root, padding=(20, 14))
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Button(top, text="←  Wróć", command=lambda: self.show(self.clinic_view)).pack(side="left")
        ttk.Label(top, text="Specjalista w regionie (NFZ)", style="Title.TLabel").pack(side="left", padx=(12, 0))

        form = ttk.Frame(f)
        form.pack(fill="x", pady=(10, 0))
        for col in (1, 3):
            form.columnconfigure(col, weight=1)
        self.s_spec = tk.StringVar(value=SPECIALTIES[0].label)
        self.s_province = tk.StringVar()
        self.s_county = tk.StringVar(value=ALL_COUNTIES)
        self.s_city = tk.StringVar()
        self.s_radius = tk.StringVar(value="25")
        self.s_age = tk.StringVar(value=AGE_OPTIONS[0][0])
        self.s_urgent = tk.BooleanVar(value=False)

        def field(row, col, label, widget):
            ttk.Label(form, text=label).grid(row=row, column=col, sticky="w", padx=(0 if col == 0 else 16, 6), pady=3)
            widget.grid(row=row, column=col + 1, sticky="ew", pady=3)

        field(0, 0, "Specjalność:", ttk.Combobox(form, textvariable=self.s_spec, values=[s.label for s in SPECIALTIES]))
        province = ttk.Combobox(form, textvariable=self.s_province, values=list(PROVINCES.values()), state="readonly")
        province.bind("<<ComboboxSelected>>", lambda _e: self._load_counties())
        field(0, 2, "Województwo:", province)
        self.s_county_box = ttk.Combobox(form, textvariable=self.s_county, values=[ALL_COUNTIES], state="readonly")
        field(1, 0, "Powiat:", self.s_county_box)
        city = ttk.Entry(form, textvariable=self.s_city)
        city.bind("<Return>", lambda _e: self.run_search())
        field(1, 2, "Miasto:", city)
        field(2, 0, "Dla kogo:", ttk.Combobox(form, textvariable=self.s_age, values=[a for a, _ in AGE_OPTIONS],
                                               state="readonly"))
        radius = ttk.Frame(form)
        ttk.Combobox(radius, textvariable=self.s_radius, values=RADIUS_OPTIONS, width=5).pack(side="left")
        ttk.Label(radius, text="km od miasta (terminy online)", style="Hint.TLabel").pack(side="left", padx=(6, 0))
        field(2, 2, "Promień:", radius)

        actions = ttk.Frame(f)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(actions, text="Skierowanie pilne", variable=self.s_urgent).pack(side="left")
        self.s_button = ttk.Button(actions, text="Szukaj", style="Accent.TButton", command=self.run_search)
        self.s_button.pack(side="right", ipadx=12)
        self.s_msg = ttk.Label(f, style="Hint.TLabel", wraplength=730, justify="left")
        self.s_msg.pack(anchor="w", pady=(4, 2))

        self.s_tabs = ttk.Notebook(f)
        self.s_tabs.pack(fill="both", expand=True)
        nfz_tab = ttk.Frame(self.s_tabs, padding=4)
        self.s_nfz_tree = self._results_tree(nfz_tab, (
            ("wait", "Oczekiwanie", 105), ("place", "Placówka", 250), ("loc", "Miejscowość", 125),
            ("addr", "Adres", 130), ("phone", "Telefon", 110),
        ))
        self.s_nfz_tree.bind("<Double-1>", self._copy_phone)
        self.s_nfz_note = ttk.Label(nfz_tab, style="Hint.TLabel", wraplength=720, justify="left")
        self.s_nfz_note.pack(anchor="w", pady=(4, 0))
        self.s_tabs.add(nfz_tab, text="Kolejki NFZ (prognoza)")
        online_tab = ttk.Frame(self.s_tabs, padding=4)
        self.s_online_tree = self._results_tree(online_tab, (
            ("when", "Termin", 110), ("kind", "Wizyta", 140), ("doctor", "Lekarz", 170), ("where", "Placówka", 300),
        ))
        self.s_online_tree.bind("<Double-1>", self._open_booking)
        self.s_online_urls = {}
        self.s_online_note = ttk.Label(online_tab, style="Hint.TLabel", wraplength=720, justify="left")
        self.s_online_note.pack(anchor="w", pady=(4, 0))
        self.s_tabs.add(online_tab, text="Wolne terminy online")

        notify = ttk.Frame(f)
        notify.pack(fill="x", pady=(8, 0))
        ttk.Label(notify, text="Powiadom o kolejce NFZ do").pack(side="left")
        self.s_max_days = tk.StringVar()
        ttk.Entry(notify, textvariable=self.s_max_days, width=5).pack(side="left", padx=4)
        ttk.Label(notify, text="dni (puste = o każdej krótszej od dzisiejszej najkrótszej)", style="Hint.TLabel").pack(
            side="left"
        )
        self.s_telegram = TelegramSection(self, f)
        bottom = ttk.Frame(f)
        bottom.pack(fill="x", pady=(8, 0))
        self.s_telegram.before = bottom
        self.s_telegram.refresh()
        self.s_watch_msg = ttk.Label(bottom, style="Error.TLabel", wraplength=480, justify="left")
        self.s_watch_msg.pack(side="left")
        ttk.Button(bottom, text="Pilnuj i powiadamiaj  →", style="Accent.TButton", command=self.save_and_watch_region).pack(
            side="right", ipadx=12, ipady=4
        )
        return f

    def _results_tree(self, parent, columns):
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True)
        tree = ttk.Treeview(box, columns=[c for c, _, _ in columns], show="headings", selectmode="browse", height=6)
        for col, text, width in columns:
            tree.heading(col, text=text, anchor="w")
            tree.column(col, width=width, minwidth=50, anchor="w")
        scroll = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return tree

    def open_search(self, cfg=None):
        cfg = cfg or self.region_cfg or self._saved_region_config()
        if cfg:
            self._fill_search_form(cfg)
        self.s_telegram.refresh()
        self.show(self.search_view)

    def _fill_search_form(self, cfg):
        self.s_spec.set(cfg.specialty.label if cfg.spec in {s.key for s in SPECIALTIES} else cfg.spec)
        self.s_province.set(PROVINCES.get(cfg.province, ""))
        self.s_county.set(cfg.county or ALL_COUNTIES)
        self.s_city.set(cfg.locality)
        self.s_radius.set(str(cfg.lbk_radius_km))
        self.s_age.set(next((label for label, value in AGE_OPTIONS if value == cfg.age), AGE_OPTIONS[0][0]))
        self.s_urgent.set(cfg.urgent)
        self.s_max_days.set(str(cfg.max_days) if cfg.max_days else "")
        if cfg.province:
            self._load_counties(keep=cfg.county)

    def _load_counties(self, keep=""):
        province = self.s_province.get()
        if not keep:
            self.s_county.set(ALL_COUNTIES)
        self.s_county_box.configure(values=[ALL_COUNTIES])
        if province:
            self.run_in_thread(self._counties_worker, province)

    def _counties_worker(self, province):
        try:
            names = list_counties(make_session(), province)
        except (requests.RequestException, NfzApiError):
            return  # lista powiatów to tylko podpowiedź – bez niej można szukać po mieście
        self.ui(self._set_counties, province, names)

    def _set_counties(self, province, names):
        if self.s_province.get() == province:
            self.s_county_box.configure(values=[ALL_COUNTIES] + [n.title() for n in names])

    def _form_config(self):
        """Ustawienia z formularza -> (SearchConfig, None) albo (None, komunikat błędu)."""
        max_days, error = parse_max_days(self.s_max_days.get())
        if error:
            return None, error
        province_name = self.s_province.get()
        province = next((code for code, name in PROVINCES.items() if name == province_name), "")
        county = self.s_county.get()
        try:
            radius = int(self.s_radius.get())
        except ValueError:
            return None, "Promień podaj w kilometrach, np. 25."
        try:
            cfg = validate_search_config(SearchConfig(
                spec=spec_key(self.s_spec.get()),
                province=province,
                county="" if county == ALL_COUNTIES else county,
                locality=self.s_city.get().strip(),
                urgent=self.s_urgent.get(),
                age=dict(AGE_OPTIONS).get(self.s_age.get(), "all"),
                max_days=max_days,
                lbk_radius_km=radius,
            ))
        except ConfigError as exc:
            return None, str(exc)
        return cfg, None

    def run_search(self):
        cfg, error = self._form_config()
        if error:
            self.s_msg.configure(text=error, style="Error.TLabel")
            return
        self.s_msg.configure(text="Szukam… (kolejki NFZ z całego województwa i terminy online w okolicy)", style="Hint.TLabel")
        self.s_button.state(["disabled"])
        self.search_generation += 1
        self.run_in_thread(self._search_worker, self.search_generation, cfg)

    def _search_worker(self, generation, cfg):
        session = make_session()
        queues = online = all_queues = None
        errors = []
        if cfg.nfz_enabled:
            key = (cfg.nfz_benefit, cfg.province, cfg.urgent, cfg.age)
            cached = self.nfz_cache.get(key)
            try:
                if cached and (datetime.now() - cached[0]).total_seconds() < 600:
                    all_queues = cached[1]
                else:
                    all_queues = search_nfz_region(session, cfg)
                    self.nfz_cache[key] = (datetime.now(), all_queues)
                queues = filter_queues(all_queues, cfg.county, cfg.locality, include_wards=True)
            except (requests.RequestException, NfzApiError):
                errors.append("Nie udało się pobrać kolejek z API NFZ – sprawdź internet i spróbuj ponownie.")
        if cfg.lbk_enabled:
            try:
                search, results = search_online(session, cfg)
                online = (search, results)
            except ClinicError as exc:
                errors.append(str(exc))
            except requests.RequestException:
                errors.append("Nie udało się otworzyć lekarzebezkolejki.pl – sprawdź internet.")
        hint = county_hint(all_queues) if cfg.nfz_enabled and queues == [] and all_queues else ""
        self.ui(self._search_done, generation, cfg, queues, online, errors, hint)

    def _search_done(self, generation, cfg, queues, online, errors, hint=""):
        if generation != self.search_generation:
            return
        self.s_button.state(["!disabled"])
        self.s_nfz_tree.delete(*self.s_nfz_tree.get_children())
        self.s_online_tree.delete(*self.s_online_tree.get_children())
        self.s_online_urls.clear()

        parts = []
        if queues is not None:
            for row in queue_rows(queues):
                self.s_nfz_tree.insert("", "end", values=row)
            stamp = as_of_text(queues)
            self.s_nfz_note.configure(text=(
                f"Prognoza czasu oczekiwania{', ' + stamp if stamp else ''}. Wizytę umawia się telefonicznie – "
                f"dwuklik kopiuje numer. {SOURCE_NOTE}" if queues else
                f"W tym powiecie/mieście NFZ nie podaje poradni. Poradnie są w powiatach: {hint}." if hint else
                "NFZ nie podaje w województwie żadnej poradni dla tej specjalności."
            ))
            shortest = next((q.wait_text for q in queues if q.wait_days is not None), "")
            parts.append(f"kolejki NFZ: {len(queues)}" + (f" (najkrótsza {shortest})" if shortest else ""))
        else:
            self.s_nfz_note.configure(text=(
                "Wybierz województwo, żeby zobaczyć kolejki NFZ." if cfg.nfz_benefit else
                "NFZ nie publikuje kolejek dla tej specjalności (np. kardiologia jest w centralnej e-rejestracji – IKP)."
            ))
        if online is not None:
            search, results = online
            rows = slot_rows(results, cfg.include_followups)
            for row in rows:
                item = self.s_online_tree.insert("", "end", values=row[:4])
                self.s_online_urls[item] = row[4]
            self.s_online_note.configure(text=(
                "Dwuklik otwiera rezerwację w przeglądarce." if rows else online_summary(results, cfg.include_followups)
            ))
            parts.append(f"wolne terminy online: {len(rows)}")
            self.s_tabs.tab(1, text=f"Wolne terminy online ({len(rows)})")
        else:
            self.s_online_note.configure(text="Wpisz miasto, żeby szukać wolnych terminów online (lekarzebezkolejki.pl).")
            self.s_tabs.tab(1, text="Wolne terminy online")
        if queues is not None:
            self.s_tabs.tab(0, text=f"Kolejki NFZ ({len(queues)})")
        if online is not None and slot_rows(online[1], cfg.include_followups):
            self.s_tabs.select(1)
        else:
            self.s_tabs.select(0)
        text = " · ".join(parts)
        if errors:
            self.s_msg.configure(text=" ".join(errors + ([text] if text else [])), style="Error.TLabel")
        else:
            self.s_msg.configure(text=f"Znaleziono – {text}.", style="Hint.TLabel")

    def _copy_phone(self, event):
        row = self.s_nfz_tree.identify_row(event.y)
        if not row:
            return
        phone = self.s_nfz_tree.set(row, "phone")
        if phone:
            self.root.clipboard_clear()
            self.root.clipboard_append(phone)
            self.s_msg.configure(text=f"Skopiowano numer {phone}.", style="Ok.TLabel")

    def _open_booking(self, event):
        url = self.s_online_urls.get(self.s_online_tree.identify_row(event.y))
        if url:
            webbrowser.open(url)

    def save_and_watch_region(self):
        cfg, error = self._form_config()
        if error:
            self.s_watch_msg.configure(text=error)
            return
        if self.s_telegram.wanted_but_missing():
            self.s_watch_msg.configure(text="Dokończ łączenie z Telegramem albo odznacz tę opcję.")
            return
        self.s_watch_msg.configure(text="")
        cfg.active = True
        write_search_config(appdata.search_config_path(), cfg)
        self.start_region_watch(cfg)

    # --- widok 3: pilnowanie

    def _build_watch_view(self):
        f = ttk.Frame(self.root, padding=24)
        self.watch_title = ttk.Label(f, style="Title.TLabel", wraplength=700)
        self.watch_title.pack(anchor="w")
        self.watch_doctors = ttk.Label(f, wraplength=700, justify="left")
        self.watch_doctors.pack(anchor="w", pady=(4, 0))
        self.watch_status = ttk.Label(f, style="Status.TLabel", wraplength=700)
        self.watch_status.pack(anchor="w", pady=(16, 0))
        ttk.Label(
            f, style="Hint.TLabel", wraplength=700, justify="left",
            text="Gdy zwolni się termin, wyskoczy okienko z dźwiękiem i przyciskiem „Zarezerwuj”. "
                 "Możesz zamknąć to okno – program dalej pilnuje (ikona przy zegarku). "
                 "Komputer musi być włączony.",
        ).pack(anchor="w", pady=(8, 12))

        buttons = ttk.Frame(f)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Sprawdź teraz", command=self.check_now).pack(side="left")
        self.pause_button = ttk.Button(buttons, text="Wstrzymaj", command=self.toggle_pause)
        self.pause_button.pack(side="left", padx=(8, 0))
        self.change_button = ttk.Button(buttons, text="Zmień lekarzy", command=self.change_selection)
        self.change_button.pack(side="left", padx=(8, 0))

        ttk.Label(f, text="Historia:", style="Hint.TLabel").pack(anchor="w", pady=(16, 2))
        self.log_box = ScrolledText(f, height=10, font=("Segoe UI", 10), state="disabled", wrap="word")
        self.log_box.pack(fill="both", expand=True)
        return f

    def _sender(self):
        env = read_env(appdata.env_path())
        senders = [lambda text: self.ui(show_popup, self.root, text)]
        if env.get("TELEGRAM_TOKEN") and env.get("TELEGRAM_CHAT_ID"):
            senders.append(telegram_sender(env["TELEGRAM_TOKEN"], env["TELEGRAM_CHAT_ID"]))
        return combined_sender(senders, lambda exc: self.log(f"Nie udało się wysłać na Telegram: {exc}"))

    def _start_worker(self, target, cfg):
        self.pause_button.configure(text="Wstrzymaj")
        self.watch_status.configure(text="Pierwsze sprawdzenie za chwilę…")
        self.show(self.watch_view)
        self.stop_event, self.wake_event = threading.Event(), threading.Event()
        self.worker = threading.Thread(
            target=target, args=(cfg, self._sender(), self.stop_event, self.wake_event), daemon=True
        )
        self.worker.start()
        appdata.keep_awake(True)
        self._update_tray()

    def start_watch(self, cfg):
        self.stop_watch()
        self.mode, self.cfg = "clinic", cfg
        set_search_active(appdata.search_config_path(), False)  # po restarcie wznów przychodnię, nie region
        self.watch_title.configure(text="Pilnuję terminów…")
        self.watch_doctors.configure(text=cfg.clinic_url)
        self.change_button.configure(text="Zmień lekarzy")
        self._start_worker(self._watch_worker, cfg)

    def start_region_watch(self, cfg):
        self.stop_watch()
        self.mode, self.region_cfg = "region", cfg
        self.watch_title.configure(text=f"Szukam: {cfg.title}")
        self.watch_doctors.configure(text="Sprawdzam " + describe_sources(cfg) + ".")
        self.change_button.configure(text="Zmień wyszukiwanie")
        self._start_worker(self._region_worker, cfg)

    def _region_worker(self, cfg, send, stop, wake):
        while not stop.is_set():
            try:
                region_watch(cfg, appdata.search_state_path(), send, out=self.log, stop=stop, wake=wake)
                return
            except (ClinicError, ConfigError, NfzApiError) as exc:
                self.ui(self._region_failed, str(exc))
                return
            except Exception as exc:  # noqa: BLE001 – nieoczekiwany błąd: zapisz i spróbuj ponownie
                self.log(f"Błąd: {exc!r}")
                stop.wait(60)

    def _region_failed(self, text):
        self.stop_watch()
        self.open_search(self.region_cfg)
        self.s_watch_msg.configure(text=text)
        self._restore_window()

    def _watch_worker(self, cfg, send, stop, wake):
        while not stop.is_set():
            try:
                code = watch(cfg, appdata.state_path(), send, out=self.log, stop=stop, wake=wake)
            except (ClinicError, ConfigError) as exc:
                self.ui(self._watch_failed, str(exc))
                return
            except Exception as exc:  # noqa: BLE001 – nieoczekiwany błąd: zapisz i spróbuj ponownie
                self.log(f"Błąd: {exc!r}")
                code = 1
            if code == 0:
                return
            self.log("Strona przychodni nie odpowiada, spróbuję ponownie za chwilę.")
            stop.wait(cfg.interval_seconds)

    def _watch_failed(self, text):
        self.stop_watch()
        self.url_var.set(self.cfg.clinic_url)
        self._clinic_failed(text)
        self._restore_window()

    def stop_watch(self):
        if self.stop_event:
            self.stop_event.set()
            self.wake_event.set()
        self.stop_event = self.wake_event = None
        appdata.keep_awake(False)
        self._update_tray()

    @property
    def watching(self):
        return self.stop_event is not None

    def log(self, msg):
        """Wywoływane z wątku pilnowania. Do log.txt trafia pełna linia, w oknie zdanie dla człowieka."""
        try:
            appdata.append_log(msg if ROUND_RE.match(msg) else f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}")
        except OSError:
            pass
        self.ui(self._show_log, msg)

    def _show_log(self, msg):
        watching = WATCHING_RE.match(msg)
        region = REGION_RE.match(msg)
        if watching:
            self.watch_title.configure(text=watching.group(1))
            self.watch_doctors.configure(text="Pilnuję: " + watching.group(2))
            line = f"{datetime.now():%H:%M} – zaczynam pilnować"
        elif region:
            self.watch_title.configure(text=f"Szukam: {region.group(1)}")
            self.watch_doctors.configure(text=f"Sprawdzam {region.group(2)}.")
            line = f"{datetime.now():%H:%M} – zaczynam pilnować regionu"
        else:
            status = friendly_status(msg)
            if status:
                self.watch_status.configure(text=status)
            line = status or f"{datetime.now():%H:%M} – {msg}"
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def resume(self):
        if self.mode == "region":
            self.start_region_watch(self.region_cfg)
        else:
            self.start_watch(self.cfg)

    def check_now(self):
        if self.watching:
            self.watch_status.configure(text="Sprawdzam…")
            self.wake_event.set()
        else:
            self.resume()

    def toggle_pause(self):
        if self.watching:
            self.stop_watch()
            self.watch_status.configure(text="Wstrzymane – nie pilnuję terminów.")
            self.pause_button.configure(text="Wznów")
        else:
            self.resume()

    def change_selection(self):
        self.stop_watch()
        if self.mode == "region":
            self.open_search(self.region_cfg)
            return
        self.url_var.set(self.cfg.clinic_url)
        self.show(self.clinic_view)
        self.load_clinic(preselect=(self.cfg.doctors, self.cfg.visit_types))

    # --- ikona przy zegarku i zamykanie

    def _start_tray(self):
        try:
            import pystray

            from .icon import make_icon_image
        except ImportError:  # bez pystray zamknięcie okna kończy program
            return

        menu = pystray.Menu(
            pystray.MenuItem("Pokaż okno", lambda: self.ui(self._restore_window), default=True),
            pystray.MenuItem(lambda _item: "Wstrzymaj pilnowanie" if self.watching else "Wznów pilnowanie",
                             lambda: self.ui(self.toggle_pause)),
            pystray.MenuItem("Zakończ", lambda: self.ui(self.quit)),
        )
        self.tray = pystray.Icon("terminator-nfz", make_icon_image(64), TITLE, menu)
        self.tray.run_detached()

    def _update_tray(self):
        if self.tray:
            self.tray.title = f"{TITLE} – pilnuję" if self.watching else f"{TITLE} – wstrzymany"
            self.tray.update_menu()

    def _restore_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def on_close(self):
        if self.tray and self.watching:
            self.root.withdraw()
            if not self.hide_hint_shown:
                self.hide_hint_shown = True
                self.tray.notify("Nadal pilnuję terminów. Ikona jest przy zegarku.", TITLE)
            return
        if self.watching and not messagebox.askyesno(TITLE, "Zamknąć program i przestać pilnować terminów?"):
            return
        self.quit()

    def quit(self):
        if self.quitting:
            return
        self.quitting = True
        self.stop_watch()
        if self.tray:
            self.tray.stop()
        self.root.destroy()


def _dpi_aware():
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    _dpi_aware()
    if not appdata.single_instance():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(TITLE, "Terminator NFZ już działa.\nKliknij jego ikonę przy zegarku (prawy dolny róg ekranu).")
        root.destroy()
        return
    root = tk.Tk()
    App(root, autostart="--autostart" in argv)
    root.mainloop()


if __name__ == "__main__":
    main()
