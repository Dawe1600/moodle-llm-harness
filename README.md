# Moodle LLM Harness

> ⚠️ **Projekt badawczo-edukacyjny — nie służy do oszukiwania** na ocenianych sprawdzianach ani egzaminach. Używaj go tylko na quizach ćwiczebnych, własnych instancjach Moodle lub za zgodą prowadzącego ([Zastrzeżenie prawne](#zastrzeżenie-prawne)).

**Moodle LLM Harness** to warstwa (harness) wokół modelu językowego, która rozwiązuje quizy Moodle w przeglądarce sterowanej przez **Playwright**. Pokazuje, jak połączyć automatyzację przeglądarki, ustrukturyzowane odpowiedzi JSON i kontekst rozmowy z modelem, oraz jak modele radzą sobie z pytaniami testowymi. Działa z dowolnym przedmiotem: odpowiedzi opiera na Twoich wykładach i notatkach, a model dostarcza **Antigravity CLI (`agy`)**, **Claude Code** albo **Google Gemini API**.

---

## 1. Szybki start

1. **Instalacja** — skrypt utworzy `venv`, zainstaluje paczki i przeglądarkę Chromium dla Playwrighta:
   - **Windows (CMD / PowerShell):**
     ```powershell
     git clone https://github.com/Dawe1600/moodle-llm-harness.git
     cd moodle-llm-harness
     .\setup.bat
     ```
   - **Linux / macOS:**
     ```bash
     git clone https://github.com/Dawe1600/moodle-llm-harness.git
     cd moodle-llm-harness
     chmod +x setup.sh
     ./setup.sh
     ```
2. **Adres Moodle** — skopiuj `.env.example` do `.env` i ustaw `MOODLE_URL` na stronę logowania Moodle Twojej uczelni (np. `https://moodle.twoja-uczelnia.pl/login/index.php`). Zamiast tego możesz podać flagę `--url`. Bez adresu bot nie wystartuje.
3. **Silnik AI** — miej zalogowane `agy` lub `claude` w `PATH` albo wpisz `GEMINI_API_KEY` do `.env` (patrz [Silniki AI](#3-silniki-ai-ai-engine)).
4. **Uruchomienie:**
   - **Windows:** `.\venv\Scripts\activate`, potem `python bot.py`
   - **Linux / macOS:** `source venv/bin/activate`, potem `python bot.py`
5. W oknie Chromium zaloguj się na Moodle i wejdź w quiz, a w terminalu wciśnij **`Enter`**.

---

## 2. Jak to działa

1. **Start.** Bot wybiera silnik AI (patrz [kolejność wyboru](#kolejność-wyboru-i-zapamiętywanie)) oraz pierwszy profil przedmiotu (Subject Profile) z `profiles.json` i otwiera Chromium.
2. **Rozgrzewka sesji (Session Warm-up).** W panelu Textual bot od razu, w tle, wczytuje do rozmowy z modelem instrukcję profilu i materiały referencyjne (Reference Materials), więc kolejne pytania nie muszą ich ponownie przesyłać. Stan widać w panelu jako „Sesja AI: rozgrzewanie… / gotowa”. Rozgrzewka dotyczy silników z kontekstem rozmowy (`agy`, `claude`) i powtarza się po zmianie profilu, silnika lub modelu.
3. **Znalezienie quizu.** Po `Enter` bot czeka na pytania na stronie. Jeśli quiz jest otwarty w innej karcie, przełącza się na nią. Na stronie wstępnej quizu sam klika „Kontynuuj ostatnie podejście”, a przed „Rozpocznij nowe podejście” pyta Cię o potwierdzenie, bo tego kroku nie da się cofnąć.
4. **Tryb AUTO (Auto Mode).** Bot wyciąga pytania z bieżącej strony quizu, wysyła je do modelu, zaznacza odpowiedzi i klika `Następna strona`, aż dojdzie do ekranu `Zapisz podejście`. **Samego podejścia nie wysyła** — to zawsze robisz Ty. W logu aktywności przy każdym pytaniu widać krótkie uzasadnienie modelu i czas rozwiązania.
5. **Kontrola.** **`Esc`** (lub **Ctrl+C**) natychmiast przerywa tryb AUTO, także w trakcie oczekiwania na odpowiedź modelu. Opcja `confirm_before_next` każe pytać przed każdą kolejną stroną, a tryb krokowy (`s`) rozwiązuje tylko bieżącą stronę.

Kontekst rozmowy z modelem obowiązuje w obrębie jednego quizu. Przed kolejnym quizem zresetuj go klawiszem `r`.

---

## 3. Silniki AI (AI Engine)

| Silnik | Wymaga | Domyślny model | Kontekst quizu |
|---|---|---|---|
| `agy` (Antigravity CLI) | `agy` zalogowane w `PATH` (subskrypcja) | `gemini-4-hydrogen-medium` lub pole `model` profilu | tak (`--conversation`) |
| `claude` (Claude Code) | `claude` zalogowany w `PATH` (subskrypcja Claude) | Sonnet 5.5 (`claude-sonnet-5-5`, `--effort medium`) | tak (`--resume`) |
| `api` (Google Gemini API) | `GEMINI_API_KEY` w `.env` | `fallback_models` profilu | nie |

Silnik zmienisz na żywo klawiszem **`b`** bez utraty sesji przeglądarki, a model klawiszem **`m`** (z listy albo wpisując własny identyfikator).

### `agy` (Antigravity CLI)

Wywołuje `agy -p` w trybie ustrukturyzowanego JSON-a. Listę dostępnych modeli sprawdzisz poleceniem `agy models`. Menu `m` ukrywa przy `agy` modele dostępne wyłącznie w trybie `api`.

<details>
<summary>Izolacja wywołań <code>agy</code></summary>

`agy` działa z prywatnym katalogiem domowym `agy-home` w katalogu cache aplikacji i z pustym katalogiem roboczym. Dzięki temu do wywołań quizu nie trafiają Twoje serwery MCP, hooki ani pluginy `agy`, co skraca każde wywołanie nawet o ok. 35 s. Katalog jest trwały, bo wymaga go `--conversation`. Do materiałów referencyjnych i obrazków z pytań `agy` dostaje dostęp przez `--add-dir`.

</details>

### `claude` (Claude Code)

Wywołuje `claude -p` i zwraca ustrukturyzowany JSON według schematu odpowiedzi. Instrukcja systemowa profilu trafia do `--system-prompt` zamiast domyślnego promptu Claude Code. Logowanie odbywa się przez subskrypcję, bez klucza API. `Esc` przerywa trwające wywołanie i zabija proces `claude`.

**Wybór modelu:** klawisz `m` oferuje Sonnet 5.5 (`claude-sonnet-5-5`, domyślny), Opus 5.5 (`claude-opus-5-5`) albo własny identyfikator. Modele Gemini z profili nie są tu pokazywane. Przy Opusie bot dodaje `--fallback-model claude-sonnet-5-5`, więc gdy Opus jest przeciążony, Claude Code przełączy się na Sonneta. Model Claude nie należy do profilu: nie jest zapisywany w `profiles.json` i nie zmienia się przy zmianie profilu. Własny identyfikator obowiązuje tylko do końca sesji, a po restarcie wraca Sonnet 5.5. Zmiana modelu buduje Solver od nowa i rozgrzewa sesję AI w tle. Aktywny model widać w panelu statusu.

<details>
<summary>Izolacja wywołań <code>claude</code></summary>

- Materiały referencyjne i obrazki z pytań Claude czyta z dysku narzędziami tylko do odczytu (`Read`, `Glob`, `Grep`).
- Wywołania nie ładują Twoich serwerów MCP, hooków, pluginów, ustawień ani `CLAUDE.md` (`--setting-sources ""`, `--strict-mcp-config`) i startują w pustym katalogu roboczym `claude-workdir` w cache aplikacji.
- `HOME` pozostaje prawdziwy, więc działa logowanie z subskrypcji.

</details>

### `api` (Google Gemini API)

Używa klucza `GEMINI_API_KEY` z `.env` i modeli z pola `fallback_models` profilu. Nie utrzymuje kontekstu rozmowy, więc nie ma też rozgrzewki sesji.

### Kolejność wyboru i zapamiętywanie

Przy starcie silnik wybierany jest w kolejności: flaga `--backend` → zapamiętany wybór → pierwszy dostępny z `agy` → `claude` → `api`. Niedostępny silnik wymuszony flagą `--backend` kończy start błędem konfiguracji. Jeśli niedostępny jest zapamiętany silnik, bot startuje na pierwszym dostępnym i wypisuje notkę w logu aktywności.

Ostatnio wybrany silnik i model Claude bot zapisuje w pliku `state.json` w katalogu cache aplikacji (`%LOCALAPPDATA%\moodle-llm-harness` na Windows, `~/.cache/moodle-llm-harness` na Linuksie i macOS). Plik zapisuje się przy każdej zmianie silnika lub modelu Claude oraz przy starcie z flagą `--backend`. Usunięcie lub uszkodzenie `state.json` przywraca ustawienia domyślne.

---

## 4. Profile przedmiotów i materiały referencyjne

Profil przedmiotu (Subject Profile) to nazwa, model, instrukcja systemowa i lista materiałów referencyjnych (Reference Materials) — wykładów, notatek lub danych do zadań (`.pdf`, `.md`, `.txt`, `.csv`, `.xlsx`), na których model opiera odpowiedzi w pierwszej kolejności. Arkusz `.xlsx` bot zamienia na tekst CSV (wszystkie arkusze, wartości policzone przez Excela) i zapisuje w katalogu cache aplikacji, bo silniki CLI nie czytają plików Excela. Jeśli quiz odsyła do pliku z danymi na stronie kursu (np. „plik XLS jest dostępny poniżej tego Quizu”), pobierz go i podepnij do profilu. Stary format `.xls` zapisz najpierw jako `.xlsx`. Profile żyją w pliku `profiles.json`, który jest w `.gitignore`, żeby Twoje lokalne ścieżki nie trafiały do repozytorium. Bez tego pliku bot startuje z jednym profilem `Ogólny`.

Najprościej skopiować przykład (`copy profiles.example.json profiles.json` na Windows, `cp profiles.example.json profiles.json` na Linuksie/macOS) albo utworzyć profil w edytorze w panelu (`n`). Schemat:

```json
{
  "probabilistyka": {
    "name": "Probabilistyka i Statystyka",
    "model": "gemini-4-hydrogen-medium",
    "fallback_models": [
      "gemma-4-31b-it",
      "gemma-4-26b-a4b-it"
    ],
    "system_prompt": "Jesteś ekspertem z rachunku prawdopodobieństwa i statystyki. Opieraj się przede wszystkim na podpiętych materiałach źródłowych.",
    "materials_paths": [
      "C:\\Sciezka\\Do\\Materialow\\wyklad.pdf"
    ]
  }
}
```

- **Klucz** (`probabilistyka`): identyfikator do flagi `--profile`.
- **`name`**: nazwa wyświetlana w bocie.
- **`model`**: model dla `agy`.
- **`fallback_models`**: modele Gemini używane w trybie `api`.
- **`system_prompt`**: rola i styl rozwiązywania zadań dla danego przedmiotu.
- **`materials_paths`**: absolutne ścieżki do materiałów. Na Windowsie w JSON-ie ukośniki muszą być podwójne (`\\`). Nieistniejące ścieżki bot pomija.

**Edytor profili w panelu Textual** (`e` — aktywny profil, `n` — nowy) ma pola klucza, nazwy, modelu i instrukcji systemowej oraz drzewo katalogów do wskazywania materiałów. Pole nad drzewem zmienia jego folder główny. `Enter` na pliku dodaje ten plik, a na folderze — obsługiwane pliki leżące bezpośrednio w nim. `Delete` na liście usuwa materiał. **Zapisz do profiles.json** zapisuje atomowo na dysk tylko edytowany profil, a **Zastosuj tylko w sesji** zmienia profil wyłącznie w pamięci.

Profil przełączysz na żywo klawiszem `p` (resetuje to kontekst AI i ładuje materiały nowego profilu bez zamykania przeglądarki), a `profiles.json` przeładujesz z dysku klawiszem `l`.

---

## 5. Sterowanie

W interaktywnym terminalu (TTY) bot uruchamia **pełnoekranowy panel Textual**: stan sesji po lewej, strumień aktywności trybu AUTO po prawej, okna wyboru profilu, silnika, modelu i opcji. Poza TTY (np. przy przekierowanym wejściu/wyjściu) działa **tryb tekstowy** z konsolą `rich`, w którym komendy wpisuje się i zatwierdza `Enter`.

| Działanie | Panel Textual | Tryb tekstowy |
|---|---|---|
| Tryb AUTO | `Enter` / `a` | `Enter` (pusta linia) |
| Krok — tylko bieżąca strona | `s` | `s` / `step` |
| Przerwanie trybu AUTO | `Esc` lub przycisk **Zatrzymaj** | `Esc` / Ctrl+C |
| Profil przedmiotu | `p` | `p` / `profile` |
| Edycja aktywnego / nowy profil | `e` / `n` | w menu `o` / `options` |
| Silnik AI | `b` | `b` / `backend` |
| Model AI | `m` | `m` / `model` |
| Opcje sesji (`confirm_before_next`, `show_reasoning`) | `o` | `o` / `options` |
| Przejście pod adres URL | `u` | `url [adres]` |
| Ponowne otwarcie przeglądarki | `c` | `open` |
| Przeładowanie `profiles.json` | `l` | `l` / `reload` |
| Reset kontekstu AI | `r` | `r` / `reset` |
| Pomoc | `h` | `h` / `help` |
| Wyjście (zamyka przeglądarkę) | `q` | `q` / `quit` |

Opcja `show_reasoning` włącza i wyłącza wyświetlanie uzasadnień modelu.

> **Ograniczenia trybu tekstowego:** nie ma rozgrzewki sesji (materiały trafiają do modelu przy pierwszym pytaniu), a bot nie rozpocznie nowego podejścia do quizu. Otwórz je ręcznie w przeglądarce. „Kontynuuj ostatnie podejście” działa w obu trybach.

Przechwytywanie `Esc` w trybie tekstowym nie wymaga `sudo` ani biblioteki `keyboard` (Windows: `msvcrt`, Linux/macOS: `termios` + `select`, z fallbackiem na `SIGINT`).

### Flagi CLI

```bash
python bot.py --profile matematyka --backend claude --url https://moodle.twoja-uczelnia.pl/login/index.php
```

- `--profile <klucz>`: profil z `profiles.json` (np. `ogolny`).
- `--backend <agy|claude|api>`: wymuszenie silnika AI.
- `--url <adres>`: adres startowy Moodle (zamiast `MOODLE_URL` w `.env`).

---

## 6. Obsługiwane typy pytań

- Jednokrotny wybór (`radio`) i wielokrotny wybór (`checkbox`), z bezpiecznym klikaniem przy wzorach MathJax.
- Odpowiedź tekstowa (`text` / `textarea`).
- Dopasowanie (`select`, czyli wiele list rozwijanych), łącznie z obrazkami w wierszach.
- Obrazki z treści pytań trafiają do modelu. Silniki CLI czytają je z tymczasowego katalogu usuwanego po pytaniu.
- Bloki opisowe Moodle („Pytanie info”, bez pól odpowiedzi) są pomijane.

---

## 7. Dla deweloperów

**Architektura w skrócie:** `bot.py` to cienki punkt wejścia. Logika jest w pakiecie `moodle_quiz_solver/`:

- `quiz_page.py`: wyciąganie pytań i zaznaczanie odpowiedzi przez Playwright.
- `solver.py`: Solver i silniki AI (transporty `agy`, `claude`, `api`).
- `auto_mode.py`: pętla trybu AUTO emitująca zdarzenia.
- `tui*.py`: panel Textual.
- `cli_ui.py`: tryb tekstowy.
- `config.py`: profile i zapamiętany wybór.

Synchroniczne API Playwrighta jest związane z wątkiem, więc każda operacja na przeglądarce idzie przez jeden dedykowany wątek (`browser_worker.py`), a panel Textual zleca mu pracę i czeka na wynik.

- **Słownik domenowy:** [`GLOSSARY.md`](GLOSSARY.md) — znaczenie pojęć takich jak Subject Profile, AI Engine, Solver czy Session Warm-up.
- **Decyzje architektoniczne:** [`docs/adr/`](docs/adr/), np. [ADR 0001 — panel Textual z jednowątkowym workerem przeglądarki](docs/adr/0001-textual-tui-with-single-thread-browser-worker.md).
- **Zgłoszenia:** GitHub Issues.

**Testy i typy** (zależności deweloperskie w `pyproject.toml`):

```bash
pip install -e ".[dev]"
python -m pytest
python -m mypy --strict
```

---

## Zastrzeżenie prawne

Moodle LLM Harness jest projektem badawczo-edukacyjnym. Jego celem jest pokazanie, jak budować warstwę automatyzacji (Playwright) i integracji z modelami językowymi wokół realnej platformy e-learningowej oraz jak modele radzą sobie z pytaniami testowymi.

**Dozwolone zastosowania** to w szczególności:
- quizy ćwiczebne, próbne i nieoceniane,
- własne lub testowe instancje Moodle,
- sprawdzanie i testowanie quizów przez prowadzących kursy,
- każde inne użycie za wyraźną zgodą prowadzącego lub uczelni.

**Niedozwolone** jest używanie narzędzia podczas ocenianych sprawdzianów, kolokwiów i egzaminów bez takiej zgody.

Użytkownik ponosi wyłączną odpowiedzialność za korzystanie z narzędzia zgodnie z regulaminem swojej uczelni, zasadami uczciwości akademickiej oraz regulaminem danej platformy Moodle. Autor nie ponosi odpowiedzialności za sposób użycia oprogramowania ani za jego skutki.

Odpowiedzi generowane przez AI mogą być błędne lub niepełne, więc nie należy na nich polegać bez samodzielnej weryfikacji.

---

## Licencja

Projekt jest udostępniony na licencji MIT. Pełny tekst znajduje się w pliku [`LICENSE`](LICENSE).
