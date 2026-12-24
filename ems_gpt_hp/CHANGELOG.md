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
- Zachowane mapowanie sensor.klimat_salon_temperatura, brak zmian SQL, Core i sterowania.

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
