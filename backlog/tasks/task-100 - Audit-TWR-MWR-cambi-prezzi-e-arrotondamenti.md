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

Azioni del proprietario dopo il merge, dall'app (pagina Admin → card "Manutenzione dati di mercato", solo amministratori), senza eseguire script sul server:
1. "Valuta di quotazione degli asset" → "Verifica": anteprima in sola lettura degli asset la cui valuta salvata differisce da quella del provider (simbolo, valuta salvata → valuta del provider, portafogli) e degli asset saltati con il motivo (solo ISIN, errore del provider, valuta assente). Poi "Applica N modifiche" e conferma: il server ricalcola il piano sui soli asset scelti, aggiorna solo `assets.quote_currency` dove vale ancora il valore letto (transazioni invariate) e scarica 2000 giorni di cambi per le nuove coppie. Endpoint `GET /api/admin/assets/quote-currency` e `POST /api/admin/assets/quote-currency/apply`.
2. "Storico prezzi e cambi" → "Riscarica 2000 giorni" e conferma: la sincronizzazione dei dati di mercato parte in background (trigger `admin_rebuild`) con una finestra forzata di 2000 giorni per chiusure giornaliere e cambi di tutti gli asset in portafoglio, più le barre dei benchmark: le chiusure salvate rettificate per i dividendi vengono riscritte con quelle effettive e i cambi delle nuove coppie scaricati. La card segue l'avanzamento ogni 5 secondi (stato, passi, asset aggiornati/non aggiornati); se una sincronizzazione è già in corso lo segnala e ne segue l'avanzamento. Endpoint `POST /api/admin/market-data/rebuild-history?days=2000` e `GET /api/admin/market-data/rebuild-history`. Il trigger richiede la migrazione `database/migrations/20261212_01_market_data_sync_admin_rebuild.sql`, applicata anche all'avvio del backend.
Eseguire il passo 1 prima del 2. Alternativa da terminale, con le variabili d'ambiente del backend: `scripts/realign_quote_currency.py` (dry-run, poi `--apply`, stessa logica del passo 1) e il backfill giornaliero di ogni portafoglio (`POST /api/prices/backfill-daily?days=2000&asset_scope=all`).
Senza sessione admin (solo accesso a GitHub): workflow "Market Data Maintenance" (`.github/workflows/market-data-maintenance.yml`, input `mode` preview/apply, `asset_ids`, `rebuild_days`), con il token della sincronizzazione sugli endpoint `GET /api/internal/maintenance/quote-currency`, `POST /api/internal/maintenance/quote-currency/apply` e `POST /api/internal/market-data/sync?lookback_days=N` (stesse risposte e stessi servizi degli endpoint admin; docs/market-data-sync.md).

Lasciati invariati e documentati: convenzione di fine giornata, differenza di un giorno tra absolute_gain e TWR/MWR (AUDIT-W1), periodi a giorni fissi (AUDIT-W2). Fuori perimetro: split azionari (nessun tipo di transazione dedicato), filtro per provider nelle query di prezzi/cambi, orario delle operazioni tra mezzanotte e le 2 (data UTC), benchmark e simulazione del target su prezzi senza dividendi (potrebbero leggere adj_close).

TWR dopo una perdita totale (segnalazione del tester): con il valore del giorno prima di un flusso noto e <= 0, `_twr_flow_day_growth` (e `compute_twr` dell'auditor offline) dà crescita 0 invece della formula semplice, quindi il riepilogo resta a −100% come il grafico (prima −99% con 1.000 € persi, nuovo versamento di 1.000 € e chiusura a 1.010 €); test `test_z_*` e `test_total_loss_export_service_and_auditor_agree_on_minus_100`. Fissata anche la data dei test di fallback ISIN in `test_historical_service.py`, che fallivano nei weekend.
<!-- SECTION:NOTES:END -->
