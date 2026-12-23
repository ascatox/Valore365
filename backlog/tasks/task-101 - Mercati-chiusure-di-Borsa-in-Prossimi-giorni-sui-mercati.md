---
id: TASK-101
title: 'Mercati: chiusure di Borsa in "Prossimi giorni sui mercati"'
status: Done
assignee: []
created_date: '2026-12-23T13:10:00Z'
labels:
  - backend
  - frontend
  - ux
dependencies: []
priority: medium
type: enhancement
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Richiesta: nel tab Mercati, alla voce "Prossimi giorni sui mercati", indicare sempre (vista a 3 o 5 giorni) se sono previste chiusure di Borsa e in quale mercato.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Riquadro "Chiusure di Borsa" sempre presente, per la finestra scelta (3 o 5 giorni): Borse chiuse, chiusure anticipate con orario italiano (o "mezza giornata" se l'orario non è pubblicato) e motivo; senza chiusure lo dice esplicitamente
- [x] #2 La colonna di ogni giorno elenca le Borse chiuse
- [x] #3 Mercati: Borsa Italiana, Xetra, Euronext Parigi e Amsterdam, London Stock Exchange, NYSE e Nasdaq, Tokyo; date ufficiali 2026 e 2027
- [x] #4 Anno non coperto: avviso e nessuna affermazione sulle chiusure (`closures: null`)
- [x] #5 Test backend e frontend, typecheck ed eslint verdi
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Dati statici in `EXCHANGE_CLOSURES` (`constants/market_calendar.py`), come le riunioni Fed e BCE: aggiungere il 2028 quando le Borse pubblicano i calendari. `closures` distingue `[]` (tutte aperte) da `null` (anno non coperto). Dal 2027 Milano è aperta mezza giornata il 24 e il 31 dicembre (calendario Euronext), mentre nel 2026 è chiusa. Da completare: orari delle mezze giornate Euronext del 2027 e orario Xetra del 30/12/2027. `market_hours.market_holidays` resta un'approssimazione per i prezzi fermi e non è stato toccato.
<!-- SECTION:NOTES:END -->
