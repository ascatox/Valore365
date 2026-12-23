# Changelog

Tutte le modifiche rilevanti di Valore365 sono documentate in questo file.

Il formato segue [Keep a Changelog](https://keepachangelog.com/it/1.1.0/) e il progetto
adotta il [Semantic Versioning](https://semver.org/lang/it/).

## [Unreleased]

### Added

- **Portfolio Doctor 2.0** — parametri personali verificabili accanto alla diagnosi
  standard (task backlog TASK-56).
  - **I miei parametri** (Doctor Policy): regole personali per scope (singolo
    portafoglio o vista aggregata, indipendenti fra loro) su 8 metriche MVP — quota
    azionaria, obbligazionaria e oro, peso massimo singola posizione, peso prime tre
    posizioni, esposizione USA look-through, TER medio ponderato, overlap ETF.
    Metodologia `doctor-policy-1.0`: `docs/doctor2/financial-methodology.md`.
  - **Policy Evaluation** deterministica `PASS` / `FAIL` / `UNKNOWN` /
    `NOT_APPLICABLE` / `INACTIVE` con flag «vicino al limite», copertura, bounds
    conservativi ed evidenze (denominatore, strumenti che contribuiscono, data delle
    quote); mai `PASS` su dati stale o non verificabili.
  - Editor con flusso validazione → anteprima (diff e conformità prima/dopo sugli stessi
    dati) → conferma → salvataggio; template illustrativi (Bilanciato, Prudente,
    Dinamico); storico versioni con fonte e ripristino come nuova versione.
  - **Copilot assistito**: tool `read_doctor_policy`, `read_doctor_metrics`,
    `read_doctor_violations`, `validate_policy_draft`, `preview_policy`,
    `build_doctor_scenario`, `compare_doctor_scenarios` nella pagina Doctor; le bozze
    arrivano come card «Bozza di parametri» (evento SSE `policy_draft`) e si salvano solo
    con «Conferma e salva».
  - **Laboratorio** (Scenario Lab): fino a 3 scenari (acquisti/vendite, solo nuova
    liquidità, ribilanciamento) confrontati con il portafoglio attuale, con fattibilità,
    liquidità necessaria senza vendite, regole risolte/nuove violazioni; simulazione pura
    senza scritture.
  - API REST `/api/doctor/*` (features, metrics, templates, policies, validate,
    preview, versions, restore, evaluation, scenarios/preview, scenarios/compare):
    `docs/doctor2/api-contracts.md`.
  - Migrazione `database/migrations/20261104_01_doctor_policies.sql` (tabelle
    `doctor_policy_sets`, `doctor_policy_scope_members`, `doctor_policy_versions`,
    `doctor_confirmation_tokens`).
  - Feature flag backend `DOCTOR_POLICY_ENABLED` e `DOCTOR_SIMULATOR_ENABLED` (default
    `true`, endpoint `GET /api/doctor/features`) e kill switch frontend in `src/features.ts`.
  - MCP: sei tool Doctor in sola lettura (`preview_policy` escluso), con `portfolio_ids`
    opzionale per le policy aggregate.
  - Documentazione: `docs/doctor2/architecture.md`, `docs/doctor2/ui-spec.md`,
    `docs/doctor2/open-decisions.md`.
- **Tribunale del portafoglio** — nuova sezione del Doctor (task backlog TASK-60…71): tre
  voci AI con filosofie diverse (*L'indicizzatore*, *Il fattoriale*, *Il prudente*)
  discutono lo stesso portafoglio, singolo o aggregato.
  - **Fascicolo** deterministico di al massimo 40 fatti del Doctor (id stabili `F1`…,
    valore formattato, fonte, qualità, citabilità) con hash; nessun LLM lo produce.
  - **Seduta** in tre fasi (apertura in parallelo, replica, sintesi con punti condivisi,
    punti contesi e domande aperte; mai un vincitore) in streaming SSE
    (`POST /api/doctor/tribunal/sessions`), con `GET /api/doctor/tribunal/status` e
    `GET /api/doctor/tribunal/sessions/latest`; contratto `tribunale-1.0` in
    `docs/tribunale/api-contracts.md`.
  - Chiamata strutturata al modello (`copilot/structured.py`) per OpenAI, Anthropic, Gemini e
    OpenRouter; numeri solo tramite segnaposto `{Fn}` sostituiti dal backend.
  - **Verificatore** deterministico: scarta cifre libere, fatti inesistenti o non
    citabili, strumenti fuori dal portafoglio, indicazioni operative e verdetti prima che
    raggiungano l'utente, che vede solo i conteggi per voce e per codice.
  - Sedute salvate cifrate (ultima per utente e scope), riuso a fascicolo invariato,
    limite giornaliero con la chiave del server; migrazione
    `database/migrations/20261110_01_tribunal_sessions.sql`.
  - Feature flag `DOCTOR_TRIBUNAL_ENABLED` (default `true`, esposto come `tribunal_enabled`
    in `GET /api/doctor/features`) e `DOCTOR_TRIBUNAL_DAILY_LIMIT` (default `3`).
  - Prove avversarie su Postgres reale (`tests/integration/test_tribunal_adversarial.py`),
    E2E Playwright con LLM finto (`scripts/e2e/tribunal_stack.sh`, `tribunal_e2e.cjs`,
    `tribunal_fake_llm.py`) e script di valutazione di prompt e modello
    (`scripts/e2e/tribunal_eval.py`); esiti in `docs/tribunale/test-report.md`.
- **Chiusure di Borsa** nel tab Mercati, in "Prossimi giorni sui mercati" (task backlog
  TASK-101): per i prossimi 3 o 5 giorni indica quali Borse sono chiuse o chiudono in
  anticipo (Milano, Francoforte, Parigi e Amsterdam, Londra, New York, Tokyo), con il
  motivo e l'orario italiano. Date ufficiali 2026 e 2027 in `constants/market_calendar.py`,
  da estendere ogni anno; `GET /api/markets/calendar` espone `closures` per giorno.

### Changed

- Ribilanciamento: la liquidità del portafoglio non si usa mai (decisione del proprietario,
  TASK-95). Pesi e scostamenti rispetto ai target sono sul valore dei soli strumenti con target,
  liquidità esclusa, con un solo numero in Copilot/MCP, tabella posizioni, card mobile, anteprima del
  ribilanciamento, what-if, PAC, snapshot ed export (9101: 70 / 20 / 10 %, scostamenti +20 / −20 / 0,
  prima 64,07 / 18,31 / 9,15); `calculate_rebalance_orders` e l'anteprima finanziano gli acquisti
  solo con le vendite (9101: vendita AUDEQ.MI e acquisto AUDBD.MI da 20.000 €, liquidità invariata),
  la nuova liquidità vale solo in «Solo acquisti»; PAC uguale a `buy_only` dello stesso importo;
  Scenario Lab ignora «Usa anche la liquidità» nel ribilanciamento. Nuova regola dell'Auditor
  B-REB-CASH-UNTOUCHED.
- Pagina Doctor organizzata in tre sezioni — **Diagnosi**, **I miei parametri**,
  **Laboratorio** — con deep link `?section=parametri` / `?section=laboratorio`
  (`docs/doctor2/ui-spec.md`). La card «I miei parametri» in Diagnosi resta separata dal
  punteggio Doctor, che non cambia (Health Score invariato).
- Doctor Copilot responsive: pannello laterale su desktop, drawer su tablet, bottom
  sheet su mobile.
- Copilot: allowlist dei tool applicata anche a runtime (un tool fuori dalla pagina
  richiesto dal modello viene rifiutato); prompt con instradamento verso `/fire`
  (capitale, rendita, pensione) e `/portfolio` (ordini).

### Fixed

- PAC (Copilot e MCP `calculate_pac_contribution`): il versamento è ripartito in proporzione a
  quanto manca a ogni strumento per arrivare al proprio target sulla base dopo il versamento
  (strumenti con target + liquidità + importo), senza mai portarne uno oltre il target; la parte
  oltre il fabbisogno totale (`total_need_eur`, solo con target che sommano meno di 100) va in
  proporzione ai target, con una nota. Prima la quota seguiva lo scostamento attuale fra i soli
  strumenti sottopesati: con un importo grande uno strumento superava il target e quello reso
  sottopesato dal versamento non riceveva nulla (seed dell'Auditor, 9101 con 100.000 €: AUDBD.MI
  55,54 % contro un target del 40 % e AUDEQ.MI a 0; ora 37,42 / 48,60 / 9,56 % contro 40 / 50 / 10,
  importi proporzionali a quelli del ribilanciamento `buy_only`). Con nessuno strumento oggi sotto
  il target l'importo non resta più non allocato (solo con tutti i target a 0). Decisione in
  `methodology.md` §7; nuova regola dell'Auditor B-PAC-NO-OVERSHOOT, B-PAC-UNDERWEIGHT-ONLY misura
  il peso sulla base dopo il versamento (TASK-90).
- Transazioni recenti (Copilot e MCP `get_recent_transactions`, `get_aggregate_recent_transactions`):
  ogni riga espone anche le imposte (`taxes`) accanto all'importo lordo e alle commissioni, così la
  liquidità di `get_cash_balance` si ricostruisce dalle righe mostrate (prima mancavano, per
  esempio, 13,40 € di imposte su una vendita e un dividendo). Il seed dell'Auditor ha una vendita e
  un dividendo con imposte in 9107 (liquidità 4.068,00 €); nuova regola dell'Auditor
  D-TX-CASH-RECONCILE (TASK-93).
- Riepilogo dei dividendi (Copilot e MCP `get_dividend_summary`): il reddito annuo previsto è la
  somma dei redditi delle posizioni (valore × rendimento), lo stesso numero del reddito lordo di
  `get_income_projection`, invece di essere ricavato dai pesi arrotondati a 2 decimali (seed
  dell'Auditor: 9102 1.324,10 € invece di 1.324,12 €, 9104 280,80 € invece di 280,79 €); il mensile
  ne è un dodicesimo e il rendimento medio ne deriva. Definizione in `methodology.md` §6; nuova
  regola dell'Auditor C-DIV-PROJECTION-MATCH (TASK-91).
- Performance di un portafoglio (o di una vista aggregata) senza capitale né movimenti: l'MWR è
  `null` come il TWR invece di uno 0,00 % «convergente»; `get_performance` lo spiega con
  `mwr_null_reason` `non_calcolabile` e la dashboard mostra «N/D» invece di 0,00 %. Stesso
  comportamento negli endpoint REST della performance e nell'export di audit. Nuova regola
  dell'Auditor D-PERF-EMPTY-NULL, provata sul portafoglio vuoto 9106 (TASK-92).
- Tabella posizioni e what-if: lo scostamento dal target è quello del Copilot e del ribilanciamento
  (strumenti con target più liquidità), letto dal nuovo `GET /portfolios/{id}/target-drift` invece
  di essere ricalcolato sul peso fra le posizioni (9101: AUDTECH.DE −0,85 pt, prima «in linea»);
  `calculate_what_if` calcola `old_drift`/`new_drift` sulla stessa base e la dichiara
  (`target_basis`), i pesi della concentrazione restano sulle posizioni. L'anteprima del
  ribilanciamento resta sul solo investito (decisione in `methodology.md` §7). Regola dell'Auditor
  B-DRIFT-REBALANCE-WEIGHTS estesa al what-if (TASK-88).
- Scostamento dal target e PAC (Copilot e MCP `get_target_drift`, `calculate_pac_contribution`,
  scostamento nello snapshot del Copilot e nell'export Markdown) usano gli stessi pesi del
  ribilanciamento: valore degli strumenti con target più la liquidità attuale, invece del valore
  delle sole posizioni; i tool dichiarano la base (`total_value`, `weight_basis_note`). Un solo peso
  per strumento nei tre tool (seed dell'Auditor, 9101: AUDTECH.DE 9,15% e 0,85 pp sotto target
  ovunque, prima «in linea» al 10,0% per lo scostamento ma comprato dal ribilanciamento; il PAC da
  500 € va 481,14 € su AUDBD.MI e 18,86 € su AUDTECH.DE invece di tutto su AUDBD.MI). Nuova regola
  dell'Auditor B-DRIFT-REBALANCE-WEIGHTS (TASK-85).
- Liquidità del Portfolio Doctor e del Laboratorio (Scenario Lab, MCP/Copilot
  `build_doctor_scenario` / `compare_doctor_scenarios`, Tribunale): lo snapshot usa la liquidità
  attuale del riepilogo (modello della performance; nella vista aggregata la somma dei portafogli)
  invece del saldo di apertura `portfolios.cash_balance`. `cash_value` e `total_value` dello
  scenario tornano coerenti con riepilogo e saldo di cassa e con `use_cash_balance` un acquisto
  coperto dalla liquidità non è più infattibile (seed dell'Auditor, 9101: 9.256,50 € invece di 0);
  le metriche del Doctor non cambiano (escludono la liquidità). Nuova regola dell'Auditor
  D-DOCTOR-CASH (TASK-84).
- Variazione giornaliera percentuale del riepilogo (`day_change_pct`: Dashboard, Copilot, MCP
  `get_portfolio_summary` / `get_aggregate_summary`): le posizioni senza chiusura precedente (o
  senza variazione misurabile) restano nel denominatore con contributo nullo, come le quotazioni
  ferme, invece di uscirne e gonfiare la percentuale (seed dell'Auditor, 9107: −0,09% invece di
  −0,13%); definizione unica in `methodology.md` §9; nuova regola dell'Auditor
  C-DAYCHANGE-DENOMINATOR (TASK-86).
- X-Ray (Doctor, Copilot e MCP `get_xray_summary` / `get_aggregate_xray`): un portafoglio senza
  posizioni (o un aggregato di soli portafogli vuoti) riceve un X-Ray vuoto dichiarato
  (`is_empty`, coperture 0, esposizioni vuote, nota «Portafoglio senza posizioni: niente da
  scomporre.») invece dell'errore generico del tool (404 via REST); nuova regola dell'Auditor
  D-XRAY-EMPTY (TASK-87).
- Doctor: ordine degli argomenti nel prompt Copilot aperto dai dettagli di un alert
  (`handleDoctorPrompt(prompt, alert)`), che prima scambiava prompt e alert; aggiunto
  test `Doctor.alertPrompt.test.tsx`.
- Doctor: in Privacy Mode il riepilogo testuale copiato maschera lo score
  («Score: ******/100»), come già facevano la card e l'immagine condivisa.
- Tribunale: il verificatore non si lasciava aggirare da lettere cirilliche o greche identiche
  a quelle latine né da accenti combinanti («cоmprare», «VWСE», «cómprare»): ora li
  riconduce a lettere latine prima dei controlli su strumenti, indicazioni operative e verdetti.
- Copilot (chiamata strutturata): i log e i messaggi d'errore di una risposta fuori schema
  non riportano più il testo prodotto dal modello, solo il percorso e la regola violata.
- PAC (`calculate_pac_contribution`, Copilot e MCP): con nessuno strumento sotto il peso
  obiettivo (tutti a target o sopra, per esempio target che sommano meno di 100) il tool
  dichiarava allocato l'intero importo con una distribuzione vuota. Ora risponde con
  `total_allocated` 0, `unallocated_amount` pari all'importo e una nota che spiega perché; i
  versamenti sono ripartiti al centesimo, quindi la loro somma è sempre esattamente
  `total_allocated`. La regola dell'Auditor `B-PAC-SUM` non è più un difetto noto (TASK-83).

### Security

- Nessun salvataggio di policy senza **token di conferma monouso** lato server (TTL 15
  minuti, legato a utente, scope, hash del documento e versione base; in DB solo lo
  sha256). Il token non viene mai inviato al LLM né scritto nei log, e le bozze del
  Copilot non vengono salvate nella cronologia locale della chat.
- Optimistic locking sulle versioni (409 `version_conflict`): un salvataggio vecchio non
  sovrascrive quello recente.
- Autorizzazione su tutti i portafogli dello scope a ogni lettura/scrittura (404 non
  rivelatore); scope mai deciso dal LLM; RLS attiva senza policy sulle nuove tabelle.
- MCP esterno resta read-only; testi dei tool ripuliti da caratteri di controllo/bidi.
- Il Laboratorio non scrive su transazioni o posizioni (verificato dai test).
- Privacy Mode nelle nuove sezioni: importi in valuta mascherati (`******`), anche dentro
  i testi del backend (motivi, note, avvertenze, spiegazioni); le percentuali restano
  visibili. Le risposte testuali del Copilot non sono ancora mascherate.
- Punti aperti e rischi residui: `docs/doctor2/open-decisions.md`.
