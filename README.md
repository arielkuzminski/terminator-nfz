# Terminator NFZ

Powiadomienie (okienko na komputerze albo wiadomość na Telegramie), gdy tylko u wybranego lekarza zwolni się
termin. Działa z każdą przychodnią, która zapisuje pacjentów przez [lekarzebezkolejki.pl](https://lekarzebezkolejki.pl).

```
🩺 Wolny termin – Przychodnia Przykładowa

Anna Kowalska – Wizyta NFZ
📅 pt. 30.10 08:30 (jutro)
👉 Zarezerwuj ten termin
Terminarz lekarza
```

Wiele przychodni wystawia terminy online tylko na dzień lub dwa do przodu, a wolne miejsca znikają w kilka minut.
Terminator sprawdza je co półtorej minuty i daje znać, zanim zrobi to ktoś inny. Zapisujesz się sam, jednym
kliknięciem w link z wiadomości.

Masz skierowanie do specjalisty i nie wiesz, gdzie najszybciej? Terminator przeszuka też
[cały region](#szukanie-specjalisty-w-regionie): najkrótsze kolejki NFZ w województwie, powiecie albo mieście
oraz wolne terminy online u lekarzy w okolicy.

## Najprościej: program dla Windows

Bez instalowania czegokolwiek i bez wpisywania poleceń.

1. Pobierz **[TerminatorNFZ.exe](https://github.com/arielkuzminski/terminator-nfz/releases/latest/download/TerminatorNFZ.exe)**
   i kliknij go dwa razy.
2. Windows może pokazać ostrzeżenie „System Windows ochronił ten komputer”. Program nie ma płatnego podpisu
   cyfrowego, stąd ten komunikat. Kliknij **Więcej informacji**, a potem **Uruchom mimo to**.
3. Otwórz [lekarzebezkolejki.pl](https://lekarzebezkolejki.pl), znajdź swoją przychodnię, skopiuj adres jej strony
   i wklej go w programie.
4. Kliknij nazwisko lekarza, którego program ma pilnować, i **Zacznij pilnować**.

Gdy zwolni się termin, wyskoczy okienko z dźwiękiem i przyciskiem **Zarezerwuj ten termin**. Okno programu możesz
zamknąć, bo pilnowanie trwa dalej, a program czeka przy ikonie obok zegara (prawy dolny róg ekranu). Stamtąd go
wstrzymasz albo zakończysz. Opcjonalnie:

- **Szukaj specjalisty w regionie** (przycisk na pierwszym ekranie): wybierz specjalność, województwo, powiat
  albo miasto i zobacz najkrótsze kolejki NFZ oraz wolne terminy online. Przycisk **Pilnuj i powiadamiaj** dalej
  sprawdza region i daje znać o krótszej kolejce albo nowym terminie.
- **Uruchamiaj razem z Windowsem**: po włączeniu komputera program sam wraca do pilnowania.
- **Telegram**: powiadomienia przychodzą też na telefon. Program przeprowadzi Cię przez połączenie z botem.

Komputer musi być włączony. Program nie pozwala mu się uśpić, dopóki pilnuje, ale ekran może zgasnąć. Ustawienia
leżą w `%APPDATA%\TerminatorNFZ`.

Reszta tej instrukcji dotyczy wersji dla zaawansowanych: terminal, serwer albo GitHub Actions, czyli pilnowanie
także przy wyłączonym komputerze.

## Spis treści

1. [Jak to działa](#jak-to-działa)
2. [Szukanie specjalisty w regionie](#szukanie-specjalisty-w-regionie)
3. [Instalacja](#instalacja)
4. [Konfiguracja](#konfiguracja)
5. [Uruchamianie](#uruchamianie)
6. [Polecenia](#polecenia)
7. [Rozwiązywanie problemów](#rozwiązywanie-problemów)
8. [Ograniczenia i zasady](#ograniczenia-i-zasady)
9. [Licencja](#licencja)

## Jak to działa

1. Ze strony przychodni program odczytuje listę lekarzy wraz z parametrami ich terminarzy.
2. Co `interval_seconds` sekund pobiera dla każdego wybranego lekarza ten sam fragment strony, który widzisz w
   przeglądarce: najbliższy wolny termin NFZ lub prywatny. Logowanie nie jest potrzebne.
3. Każdy **nowy** termin wysyła na Telegram. Termin, o którym już powiadomił, nie przyjdzie drugi raz (pamięta je w
   `state.json`).
4. Gdy strona przestanie odpowiadać albo zmieni wygląd (np. przy blokadzie), po 3 nieudanych rundach z rzędu
   przyśle ostrzeżenie, a po powrocie do normy jedno „znowu działa”. Nie zamilknie więc po cichu.

## Szukanie specjalisty w regionie

Dla pacjenta ze skierowaniem, który szuka najbliższego terminu na NFZ, a nie konkretnej przychodni. Program łączy
dwa źródła:

| | Kolejki NFZ | Wolne terminy online |
|---|---|---|
| Skąd | oficjalne API NFZ „Terminy leczenia” | wyszukiwarka lekarzebezkolejki.pl |
| Zasięg | wszystkie poradnie NFZ w województwie (filtr: powiat, miasto) | lekarze w promieniu od miasta, tylko placówki z rejestracją online |
| Co podaje | prognozę czasu oczekiwania („7 dni”, „1 mies. 2 tyg.”), adres i telefon | konkretny dzień i godzinę z linkiem do rezerwacji |
| Jak często | domyślnie co 60 min (NFZ aktualizuje dane co kilka dni lub tygodni) | domyślnie co 3 min |

Od lipca 2026 r. NFZ nie publikuje już „pierwszego wolnego terminu”, tylko prognozę. Wizytę w takiej poradni
umawiasz telefonicznie. Wielu specjalistów nie wystawia online pierwszych wizyt NFZ. Program wtedy to mówi, a
pilnowanie da znać, gdy się pojawią.

```bash
terminator-nfz search --spec ortopeda --province pomorskie                 # całe województwo
terminator-nfz search --spec ortopeda --province pomorskie --county wejherowski
terminator-nfz search --spec ortopeda --province pomorskie --city Gdańsk --radius 25
terminator-nfz search --spec ortopeda --province pomorskie --city Gdańsk --max-days 21 --save
terminator-nfz search-watch                                                 # pilnuje zapisanego search.toml
```

Specjalności z listy pokaże `--list-specs`, a powiaty `--list-counties --province …`. Dla innej specjalności
podaj fragment nazwy świadczenia NFZ (`--benefit`, podpowiedzi: `--list-benefits ortop`). Opis pól
`search.toml` jest w [search.example.toml](search.example.toml).

Powiadomienia:
- **Kolejki NFZ**: przy pierwszym sprawdzeniu przychodzi lista 5 najkrótszych. Potem dostajesz wiadomość, gdy
  pojawi się kolejka krótsza od dotychczas najkrótszej albo, z `max_days`, każda nowa lub skrócona kolejka do tylu
  dni.
- **Terminy online**: każdy nowy wolny termin NFZ (domyślnie tylko pierwsze wizyty; `--followups` dodaje
  kontrolne).

Dane o kolejkach: NFZ ([api.nfz.gov.pl](https://api.nfz.gov.pl)).

## Instalacja

### Najprościej: gotowy plik (bez Pythona)

Jeden plik, w którym jest już wszystko. Wybierz swój system:

| System | Plik |
|---|---|
| Linux (serwer, VPS, WSL) | [`terminator-nfz-linux-x64`](https://github.com/arielkuzminski/terminator-nfz/releases/latest/download/terminator-nfz-linux-x64) |
| Raspberry Pi 4/5 (64-bitowy system) | [`terminator-nfz-linux-arm64`](https://github.com/arielkuzminski/terminator-nfz/releases/latest/download/terminator-nfz-linux-arm64) |
| macOS (M1 i nowsze) | [`terminator-nfz-macos-arm64`](https://github.com/arielkuzminski/terminator-nfz/releases/latest/download/terminator-nfz-macos-arm64) |
| Windows (terminal) | [`terminator-nfz.exe`](https://github.com/arielkuzminski/terminator-nfz/releases/latest/download/terminator-nfz.exe) |

Na Linuksie, Raspberry Pi i Macu (podmień nazwę pliku na swoją):

```bash
mkdir -p ~/terminator-nfz && cd ~/terminator-nfz
curl -L -o terminator-nfz https://github.com/arielkuzminski/terminator-nfz/releases/latest/download/terminator-nfz-linux-x64
chmod +x terminator-nfz
./terminator-nfz setup
```

Dalej w instrukcji `terminator-nfz` oznacza `./terminator-nfz`, uruchamiany w katalogu `~/terminator-nfz`. Tam
leżą też `config.toml`, `.env` i `state.json`.

> Nie znalazłeś swojego systemu, np. Raspberry Pi z 32-bitowym systemem albo Mac z procesorem Intel? Albo
> plik się nie uruchamia na bardzo starym Linuksie? Zainstaluj wersję z Pythonem, opisaną niżej.

### Z Pythonem

Wymagany jest Python 3.10 lub nowszy.

```bash
git clone https://github.com/arielkuzminski/terminator-nfz.git
cd terminator-nfz
python3 -m venv .venv
.venv/bin/pip install .
```

Na Windowsie zamiast `python3` wpisz `py`, a zamiast `.venv/bin/` wpisz `.venv\Scripts\`.

Dalej w instrukcji `terminator-nfz` oznacza `.venv/bin/terminator-nfz`. Możesz też aktywować środowisko
poleceniem `source .venv/bin/activate`.

## Konfiguracja

### Najprościej: kreator

```bash
terminator-nfz setup
```

Kreator po kolei:
1. pyta o adres przychodni,
2. pokazuje ponumerowaną listę lekarzy z aktualnymi terminami; wpisujesz np. `1 5`,
3. pyta, czy pilnować wizyt NFZ, prywatnych, czy obu, i co ile sekund sprawdzać,
4. łączy się z Twoim botem na Telegramie: sam znajduje chat id i wysyła wiadomość testową,
5. zapisuje `config.toml` i `.env`.

Potem przejdź od razu do [Uruchamiania](#uruchamianie). Poniżej to samo krok po kroku, ręcznie.

### 1. Znajdź swoją przychodnię

Wejdź na [lekarzebezkolejki.pl](https://lekarzebezkolejki.pl), wyszukaj przychodnię i otwórz jej stronę. Adres
wygląda np. tak: `https://lekarzebezkolejki.pl/placowka/NazwaPrzychodni.Miasto`. Skopiuj go.

> Na stronie przychodni muszą być widoczne terminy z przyciskami „Zarezerwuj” lub komunikaty w stylu „Zajęte są
> wszystkie udostępnione terminy…”. Jeśli są tam tylko dane kontaktowe, przychodnia nie prowadzi zapisów online i
> program nic nie znajdzie.

### 2. Wybierz lekarzy

```bash
terminator-nfz doctors --url https://lekarzebezkolejki.pl/placowka/NazwaPrzychodni.Miasto --status
```

```
PORADNIA (GABINET) LEKARZA POZ  (specialties: 3081)
    1234567  Anna Kowalska                    lekarz medycyny ogólnej  [NFZ: zajęte]
    2345678  Jan Nowak                        lekarz rodzinny  [NFZ: od 30.10 08:15]
       3456  Ewa Wiśniewska                   lekarz rodzinny, pediatra  [NFZ: —]

PORADNIA GINEKOLOGICZNO - POŁOŻNICZA  (specialties: 3227)
       4567  Piotr Zieliński                  ginekolog  [NFZ: zajęte | prywatnie: od 03.11 17:00]
    ...
```

Liczba przed nazwiskiem to **id** lekarza, a `specialties` to numer poradni. `--status` dopisuje stan terminarza:

| Status | Znaczenie |
|---|---|
| `od 30.10 08:15` | najbliższy wolny termin |
| `zajęte` | wszystkie terminy wystawione online są zajęte; warto pilnować |
| `—` | lekarz nie wystawia takich terminów online (zapis tylko telefonicznie); nie ma sensu go pilnować |

> Opis na stronie nie zawsze mówi wszystko. Na przykład „lekarz rodzinny” może przyjmować tylko dzieci. W razie
> wątpliwości zapytaj w rejestracji.

### 3. Uzupełnij `config.toml`

```bash
cp config.example.toml config.toml
```

```toml
clinic_url = "https://lekarzebezkolejki.pl/placowka/NazwaPrzychodni.Miasto"
doctors = [1234567, 2345678]   # id z `terminator-nfz doctors`; [] = wszyscy
specialties = []               # np. [3081] = tylko POZ; [] = wszystkie
visit_types = ["nfz"]          # "nfz", "prywatna" albo obie
interval_seconds = 90          # minimum 30
```

Filtry `doctors` i `specialties` działają razem. Na przykład `doctors = []` i `specialties = [3081]` oznacza
wszystkich lekarzy POZ w przychodni.

### 4. Podłącz Telegram

1. Na Telegramie napisz do [@BotFather](https://t.me/BotFather), wyślij `/newbot` i nadaj botowi nazwę. Dostaniesz
   **token**. Możesz też użyć bota, którego już masz.
2. Napisz cokolwiek do swojego bota. Telegram nie pozwala botowi pisać do kogoś, kto nie zaczął rozmowy.
3. Odczytaj chat id:
   ```bash
   terminator-nfz telegram-chats <TOKEN>
   ```
4. Utwórz w katalogu projektu plik `.env`. Nigdy nie trafia do gita.
   ```
   TELEGRAM_TOKEN=123456:ABC...
   TELEGRAM_CHAT_ID=123456789
   ```
5. Sprawdź, czy wiadomość dochodzi:
   ```bash
   terminator-nfz test-notify
   ```

### 5. Pierwsze sprawdzenie

```bash
terminator-nfz run --once --dry-run
```

Polecenie wykona jedną rundę i pokaże stan każdego lekarza. Nie wysyła nic na Telegram.

## Uruchamianie

### Na próbę, w terminalu

```bash
terminator-nfz run
```

Program działa, dopóki go nie zatrzymasz (Ctrl+C). Opcja `--minutes 120` kończy pracę po 2 godzinach.

### Na stałe: systemd (Linux, Raspberry Pi, serwer)

```bash
mkdir -p ~/.config/systemd/user
curl -L -o ~/.config/systemd/user/terminator-nfz.service   https://raw.githubusercontent.com/arielkuzminski/terminator-nfz/main/deploy/terminator-nfz.service
# usługa uruchamia ~/terminator-nfz/terminator-nfz (gotowy plik) albo ~/terminator-nfz/.venv (wersja z Pythonem);
# jeśli trzymasz program gdzie indziej, popraw WorkingDirectory w pliku usługi
systemctl --user daemon-reload
systemctl --user enable --now terminator-nfz
loginctl enable-linger "$USER"        # żeby działało też po wylogowaniu
journalctl --user -u terminator-nfz -f   # podgląd logów
```

Na WSL najpierw włącz systemd: w `/etc/wsl.conf` dodaj sekcję `[boot]` z linią `systemd=true`, a potem w Windows
uruchom `wsl --shutdown`. WSL działa tylko wtedy, gdy komputer jest włączony.

### Na stałe: cron

```cron
*/15 * * * * cd ~/terminator-nfz && flock -n /tmp/terminator-nfz.lock ./terminator-nfz run --minutes 14 >> logs.txt 2>&1
```

W wersji z Pythonem zamiast `./terminator-nfz` wpisz `.venv/bin/terminator-nfz`.

### Na stałe: GitHub Actions (bez własnego komputera)

Repozytorium zawiera gotowy workflow `.github/workflows/watch.yml`. Startuje co 15 minut, sprawdza terminy co 90 s
przez 14 minut, a zapamiętane terminy trzyma w gałęzi `state`.

1. Zrób fork lub kopię repozytorium jako **publiczne** repo. W prywatnym darmowy limit 2000 minut miesięcznie
   skończy się po kilku dniach.
2. *Settings → Secrets and variables → Actions*:
   - **Secrets**: `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`
   - **Variables**: `TERMINATOR_CONFIG` z całą zawartością Twojego `config.toml`. Twoja konfiguracja nie leży
     wtedy w kodzie, który widzi każdy.
3. *Actions* → włącz workflowy → `watch` → **Run workflow**, żeby sprawdzić, czy działa.

Bez zmiennej `TERMINATOR_CONFIG` workflow jest pomijany. Cron GitHuba bywa opóźniony o kilka do kilkunastu minut,
więc czasem w sprawdzaniu jest przerwa. Jeśli zależy Ci na każdej minucie, wybierz systemd.

## Polecenia

| Polecenie | Co robi |
|---|---|
| `terminator-nfz setup` | kreator: przychodnia, lekarze, Telegram; zapisuje `config.toml` i `.env` |
| `terminator-nfz doctors [--url URL] [--status]` | lista lekarzy przychodni z numerami id; ✓ przy pilnowanych |
| `terminator-nfz run` | sprawdza terminy w pętli i wysyła powiadomienia |
| `terminator-nfz run --once --dry-run` | jedna runda, bez wysyłania; dobre do testu konfiguracji |
| `terminator-nfz search --spec S --province W [--county P] [--city M]` | kolejki NFZ i wolne terminy online w regionie |
| `terminator-nfz search … --save` | zapisuje wyszukiwanie do `search.toml` |
| `terminator-nfz search-watch` | pilnuje regionu z `search.toml` i wysyła powiadomienia |
| `terminator-nfz search-watch --once --dry-run` | jedna runda, bez wysyłania |
| `terminator-nfz test-notify` | wysyła wiadomość testową na Telegram |
| `terminator-nfz telegram-chats [TOKEN]` | pokazuje `TELEGRAM_CHAT_ID` rozmów z botem |

Opcje `run`: `--config PLIK` (domyślnie `config.toml`), `--state PLIK` (domyślnie `state.json`),
`--minutes N`, `--interval S`, `--once`, `--dry-run`.

Opcje `search`: `--radius KM` (domyślnie 25), `--urgent` (skierowanie pilne), `--adults`/`--children`,
`--followups`, `--source nfz|online`, `--limit N`, `--max-days N`, `--online-city ADRES` (gdy miasto ma w
lekarzebezkolejki.pl adres z numerem, np. `augustow-4`). Opcje `search-watch`: `--search-config PLIK`
(domyślnie `search.toml`), `--state PLIK` (domyślnie `search_state.json`), `--minutes N`, `--once`, `--dry-run`.

Żeby pilnować kilku przychodni, uruchom osobne procesy z różnymi plikami, np.
`--config przychodnia2.toml --state przychodnia2.json`.

## Rozwiązywanie problemów

| Objaw | Co zrobić |
|---|---|
| `Brak pliku config.toml` | uruchom `terminator-nfz setup` (albo `cp config.example.toml config.toml` i uzupełnij) |
| `nie ma lekarzy z rejestracją online` | przychodnia nie prowadzi zapisów przez lekarzebezkolejki.pl albo adres jest zły |
| `Żaden lekarz … nie pasuje do konfiguracji` | sprawdź `doctors` i `specialties` z wynikiem `terminator-nfz doctors` |
| `Brak TELEGRAM_TOKEN / TELEGRAM_CHAT_ID` | uzupełnij `.env` w katalogu, z którego uruchamiasz program |
| `telegram-chats` nic nie pokazuje | najpierw napisz cokolwiek do bota |
| Na Telegram przyszło ostrzeżenie „nie może sprawdzić terminów” | strona nie odpowiada albo zmieniła wygląd; jeśli to blokada, zwiększ `interval_seconds` (np. do 300) |
| Lekarz ciągle `NOT_PUBLISHED` | ten lekarz nie wystawia terminów online; zostaje telefon |
| `search`: „Brak wolnych pierwszych wizyt NFZ online” | lekarze w okolicy nie publikują ich w internecie; dzwoń do poradni z listy kolejek NFZ albo pilnuj (`search-watch`) |
| `search`: „lekarzebezkolejki.pl nie ma strony …” | znajdź specjalność i miasto na stronie i podaj adres z paska: `--online-city https://lekarzebezkolejki.pl/ortopeda/augustow-4` |
| `search`: kolejki NFZ puste | spróbuj bez powiatu/miasta; kardiologii NFZ nie publikuje (jest w centralnej e-rejestracji, IKP) |

## Ograniczenia i zasady

- **To nieoficjalne narzędzie.** Nie jest powiązane z LekarzeBezKolejki.pl, Kamsoft S.A., NFZ ani żadną
  przychodnią. Korzysta z tych samych publicznych stron, które widzi każdy odwiedzający. Gdy serwis zmieni
  wygląd, program może przestać działać; wtedy wyśle ostrzeżenie.
- **Kolejki NFZ to prognoza, nie termin.** Pochodzą z oficjalnego API NFZ i są aktualizowane przez NFZ.
  Prawdziwy termin podaje rejestracja poradni.
- **Nie rezerwuje za Ciebie.** Tylko powiadamia. Zapisujesz się sam, a w razie wątpliwości dzwonisz do rejestracji.
- **Bądź łaskawy dla serwera.** Pilnuj tylko lekarzy, których potrzebujesz, i nie schodź poniżej domyślnych 90 s.
  Program wymusza minimum 30 s i robi przerwę między zapytaniami. Szukanie w regionie sprawdza API NFZ najczęściej
  co 30 min, a wyszukiwarkę online co minutę (domyślnie 60 min i 3 min).
- Na stronie przychodni widać tylko **najbliższy** wolny termin każdego lekarza. Gdy ktoś go zajmie i pojawi się
  następny, dostaniesz nowe powiadomienie.
- Daty i godziny są w czasie polskim (Europe/Warsaw).

## Rozwój

```bash
.venv/bin/pip install -e ".[dev,gui]"
.venv/bin/python -m pytest -q
.venv/bin/terminator-nfz-gui          # okienkowa wersja uruchomiona z kodu
```

Gotowe pliki buduje `python packaging/build_exe.py cli` (terminal, na bieżącym systemie) albo
`python packaging/build_exe.py gui` (okienkowy `.exe`, na Windowsie). Potrzebne są `pip install pyinstaller tzdata`.
Automatycznie robi to workflow `release`: po wypchnięciu tagu `v*` buduje pliki dla Linuksa, Raspberry Pi, macOS
i Windows i dołącza je do GitHub Release.

Testy działają na zapisanych prawdziwych odpowiedziach serwisu (`tests/fixtures/`) i nie łączą się z internetem.

## Licencja

[MIT](LICENSE). Program jest darmowy: możesz go używać, kopiować, zmieniać i rozpowszechniać, także w zmienionej
wersji. Program jest udostępniony „tak jak jest”, bez żadnej gwarancji.
