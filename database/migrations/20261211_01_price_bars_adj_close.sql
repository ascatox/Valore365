-- Daily bars keep the raw close and the dividend-adjusted close apart.
-- price_bars_1d.close is Yahoo's chart close (adjusted for splits, not for
-- dividends): portfolios are valued with it and dividends are recorded as cash
-- transactions, so a dividend-adjusted close would count them twice.
-- The provider's dividend-adjusted close goes in adj_close (null for providers
-- without one, e.g. TwelveData), written by batch_upsert_price_bars_1d.
-- The column is in schema.sql and supabase_full_setup.sql; no migration created
-- the table, so this makes sure every database has it. Additive and idempotent.

alter table price_bars_1d add column if not exists adj_close numeric(28,10);
