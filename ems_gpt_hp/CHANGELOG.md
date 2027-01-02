## 0.5.64

- Punkt odniesienia odzyskanych temperatur jest przypisany do zapisanej partii A, aby zwykły restart dodatku nie powodował ponownej emisji.
- Archiwum shadow zawiera 48-godzinne profile ciepła CO, prądu CWU i ciepła CWU. WebUI pokazuje prognozę i pokrycie, a Wykonanie HP zestawia ją z późniejszymi pomiarami.

## 0.5.63

- Ekonomika publikuje raport po pierwszym zakończonym cyklu kolektora dla nowego kwadransa. Kwoty, pokrycie i diagnostyka korzystają z jednego odczytu archiwum.
- Procesy PPD mają stałą kolejność i polskie nazwy. Schemat Dom używa etykiety Podłoga.

## 0.5.62

- Rozliczenia shadow stosują odstęp 15 minut dla tej samej sygnatury Recorder w kolejce priorytetowej, ostatnim zamkniętym kwadransie i przeglądzie historii. Nowe dowody są kwalifikowane w najbliższym cyklu. Zachowano kompletność 15/15, pełny przegląd co sześć godzin i archiwum INSERT-only.

## 0.5.61

- Kalibracja czterostrefowa może ponowić próbę po odzyskaniu co najmniej 24 kompletnych kwadransów we wspólnej części okna pomiarów. Uwzględnia temperatury, irradiancję i udokumentowaną moc obiegu CO.
- Kontrola odzysku działa najwyżej raz na godzinę pomiędzy zaplanowanymi przebiegami. Zachowano progi akceptacji, archiwum SQL i tryb shadow.

## 0.5.59

- Wycofano aktywne kalibracje jedno- i dwustrefowe, podgląd referencyjny V2 i dawny pilot domu. Dom i Uczenie pokazują wyłącznie model czterostrefowy; modele A/B/C/C+ pozostają bez zmian.
- Kolektory irradiancji i klimatu garażu działają niezależnie od wycofanych modeli, z dotychczasowym odzyskiem i INSERT-only. Historyczne raporty pozostają w bazie; bez migracji i nowych grantów. Zachowano wszystkie progi i shadow.

## 0.5.58

- Kolejka shadow priorytetowo kwalifikuje kwadranse z nowymi dowodami Recorder, niezależnie od kursora historii. Rozróżnienie odrzuceń dla bieżących dowodów, okresowy pełny przegląd, audyt różnic prognoz, koszt i czas rozliczenia wyłącznie odzyskanych minut. Bez nowych uprawnień, zmian progów, sterowania ani archiwum.

## 0.5.57

- Rozliczenia shadow: LIVE i RECOVERED (pełne 15/15 unikalnych minut); walidacja dowodów Recorder, taryf i planu, oddzielne liczniki, niezmienne archiwum. Bez wpływu na sterowanie i kalibrację.

## 0.5.56

- Pokrycie badawcze Core rozróżnia pełne minuty live, minuty z NULL i kompletne szacunki Recorder; próg 15/15 dla ścisłego rozliczenia bez zmian.

## 0.5.55

- Naprawa kalibracji czterostrefowej: dzienne pokrycie używa strefy ZoneInfo przekazanej przez Options.load, bez ponownego konstruowania. Test pełnego przebiegu workera z rzeczywistą konfiguracją, kwalifikacją danych, raportem i ochroną przed ponownym zapisem. Bez zmiany progów, źródeł, SQL, prognoz ani sterowania.

## 0.5.54

- Dom: bieżąca wilgotność zewnętrzna z istniejącego kanału rh i prędkość wiatru z kanału wind, bez prezentowania wilgotności pomieszczeń; brak pomiaru to luka, nie zero.
- Uczenie: wyłącznie bieżący status kalibracji czterostrefowej (pary uczące i komplet temperatur); dawne raporty jedno- i dwustrefowe przeniesione do zwijanych sekcji archiwalnych w Dom, bez usuwania danych. Bez zmian modeli, progów, SQL ani sterowania.

## 0.5.53

- Nazwy pomieszczeń: jawna konfiguracja etykiet w opcjach lokalnych, prawidłowy odczyt friendly_name z HASS jako alternatywa; bez utrwalania nazw w historii.
- Audyt czterech stref: zakres kwalifikacji garażu od potwierdzonego cutover, niezależna diagnostyka aktualnego pokrycia dziennego, rozróżnienie bieżących temperatur od wejść ostatniej kalibracji. Parametry i kontrakt kalibracji nie zmieniają progów; zakres archiwum uwzględnia cutover. Brak zmian prognoz, SQL i sterowania.

## 0.5.52

- Dom: aktualna geometria, stare dane dwustrefowe schowane jako archiwalne; osobne bieżące pomiary i wspólny kwadrans walidacji. Odrzucony kandydat nie zasila schematu mocy.
- Obserwacyjna detekcja lokalnych zysków/strat z pięciu czujników (salon, jadalnia, trzy pokoje), bez harmonogramu i bez oczekiwania na promieniowanie. Wykresy 48 h z lukami. Sygnał kominka/okna jest hipotezą; bez zmian kalibracji, progów, SQL, prognoz i sterowania.

## 0.5.51

- Czterostrefowy model cieplny shadow, wyłącznie bezpośrednia historia temperatur Core; geometria konfigurowalna, wspólne opóźnienie podłogi, symetryczne straty wymiany, szacowany podział CO. Dotychczasowy model pozostaje niezależny.
- Progi 672 par, 2 bloki / horyzont 6/12/24 h, RMSE 0,5°C, max 1,5°C, poprawa 10% bez zmian; wszystkie cztery strefy muszą spełnić. Brak aktuacji i zmian prognoz A/B/C/C+.
- Widok Dom: cztery strefy z pomiarem, modelem, mocą strat/posadzki i resztą bilansu.

## 0.5.50

- Kalibracja domu: regresja najmniejszych kwadratów z dotychczasowymi granicami fizycznymi; porównanie błędu uczącego z regresją bez ograniczeń, diagnostyka aktywnych granic, kroku temperatury i opóźnień promieniowania. Bez obniżania progów walidacji.
- Wszystkie termiczne odczyty historii stosują zarejestrowane źródło temperatury z danego pełnego kwadransa; brak mapowania i estymacje są wykluczane.
- Bez zmian SQL, uprawnień, archiwalnych emisji, sterowania lub trybu shadow.

## 0.5.49

- B/C/C+: wybór całego rekordu według dostępności w chwili decyzji i wersjonowane źródło temperatury Core; bez zmian progów, A, sterowania lub emitowanych archiwów.

## 0.5.48

- Kwalifikacja B, C i C+ przegląda wszystkie zapisane decyzje, ponawia wybór w oknie ±3 h i liczy rzeczywiste unikalne dni UTC. Każdy model wybiera pierwszą przyczynowo dopuszczalną emisję, z przypisanym snapshotem pogody i zakończonym horyzontem 48 h.
- Dzienny audyt kwalifikacji w Prognozie: liczba emisji, dojrzałych kandydatów, etykiety, wybrana decyzja i przyczyny odrzucenia. Bez zmiany progów, SQL, kalibracji, archiwalnych emisji ani sterowania (shadow).

## 0.5.47

- Wszystkie wyzwalacze prognozy A przy aktywnej wspólnej temperaturze Core czekają na 96/96 par i przyczynową dostępność ostatniej zamkniętej pary (istniejący margines zapisu 1 min). Brak danych nie uruchamia pełnego dopasowania ani nie tworzy odrzuconej emisji. Ponowienie co minutę, bez emisji dla przedawnionego origin.
- Wspólny lekki odczyt 24 h dla planowych emisji i ponowień, jawny status oczekiwania na Core. Bez zmiany kontraktu prognoz, kalibracji, progów, SQL ani sterowania.

## 0.5.46

- Ponowna emisja A po odzyskaniu pełnego kontekstu 96/96 (również po restarcie), niezależnie od progu czterech odzyskanych kwadransów; analogicznie dla odrzuconego kontekstu przyczynowego B. Ograniczony odczyt 24 h, bez ponawiania pełnego uczenia przy brakujących danych; nowe origin UTC, INSERT-only.
- Dokładny czas brakujących kwadransów, kanał/kwalifikacja oraz dostępność przy decyzji A/B; diagnostyka dopasowania termicznego z rzędem macierzy, uwarunkowaniem, niedoborem par i odległością od granic fizycznych. Bez zmiany progów i parametrów modelu.
- Domyślny odzysk Recorder 168 h; dla istniejącej instalacji należy zmienić opcję. Bez zmian SQL, uprawnień, Core i sterowania.

## 0.5.45

- Zakładka Dom (bez oznaczenia V2) pokazuje schemat domu i garażu: aktualne stany HA, bieżącą moc obiegu HP i estymowane straty/wymianę w kW oraz temperatury i moce w ostatnim zgodnym kwadransie modelu.
- Podział opóźnionej mocy podłogi 90/10, kominek według harmonogramu; jawne oznaczenia estymacji, nieznanych danych i czasu modelu. Bez zmian kalibracji, progów, SQL ani sterowania.

## 0.5.44

- Osobna zakładka Dom V2: temperatura domu i garażu, model, podpisane odchylenia (pomiar minus model), wykresy i ostatnie porównania kwadransów.
- Podgląd odświeżany w cyklu garażu, maksymalnie 24 h spójnych danych po rozgrzaniu 4τ; ograniczony odczyt 36 h 15 min i brak zapisu podglądu. Czas wspólnego kwadransa wyraźnie oddzielony od czasu kontroli; brak interpolacji, nie prognoza live.
- Bez zmian parametrów V2, kontraktu raportów, harmonogramu automatycznej kalibracji, progów, SQL i sterowania. Tryb shadow.

## 0.5.43

- Niezależny, stały model referencyjny V2 domu i garażu (150/45 W/K, 5,8/3,5 kWh/K, podłoga 3 h), z jawnymi założeniami podziału ciepła, wiatru, słońca i kominka.
- Warunkowa ocena na nowych kwadransach, po 16:00 CET 1.01.2027, z niezmienionymi progami 672 par, 6/12/24 h, 2 bloki, RMSE 0,5°C, maks. 1,5°C, poprawa 10%; raporty odrębne, INSERT-only, nigdy zaakceptowane jako kalibracja.
- WebUI pokazuje parametry referencyjne i wynik obu stref niezależnie od automatycznej kalibracji. Bez zmian schematu SQL, uprawnień, Core, progów, sterowania i trybu shadow.

## 0.5.42

- Kalibracja domu bada 12 stałych czasowych podłogi/obiegu (0,5–6 h co 0,5 h). Dla każdej pokazuje liczbę par po rozgrzewaniu, wspólną próbę i przyczyny odrzucenia; wybór tylko na danych uczących.
- Nowa rewizja badania jest wykonywana przy pierwszej kontroli po aktualizacji; wyniki mają odrębny hash, stare raporty pozostają niezmienione.
- Bez skracania rozgrzewania, uzupełniania luk, zmiany granic fizycznych i progów walidacji 6/12/24 h; garaż, schemat SQL i uprawnienia bez zmian. LEARNING/shadow bez sterowania.

## 0.5.41

- Wilgotność względna, jak temperatura, zachowuje ważność aktualnego numerycznego stanu HA niezależnie od wieku raportu; jednostka, zakres 0–100%, dostępność i poprawność czasu nadal są kontrolowane.
- Kolektor garażu po pierwszym odczycie rozruchowym synchronizuje kolejne kontrole z granicą kwadransa + 5 min + 10 s; nie zmienia czasów kwalifikacji ani wymogu trzech natywnych średnich Recorder.
- Pozostałe limity, modele, schemat SQL i uprawnienia bez zmian; tryb LEARNING/shadow bez sterowania.

## 0.5.40

- Monitoring rozróżnia bieżące problemy, braki historyczne, gotowość badawczą i trwający audyt; nie ukrywa błędów ani nie zmienia progów.
- Osobne liczniki zatwierdzonych rozliczeń, pełnych minut live i pokrycia po odzysku shadow.
- Diagnostyka kierunku przekroczenia granic parametrów termicznych oraz brakujących kwalifikujących się dni emisji B/C/C+.
- Dodatkowe ograniczone ponowienie archiwum promieniowania dla starszych luk, bez nadpisywania i bez interpolacji.
- Bez zmian schematu SQL, uprawnień, Core, sterowania ani trybu shadow.

## 0.5.39

- Ponowienia wyłącznie brakujących, chwilowo unknown/unavailable kanałów liczbowych po 2, 5 i 10 s w pozostałym budżecie minuty.
- Zachowanie pierwszego pomiaru, rzeczywiste czasy odzyskanych kanałów, niezmienione progi walidacji i kontrola zgodności flag HP.
- Diagnostyka kanału i wyniku ponowienia w WebUI; niepełne kwadranse nadal kwalifikowane do niezależnego odzysku Recorder (bez nadpisania próbek).
- Tryb LEARNING/shadow, bez zmian schematu SQL, Core i sterowania.

## 0.5.38

- Separate research-only minute coverage of Core for 24 h and 7 days, including Recorder-backed gaps, with duplicates excluded from complete quarters. Never changes strict 15/15 settlement evidence, eligibility, or acceptance gates.
- Core 0.41.20 replay supported after unchanged solver contract regression; future versions remain fail closed.
- Optional narrowly scoped SELECT on timestamp/source only; no readings, changes, or actuation. Missing grant is reported independently.

## 0.5.37

- Restore bounded settlement rejection diagnostics and recovery cursor from an atomic add-on data checkpoint; MariaDB remains authoritative.
- Support independent selected economic replay of Core 0.41.19 after synthetic optimizer parity tests, retaining strict contracts and support for 0.41.8.
- Reuse bounded validated projections/reports for identical verified archive bytes, with integrity checks retained.
- Rejected thermal models may retry after 6 h and 24 newly usable quarters; unchanged training/holdout/physical acceptance gates. Show reason codes for model-fit failures.
- No change to actuation, shadow mode, SQL schema or privileges.

## 0.5.36

- Bounded process RSS event history, independent collector observations and private resident memory sampling.
- Best-effort glibc heap trimming after growth, only when the research queue is idle; no forced GC or change to collector scheduling.
- Read Core trace as original binary bytes, avoiding the intermediate decoded SQL string and extra copy; preserve SHA-256, strict JSON and archive limits.
- No changes to SQL schema, validation thresholds, forecasts or LEARNING/shadow actuation policy.

## 0.5.35

- Wszystkie kanały temperatur (salon, ogród, zewnętrzna, zasilanie i powrót): poprawna bieżąca wartość HA nie wygasa z powodu wieku raportu. Nadal odrzucamy niedostępność, brak stanu, wartości poza zakresem, złą jednostkę oraz przyszły czas.
- Dotychczasowe progi wieku kanałów nietemperaturowych, pokrycia kwadransów, SQL i sterowanie pozostają bez zmian. Shadow.

## 0.5.34

- Monitor Kolektory: oddzielna kontrola rzeczywistych unikalnych minut telemetrii Core w ostatnich 24 h zamkniętych kwadransów, z listą ostatnich braków i duplikatów. Nie myli źródła Core z własnym kolektorem HP.
- Istniejący widok SQL tylko do odczytu; bez zmian kryterium 15/15, danych historycznych, uprawnień i trybu shadow.

## 0.5.33

- WebUI „Kolektory”: wspólna generacja danych ze wszystkimi kolektorami i zadaniami badawczymi. Oddzielne czasy kontroli, danych i potwierdzonego zapisu, opóźnienie, pokrycie, kolejka i przyczyny. Luki odszraniania sklasyfikowane na podstawie dowodu live; bez domyślnych zer.
- Tylko odczyt istniejących pól i statusów; bez nowych tabel, uprawnień, harmonogramów, poleceń, trybu sterowania i zmiany bramek rozliczeń. Tryb shadow.

## 0.5.32

- Rozliczenia shadow: minimalna wersja Core 0.41.8 bez górnego limitu wersji stabilnych; zgodność 0.41.17, również z zaakceptowanym planem awaryjnym przy nieosiągalnym ekonomicznym SOC końca doby. Weryfikacja dowodów, odzysk 168 h i niezależny replay 0.41.8 bez zmian.

## 0.5.31

- Jeden ciężki przebieg badawczy naraz (FIFO), niezależnie od kolektora, zapisu i odzysku pomiarów; limit aren alokatora glibc.
- Audyt, replay i rozliczenia dekodują ślad tylko raz na walidację, rozliczenia zachowują jeden wynik i nie przechowują tracebacków.
- Porównania shadow przetwarzają archiwalne prognozy w strumieniu, z zachowaniem kohort, chronologii i metryk.
- Wydajność: RSS procesu przed/po zadaniu, zmiana, próbkowane maksimum, czas i kolejka; brak zmian SQL, historii i sterowania.

## 0.5.30

- Opcjonalne archiwum garażu: osobno temperatura i RH, okno 15 min wyłącznie z trzech statystyk 5-minutowych, jawny moment zmiany lokalizacji, odzysk 7 dni, INSERT-only.
- Oddzielna kalibracja termiczna dom/garaż: symetryczna wymiana ciepła, wyznaczane efektywne straty, pojemności i podział mocy obiegu CO; kominek tylko w domu. Obie strefy przechodzą te same progi 6/12/24 h; brak parametrów przy nieidentyfikowalności lub nieudanej walidacji.
- Zachowany dotychczasowy model jednostrefowy. Nowy widok w Uczenie z pokryciem, ostatnim pomiarem i wynikami obu stref. Żadnego sterowania; nowe archiwum wymaga jednorazowego DDL i SELECT/INSERT od DBA.

## 0.5.29

- Opcjonalny wspólny sensor outdoor/garden; pozostałe aliasy nadal zabronione. Dedup odczytu Recorder i spójny limit wieku czujnika ogrodowego.
- Shadow: zachowane A/B/C/C+; dwa dodatkowe warianty na identycznych danych treningowych B: bez RH oraz z wilgotnością bezwzględną zamiast RH. Punkt rosy i wilgotność bezwzględna wyliczane z tej samej archiwalnej prognozy. Metryki MAE/WAPE/bias tylko na wspólnych rzeczywistych pomiarach, oddzielny kohortowy identyfikator.
- Bez DDL, nowych uprawnień, nadpisywania prognoz i sterowania.

## 0.5.28

- Jedno odświeżanie WebUI co 30 s; wspólna odpowiedź, atomowa prezentacja wszystkich zakładek, czas odczytu, brak nadpisania nowszego zakresu i automatyczny Wykonanie HP. Wydajność pozostaje co 5 s.
- Bilans, Wykonanie, porównanie CO i wykres energii korzystają z jednego odczytu kwadransów (15 min marginesu publikacji). Wykres godzinowy wymaga czterech znanych kwadransów na kanał. Pokrycie Wykonania w kwadransach, zachowanie zer i braków.
- Temperatury oraz Jakość danych mają wspólne okno 24 h i ten sam odczyt po aktywacji; zachowany 2-minutowy margines Core. Bez zmiany SQL, zbierania danych, modelu ani sterowania.

## 0.5.27

- WebUI HP: własna zakładka Wydajność, rzeczywiste CPU procesu, RSS, systemowe CPU/RAM widoczne w kontenerze oraz czas ostatniego obliczenia uczenia lub prognozy CO (nie Core).
- Niezależne próbkowanie co 5 s; historia do 48 h w RAM, maksima w przedziałach, brak interpolacji luk. Bez zapisu SQL i bez zmian sterowania.

## 0.5.26

- Rozliczenia shadow: jawna zgodność Core 0.41.13–0.41.16 z niezmienionym kontraktem śladu publikacji, przepływami oraz weryfikacją PPD i 15 próbek. Nieznane wersje nadal odrzucane.
- Diagnostyka 168 h według dni lokalnych (DST): źródło, oczekujące, odrzucone, wszystkie różniące się pola prognoz, wersje Core i liczby próbek.
- Kolektor ponawia brakujące kwadranse w dotychczasowym oknie 168 h; cache odrzuceń śladu tylko w bieżącym cyklu. Bez imputacji, zmian archiwum, schematu ani sterowania.
- Diagnostyczne SELECT do phpMyAdmin: porównanie pól z opublikowaną partią oraz liczby i unikalności próbek.

## 0.5.23

- Jedna oś 15 min dla A, B, C, C+, odniesień, opcjonalnej średniej 7 dni, zmierzonego EE CO i rzeczywiście opublikowanego planu Core. Jawne identyfikatory/czasy partii, pokrycie, sumy znane, MAE, bias i WAPE. Dodatkowe porównanie A z ostatnim zaakceptowanym planem Core opublikowanym nie później niż emisja A, na tej samej próbie pomiarowej.
- Bilans monitora: CO, CWU i chłodzenie narastająco od lokalnej północy do zamkniętego kwadransa; równoległa kolumna poprzedniej doby lokalnej, pokrycie EE i energii cieplnej/chłodu, COP/EER tylko przy pełnym pokryciu. Doby 23/25 h i luki obsłużone bez imputacji.
- Wyłącznie odczyt, bez nowych tabel, zmian progów uczenia i bez sterowania. Do Core potrzebne ograniczone uprawnienia SELECT z przykładu SQL; ich brak nie ukrywa pozostałych danych.

## 0.5.22

- Ponawianie odczytu HA przy przejściowych błędach wykorzystuje budżet do 34 s minuty, z granicą startu 35 s i zachowaną granicą pomiaru 50 s. Nie odtwarza minut bez pomiarów.
- Diagnostyka SQL rozróżnia kody blokad, zerwanego połączenia, timeoutu, konfiguracji i niepotwierdzonej przyczyny. Po 180 s utrzymujący się błąd jest klasyfikowany jako trwały w bieżącym incydencie; znane błędy schematu/uprawnień od razu wymagają uwagi. FIFO pozostaje aktywne.
- Każdy nowo odtworzony kwadrans Recorder jest logowany dopiero po zatwierdzeniu transakcji, bez logowania danych pomiarowych i bez zmiany INSERT-only.
- Shadow, kalibracja termiczna, wspólne temperatury, źródła i progi odzysku bez zmian.

## 0.5.21

- Opcjonalny, badawczy profil codziennego kominka w czasie lokalnym (domyślnie 18:00–22:00), z wykładniczym wygaszaniem po zakończeniu.
- Osobny nieujemny efektywny współczynnik zysku, porównanie bez kominka na identycznych danych, diagnostyka bilansu poza nominalnym profilem.
- Oddzielna tożsamość modelu i harmonogramu; zachowane poprzednie wyniki, kryteria walidacji, brak migracji SQL i sterowania.

## 0.5.20

- Opt-in independent thermal research worker and separate immutable historical irradiance archive (Open-Meteo satellite native interval means, no PV or forecast substitution).
- Effective energy-balanced delay model for room heat loss, room thermal capacity and hydronic/floor heat release; canonical quarter temperatures and signed ROOM power, including strict full-minute attribution of CO/CWU transitions.
- Chronological 80/20 fit, physically plausible/identifiable parameters, conditional independent 6/12/24 h validation vs persistence; failed fits preserve previously accepted research results. No promotion or actuator.
- New learning panel with coverage, result, accepted parameters and validation metrics. Optional two-table DBA schema and exact SELECT/INSERT grants; disabled until explicitly enabled.

## 0.5.19

- Collector: bounded retries of transient HA API errors in the original minute, with fixed diagnostic codes and no exception text. The 35s poll-start and 50s capture deadlines remain enforced.
- Recorder: a newest-first fast lane scans closed quarters every 5 minutes after a 5-minute statistics grace, without waiting for the end of the hour. The existing bounded hourly recovery continues independently.
- WebUI: distinguishes raw minute continuity from independently checked coverage of affected HP quarters; recovered aggregates never count as samples. Displays retry diagnostics, pending and missing quarter counts. Shared temperatures and long-term training quality remain separate.
- No changes to actuator permissions, SQL schema/grants, immutable history or append-only recovery.

## 0.5.18

- Monitor: one mutually exclusive real-time HP mode card (CO, CWU, COOL, defrost, idle/unknown); fresh mode-specific power and COP/EER, total electric draw for defrost, hydraulic circuit CO/CWU from the three-way valve and separately reported electrical channel, signed water-side thermal estimate (not a meter).

- Forecast UI: readable and consistent names for A, B, C, C+, separate historical references and conditional hybrid COP model; same-batch archived comparison chart, explicit quarter-energy units, coverage and source status.

- Wykonanie HP: three comparable local-day CO/CWU/COOL tables for a common closed 168-hour window, historical CO electrical forecast, measured electrical/thermal energy, COP/EER and independent coverage; explicitly missing unsupported forecast channels.

- One hourly CO/CWU/COOL energy chart with carrier-specific line styles and independent defrost minute bars; union of UTC hours, no invented zero values.
- Shadow settlement: prioritize the newest closed quarter separately from historical retry and classify the full rolling 168-hour grid into archived, missing source header, pending, and rejected; expose unique rejection counts in Economics.
- Existing append-only evidence and strict validation remain unchanged; no actuator or SQL schema changes.

## 0.5.17

- Independent append-only CWU/cooling energy archive in MariaDB, with 15-minute Recorder recovery (7 days) and hourly history (30–90 days); DBA installation of operation_power.sql and SELECT/INSERT grants required.
- Separate electrical and thermal/cooling channels, COP/EER and local-day coverage, explicit estimated canonical temperatures and shadow rejection fields.
- No actuator changes.

## 0.5.16

- Separate temperature tab; read-only 48-hour research preview and 168-hour CWU/defrost coverage; extended shadow daily table and explicit settlement version compatibility.

## 0.5.15
- Jednolity panel wspólnych temperatur Core/HP: źródło, czas kwadransa i jego publikacji, pokrycie 24 h, osobne luki i opóźnione zapisy dla obu czujników.
- Nowy GET /api/temperatures, tylko SELECT z istniejącej tabeli. Brak uprawnień odróżniony od rzeczywistych luk; bez starych wartości udających aktualne.
- Bez zmian kolektora, odzysku, historii, prognoz, sterowania, schematu SQL i uprawnień.

## 0.5.14
- Optional shared, Core-owned 15-minute room and outdoor temperature contract; HP reads by configured entity and UTC quarter only.
- After coordinated cutover, these two fields are intentionally absent in minute samples; technical minutes, HP modes and energy recovery retained.
- Late canonical temperature fills NULL derived fields and refreshes hourly/daily rollups. Missing temperatures are never inferred from energy or marked as missing minute samples.
- Read-only permission diagnostics, separate availability timestamp for causal forecasts, room/outdoor coverage and monitoring. Old data and forecasts remain immutable.

## 0.5.13
- Usunięcie limitu 12 h poprawnego bieżącego stanu salonu i historii Recorder. Wiek raportu ma wyłącznie znaczenie diagnostyczne.
- Uznawanie potwierdzonego stanu początkowego HA (także syntetycznej granicy historii) bez udawania nowego raportu czujnika.
- Odzysk pozostaje INSERT-only, bez zastępowania oryginałów i bez mostkowania rzeczywistych stanów unknown/unavailable. Pozostałe kanały i zakres skanowania bez zmian.
- Testy wielodniowej stałości, granic przedziału, nieprawidłowych danych, agregacji i WebUI.

## 0.5.10
- Independent read-only 168-hour settlement analysis in a separate shadow worker, refreshed every 15 minutes using the existing immutable archive and bounded consistent reads.
- Matched-quarter market-cost decomposition, actual-vs-forecast conditioning (heat/cooling excludes DHW), PV errors, sampled end-SOC error, and descriptive PPD groups.
- Local-day coverage including partial boundary days and DST. Missing quarters are never silently zero or extrapolated.
- Separate desktop/mobile Economics tab, per-process flags and explicit data age; schema, permissions, settlement collector and device control unchanged.

## 0.5.9
- Optional append-only reconciliation of finalized Core 0.41.8 plan, PPD and 15 distinct minute samples.
- Separate signed grid import/export before integration; use observed consistent PSE tariff, not invoice settlement.
- Narrow DBA-provisioned views; fail closed on ambiguous time, missing data, changed plan, tariff or duplicate PPD.
- WebUI coverage, observed/planned market cost and PPD diagnostics; no counterfactual savings or control.

## 0.5.8
- Read-only, bounded independent selected Core 0.41.8 forecast-objective replay over the archived SOC grid.
- Compare objective and reference at identical terminal SOC; show separate market costs, degradation and margin penalty.
- Refuse incomplete, unbound, unverified or unsupported evidence; no SQL writes, new grants, actuator or PPD/actual settlement claims.
- New WebUI shadow replay section and synthetic producer-oracle tests.

## 0.5.7
- Priority audit of the most recently archived plan, independent of historical scan.
- Compare committed Core flow and SOC projection to selected solver with independent hash/grid/rounding checks.
- WebUI: latest Core version, engine, selected call, row match and declared fingerprints.
- Shadow only, no schema, grants, actuation or historical edits.

# 0.5.6

- Opcjonalna weryfikacja znacznika wybranej próby od EMS-GPT Core 0.41.7: SHA-256, tożsamość publikacji, sekwencja, etap, liczba kwadransów.
- Osobne liczniki audytu wybranej próby, dowodów historycznych bez powiązania i zadeklarowanych fingerprintów uruchomionego kodu. Bez zgadywania ani zmieniania śladów.
- Bez dodatkowego SQL, migracji, uprawnień i sterowania. Pełny replay, PPD i rzeczywista ekonomika nadal niezwalidowane.

# 0.5.5

- Niezależny audyt zapisanych prób Core: bilanse PV/obciążenia, SOC, sprawność, limity mocy, okna i przeliczenie celu kosztowego.
- Audyt tylko SELECT, porcjowany, bez danych surowych w WebUI; wyniki w pamięci. Nie identyfikuje ostatecznie wybranego planu ani nie potwierdza oszczędności.
- DDL archiwum jawnie stosuje `utf8mb4_unicode_ci`, zgodnie ze źródłem Core. Bez automatycznej migracji.

# 0.5.4
- Opcjonalne archiwum oryginalnych opublikowanych śladów planera Core w MariaDB, kompresja gzip, SHA-256 i odrębny kolektor INSERT-only. Domyślnie wyłączone do zatwierdzonego przygotowania tabeli i grantów.
- Kontrola obecności wejść ekonomicznych, siatki UTC oraz dowodów optymalizatora; pełny replay pozostaje NOT_VALIDATED. Status w WebUI, limit rozmiaru i przyrostowy backlog.
- Żadnej zmiany modelu A/B/C/C+, poprzednich partii, planera ani sterowania. Bez nowych uprawnień automatycznych.

# 0.5.3

- Niezależny model C+ shadow: empiryczny profil defrostu i częstotliwości sprężarki CO/IDLE, kontekst 6 h oraz wyłącznie przyczynowe dane.
- Dopasowany benchmark C/C+, osobna dostępność i diagnostyka WebUI; dotychczasowe A/B/C, harmonogram i kontrakt CO_INPUT_V2 bez zmian.
- Wyłącznie zapis nowych partii w istniejącym JSON MariaDB; bez zmian SQL, Core i sterowania.

# 0.5.2

- Wspólna normalizacja CO kW/kWh w A/B/C; natywne dane Recorder i rzeczywiste zera.
- Jakość wejść według modelu, jawne wersje partii i oddzielna walidacja nowego kontraktu.
- Benchmark porównawczy x86/ARM; bez migracji SQL i wpływu na Core/sterowanie.

# 0.5.1

- Brak zmiany temperatury nie jest błędem. Odzysk wyłącznie ciągłego, potwierdzonego i nieprzeterminowanego stanu, nawet bez natywnych statystyk; osobne źródło HA_ROOM_RECORDER_HELD. Niezmienny limit 12 h, brak interpolacji, nie zmieniamy istniejących zapisów.
- Oddzielne rzeczywiste porównania A/B/C w trybie shadow, niezmienne wydania skojarzone z rzeczywistą partią A, dostępność przyczynowa pomiarów i archiwalnej pogody Open-Meteo.
- Opcjonalna tabela MariaDB: sql/shadow_forecasts.sql, wyłącznie SELECT/INSERT. Brak automatycznych migracji.
- WebUI i API pokazują błędy z późniejszych pomiarów oraz dostępność. Nie zmieniono prognozy A, Core, sterowania ani harmonogramu.

# 0.5.0

- Niezależny kolektor Open-Meteo w trybie shadow: co 3 h, 60 h prognozy w kwadransach UTC, pełna odpowiedź źródłowa z SHA-256 i rzeczywisty moment odbioru. Bez zmian prognozy CO, Core i sterowania.
- MariaDB: dwie nowe tabele INSERT-only, atomowa partia z 240 kwadransami. DBA: `sql/weather_shadow.sql`, wyłącznie SELECT/INSERT dla konta aplikacji. Brak automatycznej migracji i SQLite.
- Osobny status archiwizacji i ponawianie, odporny na restart ograniczony plik przekazania niezapisanej partii. Brak udawanych prognoz historycznych; model run/publikacja nieznane.
- Badawcze modele B/C i warunkowy COP D pozostają offline, bez aktywacji w produkcyjnym modelu A.

# 0.4.12

- Prognoza CO jest ponownie przeliczana po odzyskaniu co najmniej 4 nowych kwadransów; harmonogram sześciogodzinny pozostaje aktywny.
- Nowa prognoza jest dopisywana jako osobna partia; wcześniejsze partie nie są modyfikowane.

# 0.4.10

- Częściowy rekord historyczny nie blokuje już odzysku Recorder. Kompletne rekordy trafiają do osobnych tabel append-only; istniejące rekordy i tabele pozostają niezmienione.
- Uczenie, prognozy i liczniki pokrycia uwzględniają odzyskane klucze UTC; pełny pomiar live pozostaje nadrzędny.
- DBA: zastosuj `sql/history_recovery.sql` i SELECT/INSERT grants do dwóch tabel uzupełnień.

# 0.4.9

- Automatyczny odzysk kwadransów ze stanami `unknown` do 5 s, tylko przy pełnych natywnych statystykach wszystkich kanałów HP, identycznym stanie przed/po i stabilności wszystkich sześciu flag. Limit 5 s sumy przedziałów bez podwójnego liczenia równoczesnych przerw.
- Osobne pochodzenie `HA_RECORDER_5MIN_FLAG_BRIDGED`, odczyt przez uczenie i liczniki, niezależna diagnostyka (braki minutowe nie są ukrywane). Salon w takim rekordzie pochodzi wyłącznie z oryginalnej lub niezależnie uzupełnionej historii.
- Bez zmian schematu, uprawnień, Core/HASS, ważności salonu i sterowania.

# 0.4.8

- Oddzielna historia temperatury salonu: odzysk także wtedy, gdy pozostałe kanały HP są poprawne. Zapis wyłącznie INSERT w opcjonalnej tabeli ems_gpt_hp_room_history i per-sensor provenance.
- Odczyt z Recordera wymaga kompletu statystyk 5-min oraz poprawnego udokumentowanego stanu w limicie 12 h; dla godziny dodatkowo natywna średnia godzinna. Brak podmiany oryginalnych wartości lub danych CO/CWU.
- Wskaźnik pokrycia temperatury i stan niezależnego odzysku w WebUI. Bez zmiany Core/HASS, bez sterowania.

# 0.4.7

- Wydłużenie ważności bieżącego poprawnego stanu temperatury salonu z 6 do 12 godzin od ostatniego raportu Zigbee, włącznie. Powyżej limitu wartość wyłącznie do wyświetlenia. Pozostałe kanały, SQL, Core i sterowanie bez zmian.

# 0.4.6

- Temperatura salonu: poprawny stan raportowany zdarzeniowo przez ZHA jest ważny do 6 h, włącznie; bez fałszywego alarmu, z zachowaniem faktycznego czasu raportu. Po przekroczeniu 6 h wartość nie wchodzi do uczenia. Pozostałe kanały, SQL, Core i sterowanie bez zmian.

# 0.4.5

- MariaDB pozostaje jedyną bazą danych. Trwała kolejka plikowa `/data/hp-outbox-v1` oddziela odczyt od zapisu i przeżywa restart dodatku.
- Zapis FIFO, ponowienie po blokadzie/awarii, niezmienne klucze UTC, potwierdzenie lokalne dopiero po transakcji SQL. Watermark chroni zamknięte kwadranse.
- Status kolejki, opóźnienie zapisu oraz błędy synchronizacji w WebUI. Braki HA pozostają brakami; nie generujemy próbek z Recorder.
- Automatyczny odzysk Recorder: niezależny wątek, okno 24 h (konfigurowalne 12–168 h), natywne statystyki 5 min/godzina, deduplikacja UTC i jawne źródło.
- Wymagany jedynie dodatkowy INSERT do dwóch istniejących tabel historycznych, bez UPDATE i DELETE.
- Bez migracji SQL v2, nowych zależności, SQLite, zmian Core lub sterowania.

# 0.4.4

- Oddzielne wątki: kolektor minutowy, agregacja/uczenie/prognoza, niezależna weryfikacja zapisu SQL.
- Watermark zakończonych prób zapobiega zbyt wczesnemu zamykaniu kwadransa w trakcie zapisu.
- Jawne kody pominiętych prób i log alarmu ciągłości; w WebUI ostatnia minuta, luki i brak mocy CO w oknie 60 min.
- Bez zmiany schematu v2, modelu, progu świeżości, zasad braków/zer ani sterowania Core/HP.

# 0.4.3

- Prognoza badawcza CO ujednolicona z Core do kwadransów UTC: 192 sloty / 48 h.
- Próg aktywnego slotu porównuje energię >0,02 kWh przed agregacją; braki
  pozostają nieznane, zmierzone zero nie jest aktywnością.
- Dodano tabelę forecast_slots do addytywnego schematu v2. Zachowano
  historyczne dane godzinne; bez sterowania i bez zapisu do Core.

# 0.4.2

- Salon: ostatni poprawny stan HA i rzeczywisty czas raportu są widoczne na panelu także przy powolnym raportowaniu ZHA. Próbki starsze od dotychczasowego progu nie trafiają do uczenia jako świeże dane.
- Ikona paska bocznego HA: mdi:home-thermometer; własna ikona HP w nagłówku i favicon WebUI.
- Zachowane lokalne mapowanie czujnika temperatury pomieszczenia, brak zmian SQL, Core i sterowania.

# 0.4.1

- Logo i ikona EMS-GPT HP w konwencji Core.
- Naprawa odczytu last_reported i zachowanie progów jakości.
- Opcjonalny jednorazowy import natywnej historii Recorder, oddzielne tabele tylko do odczytu dla aplikacji.
- Rozdzielenie źródeł i ponowna próba uczenia po imporcie; bez sterowania.

# 0.4.0

- Osobna aplikacja Home Assistant dla aarch64 i amd64.
- Addytywny schemat MariaDB ems_gpt_hp_ i odczyt kalendarza UTC Core.
- Kwadransowe, godzinowe i dobowe agregaty z jawną jakością.
- Cykl uczenia, wersjonowanie zaakceptowanych modeli i prognozy shadow.
- WebUI przez Ingress, bez funkcji sterowania lub zmian EMS-GPT Core.

