---
id: TASK-100
title: 'Audit TWR/MWR: cambi, prezzi rettificati, solver IRR e coerenza dei dati'
status: Done
assignee: []
created_date: '2026-12-11T14:30:00Z'
labels:
  - backend
  - frontend
  - performance
  - dati
dependencies:
  - TASK-41
  - TASK-55
priority: high
type: bug
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Analisi su tutta la base di codice per verificare che TWR e MWR siano corretti: cambi dei titoli, arrotondamenti, finestre, valorizzazione, solver IRR e visualizzazione. Trovati e corretti errori nei dati di ingresso (valuta di quotazione, prezzi rettificati per i dividendi, cambi mancanti, titoli senza prezzo), nel calcolo (solver IRR, serie del guadagno, saldo residuo, finestre MWR) e nella presentazione (date di inizio periodo, badge MWR, zero con segno). Gli arrotondamenti (valori a 2 decimali, risultati a 4) non introducono errori rilevanti.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Nuovi asset con la valuta di quotazione del provider (GBp → GBX), non con la valuta base del portafoglio; script di riallineamento degli asset esistenti in dry-run (TASK-41, nessuna modifica silenziosa dello storico)
- [x] #2 Una sola regola di cambio (repository/_fx.py) per valorizzazione, flussi, liquidità, posizioni e riepilogo; prima del primo tasso salvato il tasso più vecchio disponibile invece di 1.0; unità minori × 0,01; coppie FX richieste sulla valuta principale
- [x] #3 La valorizzazione di TWR/MWR valuta al costo medio un titolo senza prezzo o senza cambio, come posizioni e riepilogo (invariante TASK-49)
- [x] #4 Prezzi Yahoo salvati non rettificati per i dividendi (close), la chiusura rettificata in adj_close: i dividendi registrati non sono più contati due volte
- [x] #5 MWR calcolabile anche su finestre brevi (tasso annuo fuori da [-99%, +1000%])
- [x] #6 Serie del guadagno dal valore iniziale della finestra, coerente con absolute_gain del riepilogo
- [x] #7 TWR robusto con un piccolo saldo residuo e un grande versamento (denominatore max(V_{t-1}, flusso))
- [x] #8 Serie MWR e MWR annuale con la stessa finestra effettiva di calculate_mwr (AUDIT-F2)
- [x] #9 Frontend: stesse finestre del backend senza slittamento di fuso, MWR finale, zero senza segno, annualizzati per periodi ≥ 1 anno
- [x] #10 Copilot: MWR e annualizzati nello snapshot; note sui cambi aggiornate
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Dettagli e finding nella PR e in docs/audit/twr-mwr-aggregate-findings.md (AUDIT-S1, AUDIT-T1, AUDIT-F2b, AUDIT-GAIN1).

Azioni del proprietario dopo il merge:
- riallineare la valuta degli asset esistenti con `scripts/realign_quote_currency.py` (prima in dry-run, poi `--apply`);
- rilanciare un backfill giornaliero lungo per ogni portafoglio (`days=2000`, `asset_scope=all`) e per i benchmark, così le chiusure già salvate rettificate per i dividendi e i cambi delle nuove coppie vengono riscritti.

Lasciati invariati e documentati: convenzione di fine giornata, differenza di un giorno tra absolute_gain e TWR/MWR (AUDIT-W1), periodi a giorni fissi (AUDIT-W2). Fuori perimetro: split azionari (nessun tipo di transazione dedicato), filtro per provider nelle query di prezzi/cambi, orario delle operazioni tra mezzanotte e le 2 (data UTC), benchmark e simulazione del target su prezzi senza dividendi (potrebbero leggere adj_close).
<!-- SECTION:NOTES:END -->
