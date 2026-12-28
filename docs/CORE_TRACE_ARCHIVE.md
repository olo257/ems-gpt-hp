# 0.5.4 — dowody do niezależnego replayu ekonomicznego

## Dlaczego teraz

Core 0.41.6 (analizowany commit `cd36ee6a3e78599d42c1128ff9b351d2063b9f11`)
zapisuje `ems_gpt_planner_traces` przez `persist_trace()` w
`planner_diagnostics_service.py`. Po udanym zapisie usuwa z tego źródła
ślady starsze niż siedem dni. Tabela `ems_gpt_core_consumption_forecasts`
ma PK `slot_start` (bieżący stan, nie archiwum kolejnych wydań).
W przyszłym replayu nie wolno podstawić późniejszego stanu tabeli za
prognozę znaną w momencie decyzji.

**0.5.4 zachowuje dowody, nie wykonuje replayu i nie przewiduje oszczędności.**
W szczególności nie modyfikuje Core, PPD, cen, modelu A/B/C/C+,
sterowania HP lub baterią, historycznych prognoz ani pomiarów. Wersja A
pozostaje 0.5.2, C+ 0.5.3. Brak danych nie jest zerem.

## Archiwum i uprawnienia

DBA, po zatwierdzeniu, stosuje addytywny
`ems_gpt_hp/sql/core_trace_archive.sql` w istniejącej MariaDB `ems_gpt`.
Tylko nowa tabela `ems_gpt_hp_core_trace_archive`, PK `attempt_id`.
Sprawdzić zawczasu, czy nie istnieje z niezgodnym schematem. Nie tworzyć
nowej bazy ani konta, nie zmieniać hasła. Na każdym istniejącym koncie
hostowym HP ograniczyć nowe uprawnienia do:
- SELECT tylko pięciu kolumn tabeli Core `ems_gpt_planner_traces`:
  attempt_id, run_id, created_at, status, trace_json;
- SELECT, INSERT do nowej tabeli archiwum HP.
  Przykładowe instrukcje w `core_trace_archive_grants.example.sql`;
  zastąpić placeholder rzeczywistym hostem. Brak UPDATE, DELETE, DDL,
  dostępu do innych tabel Core. Nie stosować przykładu tworzenia użytkownika.

Opcja `core_replay_enabled` jest **domyślnie false**. Włączyć dopiero
po przygotowaniu DDL, sprawdzeniu uprawnień, dostępnego miejsca w bazie
i zaakceptowaniu archiwizacji. Nie tworzymy schematu automatycznie.
Nie ma SQLite, plików z rzeczywistymi danymi poza MariaDB ani eksportu
pełnego śladu przez WebUI; wewnętrzny odczyt `read_verified(attempt_id)`
sprawdza limit, długość i SHA-256 po dekompresji.

Każdy rzeczywiście opublikowany ślad (status źródłowy PUBLISHED) jest
kopiowany w całości jako oryginalny UTF-8, gzip level 3, SHA-256, PK
źródłowego attempt_id; zachowane źródłowe run_id, created_at (naive
DATETIME zachowany bez przypisania strefy), czas odbioru/archiwizacji UTC.
Nie rekonstruujemy modelu ani nie przypisujemy obecnej wersji Core do
dawnych partii, których build nie jest pewny. Nie archiwizujemy prób
WAITING/REJECTED. Duplikat po restarcie nie nadpisuje rekordu.
Ślad niekompletny/malformed zostaje zachowany, zamiast uznać go za pełny.
Utrata źródła podczas odczytu jest jawna; brak nie jest odtwarzany.

Kolektor oddzielny od minutowego SQL Writer, ResearchWorker, pogody,
odzysku i shadow. Co 5 minut do 8 śladów, jeden na transakcję; przy
backlogu próba co 60 s. Miękki budżet 20 s sprawdzany pomiędzy zapisami;
połączenia SQL z istniejącymi timeoutami. Max 8 MiB surowego JSON na ślad.
Ślady puste/większe pozostają niezaksięgowane w źródle i są widoczne w
liczniku; nie blokują mniejszych. Podczas pełnych stron backfillu
liczba przekroczeń jest nieznana (— w WebUI), aby nie skanować ponownie
wszystkich LONGTEXT; dokładny licznik wraca po opróżnieniu strony.
Przy stale dużych śladach trzeba przed
wygaśnięciem źródła osobno rozważyć limit/pakiet MariaDB. Bez automatycznej
retencji archiwum (możliwy przyrost miejsca; monitorować liczbę i MiB,
uzgodnić politykę retencji/backup po pierwszej obserwacji).

## Dowody i ograniczenia

Rozdzielamy ARCHIVED_INCOMPLETE od INPUT_EVIDENCE_PRESENT. Kontrola:
- oryginalny schema_version=1 i tożsamość PUBLISHED attempt/run;
- jednoznaczne etapy INPUTS i HP_ENERGY_INPUT, 1..288 kolejnych kwadransów UTC
  z jawnym polem slot_start_utc, zgodny horyzont obu etapów;
- rzeczywiste ceny **źródłowe** PSE_API (także ujemne), PV, bazowa prognoza
  obciążenia, oddzielna prognoza CO, SOC i komplet parametrów baterii;
- przynajmniej jedno wywołanie optymalizatora z zapisanymi argumentami
  i przepływami o zgodnej długości, deklaracja kompletności Core.

To tylko bramka obecności dowodów, **nie walidacja optymalizatora ani
faktycznych przepływów**. `full_replay_status=NOT_VALIDATED` zawsze.
Nie zakładamy, że ostatnie wywołanie optymalizatora jest ostatecznym
planem; cały oryginalny ślad zachowuje również wszystkie inne etapy.
Nie uzupełniamy późniejszymi rekordami aktualnych tabel. Brak UTC
oznacza braki, nie zgadywanie czasu lokalnego (DST).

Przed rzeczywistym replayem: powiązać treść zachowanej prognozy HP
z poprawnym instantem decyzji Core (naive started_at nie wystarcza w DST),
potwierdzić dokładny build/fingerprint Core, opcje i pełny finalny plan,
pozyskać niezależne zamknięte pomiary PV, bazowego zużycia (bez podwójnego
doliczenia CO/DHW), SOC, cen RCE i przepływów. Dopiero wtedy porównać
koszty i ograniczenia dla baterii 15 kWh / 5 kW bez sterowania.
Do tego czasu nawet poprawnie zachowany ślad nie dowodzi oszczędności.

## Kontrole

`python -m unittest discover -s tests -p test_core_replay_archive.py -v`

`python -m benchmarks.core_trace_archive --output core-trace-archive.json`

CI na x86_64 oraz ARM64, MariaDB z ograniczonymi uprawnieniami i WebUI.
Benchmark mierzy kompresję/inspekcję deterministycznych syntetycznych
śladów 48/96/192 slotów, 2/5/10/20 wywołań optymalizatora; nie jest
pomiarem rzeczywistego rozmiaru bazy, obciążenia MariaDB ani oszczędności.
