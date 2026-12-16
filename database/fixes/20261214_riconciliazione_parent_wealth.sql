-- =============================================================================
-- Riconciliazione Parent (portfolio 19) + Wealth (portfolio 26)
-- Fonte: Valore365_riconciliazione_Parent_Wealth.xlsx (snapshot 14/12/2026)
--
-- COSA FA (sezioni attive):
--   1. Corregge il doppio conteggio delle commissioni su 4 operazioni
--      (ID 5828, 5835, 5805, 5810): il prezzo era già al netto/lordo dei 19 €
--      e in più le fees erano registrate a parte. Si riporta il prezzo al valore
--      del report, si tengono le fees = 19 e si pulisce la quantità sporca
--      (es. 2.9999999848 -> 3).
--   2. Inserisce la vendita mancante di 11 EQQQ.DE del 13/10/2026 (Wealth)
--      -> quantità V365 22 => 11 (come da report). Si vende l'intera
--      quantità netta di Wealth (10.99999...: residui di arrotondamento),
--      così la posizione va a zero esatto invece che negativa.
--   3. Inserisce i 3 acquisti mancanti IWVL.L (31 + 63 + 63 = 157 quote)
--      -> quantità V365 354 => 511 (come da report).
--
-- COSA NON FA (sezioni commentate in fondo, da attivare solo dopo verifica
-- sull'estratto conto):
--   A. Acquisto DBXP.DE 58 quote del 27/11/2025 (delta netto 57, non 58).
--   B. Operazione 5800 (Parent, IWVL.L 34 @ 68.36 vs report 56.82): possibile prova.
--   C. Movimenti di liquidità possibilmente di test (5801-5804, 5844, 5788).
--   Non tocca le differenze di quantità senza operazione candidata
--   (VWRA.L -8, SE15.L -1, IHYG.L -1, XAD1.DE -3, FRC3.DE -5) né il problema
--   di mapping valuta/prezzi di VWRA.L, IWVL.L, SE15.L, IBTM.L (anagrafica asset,
--   non transazioni).
--
-- COME LANCIARLO:
--   * Impostare il portafoglio di destinazione degli acquisti IWVL.L in
--     fix_params (iwvl_portfolio_id): il report è aggregato e non lo attribuisce.
--     Lanciare prima la query "0. Diagnostica" per vedere chi detiene IWVL.L.
--   * Prima esecuzione = DRY RUN (finisce con ROLLBACK): controllare le query
--     di verifica, poi sostituire ROLLBACK con COMMIT e rilanciare.
--   * Gira in un'unica transazione; ogni controllo
--     preliminare fallito fa abortire tutto (nessuna modifica parziale).
--   * Lo script è idempotente: le righe inserite sono marcate in notes con
--     [RICONC-20261214] e non vengono duplicate se rilanciato.
--   * Le righe modificate vengono salvate in backup_tx_riconc_20261214.
-- =============================================================================


-- -----------------------------------------------------------------------------
-- 0. Diagnostica (sola lettura) – lanciare prima, da sola
-- -----------------------------------------------------------------------------
-- select t.portfolio_id, a.symbol, a.isin, a.quote_currency,
--        sum(case t.side when 'buy' then t.quantity when 'sell' then -t.quantity else 0 end) as qty_netta
--   from transactions t
--   join assets a on a.id = t.asset_id
--  where t.portfolio_id in (19, 26)
--    and a.isin in ('IE00BP3QZB59','IE0032077012','LU0290356871')
--  group by 1, 2, 3, 4
--  order by 3, 1;


begin;

-- -----------------------------------------------------------------------------
-- Parametri
-- -----------------------------------------------------------------------------
create temp table fix_params on commit drop as
select 19::bigint as parent_id,
       26::bigint as wealth_id,
       -- !!! DA IMPOSTARE: 19 (Parent) oppure 26 (Wealth) per i 3 acquisti IWVL.L.
       --     Lasciato NULL lo script si blocca di proposito.
       null::bigint as iwvl_portfolio_id,
       '[RICONC-20261214]'::text as marker;


-- -----------------------------------------------------------------------------
-- Controlli preliminari
-- -----------------------------------------------------------------------------
do $$
declare
  p record;
  n int;
  eqqq_qty numeric;
begin
  select * into p from fix_params;

  if p.iwvl_portfolio_id is null or p.iwvl_portfolio_id not in (p.parent_id, p.wealth_id) then
    raise exception 'Impostare fix_params.iwvl_portfolio_id a % (Parent) o % (Wealth)', p.parent_id, p.wealth_id;
  end if;

  select count(*) into n from portfolios where id in (p.parent_id, p.wealth_id);
  if n <> 2 then
    raise exception 'Portafogli 19/26 non trovati (trovati %)', n;
  end if;

  select count(*) into n from assets where isin in ('IE0032077012', 'IE00BP3QZB59');
  if n <> 2 then
    raise exception 'Asset EQQQ.DE (IE0032077012) / IWVL.L (IE00BP3QZB59) non trovati per ISIN (trovati %)', n;
  end if;

  -- Le 4 operazioni da correggere devono esistere con i valori attesi
  -- (se sono già state corrette lo script le salta, vedi WHERE degli update).
  select count(*) into n
    from transactions
   where id in (5828, 5835, 5805, 5810)
     and portfolio_id = p.wealth_id
     and fees = 19;
  if n <> 4 then
    raise exception 'Attese 4 operazioni (5828, 5835, 5805, 5810) su Wealth con fees = 19, trovate %', n;
  end if;

  -- Wealth deve detenere almeno 11 EQQQ.DE per poter registrare la vendita
  -- (se la vendita è già stata inserita il controllo non serve).
  if not exists (select 1 from transactions where notes like p.marker || ' EQQQ%') then
    select coalesce(sum(case t.side when 'buy' then t.quantity when 'sell' then -t.quantity else 0 end), 0)
      into eqqq_qty
      from transactions t
      join assets a on a.id = t.asset_id
     where t.portfolio_id = p.wealth_id
       and a.isin = 'IE0032077012';
    -- Tolleranza per i residui di arrotondamento (es. 10.9999942633).
    if abs(eqqq_qty - 11) > 0.001 then
      raise exception 'Wealth detiene % EQQQ.DE, attese ~11: verificare a quale portafoglio attribuire la vendita', eqqq_qty;
    end if;
  end if;
end $$;


-- -----------------------------------------------------------------------------
-- Backup delle righe che verranno modificate
-- -----------------------------------------------------------------------------
create table if not exists backup_tx_riconc_20261214 as
select now() as backed_up_at, t.*
  from transactions t
 where false;

insert into backup_tx_riconc_20261214
select now(), t.*
  from transactions t
 where t.id in (5828, 5835, 5805, 5810)
   and not exists (select 1 from backup_tx_riconc_20261214 b where b.id = t.id);

-- Tabella solo backend (come le altre: RLS attiva senza policy).
alter table backup_tx_riconc_20261214 enable row level security;


-- -----------------------------------------------------------------------------
-- 1. Doppio conteggio commissioni (prezzi dal report, fees 19 invariate)
--    Il WHERE sul prezzo attuale evita di riapplicare la correzione.
-- -----------------------------------------------------------------------------

-- 5828 Wealth VWRA.L vendita 1 @ 153.89 -> 172.89 (153.89 = 172.89 - 19)
update transactions
   set price = 172.89
 where id = 5828 and price = 153.89;

-- 5835 Wealth EQQQ.DE vendita 2.9999999848 @ 658.73667 -> 3 @ 665.07
--      (1976.21 = 3 * 665.07 - 19)
update transactions
   set quantity = 3, price = 665.07
 where id = 5835 and abs(price - 658.73667) < 0.001;

-- 5805 Wealth SE15.L acquisto 374.9999881213 @ 105.23067 -> 375 @ 105.18
--      (39461.50 = 375 * 105.18 + 19)
update transactions
   set quantity = 375, price = 105.18
 where id = 5805 and abs(price - 105.23067) < 0.001;

-- 5810 Wealth EUN5.DE acquisto 31.0000008439 @ 118.4929 -> 31 @ 117.88
--      (3673.28 = 31 * 117.88 + 19)
update transactions
   set quantity = 31, price = 117.88
 where id = 5810 and abs(price - 118.4929) < 0.001;


-- -----------------------------------------------------------------------------
-- 2 + 3. Operazioni mancanti
--    trade_currency EUR: i prezzi del report sono in EUR, il backend converte
--    con fx_rates_1d verso la valuta base del portafoglio.
-- -----------------------------------------------------------------------------
with params as (select * from fix_params),
new_tx (portfolio_id, isin, side, trade_at, quantity, price, label) as (
  select p.wealth_id, 'IE0032077012', 'sell', timestamptz '2026-10-13 00:00:00+00',
         -- quantità netta di Wealth calcolata dopo le correzioni della sezione 1
         (select sum(case t.side when 'buy' then t.quantity when 'sell' then -t.quantity else 0 end)
            from transactions t join assets a on a.id = t.asset_id
           where t.portfolio_id = p.wealth_id and a.isin = 'IE0032077012'),
         665.07::numeric,
         'EQQQ.DE vendita 11 mancante (report: 15 vendute, 4 registrate)'
    from params p
  union all
  select p.iwvl_portfolio_id, 'IE00BP3QZB59', 'buy', timestamptz '2026-05-18 00:00:00+00', 31, 64.37,
         'IWVL.L acquisto mancante 1/3 (157 quote)'
    from params p
  union all
  select p.iwvl_portfolio_id, 'IE00BP3QZB59', 'buy', timestamptz '2026-06-15 00:00:00+00', 63, 69.96,
         'IWVL.L acquisto mancante 2/3 (157 quote)'
    from params p
  union all
  select p.iwvl_portfolio_id, 'IE00BP3QZB59', 'buy', timestamptz '2026-07-15 00:00:00+00', 63, 68.67,
         'IWVL.L acquisto mancante 3/3 (157 quote)'
    from params p
)
insert into transactions
       (portfolio_id, asset_id, side, trade_at, quantity, price, fees, taxes, trade_currency, notes, owner_user_id)
select n.portfolio_id, a.id, n.side, n.trade_at, n.quantity, n.price, 0, 0, 'EUR',
       (select marker from params) || ' ' || n.label,
       pf.owner_user_id
  from new_tx n
  join assets a      on a.isin = n.isin
  join portfolios pf on pf.id = n.portfolio_id
 where not exists (
         select 1
           from transactions t
          where t.notes = (select marker from params) || ' ' || n.label
       );


-- -----------------------------------------------------------------------------
-- Verifica: quantità nette per ISIN vs report (aggregato Parent + Wealth)
-- -----------------------------------------------------------------------------
with report (isin, ticker, qty_report) as (
  values ('IE00BK5BQT80','VWRA.L',1666), ('IE00B4L60045','SE15.L',596),
         ('IE00BDBRDM35','0GGH.L',9081), ('LU0290356871','DBXP.DE',284),
         ('IE00B3F81R35','EUN5.DE',332), ('NL0011683594','TDIV.AS',573),
         ('IE00BP3QZB59','IWVL.L',511),  ('IE00BQN1K901','IEVL.L',1549),
         ('IE00B66F4759','IHYG.L',238),  ('DE000A1EK0G3','XAD1.DE',97),
         ('IE00B1FZS798','IBTM.L',155),  ('LU1645380368','FRC3.DE',1140),
         ('IE00B441G979','MSCI World EUR H',131), ('IE0032077012','EQQQ.DE',11)
),
v365 as (
  select a.isin,
         sum(case t.side when 'buy' then t.quantity when 'sell' then -t.quantity else 0 end) as qty
    from transactions t
    join assets a on a.id = t.asset_id
   where t.portfolio_id in (19, 26)
   group by a.isin
)
select r.ticker, r.isin, r.qty_report,
       round(coalesce(v.qty, 0), 4)                as qty_v365,
       round(r.qty_report - coalesce(v.qty, 0), 4) as delta_atteso_meno_attuale
  from report r
  left join v365 v on v.isin = r.isin
 order by abs(r.qty_report - coalesce(v.qty, 0)) desc;

-- Righe inserite / modificate
select id, portfolio_id, side, trade_at::date, quantity, price, fees, notes
  from transactions
 where id in (5828, 5835, 5805, 5810)
    or notes like '[RICONC-20261214]%'
 order by trade_at, id;

-- Atteso: EQQQ.DE e IWVL.L con delta 0; restano VWRA.L -8, DBXP.DE 57,
-- XAD1.DE -3, FRC3.DE -5, SE15.L -1, IHYG.L -1 (sezioni non automatiche).
--
-- DRY RUN di default: la prima esecuzione annulla tutto. Se l'output sopra è
-- corretto, commentare ROLLBACK, scommentare COMMIT e rilanciare.
rollback;
-- commit;


-- =============================================================================
-- SEZIONI OPZIONALI – NON ESEGUITE. Attivare solo dopo verifica sull'estratto
-- conto originale (il file Excel le classifica "Da verificare").
-- =============================================================================

-- A. DBXP.DE acquisto 58 @ 173.63 del 27/11/2025 (report 284 vs V365 227).
--    Attenzione: il delta netto è 57, non 58 -> c'è un'altra quota da spiegare.
--    Impostare il portafoglio (19 o 26).
-- insert into transactions (portfolio_id, asset_id, side, trade_at, quantity, price, fees, taxes, trade_currency, notes, owner_user_id)
-- select pf.id, a.id, 'buy', timestamptz '2025-11-27 00:00:00+00', 58, 173.63, 0, 0, 'EUR',
--        '[RICONC-20261214] DBXP.DE acquisto 58 mancante', pf.owner_user_id
--   from assets a, portfolios pf
--  where a.isin = 'LU0290356871' and pf.id = /* 19 o 26 */ 0
--    and not exists (select 1 from transactions where notes = '[RICONC-20261214] DBXP.DE acquisto 58 mancante');

-- B. 5800 Parent IWVL.L acquisto 34 @ 68.36 (report 56.82, nessuna fee).
--    Se era una prova: eliminarla (ma allora mancherebbero 34 quote IWVL.L
--    rispetto al report: rivedere la sezione 3).
--    Se è reale con prezzo errato: correggere il prezzo.
-- insert into backup_tx_riconc_20261214 select now(), t.* from transactions t where t.id = 5800;
-- delete from transactions where id = 5800 and portfolio_id = 19;
-- update transactions set price = 56.82 where id = 5800 and portfolio_id = 19;

-- C. Movimenti di liquidità possibilmente di test (02/10/2026 Parent: +1000,
--    +8000, -10000 = netto -1000; Wealth +2000; 28/10 Wealth -14000;
--    18/03 Wealth -3203). Eliminare solo quelli confermati come test.
-- insert into backup_tx_riconc_20261214 select now(), t.* from transactions t
--  where t.id in (5801, 5802, 5803, 5804, 5844, 5788);
-- delete from transactions
--  where asset_id is null
--    and (   (id in (5802, 5803, 5804) and portfolio_id = 19)
--         or (id in (5801, 5844, 5788) and portfolio_id = 26));
