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
