# EMS-GPT HP 0.4.4 — Home Assistant, tryb uczenia

**Wyłącznie odczyt i badania.** Panasonic Aquarea K, WH-SDC0309K3E5 +
WH-UDZ07KE5 (KIT-WC07K3E5). Raspberry Pi 5 (aarch64) oraz amd64.

## Instalacja (dopiero po zatwierdzeniu wdrożenia)

1. Wykonaj kopię bazy EMS-GPT Core. Potwierdź host, port i nazwę bazy
   konfiguracji Core (domyślnie `core-mariadb:3306/ems_gpt`).
   Nie zmieniaj konfiguracji Core.
2. Jako administrator SQL w **istniejącej bazie** sprawdź nazwy nowych tabel
   i zastosuj `sql/schema.sql` oraz opcjonalnie `sql/history.sql`, np. z klienta MariaDB:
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
   Po odświeżeniu sklepu wybierz **EMS-GPT HP**, wersja 0.4.4, i zainstaluj.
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
| ems_gpt_hp_history_15 | opcjonalny import DBA: statystyki HA 5 min + historia flag |
| ems_gpt_hp_history_hourly | opcjonalny import DBA: natywna średnia godzinna HA |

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

Temperatura salonu z domyślnie skonfigurowanego `sensor.klimat_salon_temperatura`: panel pokazuje ostatnią poprawną wartość HA z faktycznym czasem raportu. Po przekroczeniu 60 minut pokazuje ją jednoznacznie jako ostatnią znaną, nie do uczenia. Braki, błędna jednostka, niepoprawne wartości i przyszły timestamp nadal są odrzucane. Nie zmieniono progu świeżości pozostałych kanałów ani schematu SQL.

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
Opcjonalny import historyczny DBA opisano poniżej. 40 dni ruchomego okna uczenia (14–90),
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

## Ciągłość pracy 0.4.4

Trzy osobne wątki korzystają z oddzielnych połączeń SQL: odczyt minutowy,
agregacja/uczenie/prognoza i kontrola ciągłości. Kolektor publikuje w pamięci
watermark dopiero po zakończeniu próby zapisu minuty. Agregacja zamyka tylko
kwadranse, dla których wszystkie minuty zostały zakończone albo pominięte.
Nie odtwarza brakujących próbek, nie zmienia wcześniejszych pomiarów ani
kryterium 15/15. Po długim uczeniu prognoza jest oceniana dla aktualnego
kwadransa po nadrobieniu agregacji.

W zakładce Jakość danych widać licznik pominiętych prób od uruchomienia,
czas ostatniej kontroli SQL, liczbę zapisanych i brakujących minut oraz
zapisanych minut bez ważnej mocy elektrycznej CO. Niezależny od WebUI
monitor co minutę czyta rzeczywiście zatwierdzone wiersze z żywego kolektora.
Okno 60 min ma jednominutową karencję: pomija minutę bieżącą i bezpośrednio
poprzednią. Braki z okresu przed restartem są widoczne przez godzinę.
Importowana historia nie liczy się do tego wskaźnika. Alarm OUTAGE oznacza
brak zapisanej próbki przez co najmniej 3 min (rozruch ma karencję);
GAPS oznacza brakujące wiersze lub brak ważnej mocy CO; READ_ERROR oznacza
brak możliwości weryfikacji, a MONITOR_STALE przeterminowany odczyt.
Alarmy są w logach dodatku i WebUI, bez wywoływania usług HA.

Logi kolektora mają kontrolowane kody, np. HA_READ_FAILED, SQL_WRITE_FAILED,
SNAPSHOT_INVALID, LATE_POLL i COLLECTOR_OVERRUN; bez wartości czujników,
poświadczeń i treści wyjątków. Błąd uczenia nie nadpisuje stanu kolektora.
Przeciążenie CPU, awaria HA/SQL lub restart mogą nadal skutkować rzeczywistymi
lukami. Wymagany jest ten sam schemat SQL v2; brak nowych uprawnień.

## Start z historią (opcjonalny, bez zmian Core)

Dla istniejącej instalacji 0.4.0 nie zmieniaj hasła, konta ani tabel
żywego kolektora. DBA tworzy tylko dwie dodatkowe tabele z `sql/history.sql`
i nadaje istniejącemu kontu HP SELECT do nich. Bez nowych uprawnień Core.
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

Brak MQTT, wywołań usług HA, zapisów stanów HA i sygnałów sterujących.
Chociaż token Supervisor ma szersze uprawnienia, kod realizuje tylko
POST do stałego endpointu odczytu/renderowania /api/template (nie usługa ani zapis stanu), bez przekierowań. WebUI tylko przez
Ingress Supervisor (brak publikacji portu, weryfikacja adresu proxy,
tylko GET); API nie ma zapisów ani administracji SQL.
Aplikacja nie ma ustawienia trybu sterowania; opcja `mode` akceptuje tylko
`learning`. Brak zmian w PPD, taryfach, baterii i harmonogramie pompy.
Nie uruchamiać jednocześnie wielu instancji na tych samych tabelach.

