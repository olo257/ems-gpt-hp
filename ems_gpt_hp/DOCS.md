> **0.5.59:** jedyną aktywną kalibracją budynku jest model czterostrefowy. Starsze opisy jedno-/dwustrefowe i V2 poniżej są dokumentacją archiwalną; ich wyniki pozostają w `ems_gpt_hp_thermal_runs`. `thermal_calibration_enabled` nadal włącza archiwum promieniowania i kalibrację wielostrefową; kolektor garażu nadal zapisuje temperaturę i RH. API stanu kolektorów: `radiation_archive`, `garage_climate`; aktywny model: `multizone`. Brak zmian SQL, progów, trybu shadow i prognoz A/B/C/C+.

# EMS-GPT HP 0.5.7 — Home Assistant, tryb uczenia

**Wyłącznie odczyt i badania.** Inwerterowa pompa ciepła z telemetrią Home Assistant. Raspberry Pi 5 (aarch64) oraz amd64.

## Instalacja (dopiero po zatwierdzeniu wdrożenia)

1. Wykonaj kopię bazy EMS-GPT Core. Potwierdź host, port i nazwę bazy
   konfiguracji Core (domyślnie `core-mariadb:3306/ems_gpt`).
   Nie zmieniaj konfiguracji Core.
2. Jako administrator SQL w **istniejącej bazie** sprawdź nazwy nowych tabel
   i zastosuj `sql/schema.sql`, opcjonalnie `sql/history.sql`, a przy odzysku częściowych rekordów także `sql/history_recovery.sql`, np. z klienta MariaDB:
   `mariadb -h HOST -u ADMIN -p ems_gpt < schema.sql`.
   DDL jest addytywne i powtarzalne; jeśli tabela o jednej z tych nazw
   istnieje z innym schematem, przerwij przed wykonaniem. Skrypt nie tworzy
   bazy, nie usuwa tabel i nie dotyka `ems_gpt_hp_schedule`.
   Nie zmieniaj znacznika wersji w celu obejścia niezgodności.
3. Dostosuj `sql/grants.example.sql` (nazwa bazy, silne unikalne hasło,
   ograniczony host, opcjonalny SELECT kalendarza) i wykonaj jako DBA.
   Nie używaj konta Core ani administratora w aplikacji.
   Sprawdź `SHOW GRANTS`. Aplikacja nie ma uprawnień DDL/DELETE ani
   zapisu do żadnej istniejącej tabeli Core.
4. W Home Assistant otwórz Ustawienia → Aplikacje (dodatki) → Sklep,
   wybierz menu ⋮ → Repozytoria i dodaj
   `https://github.com/olo257/ems-gpt-hp`.
   Po odświeżeniu sklepu wybierz **EMS-GPT HP**, wersja 0.5.7, i zainstaluj.
   Instalacja bez poświadczeń Git wymaga publicznie dostępnego repozytorium.
   Alternatywa lokalna: rozpakuj paczkę tak, aby w HA OS istniał katalog
   `/addons/ems_gpt_hp/` z config.yaml, Dockerfile, plikami .py, sql i webui.
   Odśwież sklep i wybierz dodatek lokalny. Instaluj tylko jedną instancję.
5. Ustaw `db_password`, zweryfikuj adres SQL i wszystkie 20 encji
   w konfiguracji dodatku. Domyślne mapowanie przygotowano dla tej instalacji;
   zweryfikuj dostępność, jednostki i częstotliwość aktualizacji.
   Opcjonalnie wyłącz `core_calendar_enabled` przy braku SELECT kalendarza.
   Hasło pozostaje w opcjach Supervisor, nie umieszczaj go w Git.
6. Uruchom ręcznie po weryfikacji. Otwórz WebUI z bocznego panelu.
   Potwierdź status połączenia i jakość próbki; sprawdź pierwszą zamkniętą
   ćwiartkę po 15 minutach **pełnego** zbierania.
   Po weryfikacji można osobno rozważyć autostart.

## Architektura danych

Wspólna baza MariaDB `ems_gpt`, niezależne tabele HP:

| Tabela | Zapis |
|---|---|
| ems_gpt_hp_schema | wersja schematu (DBA) |
| ems_gpt_hp_samples | jedna rzeczywista próbka/min |
| ems_gpt_hp_slot_15 | zamknięte kwadranse UTC, stan jakości, tryb, energia |
| ems_gpt_hp_hourly | agregaty godzin UTC |
| ems_gpt_hp_daily | agregaty doby lokalnej, również 23/25 godzin |
| ems_gpt_hp_runs | historia uczenia i walidacji |
| ems_gpt_hp_models | wersje zaakceptowanego badawczo modelu hybrydowego |
| ems_gpt_hp_forecast_batches | metadane kolejnych wydań prognoz |
| ems_gpt_hp_forecast_slots | prognoza CO co 15 min do 48 h (192 sloty, badawcza) |
| ems_gpt_hp_history_15 | odzysk Recorder / import DBA: statystyki HA 5 min + historia flag |
| ems_gpt_hp_history_hourly | odzysk Recorder / import DBA: natywna średnia godzinna HA |

Core 0.41.5: opcjonalny SELECT na `ems_gpt_core_slot_calendar`
po `slot_start_utc`; wynik jako `core_slot_id` przy materializacji kwadransu.
Brak wpisu/uprawnień nie blokuje zbierania i pozostawia NULL; nie ma FK,
nie aktualizujemy kalendarza i nie uzupełniamy automatycznie spóźnionych
powiązań historycznych. Łączenie SQL po UTC jest zawsze możliwe dla
istniejących kwadransów (patrz `sql/read_examples.sql`).

Próbki nie są korygowane wstecz. Awaria lub postój = brak, nigdy zero.
Przy restarcie materializujemy jawne brakujące kwadranse, maks. 96 na
przebieg. Każdy kanał średniej wymaga 15 odczytów w 15 minutach;
próbki są punktowe, nie całkami. Energia jest aproksymacją mocy × czas,
nie certyfikowanym pomiarem energii. Wartości brakujące pozostają NULL,
a znane sumy częściowe są oddzielne od całkowitych.
Zliczanie minut defrostu dotyczy wyłącznie flagi przy odczycie, nie czasu
rzeczywistych zdarzeń między odczytami.

## WebUI oraz tryb uczenia

Temperatura salonu z lokalnie skonfigurowanego `sensor.example_room_temperature`: panel pokazuje poprawną wartość bieżącego stanu HA i faktyczny czas raportu. Przy zdarzeniowym raportowaniu ZHA poprawny stan HA pozostaje dopuszczony do uczenia bez ograniczenia wieku ostatniego raportu. Niezmienność przez wiele dni nie jest błędem. W jakości próbki zachowujemy wiek i dowód pochodzenia stanu; `max_age_seconds: null` oznacza brak limitu, a `HELD_HA_STATE` nie oznacza nowego raportu Zigbee. Każdy odczyt musi pochodzić z bieżącego zapytania do HA; brak encji lub stan niedostępny nie jest uzupełniany cache'em. Nie przeliczamy ani nie nadpisujemy wcześniejszych próbek. Braki, błędna jednostka, niepoprawne wartości i przyszły timestamp nadal są odrzucane. Nie zmieniono progów pozostałych kanałów ani schematu SQL.

- Monitor: temperatury, moc cieplna/elektryczna, częstotliwość sprężarki,
  przepływ, tryb, energia CO i CWU, pokrycie doby; wykresy godzinowe.
- Uczenie: wynik ostatniego badania, błąd modeli hybrydowego, referencji i
  empirycznego, liczba punktów, stan modelu budynku.
- Prognoza: badawcza prognoza CO co 15 min do 48 h (192 sloty), na podstawie
  przeszłych pomiarów. Historyczne proxy używa tego samego progu kwadransowego
  >0,02 kWh co Core; nie jest pełną prognozą produkcyjną Core. Bez przyszłej
  pogody, taryfy i poleceń.
- Jakość: brakujące/stare/niezgodne kanały, stan SQL i powiązań UTC.

Co minutę jeden odczyt ze stałego szablonu HA, z aktualnym last_reported,
wyłącznie 14 kanałów liczbowych i 6 flag. Odczyt stanu nie jest historią Recorder.
Automatyczny odzysk Recorder i opcjonalny import DBA opisano poniżej. 40 dni ruchomego okna uczenia (14–90),
uczenie co 24 h i prognoza co 6 h. Pierwsza próba kalibracji COP po min.
7 dniach upływu czasu; dodatkowe bramki rozdziału czasowego 80/20,
rzeczywistych stabilnych pomiarów, pokrycia i błędu. Zaakceptowany
model pozostaje audytowalnym wynikiem badawczym, nie sterownikiem. Nieudana
próba nie usuwa wcześniejszej wersji. Prognoza kwadransowa najwcześniej po
14 dniach danych i odpowiedniej kompletności. Brak irradiancji W/m²:
model fizyczny budynku nie jest uznawany za skalibrowany, pilot na proxy
jest wyłącznie eksperymentem. Nie używa automatycznie starszego prywatnego
pliku kalibracji 0.3.0 ani danych syntetycznych.

Dane nie są automatycznie kasowane. Przy pracy 24/7 około 525 600
próbek/minutowych rocznie i 35 040 kwadransów; rozmiar (także quality_json)
zależy od realnych danych. Monitoruj miejsce na dysku i kopie MariaDB.
Retencja wymaga odrębnej decyzji; 40 dni oznacza okno obliczeń, nie kasowanie.

## Ciągłość pracy 0.4.5

MariaDB pozostaje jedyną bazą danych. Kolektor odczytuje HA co minutę, niezależnie od SQL,
i zapisuje ograniczony, zweryfikowany pomiar jako osobny plik w `/data/hp-outbox-v1`.
Pliki publikowane są atomowo (fsync + rename); zawierają tylko wiersz HP, nie surowe stany HA,
poświadczenia ani token. Kolejka nie jest drugą bazą danych i nie wymaga SQLite.
Cztery wątki: odczyt, niezależny zapis SQL FIFO, prace badawcze i kontrola ciągłości SQL.
Writer ponawia błędy co 15 s, w zdrowym stanie sprawdza kolejkę co 2 s i przetwarza do 120 minut na cykl.
Po zatwierdzeniu transakcji niezmienny klucz UTC pozwala bezpiecznie powtórzyć zapis po utracie odpowiedzi.
Writer utrwala lokalne potwierdzenie; próbki zachowuje dodatkowo w katalogu `acknowledged` przez 14 dni,
a znaczniki braków usuwa. Po starcie sprawdza próbki archiwalne względem MariaDB i dopisuje brakujące
wyłącznie przez istniejący INSERT-only. To pozwala odtworzyć bazę cofniętą w czasie względem `/data`.
Brak odczytu HA lub opóźniona próba daje znacznik braku (bez fałszywych danych).
Watermark przesuwa się dopiero po rozliczeniu starszych wpisów; zamykanie kwadransów czeka na writer.
Nie powielamy pomiaru, nie zmieniamy progu świeżości, zasad 15/15 ani źródeł historii.

Kolejka ma limit 20 160 minut (14 dni). Nie wyrzuca niezapisanych obserwacji; przy pełnym lub uszkodzonym
buforze zgłasza błąd i nie obiecuje dalszej ciągłości. Monitoruj miejsce w `/data` i nie usuwaj kolejki ręcznie.
Po zwykłym restarcie dodatku oczekujące próbki pozostają; utrata nośnika, powrót do starszej kopii,
postój HA/kolektora lub brak rzeczywistego odczytu mogą pozostawić braki. Odzysk Recorder jest
odrębnym, oznaczonym procesem opisanym niżej (nie generuje pozornych próbek minutowych).

W zakładce Jakość danych widać stan kolejki, liczbę oczekujących próbek, najstarszą minutę,
czas ostatniego pobrania i zapisu SQL, błąd writer oraz licznik pominiętych prób od uruchomienia.
Niezależny monitor co minutę czyta rzeczywiście zatwierdzone wiersze z żywego kolektora.
Okno 60 min pomija minutę bieżącą i bezpośrednio poprzednią; podczas nadganiania SQL może chwilowo
pokazywać GAPS/OUTAGE, a kolejka wskazuje opóźnienie zapisu. Braki sprzed restartu pozostają widoczne
w oknie; importowana historia nie liczy się do wskaźnika. READ_ERROR oznacza brak możliwości
weryfikacji, MONITOR_STALE przeterminowany odczyt. Logi zachowują kontrolowane kody bez wartości
czujników, poświadczeń i treści wyjątków. Schemat SQL v2 bez zmian.

Core ma niezależny logiczny backup `--single-transaction --skip-lock-tables` i odbudowę materializacji.
HP zachowuje analogiczne rozdzielenie kopii od normalnej pracy; backup Supervisora może jednak blokować
MariaDB. Nie zmieniamy konfiguracji żadnego backupu ani Core. Po powrocie SQL HP nadrabia materializacje
na podstawie zachowanych próbek, a przy braku obserwacji zachowuje NULL i jawny status jakości.

## Automatyczny odzysk Recorder (0.4.5)

Opcje `recorder_recovery_enabled: true` oraz `recorder_recovery_hours: 24`
(domyślnie; zakres 12–168 h, bez zmiany 40-dniowej historii uczenia). Po nawiązaniu
połączenia i rozliczeniu kolejki dla danego okresu, co 15 minut osobny wątek skanuje
zamknięte godziny w wybranym oknie UTC; odczekuje 15 minut po zamknięciu godziny. Maksymalnie 6 godzin na cykl,
rotacyjnie od najstarszej luki. Nie blokuje kolektora, writer ani prognozy.
Odczytuje tylko skonfigurowane encje, natywne statystyki `mean` 5 min i godzinne
oraz historię sześciu flag. Brakująca/nieprawidłowa statystyka nie staje się zerem.
Kwadrans wymaga trzech natywnych średnich dla dziewięciu kanałów HP i znanych flag (od 0.4.9 istnieje wyłącznie poniższy wyjątek dla krótkiego unknown);
pozostałe kanały opcjonalne. Godzina wymaga niezależnej natywnej średniej godzinnej
i dwunastu średnich 5-min dla każdego zapisywanego kanału, w tym CO elektryczne
i temperatura zewnętrzna. Średnie mocy kW są energią kWh dla pełnej godziny.
Natywne średnie nie dowodzą ciągłości odczytów wewnątrz pięciu minut.

Poprawka odzysku zapisuje kompletne rekordy do osobnych tabel
`ems_gpt_hp_history_15_recovery` i `ems_gpt_hp_history_hourly_recovery`
(z `sql/history_recovery.sql`). Tabele bazowe pozostają niezmienione.
Niekompletny import nie zasłania już celu Recorder; pełny pomiar bieżący ma
pierwszeństwo. Widoki i uczenie wybierają cały kompletny wiersz odzyskany nad
częściowym seedem, bez łączenia wartości z różnych źródeł. Wymagane są SELECT
i INSERT do obu tabel uzupełnień oraz istniejących tabel historycznych.
Błąd 1062 oznacza ponowienie tego samego klucza bez nadpisania; inne błędy są
raportowane. Nie zmienia próbek minutowych, agregatów dobowych, wskaźnika
ciągłości ani Core. Bez nowych tabel odzysk Recorder zgłosi błąd SQL do czasu,
aż DBA zastosuje DDL i granty.


## Krótkie przerwy komunikacyjne flag (0.4.9)

Tylko w automatycznym odzysku Recorder: `unknown` wolno pominąć, gdy przed i po
przerwie występuje identyczny dopuszczalny stan tej flagi, wszystkie sześć flag
ma stabilny znany stan i trzy natywne średnie wszystkich dziewięciu kanałów HP
są kompletne. Limit 5 s łącznie w kwadransie, jednoczesne przerwy liczone raz.
Nie obejmuje `unavailable`, przerw bez obu potwierdzonych końców, rzeczywistej
zmiany stanu, braku statystyk ani przerw przekraczających granicę kwadransa.
Nie interpolujemy mocy, nie przypisujemy sztucznych minut ani nie zmieniamy
zdarzeń zapisanych w Recorder. Defrost i grzałki zachowują własne tryby.

Taki kwadrans ma trwałe źródło `HA_RECORDER_5MIN_FLAG_BRIDGED` (istniejąca
kolumna source; bez DDL/GRANT). Oznaczenie nie potwierdza świeżości Zigbee:
kanał salonu pozostaje pusty w takim rekordzie, a widok uczenia wykorzystuje
oryginalny poprawny pomiar albo niezależny odzysk prawidłowego stanu salonu. WebUI pokazuje liczbę takich rekordów w
40-dniowym oknie. Pełne oryginalne odczyty nadal mają pierwszeństwo, a
przyrost odzyskanej historii ponawia uczenie. Prognoza zachowuje dotychczasowe
zasady i interwały. Przy cofnięciu do 0.4.8 nowe rekordy pozostają w bazie,
ale starsza wersja nie interpretuje nowego oznaczenia źródła.

## Start z historią (opcjonalny, bez zmian Core)

Dla istniejącej instalacji 0.4.0 nie zmieniaj hasła, konta ani tabel
żywego kolektora. DBA tworzy dwie tabele z `sql/history.sql`; dla odzysku częściowych rekordów dodatkowo stosuje `sql/history_recovery.sql`. Nadaje istniejącemu kontu HP SELECT oraz INSERT do tabel bazowych i uzupełnień (dla wszystkich istniejących hostów konta). Bez UPDATE, DELETE i nowych uprawnień Core. Zapytania diagnostyczne wyłącznie SELECT są w `sql/diagnose_partial_history.sql`.
Jeśli tabel nie ma, aplikacja nadal zbiera i uczy się z pomiarów bieżących.

Eksportuj średnie Recorder w natywnych interwałach 5 min i 60 min,
bez przyszłych/otwartych interwałów, z oryginalnymi jednostkami.
Plik NDJSON: jeden obiekt z polami kind ("five"/"hour"), k (klucz kanału),
unit i rows ([[start_ms,end_ms,mean],...]) na kanał i fragment.
Historia sześciu flag: JSON jak w telemetry.py, bez cofania nieznanego
stanu przed pierwsze zdarzenie. Sprawdź kompletność paginacji.
Uruchom lokalnie:

```sh
python -m ems_gpt_hp.history_seed --stats recorder.ndjson --events flags.json \
  --quarter-start 2026-01-01T00:00:00Z --quarter-end 2026-01-08T00:00:00Z \
  --hour-start 2025-11-29T00:00:00Z --hour-end 2026-01-08T00:00:00Z \
  --output seed-private.sql
```

DBA importuje seed-private.sql do tej samej bazy; nie przesyłaj danych
ani pliku do GitHub. Powtórzenie nie nadpisuje istniejących wierszy.
Nie tworzą się sztuczne minutowe próbki. Gdy pełny pomiar bieżący pokrywa
ten sam UTC, używany jest cały wiersz bieżący, a nie mieszanka kanałów.
Starsze statystyki godzinne nie są sztucznie dzielone na kwadranse. Liczniki historii
w WebUI są oddzielone od pokrycia bieżącego kolektora. Restart z
zaimportowaną historią umożliwia ponowną próbę uczenia i prognozy po
wcześniejszym braku danych; pełna prognoza wymaga nadal aktualnego,
ciągłego kontekstu 24 h. Nie zastępuj nieznanych wartości zerami.

## Granice bezpieczeństwa

Brak MQTT, wywołań usług sterujących, zapisów stanów HA i sygnałów sterujących.
Chociaż token Supervisor ma szersze uprawnienia, kod realizuje tylko
POST do stałego endpointu odczytu/renderowania /api/template, odczytową usługę
POST /api/services/recorder/get_statistics?return_response oraz GET historii /api/history/period; bez przekierowań. WebUI tylko przez
Ingress Supervisor (brak publikacji portu, weryfikacja adresu proxy,
tylko GET); API nie ma zapisów ani administracji SQL.
Aplikacja nie ma ustawienia trybu sterowania; opcja `mode` akceptuje tylko
`learning`. Brak zmian w PPD, taryfach, baterii i harmonogramie pompy.
Nie uruchamiać jednocześnie wielu instancji na tych samych tabelach.



## 0.4.8 — odzysk wyłącznie temperatury salonu

Administrator bazy stosuje `sql/room_history.sql` w bazie EMS i nadaje istniejącemu
kontu HP **tylko SELECT, INSERT** na nowej tabeli. Brak tabeli pozostawia poprzedni
kolektor i uczenie działające (status odzysku ROOM_SCHEMA_OR_PERMISSION).
Klucz obejmuje dokładną encję, rozdzielczość i początek UTC; ponowny import nigdy
nie aktualizuje historycznego wiersza. Dane są przechowywane oddzielnie od próbek
minutowych i źródeł historii CO. Nie ma zmiany istniejącej bazy Core ani uprawnień
nadrzędnych.

Odzysk niezależny od odzysku CO, co 15 min, maksymalnie sześć pełnych godzin na
cykl; to samo ustawienie zakresu (domyślnie 24 pełne zamknięte godziny z buforem
15 min dla Recordera) i przełącznik odzysku. W pierwszej kolejności stosujemy
trzy natywne średnie 5-min na kwadrans i natywną średnią godzinną z pełnymi
kwadransami. Gdy statystyki są niepełne, można odzyskać potwierdzony ciągły
identyczny stan. API historii musi zwrócić stan obowiązujący na początku
przedziału (w tym syntetyczny stan graniczny Recordera) oraz późniejsze
przejścia. Stan graniczny jest dowodem stanu, nie nowego raportu czujnika.
Wiek ostatniego raportu nie ma limitu; nie wolno wypełniać przedziału wstecz
z późniejszego pomiaru ani przez unknown/unavailable, złą jednostkę lub
nieprawidłową wartość. Brak zachowanej historii źródłowej pozostaje brakiem.

Oryginalny poprawny pokój ma pierwszeństwo, uzupełniamy tylko brak w kopii
zwróconej do uczenia/wyświetlania. Źródło kanału `room_source` jest oddzielne od
źródła wiersza `source`. Nie tworzymy wiersza pomiarów HP z samej temperatury.
Dane CO/CWU, licznik próbek, jakość oryginalnego wiersza i wskaźnik ciągłości SQL
pozostają bez zmian. Model badawczy ponawia uczenie po odzyskaniu kwadransów.
Pokrycie salonu w panelu to liczba kwadransów z poprawną temperaturą w 24
zamkniętych godzinach, osobno live i Recorder; nie oznacza kompletności CO
ani gotowości do kalibracji. Historia uczenia 40 dni i konfigurowalny zakres skanowania odzysku pozostają bez zmian.

## Open-Meteo — archiwum shadow (0.5.0)

Kolektor Open-Meteo działa niezależnie od prognozy CO. Przed uruchomieniem
administrator bazy `ems_gpt` musi wykonać `sql/weather_shadow.sql` i nadać
istniejącemu kontu aplikacji tylko SELECT, INSERT na obu nowych tabelach.
Co 3h pobierana jest rzeczywista prognoza Open-Meteo ICON-EU dla publicznej
lokalizacji ustawionej w opcjach HA; dokładne bajty odpowiedzi,
czas odbioru UTC oraz 240 kwadransów (60h) są dopisywane atomowo do MariaDB.
Czas wydania modelu nieznany. Status i błędy: zakładka Prognoza. Opcje:
`weather_shadow_enabled`, `weather_latitude`, `weather_longitude`,
`weather_interval_hours` (1–6h). Nie zmienia prognoz CO ani sterowania.


## 0.5.1 — porównania CO i stały stan salonu

Jeżeli brakuje statystyk 5-min, lecz Recorder potwierdza ciągły identyczny
stan temperatury bez błędów, niezależnie od wieku raportu, odzysk zapisuje osobne
pochodzenie HA_ROOM_RECORDER_HELD. Nie oznacza to nowego odczytu czujnika.
Oryginalne pomiary są nadrzędne.

Opcjonalny shadow A/B/C: DBA stosuje sql/shadow_forecasts.sql w MariaDB,
nadając wyłącznie SELECT, INSERT do nowej tabeli. Nie ma SQLite ani DDL
w runtime. Porównanie kopiuje rzeczywisty A, używa tylko dostępnych wcześniej
danych, zapisuje przyczynę niedostępności zamiast zera. B/C bez wpływu na
Core i pompę. Wynik w zakładce prognozy i GET /api/shadow/forecast.


## Opcjonalne archiwum dowodów Core (0.5.4)

Domyślnie `core_replay_enabled: false`. Przed włączeniem DBA stosuje
`sql/core_trace_archive.sql` i precyzyjne, ograniczone granty z
`sql/core_trace_archive_grants.example.sql` na istniejących kontach
hostowych. Nie wykonywać przykładu CREATE USER dla istniejącego konta.
Archiwum jest INSERT-only, źródło SELECT-only. Dane źródłowe są zachowane
jako skompresowany oryginalny JSON z SHA-256; w WebUI wyłącznie statystyki.
Bez automatycznej migracji, retencji, replayu, wyliczania oszczędności lub
sterowania. Szczegóły: [CORE_TRACE_ARCHIVE.md](../docs/CORE_TRACE_ARCHIVE.md).


## Audyt śladów Core (0.5.5)

Włączone `core_replay_enabled` uruchamia również audyt kontrolny istniejącego archiwum (wyłącznie SELECT). Sprawdzane są zapisane udane próby solvera na ich własnych wejściach: bilans energii, SOC, sprawność, limity mocy, okna BUY/SELL i cel kosztowy. Licznik w WebUI pokazuje zakres bieżącego cyklu; maksymalnie 2 wpisy na minutę, wyniki w RAM, ponowienie po restarcie. Brak danych nie jest zerem. Nie identyfikujemy finalnej wybranej próby, nie oceniamy wykonania PPD, nie obliczamy rzeczywistych oszczędności. Nie wymaga nowych tabel, uprawnień, zmiany Core ani aktualizacji istniejących danych. DDL nowego archiwum ma jawne `utf8mb4_unicode_ci`; istniejącego poprawnie skonfigurowanego archiwum nie modyfikować.


## Identyfikacja opublikowanej próby (0.5.6)

Od Core 0.41.7 nowy ślad może zawierać opcjonalny znacznik wybranej próby solvera i zadeklarowany fingerprint kodu. EMS-GPT HP niezależnie sprawdza jego SHA-256, sekwencję, etap, identyfikator publikacji oraz liczby kwadransów i udaną walidację Core. Następnie odróżnia kontrolę wybranej próby od kontroli pozostałych alternatyw. Starsze ślady bez znacznika pozostają LEGACY_UNBOUND; nie są błędami ani nie otrzymują sztucznego powiązania. Fingerprint jest deklaracją Core, nie niezależnym podpisem całego obrazu. Bez nowych uprawnień, tabel i sterowania; pełny replay nadal NOT_VALIDATED.

## Priorytet najnowszego śladu i odczyt opublikowanych pól (0.5.7)
Zakładka uczenia wyświetla osobny status ostatnio zarchiwizowanego planu,
wybraną próbę, wersję Core, silnik i zadeklarowane skróty SHA-256.
Co minutę kolektor sprawdza ostatni rekord według czasu archiwizacji; nie
czeka na zakończenie historycznego cyklu, buforuje niezmienny odczyt i nie
dolicza kontroli priorytetowej do liczników cyklu. Od Core 0.41.8 porównuje
siedem pól rzeczywiście odczytanych po publikacji z wybranymi przepływami
oraz SOC, na tym samym UTC horyzoncie. Brak danych historycznych nie oznacza
naruszenia. Nie jest to pełny replay, weryfikacja wykonania PPD lub optymalności.
Brak nowych tabel, GRANT, zmian wcześniejszych rekordów lub sterowania.

### Konfiguracja instalacji

Domyślne encje przykładowe należy zastąpić lokalnym mapowaniem HA. Dla nowej instalacji archiwizacja pogody jest wyłączona do chwili ustawienia właściwej lokalizacji i jej jawnego włączenia. Istniejące zapisane opcje dodatku zachowują pierwszeństwo.


### Replay ekonomiczny 0.5.8 — tylko shadow

Dla najnowszego niezmiennego archiwum Core 0.41.8 niezależny solver
NumPy wylicza optimum na zapisanym horyzoncie i siatce SOC, używając
pełnego zestawu związanych argumentów solvera. Porównujemy wynik celu,
końcowy SOC oraz cel przy IDENTYCZNYM końcowym SOC (nie jest to suma
oszczędności). Przeliczenie kontroluje okna, limity, rezerwę, wymagany
SOC, pełną objętość BUY, cele i fallback, priorytet PV i fizyczne
dostawy do obciążenia. Oddzielnie saldo zakupu/sprzedaży, degradacja
i kara marży. Różnice wymagają analizy; brak dowodów nie oznacza zera.

Wymagany unikalny znacznik publikacji, zgodny odczyt 7 pól SQL,
poprawny audyt wybranego wywołania, wersja Core i deklarowane
fingerprinty. Rejestrowane w `GET /api/status` jako
`core_economic_replay`; schema SQL i uprawnienia bez zmian. Wyłącznie
SELECT istniejącego archiwum, jeden nowy ślad co minutę, wyniki w RAM.
Limit 12 s i 110 mln potencjalnych przejść, porcje do 100 tys. komórek;
przekroczenie budżetu oznacza UNAVAILABLE, bez zmian planu.

Scope SELECTED_FORECAST_OPTIMIZER — nie replay całego procesu
planistycznego (alternatywy polityki, decyzje PPD, wykonanie urządzeń
i późniejsze rzeczywiste ceny/pomiary wymagają osobnych dowodów).
Nie promujemy żadnego modelu HP ani nie wyliczamy oszczędności
rzeczywistych z prognoz. Core zachowuje pełne sterowanie.


### Replay rozliczeniowy 0.5.9 — shadow

Domyślnie wyłączony (`core_settlement_enabled: false`). Wymaga
`core_replay_enabled: true`, Core 0.41.8 oraz ręcznie przygotowanych
trzech widoków i nowej tabeli w MariaDB: `sql/core_settlement.sql`.
DBA przegląda definera; nie przyznaje HP bezpośredniego SELECT na tabele
telemetrii czy PPD. Przykład minimalnych uprawnień jest w
`sql/core_settlement_grants.example.sql`: SELECT na widoki,
SELECT/INSERT na archiwum, bez UPDATE/DELETE. Nie modyfikować istniejących
obiektów; `IF NOT EXISTS` nie weryfikuje tożsamości definicji, więc DBA
musi sprawdzić SHOW CREATE VIEW/TABLE po instalacji. Żadne DDL w runtime.

UTC slot, dokładny plan_run_id, hash archiwalnego śladu i wybrana próba
są weryfikowane przed dopasowaniem finalnego PPD oraz sześciu obserwacji.
Plan, PPD i zakończony moduł muszą istnieć przed początkiem kwadransa.
Wykluczamy niejednoznaczne lokalne kwadranse zmiany czasu oraz replany
w trakcie kwadransa; starsze ślady bez powiązania pozostają nieznane.
Nie przyjmujemy danych bez 15 różnych minut i wszystkich wymaganych
kanałów, zgodnych cen PSE oraz zgodności siedmiu pól opublikowanego planu.
Nie utożsamiamy PPD ON z wykonaniem polecenia. Rzeczywista energia
PV, odbiorów, HP i baterii jest estymowana z minut; SOC to pierwsza/ostatnia
próbka, nie dokładna wartość na granicy. Koszt zakupu minus sprzedaż
obliczamy osobno dla dodatniej i ujemnej mocy sieci (bez kwadransowego
netowania), a plan uwzględnia finalną alokację PV przez PPD. Ceny
muszą odpowiadać wszystkim minutom; brak ceny nie jest zerem.

Co minutę najwyżej cztery kwadranse z ostatnich 168 h (od najnowszych); tylko poprawne
dowody INSERT-only z kanonicznym JSON i SHA-256, brakujące ponawiane.
Podsumowanie ostatnich 24 h zawiera tylko wspólne zweryfikowane kwadranse,
licznik pokrycia i przyczyny odrzuceń. Brak danych nie jest sumą zero.
Nie jest to faktura (brak liczników rozliczeniowych i faktur), wycena
degradacji, ciągły audyt poleceń, optymalizacja z pełną wiedzą o przyszłości
ani dowód oszczędności. Różnice SOC, przewidywania i odbiory elastyczne
uniemożliwiają traktowanie różnicy salda jako oszczędności. Core bez zmian.


### Analiza rozliczeń 0.5.10 — 7 × 24 h shadow

Gdy `core_settlement_enabled: true`, wątek raportu czeka na zakończenie
pierwszego cyklu kolektora dla nowego zamkniętego kwadransa. Raport powstaje
raz na takie okno. Koszty i kompletność korzystają z tych samych zweryfikowanych
wierszy archiwum, a nagłówki Core są odczytywane w tej samej migawce SQL.
Powody odrzuceń pochodzą z zakończonego cyklu kolektora. Kolejne zapisy trafią
do następnego raportu.

Odczyt pobiera najwyżej 672 poprawne kwadranse w partiach po 96. Limit wynosi
64 KiB na wiersz i 16 MiB na raport. Budżet 12 s jest sprawdzany pomiędzy
odczytami i rekordami.
Weryfikacja SHA-256, tożsamości slotu i partii, metody rozliczenia, 15
minut, energii, ceny i sum kosztów. Niewiarygodny rekord lub błąd odczytu
unieważnia raport, nie modyfikuje kolektora ani archiwum.
Status `core_settlement_analysis` w GET /api/status; wyniki w RAM,
po restarcie odczyt od nowa, po 30 minutach od ostatniej kontroli
stan STALE bez prezentowania poprzednich sum.

Okno ma 168 h UTC. Dni lokalne mają jawne mianowniki (również 92/100
kwadransów podczas DST), graniczne dni częściowe są oznaczone. Brak
danych = brak wartości, bez sum pozornych i ekstrapolacji. Różnica
rzeczywistego salda minus plan dzieli się dokładnie na
(energia importu pomiar − plan) × cena zakupu oraz
−(energia eksportu pomiar − plan) × cena sprzedaży. Są to różnice
ilościowe przy tych samych cenach, nie przyczyny ekonomiczne.

Core 0.41.8 prognozuje dodatkowe CO/chłodzenie osobno od obciążenia
bazowego, w którym uwzględnia CWU (planner_service.py, HP_DHW).
Dlatego do forecast_heat_pump_load_kwh porównujemy wyłącznie sumę
minutowych hp_heat_consumption_w i hp_cool_consumption_w; dhw_power_w
jest raportowany oddzielnie. MAE/bias i WAPE dotyczą tylko wspólnych
kwadransów; WAPE pozostaje nieznane przy zerowej sumie pomiarów.
Analogicznie diagnostyka PV. Różnica SOC końca slotu to pomiar z
ostatniej minuty minus plan, w p.p., nie porównanie przy identycznym SOC.

Grupy PPD „tylko AUTO” i „co najmniej stan ręczny” są opisowe, bez
wniosków przyczynowych. Osobno liczba ręcznych pochodzeń i rzeczywistych
zmian decyzji ON/OFF, brak obserwacji i OFF/praca. Raport nie jest
fakturą, dowodem oszczędności, kalibracją modelu HP ani pełną
optymalizacją z wiedzą o przyszłości. Core i sterowanie bez zmian.


## Shared Core temperature contract (0.5.14)

Deploy with `shared_temperature_from_utc: ""` first. Core 0.41.9
creates and owns `ems_gpt_core_temperature_15`. DBA applies
`sql/shared_temperature_grants.example.sql` to the existing HP account.
No writes to Core are permitted. Ensure HP `entities.room` and
`entities.outdoor` exactly equal Core `room_temperature_entity` and
`garden_temperature_entity`. Schedule the same future full UTC hour on
both applications and restart before that instant. Do not change cutover
or mapping retrospectively without a planned migration.

From cutover, only room and main outdoor are omitted from the minute
snapshot (12 other numeric fields and all flags still expected); the
independent garden sensor retains its previous role/cadence. Core provides
a complete-quarter time-weighted mean from validated HA Recorder states,
including a valid unchanged value of arbitrary age. An unavailable or
unknown segment stays missing. Core recovery is independent and bounded
to seven days / six hours per 15-minute cycle. HP's technical recovery
no longer requires or writes room/outdoor for post-cutover windows.
HP's old room-only backfill continues for pre-cutover windows within
its configured recovery lookback. No existing records are removed.

HP joins only matching entity and UTC quarter; a late arrival fills NULL
derived values and rebuilds affected hourly and local-day averages;
hourly temperature needs all four quarters, daily all 92/96/100 on DST
days. SQL-derived caches are not authoritative for post-cutover model
reads; missing Core access is visible and returns unknown temperatures
without affecting technical collection. Forecast inputs use the later
of energy and canonical outdoor publication timestamps. Old issued
forecasts are not edited. Late recoveries trigger learning, and four
additional late outdoor quarters trigger a forecast evaluation using
the existing threshold. Normal quarter arrivals retain the established
learning/forecast schedule.


### Wspólny panel temperatur
GET `/api/temperatures` (`CORE_TEMPERATURE_VIEW_V1`) odczytuje wyłącznie
kanoniczne kwadranse z ostatnich maksymalnie 24 godzin od aktywacji,
z 2-minutowym buforem Recorder. Wszystkie granice i czas publikacji
są UTC; w WebUI czas lokalny (Europe/Warsaw lub strefa aplikacji).
Status GAPS oznacza brak oczekiwanego rekordu, nie starą wartość
niezmiennego czujnika. UNAVAILABLE oznacza nieudany odczyt — wartości
i liczniki dostępności są nieznane, nie zero. Wiersze opóźnione
opublikowano ponad 15 minut po zamknięciu kwadransa; to ślad
opóźnionego zapisu, nie dowód przyczyny przerwy. Dane przed aktywacją
nie są zaliczane do wspólnego pokrycia. Panel pokazuje ostatnie
osiem kwadransów, API do 96. Brak ingerencji w odzyskiwanie i sterowanie.

## 0.5.20 — efektywna kalibracja termiczna (shadow)

Opcja `thermal_calibration_enabled: false` domyślnie. DBA przed włączeniem
stosuje addytywny `sql/thermal_calibration.sql` i dokładne SELECT/INSERT
`sql/thermal_calibration_grants.example.sql` dla istniejącego konta HP.
Weryfikacja SHOW CREATE TABLE i SHOW GRANTS należy do DBA. Nie ma DDL w runtime,
UPDATE, DELETE, zapisu do Core ani automatycznego sterowania. Archiwum pogody
musi być jawnie włączone dla właściwej skonfigurowanej lokalizacji. Nie tworzyć
nowego konta ani nie zmieniać mapowania czujników z mocą wsteczną.

Osobny wątek pobiera (start, następnie co 6 h) stare dane z
[Open-Meteo Satellite Radiation API](https://open-meteo.com/en/docs/satellite-radiation-api)
ze wskazanego wcześniej punktu pogodowego; model `satellite_radiation_seamless`,
`temporal_resolution=native`, `past_days=history_days`. To estymacja satelitarna
GHI, nie lokalny pyranometr ani prognoza pogody. W odpowiedzi UTC timestamp
kończy przedział średniej promieniowania W/m². Obsługiwane siatki 10/15/30/60 min;
dla niewspółmiernej rozdzielczości dzielenie średniego natężenia na nakładające
się fragmenty zakłada stałe natężenie w obrębie źródłowego przedziału, zachowuje
energię, nie przywraca nieznanej zmienności. Każdy kwadrans wymaga 900 s pokrycia;
NULL nie staje się zerem. Bufor 3 h, wartości z późniejszego okresu nie są
przyjmowane. Przechowujemy pierwszy poprawny rekord na UTC/site wraz z natywną
rozdzielczością, czasem pozyskania i skrótem odpowiedzi; późniejsze braki są
ponawiane. Błąd dostawcy nie blokuje reszty aplikacji. Brak danych nie jest
naprawiany prognozą ICON-EU ani produkcją PV. Pełne surowe odpowiedzi satelitarne
nie są przechowywane; skrót to identyfikator pochodzenia, nie podpis dostawcy.

Uczenie wyłącznie na zamkniętych, rzeczywistych kwartalnych danych HP i
kanonicznej temperaturze Core po cutover oraz poprzednim źródle przed cutover.
Nie traktuje średniej temperatury jako wartości na granicy kwadransa: model
stosuje przybliżony bilans między sąsiednimi średnimi (środki interwałów).
Efektywny model RC: magazyn ciepła E=tau*q, dE/dt=Q_CO-q, dopływ q do pokoju;
C*dT/dt = U(T_zewn-T)+U_wiatr*v*(T_zewn-T)+A*GHI+Q_wew+q.
Znany pełny obieg ROOM używa podpisanego przepływu razy delta-T, odszranianie
może mieć ujemny transfer; pełny znany TANK oznacza zero dopływu CO, nie zero
energii HP. Dla luk atrybucji można wyznaczyć moc obiegu CO jedynie z 15
odrębnych poprawnych rzeczywistych minut z potwierdzonymi zaworami i flagami;
brak minut nie jest interpolowany. Nieznane, chłodzenie i niepotwierdzona
moc nie stają się zerem. Po braku mocy stan magazynu jest odtwarzany z
kolejnych danych z odrzuceniem czterech stałych czasowych (max 24 h).

Parametry są efektywne: U kW/K, C kWh/K, przybliżony czas oddawania ciepła
obiegu/podłogi (h). Nie jest to identyfikacja fizycznej masy posadzki ani
rzeczywisty pomiar jej pojemności. Kandydaci tau 0,5/1/2/3/4/6 h porównywani
na wspólnych parach treningowych, bez strojenia na holdoucie. Podział
chronologiczny 80/20 i co najmniej 672 poprawne pary treningowe. Przy braku
wzbudzenia, problemie identyfikowalności lub niepoprawnych znakach i ograniczeniach
parametrów odrzucenie. Walidacja niezależna w niepokrywających się pełnych
blokach 6/12/24 h, minimum dwa bloki każdego horyzontu, bez ponownego
wprowadzania temperatury zmierzonej wewnątrz bloku. RMSE <=0,5°C, max błąd
<=1,5°C, poprawa RMSE względem utrzymania T początkowej >=10% we wszystkich
horyzontach. To **warunkowa symulacja historyczna** na później znanej
pogodzie i mocy cieplnej, nie pomiar jakości prognozy wystawionej z wyprzedzeniem.
Kryteria są celowo konserwatywne, brak akceptacji nie jest awarią. Dopasowanie
nie jest stosowane do planera, prognoz CO A–C+ ani akceptacji COP.

Wyniki INSERT-only osobno od dotychczasowych badań (ograniczone do tożsamości
mapowania czujników, cutover i lokalizacji), deterministyczna tożsamość
wejść, chronologiczny holdout i SHA-256 raportu. Oddzielny stan `thermal_calibration`
w GET /api/status oraz zakładka Uczenie. Po nieudanej próbie zachowujemy ostatni
zaakceptowany model. Ponowna próba zgodnie z interwałem uczenia (domyślnie 24 h)
lub po nowym imporcie, nie częściej niż co 6 h dla tego wyzwalacza. Tabele
opcjonalne, niedostępność jest widoczna, bez wpływu na kolektor/planowanie.
Nie używać parametrów jako podstawy do sterowania bez niezależnej przyszłej
walidacji prognozy komfortu oraz osobnej autoryzacji.


## 0.5.21 — opcjonalny profil kominka

W konfiguracji dodatku włączyć `thermal_fireplace_enabled: true` tylko wtedy,
gdy kominek rzeczywiście jest używany w podobnym oknie większość dni.
`thermal_fireplace_start_local: "18:00"`, `thermal_fireplace_end_local: "22:00"`,
`thermal_fireplace_tail_hours: 2` (1–4 h). Domyślnie wyłączony; czasy na
siatce 15 minut w zakresie 04:00–23:45, okno 1–12 h w tej samej dobie, w
skonfigurowanej strefie `timezone`. Stosujemy rzeczywisty upływ czasu w
wygaszaniu, w tym przy zmianie czasu letniego. W oknie profil = 1, po nim
zanik exp(-t/tau) obcięty po 3*tau; średnia po przedziale UTC. Domyślne
tau=2 h to **założenie**, nie pomiar. Model dodaje do bilansu osobny
nieujemny współczynnik zysku [kW] razy bezwymiarowy profil; nie określa
zmierzonej mocy kominka, spalania, zużycia drewna ani rzeczywistej energii.
Dni bez palenia mogą skutkować odrzuceniem walidacji. Nie imputujemy mocy CO.

Porównanie z wariantem bez profilu wykorzystuje te same pary, wybrane tau
podłogi i bloki walidacji (ablacja, nie niezależnie optymalizowany model).
Brak fizycznie poprawnego dopasowania wariantu odniesienia jest raportowany.
Model z profilem nadal wymaga tych samych progów 672 par i walidacji 6/12/24 h.
Nie interpretować akceptacji jako potwierdzenia faktycznego działania kominka.
Dodatkowo raportujemy medianę i zakres pozornego bilansu CO / różnica temperatur
w pełnych, niepokrywających się blokach 3 h (słabe słońce <=10 W/m²,
T pokoju w zakresie 0,3°C, różnica >=5 K, nominalny profil zero). Nie jest
to pomiar współczynnika strat ani dowód, że w tych godzinach nie palono:
nieznane zyski i akumulacja nadal wpływają na wynik.

`THERMAL_INTERVAL_RC_FIREPLACE_V1` ma oddzielną tożsamość i zakres
zależny od konfiguracji harmonogramu/strefy. Zmiana harmonogramu nie
nadpisuje wyników i nie miesza zaakceptowanych parametrów. Przy wyłączeniu
dotychczasowy kontrakt i hashe pozostają niezmienione. Bez dodatkowych
tabel, grantów i bez zmian sterowania, prognoz Core czy HP.


## 0.5.22 — odporność na restart HA i diagnostyka zapisu

Przejściowe błędy HA (m.in. HTTP 502) są ponawiane z odstępami 2/5/10 s, następnie maksymalnie co 10 s; ostatnia próba jest planowana około 34 s od początku minuty. Start po 35 s lub pomiar po 50 s nie zostanie uznany za prawidłowy. Po dłuższej awarii brakujące minuty pozostają widoczne; istniejący odzysk zamkniętego kwadransa wykorzystuje rzeczywiste statystyki Recorder (5 min karencji, skan co 5 min), nie syntetyzuje minut.

W monitorze kolejki MariaDB widoczne są rodzaj błędu, klasyfikacja i czas od pierwszego błędu. Timeout/zerwane połączenie/blokada to rozpoznane usterki potencjalnie przejściowe, a nie automatyczne rozpoznanie backupu. Po 180 s bez odzyskania zapisu incydent jest utrzymujący się; znane błędy uprawnień i schematu wymagają uwagi od razu. Kolejka nadal ponawia zapis, nawet przy trwałym błędzie; żadna próbka nie jest celowo usuwana. Wznowienie zapisu nie jest dowodem uzupełnienia luk Recorder.

Log `HP Recorder quarter recovered slot_utc=... source=...` potwierdza nowy INSERT kwadransa dopiero po commit. Nie pojawia się po rollbacku lub duplikacie. Surowej historii minutowej nie zmieniamy. Brak zmian DDL, GRANT, konfiguracji Core, sterowania lub progów kalibracji.


## 0.5.23 — wspólna prognoza i bilans kwadransowy

`GET /api/forecast-comparison`: aktualny i referencyjny plan produkcyjny Core,
wyłącznie PUBLISHED + ACCEPTED, pobór ze zarchiwizowanych wierszy danego run_id
(`forecast_heat_pump_load_kwh`, bez CWU), nie z nadpisywanych bieżących slotów.
Core zapisuje czas publikacji lokalnie, kwadranse w UTC; niejednoznaczne
czasy publikacji DST są odrzucane. Dla statystyk CO wymagany potwierdzony tryb
grzania z wydarzenia planner_consumption_batch. Plan przed A jest wybierany
według czasu publikacji nie późniejszego niż zapisany origin A; nie jest to
reprognoza wstecz. Porównanie wspólnej próby to wyłącznie znane wartości z
tych samych docelowych kwadransów po emisji A i późniejszego pomiaru.
MAE/bias w kWh/15 min; WAPE = suma błędów bezwzględnych / suma pomiarów,
nieokreślone przy zerowym mianowniku. Oddzielne statystyki per partia nie
stanowią rankingu na identycznych próbach. Prognoza modelowa Core może
obejmować chłodzenie; nie jest wtedy oceniana względem CO.

`GET /api/daily-balance`: sumy znanych kwadransów od północy do końca
okna z 15-minutowym opóźnieniem finalizacji i poprzednia pełna doba lokalna.
CO z niezależnych kanałów live/seed/recovery, CWU i chłodzenie z archiwum
operacyjnym 15 min. Braki są null i widoczne w pokryciu; COP/EER tylko przy
kompletnym pokryciu obu kanałów w tym samym oknie i dodatnim EE.

Wymagane w razie braku uprawnień: `sql/core_forecast_grants.example.sql`;
bez nowych tabel, zapisów do Core i zmiany shadow.


### Kompatybilność rozliczeń i odzysk braków (0.5.26)

Rozliczenia shadow V1 dopuszczają także Core 0.41.13–0.41.16. Zmiany
modelu CO oraz zachowanie prognoz przy zamknięciu slotu w 0.41.16
nie zmieniły kontraktu śladu publikacji ani
formatu przepływów. Nadal sprawdzane są fingerprint, wybór i hash
solvera, opublikowany plan, cena, przepływy, PPD oraz pełne unikalne 15
minut. Niezależny benchmark replay 0.41.8 pozostaje bez zmian.
Od HP 0.5.32 stosowana jest dolna granica Core 0.41.8 (wersje stabilne),
bez górnego limitu. Niezgodne kontrakty oraz niepoprawne wersje nadal
odrzucamy (fail-closed); testy kompatybilności pozostają konieczne.

Kolektor po aktualizacji sam ponawia brakujące kwadranse w 168 h,
z zachowaniem priorytetu najnowszego kwadransa, limitów cyklu i INSERT-only.
Nie przywraca brakujących próbek przez imputację; jeśli poprzednia
prognoza w źródle różni się od śladu, kwadrans nadal jest odrzucany.
WebUI pokazuje klasyfikację braków według dnia lokalnego oraz szczegóły
wersji, pól i liczby próbek; liczby powodów nie są liczbą prób.
Diagnostyka jest w RAM i odbudowuje się po restarcie.
Raport kosztów i diagnostyka mogą mieć różne granice czasowe.
Skrypt sql/diagnose_settlement.sql zawiera ograniczone czasowo SELECT
dla DBA do porównania źródła, śladu, próbek oraz partii publikacji.
Nie rozszerza uprawnień użytkownika aplikacji i nie zmienia danych.


### Wydajność HP (0.5.27)

Zakładka Wydajność korzysta z lokalnego GET /api/performance?hours=1 (1, 6, 24 lub 48).
CPU procesu jest procentem jednego rdzenia, RSS pochodzi z /proc/self/status,
a CPU systemu i RAM z /proc/stat i /proc/meminfo widocznych w kontenerze
(nie są to limity cgroup). Pierwsza próbka CPU i niedostępne odczyty są puste.
Monitor działa niezależnie od SQL; zbiera co 5 sekund i zachowuje maksymalnie
48 h historii w pamięci, bez zapisu na dysk. Wykres pokazuje maksima w maksymalnie
240 przedziałach, bez wypełniania braków. Ostatnie obliczenia mierzą pobranie
danych wejściowych i wyliczenie modelu uczenia albo prognozy CO, nie publikację
partii, nie kalibrację termiczną ani planer Core. Po restarcie historii i czasu
poprzednich obliczeń nie odtwarza się. Nie zmienia uprawnień, schematu ani trybu shadow.


### Wspólny cykl WebUI (0.5.28)

GET /api/dashboard?hours=48 (24, 48, 168, 720) zwraca jedną generację
HP_DASHBOARD_V1 z as_of_utc i energy_end_utc; odświeżanie co 30 s,
maksymalnie jedno aktywne żądanie klienta, zmiana zakresu unieważnia stary wynik.
Każdy panel przedstawia dostępność swojego źródła, bez zastępowania braków zerami.
Bilans i Wykonanie HP używają tych samych map kanonicznych kwadransów
CO (live, seed, recovery; priorytet per kanał), CWU i chłodzenia (archiwum
Recorder 15 min). Wykonanie pokazuje 672 kwadranse, COP/EER wyłącznie przy
pełnym pokryciu; prognoza tylko z archiwalnych partii przed celem. Wykres godzinowy
agreguje wyłącznie cztery znane kwadranse kanału; starsze godziny bez archiwum
15 min mogą być niekompletne, bez zamiany na niezależne sumy godzinowe.
Energia ma margines 15 min, wspólne temperatury zachowują 2 min Core; po 24 h
aktywacji obie prezentacje temperatur wykorzystują ten sam odczyt.
Wydajność pozostaje niezależna (5 s), model uczenia i logika wykonawcza bez zmian.


### Badanie wilgotności (0.5.29)

B pobiera prognozę RH Open-Meteo (ICON EU); C/C+ wykorzystują również rzeczywiste RH oraz próbki defrost. Z tej samej dostępnej przed emisją partii liczymy punkt rosy (przy RH=0 nieokreślony) i wilgotność bezwzględną. Dwa nowe warianty badawcze B są uczone na tych samych etykietach i oknach: bez RH oraz z wilgotnością bezwzględną zamiast RH. Metryki tylko na parach z rzeczywistym wykonaniem; starsze partie pozostają nietknięte. Nie doliczamy defrost drugi raz do zmierzonej EE CO.

Ustawienie outdoor i garden na tę samą encję jest dopuszczalne od tej wersji, inne aliasy są zabronione. Przy aktywnej wspólnej tabeli Core należy najpierw uzupełnić dane nowej encji po stronie Core; następnie ustawić outdoor oraz garden na tę samą encję w HP. Nie podstawiamy wartości innego sensora dla brakujących kanonicznych kwadransów. Zmiana źródła może zmienić pokrycie i wyniki uczenia, dotychczasowe prognozy zostają w archiwum. Bez zmian schematu SQL i sterowania HP.


### Garaż i dwustrefowa kalibracja termiczna (0.5.30)

DBA tworzy tabelę z `sql/garage_climate.sql` i nadaje tylko SELECT, INSERT istniejącym kontom zgodnie z `sql/garage_climate_grants.example.sql`. Nie zmienia istniejących tabel. Włącz `thermal_garage_enabled`, wskaż odrębne encje temperatury i RH oraz jawny UTC `thermal_garage_from_utc`, będący początkiem pierwszego pewnego pełnego kwadransa w nowej lokalizacji. Nie importuj pomiarów sprzed przeniesienia czujnika. Zmiana encji lub momentu tworzy nowy zakres archiwum. Niezależny worker co 15 min odczytuje Recorder po 5-minutowym buforze, po trzy pełne statystyki per kanał; uzupełnia do 6 godzin w cyklu w oknie 7 dni. Nie interpoluje braków.

Model `THERMAL_TWO_ZONE_RC_V1` ma oddzielną tożsamość w istniejących thermal_runs. Dom i garaż połączone symetrycznym przewodnictwem; efektywne pojemności i straty są identyfikowane wspólnie z nieznanym, stałym udziałem mierzonego sumarycznego ciepła CO, nie na podstawie powierzchni. Kominek działa w równaniu domu, wilgotność garażu jest archiwizowaną diagnostyką, nie arbitralną korektą bilansu. Udział CO nie jest pomiarem przepływów w strefach: zmienne nastawy zaworów i wentylacja mogą naruszyć założenia. Brak identyfikowalności, luki lub niezaliczona walidacja skutkują brakiem nowych zaakceptowanych parametrów. Progi i chronologiczny podział 80/20 pozostają; oba pomieszczenia muszą zaliczyć 6/12/24 h. Nie zmienia modelu jednostrefowego, prognoz Core ani sterowania.


### Ograniczanie pamięci badań (0.5.31)

Jedna kolejka FIFO dla ciężkich obliczeń i przebiegów archiwum/audytu/rozliczeń,
modeli pogodowych oraz kalibracji termicznej domu i garażu. Kolektor minutowy,
writer SQL, odzysk i materializacja nie wymagają tej blokady. Zadania zachowują
własne okresy, warunki kompletności i limity; rozpoczęcie może się opóźnić,
ale nie powstaje fikcyjna prognoza dla minionego kwadransa. Nie ma zmiany
trybu shadow ani automatycznego sterowania. Obraz ogranicza areny glibc
MALLOC_ARENA_MAX=2, bez ręcznego wymuszania zwalniania pamięci.

Walidacja śladu wykorzystuje jedną ścisłą deserializację na operację;
rozliczenia zachowują jeden wynik śladu naraz i kompaktowy kod odrzucenia,
bez tracebacków. Archiwum prognoz czytane jest niebuforowanym kursorem w
dotychczasowym porządku, a metryki zachowują pierwszą partię kohorty dla
każdego origin i dokładnie te same pary obserwacji. Brak zmiany uprawnień SQL.

GET /api/performance zwraca dodatkowo research_memory: aktywne zadanie,
kolejkę oraz ostatni przebieg i maksimum próbkowane per typ. RSS jest
pamięcią całego procesu; inne lekkie zadania nadal działają, więc delta
nie jest dokładną alokacją wątku. Krótkie nieaktywne ticki poniżej 20 ms
bez zauważalnej zmiany RSS nie zapełniają zestawienia. Szczyt obejmuje
próbki co 5 s i oba krańce przebiegu, nie jest gwarantowanym maksimum.
Czas i historia są resetowane przy restarcie.

### Zgodność Core 0.41.17 (HP 0.5.32)

W rozliczeniach i odczycie archiwum stosujemy tę samą dolną granicę Core 0.41.8, porównywaną numerycznie. Nie ma górnego limitu wersji; wersje niepoprawne, przedpremierowe i niższe są odrzucane. Zgodność wersji nie zastępuje walidacji kontraktu V1. Plan opublikowany z `DAILY_CLOSE_SOC_SHORTFALL` nadal ma status `ACCEPTED`. Rozliczenia V1 weryfikują wybrany solver z jego rzeczywistym wektorem SOC, hash i zatwierdzone przepływy; ostrzeżenie ekonomiczne nie oznacza braku pomiarów. Test wykorzystuje syntetyczny wynik solwera Core 0.41.17. Wszystkie bramki rozliczeń, tryb shadow, INSERT-only, odzysk 168 h i ograniczenie pełnego replay do Core 0.41.8 pozostają bez zmian.

### Monitoring kolektorów (0.5.33)

Zakładka Kolektory korzysta z tego samego GET /api/dashboard i czasu as_of co reszta WebUI. Kontrakt HP_COLLECTOR_MONITOR_V1 zawiera wiersze z czasem kontroli, najnowszym przedziałem i potwierdzonym znacznikiem zapisu (gdy jest dostępny), opóźnieniem od zamknięcia przedziału, wiekiem danych, pokryciem, kolejką i diagnostyką. Opóźnienie zapisu minutowego od początku minuty; pogodowego od otrzymania partii. Brak znacznika pozostaje null, nie zastępuje go kontrola ani watermark pustej minuty. Znaczniki odzyskanych danych są czasami faktycznego zapisu. Dane energii i defrost z tego samego okna ruchomego 24 h i zapytań co pozostałe raporty, bez dodatkowych cykli. Garaż od aktywacji; pogoda co 3 h (konfigurowalne), promieniowanie pobierane co 6 h z 3 h buforem. Rozliczenia mają oddzielne oczekujące i odrzucone kwadranse w 168 h. Niezależny benchmark replay ograniczony do zweryfikowanej wersji Core.

Odszranianie: brak kwadransa live, niepełne próbki, nieznana flaga lub odzysk tylko energii są jawnie oznaczone. Nie rekonstruujemy flag z mocy, nie wstawiamy zer ani nie nadpisujemy danych. Monitor nie wymaga zmian SQL ani nowych uprawnień. Wszystko pozostaje w trybie shadow.


### Pokrycie minutowe Core (0.5.34)
W Kolektorach dodatkowa pozycja Telemetria minutowa Core odczytuje istniejący widok rozliczeń. Liczy unikalne minuty UTC w ostatnich 24 godzinach zamkniętych kwadransów, nie liczbę wierszy SQL. Ostatnie braki, duplikaty oraz nieprawidłowe wiersze są jawne. Brak uprawnień lub błąd źródła nie jest interpretowany jako zerowe pokrycie. Monitor nie zmienia decyzji rozliczenia: wymagane jest nadal 15/15 rzeczywistych minut. Szacunki z Recorder nie są oryginalnymi pomiarami. Shadow pozostaje bez sterowania.


### Niezmienna temperatura (0.5.35)
Wszystkie kanały z jednostką °C w minutowym odczycie HASS (salon, ogród, temperatura zewnętrzna oraz woda na zasilaniu i powrocie) zachowują aktualny poprawny stan niezależnie od wieku jego raportowania. Nie oznacza to nowego raportu Zigbee ani interpolacji. Brak odpowiedzi HASS, nieznana/niedostępna wartość, błędna jednostka, wartość poza zakresem i czas z przyszłości pozostają błędem. Pozostałe kanały zachowują limity wieku. Wspólne temperatury Recorder i garaż nadal wymagają istniejącego pokrycia kwadransa; brak świeżego odczytu kwadransowego pozostaje luką, a nie dowodem zmiany temperatury. Shadow.


### Zużycie pamięci (0.5.36)

Wydajność: RSS całego procesu co 5 s; pamięć prywatna (Private_Clean + Private_Dirty)
z `/proc/self/smaps_rollup` co 30 s (brak odczytu = null). Historia ostatnich
512 istotnych zdarzeń, filtrowana zakresem czasu, nie jest trwałym archiwum.
Obserwacje kolektorów nie wchodzą do kolejki zadań badawczych; nakładające
się pomiary RSS nie dowodzą alokacji konkretnego wątku. Po wzroście RSS
o co najmniej 8 MiB względem bazowej próbki lub poprzedniej próby, przy RSS
>=96 MiB po zadaniu badawczym, sampler może wykonać `malloc_trim(0)` tylko
przy pustej kolejce i braku aktywnych zadań oraz kolektorów, maksymalnie raz na 300 s.
Brak obsługi libc lub brak zwolnienia nie oznacza błędu kolektora.
Nie jest to wymuszony GC, limit pamięci ani dowód usunięcia wycieku.
Źródło trace_json jest odczytywane jako bajty bez zmiany zawartości,
limitów, walidacji i hasha; nadal jeden ślad jednocześnie.
Stan LEARNING/shadow, dane i uprawnienia SQL bez zmian.


### Odzysk rozliczeń, replay i kalibracja (0.5.37)

Checkpoint diagnostyczny w trwałym katalogu dodatku /data (maks. 672
kwadranse, zapis atomowy) zachowuje ostatnie przyczyny odrzuceń i kursor
skanowania. Nie jest bazą pomiarów ani dowodem rozliczenia. MariaDB pozostaje
autorytatywna: zaakceptowany rekord usuwa lokalną diagnozę, brak lub uszkodzenie
checkpointu powoduje bezpieczne ponowne skanowanie. Nadal sprawdzamy najnowszy
kwadrans niezależnie od historycznego kursora.

Replay ekonomiczny obsługuje sprawdzone wersje 0.41.8 i 0.41.19; nie stosuje
dolnej granicy wersji kolektora rozliczeń. Wszystkie sprawdzenia kontraktu,
hashy, przepływów, publikacji, kosztu i terminalnego SOC pozostają obowiązkowe.
Regresje używają wyłącznie syntetycznych wyników rzeczywistego solvera Core.
Kolektor zachowuje tylko jeden kompaktowy zweryfikowany przebieg, audyt do
czterech raportów; ponowne użycie wymaga ponownej weryfikacji bajtów archiwum
i identycznego hasha. Nie buforujemy pełnego JSON ani nie omijamy kontroli SQL.

Po nieudanej kalibracji domu/garażu można wcześniej ponowić próbę:
po co najmniej 6 h i 24 nowych użytecznych kwadransach (lub wzroście
pokrycia o 24), kontrola najwyżej raz na godzinę. Cykl konfiguracji i
dotychczasowe progi 672 par, 2 bloków na horyzont i jakości walidacji pozostają.
Wynik diagnostyczny wskazuje m.in. brak zmienności, źle uwarunkowaną macierz
lub parametry poza zakresem; nie jest akceptacją modelu. Shadow bez zmian.

### Pokrycie badawcze Core (0.5.38)
Monitoring kolektorów: dwa osobne wiersze 24 h i 7 dni, pełne kwadranse minutowe live i uzupełnione udokumentowanym szacunkiem Recorder. Duplikat wyklucza kwadrans, szacunek uzupełnia tylko brakującą minutę, nigdy rzeczywisty zapis. To pokrycie, nie rozliczenie finansowe ani dowód kompletności prognozy. SELECT wyłącznie `minute_start_utc,source` z `ems_gpt_core_recorder_minute_shadow` dla każdego istniejącego konta HP; brak dostępu widoczny jako osobny błąd monitoringu. Odczyt co 5 min, w siedmiu ograniczonych dobowych partiach. Brak zmian istniejących danych, progów, sterowania lub trybu shadow.


### Ponowienia częściowego odczytu minutowego (0.5.39)

Po prawidłowej odpowiedzi HA z niepełną wartością liczbową collector ponawia
tylko brakujące/unknown/unavailable kanały (odstępy 2, 5, 10 s), w ramach
dotychczasowego budżetu minuty. Dla kanałów HP dodatkowo sprawdza flagi
trybu; przy zmianie lub nieznanym stanie nie uzupełnia wartości w próbce.
Każdy odzyskany kanał przechodzi ten sam dekoder (jednostki, zakres, ważność).
Czas captured_at_utc pozostaje czasem pierwszego pomiaru, a quality_json
zawiera czas rzeczywistego odczytu odzyskanego kanału i wynik incydentu.
Brak potwierdzenia nie jest zerem. Niepełna próbka pozostaje niezmienna;
automatyczny odzysk zamkniętego kwadransa z Recorder używa dotychczasowych
progów, osobnego źródła i tabel odzysku. WebUI pokazuje ostatni incydent
kanału od startu i liczbę ponowień w ostatniej minucie, odrębnie od
błędów transportu HA. Brak zmian sterowania, schematu i uprawnień MariaDB.


### Monitoring gotowości i odzysku (0.5.40)

Kategoria monitoringu jest dodatkowa względem dotychczasowego health. Nieświeży
odczyt ma pierwszeństwo przed historycznym pokryciem. Trwający audyt nie
oznacza awarii; naruszenie lub błąd nadal jest widoczny. Porównanie rozliczeń
ścisłych i pokrycia badawczego pokazuje niezależne czasy odczytu i okna.
Licznik dni B/C oraz C+ pochodzi z faktycznych kwalifikujących się emisji
w ostatniej partii, nie z liczby dni kalendarzowych. Brak licznika oznacza
brak potwierdzenia, nie zero. Parametry odrzuconych modeli nie są publikowane;
diagnostyka wskazuje kierunek przekroczenia istniejących granic.
Archiwum satelitarne: dla 1–96 historycznych luk starszych niż sześć godzin
względem zamkniętego okna jedna dodatkowa próba godzinę po regularnym pobraniu,
co najwyżej raz na cykl sześciogodzinny. Ten sam provider i walidator,
INSERT-only, bez interpolacji i bez zmiany kryteriów uczenia.


### Wilgotność i faza kolektora garażu (0.5.41)

Długotrwały niezmienny aktualny stan wilgotności HA nie jest błędem.
Tak jak temperatury, RH nie ma limitu wieku ostatniego raportu; nieznany,
niedostępny, brakujący, nieliczbowy, poza zakresem, z niewłaściwą jednostką
lub niepoprawnym czasem nadal jest odrzucany. Inne kanały zachowują limity.
Garaż korzysta nadal z trzech pełnych średnich 5-minutowych Recorder,
nie wymaga zmiany wartości i nie uzupełnia brakującej średniej stanem
chwilowym. Po rozruchu kontrole są zakotwiczone w UTC co 15 minut,
5 min 10 s po zamknięciu kwadransa, niezależnie od czasu ostatniej kontroli.
Dziesięć sekund służy wyłącznie fazie uruchomienia; istniejące progi
kwalifikacji, aktualności i kalibracji oraz INSERT-only są zachowane.


### Kalibracja domu: pełna siatka stałych czasowych (0.5.42)

Jednostrefowy model bada 0,5–6 h co 0,5 h. Dla każdej stałej raportuje
liczbę kwalifikujących się par po rozgrzewaniu czterech stałych czasowych,
liczbę wspólnych par i wynik dopasowania; nie publikuje odrzuconych parametrów.
Przerwy mocy cieplnej nadal resetują magazyn podłogi, bez interpolacji.
Dopasowania porównuje wyłącznie na identycznych parach przed chronologicznym
podziałem 80/20; walidacja 6/12/24 h tylko dla zwycięzcy, bez tuningu holdout.
672 par, 2 bloki/horyzont, RMSE ≤0,5°C, max ≤1,5°C i poprawa ≥10% względem
persistencji pozostają obowiązkowe, jak dotychczasowe fizyczne granice parametrów.
Nowa rewizja `HOUSE_DELAY_GRID_0_5H_V2` uruchamia jedną próbę po aktualizacji
i wchodzi do hasha wejść; istniejące raporty są niezmienne. Garaż i profil
kominka bez zmian. Tylko badanie shadow, nie sterowanie.


### Model referencyjny V2 (0.5.43)

Stały punkt odniesienia dwustrefowy, bez uczenia parametrów, z oddzielnym kontraktem
`THERMAL_TWO_ZONE_REFERENCE_V2` w istniejącym archiwum `ems_gpt_hp_thermal_runs`.
Założenia: dom/garaż 150/45 W/K, 5,8/3,5 kWh/K, wymiana 50 W/K,
τ podłogi 3 h, 10% mocy CO do garażu, zyski stałe 0,3/0,1 kW, słoneczne
3/0,5 kW/(kW/m²), wiatr 1,5/0,5 W/K/(km/h), nominalny kominek 3 kW wg
istniejącego profilu. Są hipotezą, nie identyfikacją pełnego budynku.

Ocena tylko dla kwadransów od 2027-01-01 15:00 UTC (16:00 CET) oraz po
aktywacji czujnika garażu; niezależna od danych wykorzystanych do przygotowania
hipotezy. Bez interpolacji, z aktualnym wymaganiem rozgrzewania 4τ. Wstępne wyniki
mogą pojawić się wcześniej, pełna ocena wymaga 672 par, co najmniej 2
niezależnych bloków na horyzont 6/12/24 h; obie strefy muszą spełnić RMSE ≤0,5°C,
maksymalny błąd ≤1,5°C i poprawę ≥10% względem utrzymania temperatury początkowej.
Wynik warunkowej symulacji używa rzeczywistej pogody i mocy wodnego obiegu CO,
nie jest prognozą z wyprzedzeniem. Raport nigdy nie jest `accepted`, parametry
kalibracji pozostają `None`; nie zasila planera, nie zmienia automatycznych
modeli. Dane i ustawienia nie są zmieniane, raporty tylko dopisywane, bez nowej
tabeli czy uprawnień. Zakładka Model pokazuje parametry i wyniki referencyjne.


### Dom V2 — bieżący podgląd (0.5.44)

Zakładka Dom V2 oddziela stałe parametry i raporty oceny od podglądu na
ostatnim porównywalnym spójnym odcinku do 24 h. Kontrola co kwadrans w cyklu
kolektora garażu, bez zapisu podglądu do SQL; odczyt ograniczony do 36 h 15 min
(dodatkowe 12 h na rozgrzanie) i 97 punktów. Symulacja startuje z jednej
zmierzonej pary temperatur, nie resetuje się do kolejnych pomiarów. Pierwszy
punkt nie ma odchylenia; znak to pomiar minus model. Łączenie przez luki jest
niedozwolone. Czas wspólnego kwadransa może być starszy od kontroli z uwagi na
archiwum promieniowania (+3 h lub więcej). Podgląd nie kwalifikuje modeli,
nie zmienia raportów ani parametrów i nie steruje HP.


### Dom — schemat przepływów (0.5.45)

W zakładce Dom wykorzystano istniejący odczyt bieżącej telemetrii HA (cache 20 s),
rozszerzony o skonfigurowany czujnik garażu. Stan liczbowy Zigbee jest ważny także
bez zmiany temperatury; nieprawidłowy stan lub jednostka pozostaje nieznana.
Obieg pomieszczeń pokazuje moc zgłoszoną przez HP lub podpisany szacunek ΔT
przy odszranianiu CO; CWU nie jest zaliczane do CO. Straty na zewnątrz są
szacowane jako (H + H_w × wiatr) × (T_strefy − T_zewn.), wymiana jako
K × (T_domu − T_garażu), dodatnia w stronę garażu. Brak wiatru nie oznacza
zerowego wiatru. Strzałki strat i wymiany dotyczą stanów HA, a strzałki podłogi
ostatniego zgodnego kwadransa modelu. Wszystkie moce w kW; znaki ujemne
odwracają kierunek. Podział podłogi 90/10 to nie pomiar osobnych obiegów.
Kominek i zyski wewnętrzne są założeniami; słońce pochodzi z archiwum.
Temperatura i bilans modelu odnoszą się do jawnego, opóźnionego kwadransa,
nie do chwili odczytu HA. Nie uzupełniamy luk ani nie cofamy początku kohorty;
brak danych zostaje oznaczony. Kontrakt, raport, automatyczna kalibracja,
parametry, SQL i sterowanie pozostają bez zmian.


### Kontekst prognozy i diagnostyka (0.5.46)

Po odrzuceniu A z powodu niepełnego kontekstu lub B z powodu braku
kontekstu przyczynowego pracownik wykonuje mały odczyt 24 h maksymalnie
raz na minutę. Dopiero 96 poprawnych par pozwala na nową emisję w nowym
kwadransie; nie zmienia wcześniejszych emisji ani minimum treningowego.
Brak pełnego kontekstu nie wyzwala ponownego pełnego uczenia. Pozostałe
przyczyny odrzucenia zachowują regularny harmonogram. WebUI rozróżnia braki
CO, temperatury, wierszy i czas dostępności. Kalibracja otrzymuje dodatkowe
diagnostyki, ale nie nowe progi. Domyślne okno odzysku to 168 h; istniejące
ustawienia Supervisor nie są nadpisywane przez manifest.


### Synchronizacja emisji ze wspólną temperaturą Core (0.5.47)

Po zamknięciu pomiarów CO Core może jeszcze zapisywać temperatury.
Dla wszystkich wyzwalaczy emisji A (harmonogram, odzysk, rozruch i ponowienie)
po aktywacji wspólnej temperatury ostatniego zamkniętego kwadransa obowiązuje
lekki odczyt 24 h: pełne 96 fizycznych par CO/temperatura i przyczynowa
dostępność najnowszej pary zgodnie z dotychczasowym marginesem jednej minuty.
Niepełny kontekst oznacza WAITING_SHARED_CONTEXT, z dokładnym wskazaniem luk,
bez pełnego dopasowania i bez zapisywania pustej emisji. Pozostaje dotychczasowy
zapisany wynik prognozy, a wyzwalacz odzysku nie jest konsumowany. Odczyt
ponawiany maksymalnie raz na minutę; po zmianie origin nie zapisuje się emisji
wstecz. Przyczynowa kwalifikacja całej historii B/C, progi, SQL i sterowanie
pozostają bez zmian. Jeśli brak historyczny nie zostanie odzyskany, prognoza
czeka aż 24-godzinne okno stanie się kompletne.


### Audyt kwalifikacji B/C/C+ (0.5.48)

Dla każdej rzeczywistej daty UTC wybierana jest najwyżej jedna zapisana emisja
na model: najbliższa godzinie bieżącego origin (±3 h, także przez północ),
następnie wcześniejszy origin i wcześniejsza decyzja. Kandydat musi mieć dojrzały
horyzont 48 h, komplet 96 przyczynowo dostępnych kwadransów i przypisany przy
emisji snapshot pogody; kolejne zapisane decyzje są sprawdzane po odrzuceniu
poprzednich. C wymaga wsparcia odszraniania, C+ również kontekstu i wsparcia
modulacji. Nie wybieramy na podstawie błędu prognozy ani nie uzupełniamy
historycznych wejść późniejszymi danymi. Etykiety pomiarowe dostępne przy nowej
decyzji mogą się nakładać; C+ zachowuje próg unikalnych etykiet.
Tabela Prognoza pokazuje dzienne przyczyny odrzucenia i wybrane decyzje;
brak audytu oznacza wcześniejszą blokadę lub starszą partię. Bez zmian progów,
schematu SQL, kontraktu pomiarowego, kalibracji i trybu shadow.

### Historyczne źródło temperatury i kwalifikacja as-of (0.5.49)
Shadow B/C/C+ odczytuje wszystkie wersje rekordów raz, następnie dla każdej
zarejestrowanej decyzji wybiera wyłącznie rekordy dostępne w jej chwili,
przed rankingiem kompletności i źródła. Nie łączy technicznych części
różnych rekordów. Źródło temperatury pochodzi z historii konfiguracji Core
(`ems_gpt_core_temperature_source_history`, HP tylko SELECT). Bieżące prognozy
używają aktualnej konfiguracji; brak lub konflikt historycznego przypisania
jest jawny, nie wolno wnioskować o konfiguracji z daty backfillu.
Czas publikacji temperatury i margines jednej minuty pozostają obowiązujące.
Archiwum poprzednich emisji jest niezmienne. Wyniki kwalifikacji i metadane
źródła są dostępne w kolejnych rzeczywistych raportach shadow, nie jako
sztucznie antydatowane emisje. Progi i sterowanie bez zmian.


### Kalibracja fizycznie ograniczona (0.5.50)
Dopasowanie domu minimalizuje błąd na identycznych parach uczących wewnątrz
dotychczasowych granic fizycznych. Granice współczynników względem odwrotności
pojemności są liniowe; mały solver QR enumeruje ściany zbioru dopuszczalnego,
bez nowych zależności i bez prostego obcinania parametrów. Raport porównuje
błąd uczący przed i po ograniczeniu oraz aktywne granice; nigdy nie publikuje
odrzuconych parametrów. Walidacja 6/12/24 h pozostaje bez zmian.
Diagnostyka niezmiennej temperatury i korelacji opóźnień promieniowania
0/0,5/1/2 h używa wyłącznie próby uczącej i nie służy do automatycznej
zmiany opóźnienia słonecznego. Wspólne temperatury domu i garażu są
odczytywane według wersji źródła obowiązującej przez pełny kwadrans; luki i
estymacje nie są zastępowane aktualnym czujnikiem.

### Czterostrefowy model (0.5.51)
Ustaw `thermal_multizone_enabled: true`, pięć encji `thermal_zone_dining_entity`, `thermal_zone_room1_entity`, `thermal_zone_room2_entity`, `thermal_zone_room3_entity`, `thermal_zone_bath_entity`; salon i garaż z istniejących opcji. Core musi archiwizować te encje i temperaturę garażu. `thermal_zone_geometry_json` zawiera cztery pary [m² podłogi, średnia wysokość m] w kolejności dzienna, pokoje, pozostałe, garaż. Temperatura pozostałych pomieszczeń jest reprezentowana przez czujnik łazienki. Geometria nie jest pomiarem pojemności cieplnej; model przyjmuje proporcjonalność pojemności efektywnej do powierzchni posadzki. Udziały CO i symetryczne przewodności są estymowane wspólnie; nie są pomiarami przepływów.
Ścisła kwalifikacja tylko kompletnych, bezpośrednich kwadransów Core. Raport archiwalny append-only w dotychczasowej tabeli thermal_runs, osobny kontrakt i hash. Podział chronologiczny, dopasowanie opóźnienia i wariantu harmonogramu kominka wyłącznie na treningu; wszystkie cztery strefy muszą spełnić identyczne progi. Reszta bilansu to hipoteza lokalnych zysków/strat, nie pomiar kominka/wietrzenia, nigdy wejście walidacji. Stary model jest zachowany jako odrębna referencja z inną temperaturą docelową (wyniki nie są wprost porównywalne). Brak nowego SQL, uprawnień i sterowania.

Opcja `thermal_zone_room_areas_json` określa trzy powierzchnie pokoi w kolejności encji room1/room2/room3. Suma musi odpowiadać powierzchni strefy pokoi. Temperatura strefy jest ważona powierzchnią; wagi te nie są pomiarami przepływów CO.


### Rozpoznawanie lokalnego zysku ciepła (0.5.52)

Detektor obserwacyjny shadow czyta bezpośrednio zarejestrowane kwadranse temperatur Core z pięciu
czujników (dwa dzienne i trzy pokojowe); nie wymaga garażu,
łazienki, promieniowania ani zaakceptowanej kalibracji. Historia 48 h, 1 h
ciągłej historii do porównania, dwie kolejne detekcje. Próg początkowy: wzrost
średniej dziennej ≥ 0,30°C/h, obu czujników ≥ 0,10°C/h, wzrost różnicy
względem pokojów ≥ 0,35°C/h i względem każdego pokoju ≥ 0,30°C/h
(w tym względem mediany). Gdy którykolwiek pokój nagrzewa się podobnie,
sygnał mieszany nie jest przypisywany kominkowi.
Analogicznie dla lokalnego chłodzenia. Utrzymane ciepło jest oddzielną
hipotezą (do 8 h od ostatniego sygnału wzrostu, różnica ≥ 0,25°C powyżej
punktu odniesienia). Luki zerują pamięć detektora, brak stałej zmiany jest
poprawnym pomiarem. Odczyt najpóźniejszego zamkniętego kwadransa z minutą
marginesu zapisu, niezależnie od 3 h opóźnienia promieniowania.
Sygnały nie są dowodem spalania ani pomiarem otwarcia okna: słońce, gotowanie
i niewspółmierne ogrzewanie mogą dać podobny przebieg. Nie używa się ich jako
przyszłych wejść prognozy lub walidacji; nie zmieniają progów akceptacji.


### Etykiety i kwalifikacja czterech stref (0.5.53)

Opcjonalne `thermal_zone_labels_json` jest obiektem JSON, którego klucze
to salon, dining, room1, room2, room3, bath, garage. Nazwy konfiguruje się
lokalnie (do 80 znaków), niezależnie od identyfikatorów encji i powierzchni;
bez konfiguracji używana jest friendly_name z HA lub ogólna etykieta.
Nie wchodzą w fingerprint kalibracji. Model czterostrefowy wyklucza rekordy
garażu sprzed `thermal_garage_from_utc`, także gdy Core już zapisał starsze
wartości tego sensora. Pozostają w SQL jako historyczne pomiary urządzenia,
ale nie stanowią dowodu temperatury garażu. Detektor kominka nadal używa
tylko pięciu czujników niezależnych od garażu. Widok pokazuje pokrycie
bieżącego okna i osobno wejścia ostatniego przebiegu (grace promieniowania
3 h oraz ponowienie po 24 nowych pełnych kwadransach lub 6 h).

### Prezentacja kalibracji (0.5.54)

Karta Uczenie pokazuje status, pary uczące i komplet temperatur modelu
czterostrefowego, niezależnie od statusu dawnych modeli. Raporty jedno- i
dwustrefowe są nadal dostępne w zamkniętych sekcjach archiwalnych karty Dom.
Zmiana wyłącznie prezentacyjna; starsze badania i ich wykorzystanie przez
prognozy pozostają bez zmian. Brak raportu oznacza brak wyniku, nie zero.

Otoczenie na schemacie Dom pokazuje również wilgotność zewnętrzną
(konfigurowany kanał rh, %) i prędkość wiatru (wind, km/h), z tego samego
bieżącego odczytu HA. Brak lub nieprawidłowa jednostka daje lukę; bez zmian
uczenia, prognoz, zapisu SQL i sterowania.

### Kalibracja czterostrefowa — strefa czasowa (0.5.55)
Agregacja pokrycia według lokalnej daty używa strefy ZoneInfo już
załadowanej z konfiguracji (lub rozpoznaje jej nazwę). Zachowane są czasy UTC,
kwalifikacja garażu od cutover, źródła danych, minimum 672 par i walidacja.
Brak pełnego raportu nie oznacza zera; raport z niewystarczającą liczbą
par nie publikuje parametrów i pozostaje badaniem shadow.

### Pokrycie badawcze niepełnych minut (0.5.56)

Monitoring Core rozróżnia istniejące minuty z NULL w dziewięciu kanałach telemetrycznych od pełnych danych live. Kompletna estymacja Recorder może uzupełnić brakującą lub pojedynczą niepełną minutę tylko w liczniku badawczym. Duplikat nie jest uzupełniany. Taryfy i oryginalne dowody ścisłego rozliczenia pozostają bez zmian, a 15/15 oznacza pełne oryginalne pomiary. Bez nowych uprawnień SQL.


### Rozliczenie minut Recorder (0.5.57)

LIVE pozostaje niezmienne. RECOVERED wymaga 15/15 unikalnych minut, kompletnych kanałów, prawidłowych czasów i źródła Recorder, prawidłowego planu, PPD oraz ceny PSE. Gdy pojedyncza minuta live ma NULL w telemetrii, pełna spójna estymacja Recorder zastępuje ją wyłącznie w rachunku, z zachowaniem oryginalnego częściowego dowodu oraz taryfy. Dla całkowicie brakującej minuty cena pochodzi z porównanego nagłówka PSE i planu. Duplikaty, błędne wartości i konflikty cen nie są naprawiane. Archiwum pozostaje INSERT-only; metodę RECORDER i dowody zapisujemy w tym samym niezmiennym JSON, historyczne hashe LIVE pozostają niezmienione. Raport ekonomiczny rozróżnia LIVE i RECOVERED, bez podwójnego liczenia. To estymacja, nie faktura.

Wymagany SELECT wyłącznie czterech kolumn archiwum Recorder, patrz core_settlement_grants.example.sql. Brak uprawnienia blokuje tylko kwalifikację odzysku. Dla historycznych dowodów bez pola battery_power_mode niezerowa moc baterii wymaga świadomego ustawienia recorder_legacy_battery_mode zgodnie z konwencją historyczną Core (domyślnie unknown); tryb zapisany w nowych dowodach ma pierwszeństwo. Kalibracja i sterowanie pozostają bez zmian.

### Priorytet ponownej kwalifikacji (0.5.58)

Kolektor po każdym cyklu (~60 s, zależnie od kolejki badań) odczytuje ograniczony indeks niearchiwizowanych kwadransów z dowodami Recorder w 168 h. Nowy licznik/timestamp dowodów ma pierwszeństwo, do 8 kwadransów na cykl; aktualnie zamknięty kwadrans pozostaje pierwszy. Kolejka jest rekonstruowana z SQL po restarcie i nie wymaga nowych tabel ani uprawnień. To tylko kolejność prób: wszystkie kontrole 15/15, taryfy, śladu i PPD pozostają obowiązkowe. Błędy opcjonalnego odczytu nie zatrzymują zwykłej ścieżki; ponowienie tych samych dowodów w kolejce następuje po 15 min i dodatkowo w okresowym przeglądzie.

Odrzucenie trwałe oznacza brak podstaw do przyjęcia przy obecnych dowodach/kontrakcie, nie usunięcie rekordu. Znane trwałe odrzucenia są pomijane w zwykłym obiegu z ponownym pełnym przeglądem co 6 h. Niezależny audyt porównuje pola prognozy nagłówka i zweryfikowanego planu (wartości i różnice kWh), nie łagodzi tolerancji 2e-6 kWh ani nie zmienia planu. Odrzucenia tymczasowe i oczekujące na odzysk są liczone osobno (te drugie są podzbiorem tymczasowych).

Koszt odzyskanych minut jest częścią dotychczasowego salda, nie dodatkowym kosztem. Raport pokazuje import/eksport, zakup, przychód i saldo wyłącznie minut Recorder. Czas od najpóźniejszego wymaganego odzysku do rzeczywistego archiwalnego zapisu (średnia/maksimum, jedna obserwacja na kwadrans, brak ujemnych czasów) nie jest prognozą SLA. Nie wpływa na kalibrację ani sterowanie.

### Profile energii CO i CWU w trybie shadow

Każda nowa partia archiwum shadow może zawierać trzy odrębne prognozy na 48 h:
ciepło CO, prąd CWU i ciepło CWU. Profile korzystają z 28 dni pomiarów dostępnych
przed decyzją. Każdy przedział doby wymaga danych z co najmniej trzech dni.
Profile CWU są liczone oddzielnie dla dni roboczych i weekendów. Dane niepełne
są widoczne w pokryciu, a rzeczywiste zera wchodzą do średniej. Dzienny profil
jest bazą porównawczą opartą na historii danej instalacji.

Zakładka Prognoza pokazuje energię i pokrycie pierwszej i drugiej doby.
Wykonanie HP porównuje późniejsze pomiary z prognozą dostępną przed danym
kwadransem. Domknięte partie pozostają w istniejącym archiwum shadow. Pola
prognoz historycznych pojawią się w Wykonaniu HP w miarę zamykania kwadransów
objętych nowymi partiami.
