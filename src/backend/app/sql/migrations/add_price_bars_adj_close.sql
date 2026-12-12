-- price_bars_1d.close is the raw close (split-adjusted, not dividend-adjusted);
-- the provider's dividend-adjusted close goes in adj_close, always written by
-- batch_upsert_price_bars_1d. Additive and idempotent, applied at startup.
-- Copia identica in database/migrations/20261211_01_price_bars_adj_close.sql.
alter table price_bars_1d add column if not exists adj_close numeric(28,10);
