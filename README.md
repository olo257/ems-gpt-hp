# EMS-GPT HP 0.5.13 — aplikacja badawcza i tryb uczenia

Niezależny moduł badawczy EMS-GPT: model cieplny budynku i pasywna prognoza
pompy ciepła. Projekt **shadow-only**, bez funkcji wykonawczych. Od 0.4.0 może działać
oddzielnie w Home Assistant i odczytywać stany czujników oraz zapisywać
własne tabele w bazie EMS-GPT. Nie jest sterownikiem i nie optymalizuje harmonogramu.

## Nowość 0.5.13
- Poprawny bieżący stan temperatury salonu i potwierdzony stan Recorder nie wygasają z upływem czasu.
- Odzysk uznaje stan graniczny HA, zachowuje rzeczywistą niedostępność, nie interpoluje i nie zmienia zapisów oryginalnych.
- Osobna tabela odzysku INSERT-only, bez zmian schematu, uprawnień, Core, prognoz historycznych i sterowania.
- Zakres skanowania odzysku pozostaje konfigurowalny (12–168 h); to nie limit ważności temperatury.

## Nowość 0.4.11

- Brak tabel odzysku Recorder zgłaszany jawnie jako `RECOVERY_SCHEMA_REQUIRED` z instrukcją instalacji schematu i uprawnień; kolektor live działa niezależnie.
- Testy regresyjne sprawdzają klasyfikację brakującej tabeli i brak prób odzysku bez schematu.

## Nowość 0.4.10

- Niekompletny seed z Recordera nie blokuje już odzysku dla tego samego kwadransa lub godziny.
- Odzysk zapisuje kompletne wiersze do osobnych tabel append-only i uwzględnia je w uczeniu, prognozie oraz licznikach pokrycia.
- DBA stosuje `ems_gpt_hp/sql/history_recovery.sql` i nadaje tylko SELECT + INSERT do nowych tabel.

## Nowość 0.4.9

- Odzysk Recorder: krótkie `unknown` flag pompy do 5 s przy identycznym znanym stanie po obu stronach, stabilnych stanach wszystkich flag oraz komplecie dziewięciu kanałów HP (3 natywne średnie 5-min).
- Jawne źródło `HA_RECORDER_5MIN_FLAG_BRIDGED`; bez interpolacji mocy, bez tworzenia próbek minutowych, bez zmian tabel/uprawnień. WebUI rozróżnia luki zapisu od braku mocy i liczy kwadranse z tolerancją stanu.
- Nie toleruje `unavailable`, nieznanego początku/końca, zmian trybu ani przerw przekraczających granicę kwadransa.

## Nowość 0.4.8

- Niezależny odzysk brakującej temperatury salonu z Recordera, nawet gdy pomiary CO są kompletne.
- Osobna, append-only tabela `ems_gpt_hp_room_history` (DBA: `sql/room_history.sql`, SELECT + INSERT). Bez zmian oryginalnych próbek, energii, Core i sterowania.
- W WebUI osobna kompletność temperatury w 24 zamkniętych godzinach, źródło historyczne odróżnione od live. Odczyt bieżący nadal ważny do 12 h; odzysk wymaga rzeczywistych zdarzeń HA i pełnych statystyk 5-minutowych.

## Nowość 0.4.7

- Limit ważności temperatury salonu wydłużony z 6 do 12 h (włącznie); pozostałe zasady bez zmian.

## Nowość 0.4.6

- Temperatura salonu z bieżącego stanu HA jest ważna do 6 h od ostatniego raportu Zigbee (włącznie); jawny czas raportu, bez sztucznych raportów i bez zmian pozostałych progów.

## Nowość 0.4.5

- Kolektor zapisuje rzeczywiste odczyty do prywatnej kolejki plikowej `/data` i nie czeka na backup/blokadę MariaDB.
- Oddzielny wątek synchronizuje FIFO po powrocie SQL; potwierdzony zapis zwalnia plik. Restart nie usuwa oczekujących próbek.
- Automatyczny odzysk zamkniętych okien z Recorder (domyślnie 24 h, opcjonalnie 12–168 h), co 15 min i po starcie: osobne tabele historyczne, tylko SELECT/INSERT.
- Bez SQLite, nowej bazy i sterowania. Odzysk z Recorder nigdy nie udaje próbek minutowych.
- 0.5.10: Ekonomika shadow 7 × 24 h — pokrycie, rozkład różnic kosztu import/eksport, CO i chłodzenie bez CWU, PV, końcowy SOC i diagnostyka PPD. Tylko odczyt istniejącego archiwum.
- 0.5.9: Opcjonalny replay rozliczeniowy — finalny PPD, pomiary minutowe, koszt na cenach PSE; bez faktury, oszczędności i sterowania.
- 0.5.8: Niezależny replay ekonomiki wybranego wyniku Core 0.41.8 na zapisanych prognozach (shadow; bez PPD i rozliczenia rzeczywistego).
- 0.5.7: Priorytetowy audyt najnowszego śladu i porównanie opublikowanych przepływów/SOC z wybranym wynikiem.
- 0.5.6: [Powiązanie audytu z wybraną próbą publikacji Core](docs/CORE_PUBLICATION_EVIDENCE.md) — tylko odczyt, starsze ślady pozostają bez znacznika.
- 0.5.5: [Audyt fizyczny i kosztowy zapisanych prób Core](docs/CORE_TRACE_AUDIT.md) — tylko odczyt, bez sterowania i pełnego replayu.
- 0.5.4: [Dowody do replayu ekonomicznego Core](docs/CORE_TRACE_ARCHIVE.md) — opcjonalne archiwum PUBLISHED SQL, bez replayu i sterowania.
- 0.5.3: [C+ — defrost i modulacja sprężarki](docs/MODULATION_RESEARCH.md) w trybie shadow, bez zmian A/B/C.
- 0.5.2: wspólne jednostki wejściowe CO, jakość danych A/B/C i benchmark [kontraktu](docs/FORECAST_INPUTS.md).
- 0.5.1: potwierdzony stały stan salonu i rzeczywiste porównania CO A/B/C w shadow; [szczegóły](docs/MODEL_SHADOW.md).
- 0.5.0: niezależny kolektor Open-Meteo shadow; dwie dodatkowe tabele MariaDB, tylko SELECT/INSERT. Zobacz [archiwum pogody](docs/WEATHER_SHADOW.md).

## Nowość 0.4.4

- Kolektor minutowy nie czeka na uczenie, prognozę ani materializację.
- Niezależny monitoring zapisanych minut w MariaDB, diagnostyka luk i alarm w WebUI/logach.
- Bez migracji SQL i bez odtwarzania brakujących pomiarów.

## Nowość 0.4.3

- Prognoza CO w kwadransach (192 sloty / 48 h), z tym samym progiem aktywności >0,02 kWh co Core.
- Rozróżnienie braków od zmierzonego zera; nowa addytywna tabela prognoz kwadransowych.

## Nowość 0.4.2

- Salon: ostatnia znana temperatura i czas raportu, nawet przy długiej przerwie ZHA; bez zaliczania starych raportów do świeżych pomiarów.
- Nowa ikona paska bocznego Home Assistant i logo w WebUI.

## Nowość 0.4.1

- Bezpieczny warm start z natywnych statystyk Recorder (5 min i 60 min), oddzielne tabele historyczne i jawne źródło.
- Aktualny last_reported przez stały szablon odczytu HA; bez usług i sterowania.
- Logo dodatku oraz widoczne liczniki danych historycznych.

## Nowość 0.4.0 — MariaDB + Home Assistant + WebUI

Osobna aplikacja HA dla aarch64/amd64, schemat `ems_gpt_hp_*` we wspólnej
bazie `ems_gpt`, opcjonalne powiązanie z kalendarzem UTC Core. Zbieranie
próbek minutowych, agregaty i cykle uczenia, wersje modeli i prognoza 48 h.
Nie zmienia istniejących tabel Core (w tym `ems_gpt_hp_schedule`).
[Dokumentacja i instalacja](ems_gpt_hp/DOCS.md), [DDL](ems_gpt_hp/sql/schema.sql),
[uprawnienia](ems_gpt_hp/sql/grants.example.sql). Wcześniejsze moduły
offline nadal działają niezależnie.

## Zakres

- model powietrza w budynku, wolnej masy cieplnej oraz wody/podłogówki;
- straty ciepła zależne od pogody, zyski słoneczne i wewnętrzne;
- kalibracja ze źródłowych danych CSV, rozdział chronologiczny 80/20;
- predykcja warunkowa na maks. 192 kwadranse (48 h) dla zadanego scenariusza
  mocy cieplnej oraz pogody;
- empiryczny COP w zakresie zaobserwowanych danych, bez ekstrapolacji;
- osobne traktowanie CO, CWU, bezczynności i odszraniania;
- sprawdzanie komfortu (raport, nie wymuszenie), bilans energii, jawna jakość;
- brak kalibracji albo brak wiarygodnych danych = odmowa lub wartość null,
  nie zero; częściowy wynik elektryczny nie udaje całkowitego zużycia.

Od 0.3.0 dostępny jest przykładowy profil katalogowy pompy ciepła;
pierwotny model termiczny nadal nie wykorzystuje mapy konkretnego
urządzenia ani cenników, nie przewidujemy samodzielnie momentu
defrostu, nie sterujemy CWU, nie dobieramy mocy sprężarki lub temperatury
zasilania. Dane CWU/DEFROST muszą pochodzić z jawnego scenariusza; gdy nie ma
znanej mocy elektrycznej, wynik jest częściowy. Aplikacja 0.4.0 nie zmienia prognoz ani PPD Core.

## Pochodzenie

HeishaOpt 2026.12.0b46, commit
[39644b5ad4981fef8b20ff3b1fdd0168cc65725f](https://github.com/Heronimonimo/HeishaOpt/commit/39644b5ad4981fef8b20ff3b1fdd0168cc65725f).
Wykorzystano podejście modelu termicznego i relacje fizyczne, nie cały kod
integracji. Zachowano oryginalną licencję MIT oraz atrybucję w NOTICE.
Charakterystyki OEM i mapy binarne nie są kopiowane. Nowe elementy: interfejs
offline, kalibracja, walidacja, obliczanie prognozy, walidatory i testy.

## Instalacja narzędzi offline w środowisku testowym

Python >= 3.11, NumPy >= 1.26 i < 3. Dla aplikacji HA użyj wyłącznie procedury opisanej wyżej.
W repozytorium lub w rozpakowanym katalogu źródłowym:

    python3 -m venv .venv
    source .venv/bin/activate
    python -m pip install .
    python -m ems_gpt_hp --version
    python -m unittest discover -s tests -v
    python -m ems_gpt_hp demo --output demo_result.json

Demo generuje wyłącznie deterministyczne **dane syntetyczne**, nie dane użytkownika.
Otrzymuje się model, metryki walidacyjne oraz 48 godzin prognozy warunkowej.
Dane demonstracyjne pochodzą z podobnego modelu, więc błędy są optymistyczne.

## Dane użytkownika (offline, bez API)

    python -m ems_gpt_hp fit --history history.csv --output model.json
    python -m ems_gpt_hp forecast --model model.json --state state.json --inputs forecast.csv --output forecast.json

Przy błędzie program kończy się kodem 2 i nie nadpisuje poprzedniego wyniku.
Pełna specyfikacja formatów i zasad w [docs/INTERFACE.md](docs/INTERFACE.md).
Każdy wynik pochodzący z własnego CSV ma pochodzenie USER_CSV_UNVERIFIED;
nie jest automatycznie uznawany za wiarygodny pomiar rzeczywisty.

## Kolejne etapy

1. Potwierdzenie symbolu jednostki zewnętrznej i jakości historii HA; eksport odczytowy.
2. Walk-forward na realnych danych, osobne zdarzenia DHW i defrost oraz ocena
   błędu prognoz kWh vs obecny historyczny model EMS-GPT.
3. Porównanie całej ekonomiki RCE + PV + bateria o parametrach jawnie określonych w scenariuszu i komfortu;
   natywny benchmark ARM64.
4. Dopiero po osobnej akceptacji: propozycja kontraktu z EMS-GPT Core.
   Ten projekt nie zawiera adaptera wykonawczego.

## Licencja

MIT. Patrz LICENSE i NOTICE.

## Prognoza badawcza CO 0.4.3 — interwał kwadransowy

Model prognozuje energię elektryczną CO co 15 minut, do 48 h (192 sloty).
Aktywność historii jest oceniana dla każdego kwadransa przed agregacją:
energia >0,02 kWh. Braki pozostają nieznane, zmierzone zero nie jest
aktywnością. Prognoza pozostaje badawcza i nie wpływa na plan Core.

    python -m ems_gpt_hp quarter-hour-backtest --history quarters.csv --output backtest.json
    python -m ems_gpt_hp quarter-hour-issue --history quarters.csv --origin 2026-12-24T06:00:00Z --output shadow.json

CSV: start (początek kwadransa z offsetem UTC), electric_kw (średnia moc CO
w kwadransie), outdoor_c (średnia temperatura), opcjonalnie heat_kw, inlet_c,
outlet_c, dhw_kw i cool_kw. Wartość slotu candidate_kwh jest energią przez
15 minut (moc × 0,25 h). Stare nazwy poleceń hourly-backtest i hourly-issue
pozostają aliasami, ale przyjmują już tylko dane kwadransowe.


## Nowość 0.3.0 — profil katalogowy pompy ciepła

Przykładowy profil urządzenia dzielonego z grzałką pomocniczą.
Profil katalogowy: sześć nominalnych punktów A−7/A2/A7 × W35/W55.
Interpolacja mocy cieplnej i elektrycznej wewnątrz domeny; żadnej
ekstrapolacji OEM. Jawnie założony priorytet termodynamiczny dla niskiej
temperatury zasilania W25–35, dopasowanie reszt COP wyłącznie w obserwowanej
i zwalidowanej domenie. To **warunkowa estymacja**, nie prognoza doby,
nie mapa OEM przy częściowym obciążeniu i nie algorytm sterujący.

    python -m ems_gpt_hp catalog --output catalog.json
    python -m ems_gpt_hp prepare-quarters --numeric numeric.json --events events.json --start 2025-01-01T00:00:00Z --end 2025-01-08T00:00:00Z --output quarters.csv --quality-output quality.json
    python -m ems_gpt_hp hybrid-fit --history quarters.csv --output model.json
    python -m ems_gpt_hp hybrid-scenario --model model.json --inputs scenario.csv --output shadow.json
    python -m ems_gpt_hp house-pilot --history quarters.csv --output pilot.json

Model eksportowany tylko po bramce badawczej; scenariusz wymaga zewnętrznych
założeń mocy cieplnej i temperatur. Brak danych, odszranianie, CWU i grzałki
nie są zamieniane na zero. Dane użytkownika nie trafiają do repozytorium i CI.
Wyniki oraz kontrakt formatu: [raport 0.3.0](docs/RESEARCH_0.3.0.md).
