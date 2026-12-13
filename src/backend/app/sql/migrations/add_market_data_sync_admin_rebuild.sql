-- TASK-100: innesco 'admin_rebuild' della sincronizzazione dei dati di mercato
-- (Admin → Manutenzione dati di mercato → "Riscarica 2000 giorni": barre e cambi
-- con una finestra forzata, per riscrivere le chiusure salvate rettificate per i
-- dividendi e scaricare lo storico FX delle nuove coppie).
-- Il vincolo su market_data_sync_runs.trigger viene ricreato solo se non ammette
-- ancora 'admin_rebuild': idempotente, si può rieseguire; nessun dato cambia.
-- Copia identica in src/backend/app/sql/migrations/add_market_data_sync_admin_rebuild.sql,
-- applicata anche all'avvio del backend.

do $$
begin
  if not exists (
    select 1
      from pg_constraint
     where conrelid = 'market_data_sync_runs'::regclass
       and contype = 'c'
       and position('admin_rebuild' in pg_get_constraintdef(oid)) > 0
  ) then
    alter table market_data_sync_runs drop constraint if exists market_data_sync_runs_trigger_check;
    alter table market_data_sync_runs add constraint market_data_sync_runs_trigger_check
      check (trigger in ('startup', 'external', 'scheduler', 'manual', 'admin_rebuild'));
  end if;
end
$$;
