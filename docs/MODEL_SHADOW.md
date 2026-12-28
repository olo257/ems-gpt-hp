# Rzeczywiste porównania CO (0.5.1)

- MariaDB, **oddzielny zapis INSERT-only**, bez automatycznych migracji. DBA stosuje
  `ems_gpt_hp/sql/shadow_forecasts.sql` w bazie `ems_gpt` oraz grant SELECT, INSERT
  dla istniejących kont hostowych. Brak uprawnień UPDATE/DELETE/DDL.
- Shadow działa niezależnie od kolektora, rollupów, modelu A i Core. Włączony
  wraz z `weather_shadow_enabled`. Nie zmienia `/api/forecast`, harmonogramu
  A, konfiguracji planera ani sterowania. Brak tabeli blokuje tylko shadow.
- A = rzeczywista partia istniejącego modelu historycznego, powiązana przez
  `forecast_id`; B = model z pogodą ICON-EU; C = B dopasowany na tym samym
  zbiorze co model B+defrost, wyłącznie badawczo. Wartości brakujące = null.
  Nie jest to prognoza Core (proxy Core nie jest rzeczywistą prognozą Core).
- Jedna niezmienna partia na ID A, wyłącznie w kwadransie rzeczywistego
  odczytu A. Zapis osobnego rzeczywistego czasu decyzji i zakończenia,
  identyfikator snapshotu pogody oraz SHA-256 payloadu. Nie emitujemy
  powtórnie starych porównań. Pierwszy, rozpoczęty kwadrans jest wykluczony
  z oceny błędu. Aktualnego czasu decyzji nie traktujemy jako nominalnej
  godziny wydania A. Archiwum pogodowe musi pokryć pełne 48 h, być odebrane
  przed początkiem kwadransa i zapisane najpóźniej w momencie decyzji.
- Historyczne ćwiczenie B/C używa rzeczywistych wcześniejszych decyzji i
  przypisanych wówczas identyfikatorów prognoz pogody (najbliższa pora,
  maks. ±3 h, jedna na dobę, zakończony horyzont). Bez generowania prognoz
  historycznych z dzisiejszych danych. Wymagane 14 dni historii, pełne
  ostatnie 96 kwadransów i co najmniej 7 wcześniejszych używalnych decyzji.
  Dostępność pomiaru = późniejszy z czasu zamknięcia kwadransa i zapisu/importu
  + 1 min ostrożności. Dane odzyskane później nie mogą tworzyć wcześniejszego
  kontekstu. Jeśli nowszy rekord zastąpił w odczycie wcześniejsze źródło,
  historyczna dostępność może być konserwatywnie zaniżona.
- Co godzinę obliczane są MAE, WAPE, bias i liczebność na wspólnych,
  zakończonych kwadransach z dostępnym pomiarem. Horyzonty 0–6, 6–24,
  24–48 h. Dostępność B: kompletne B i A względem zakończonych kompletnych
  A od pierwszej zachowanej partii shadow, w 40-dniowym oknie. Pierwsze
  rzeczywiste porównanie oznacza początek obserwacji. Duplikaty tego samego
  początku: najwcześniejsza zaobserwowana partia; okna zachodzą na siebie.
- API: status zawiera `model_shadow`; GET `/api/shadow/forecast` zwraca
  najnowszą partię z pełnymi 192 slotami, tylko ingress. Nie ma endpointu
  zapisu ani aktywacji. WebUI podaje dostępność, liczbę par i MAE.
- Bramka przyszłej decyzji: >=40 dni obserwacji, >=95% dostępności B,
  >=5% poprawy dopasowanego MAE, kontrola bias i brak pogorszenia ekonomiki
  zimą (niezależny replay faktycznych partii Core, RCE, PV, PPD, import SELL,
  SOC, bateria 15 kWh/5 kW), pomiar kosztu CPU/RAM na ARM64. Sama metryka
  błędu nie upoważnia do promowania B/C; wymagana jawna decyzja operatora.
  C tylko przy dodatkowym zysku względem B dopasowanego. D pozostaje
  warunkowy i offline do czasu dostępności przyczynowej prognozy ciepła/zasilania.
- Brak automatycznego kasowania danych i rozszerzania uprawnień. Retencję
  >=90 dni rozważyć oddzielnie. Brak jeszcze wyniku rzeczywistej ekonomiki.
- Uwaga: aktualny model A czyta pola energii kWh z rollupów, natomiast
  tabele seed/recovery mają natywne średnie mocy kW. B poprawnie rozróżnia
  jednostki. Ewentualna naprawa wejścia A wymaga odrębnego testu i
  porównania z rzeczywiście wystawionymi poprzednimi partiami A; tutaj
  celowo nie zmieniamy modelu odniesienia.
