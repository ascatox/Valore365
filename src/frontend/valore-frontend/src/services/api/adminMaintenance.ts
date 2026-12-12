// Manutenzione dei dati di mercato dall'area Admin (TASK-41 / TASK-100), solo amministratori.
// - Valuta di quotazione degli asset: anteprima, poi applicazione esplicita (il piano viene
//   ricalcolato lato server sugli id inviati, mai sulle valute del client).
// - Storico prezzi e cambi: sincronizzazione in background con una finestra forzata di giorni.
import { apiFetch } from './client';

export interface QuoteCurrencyChange {
  asset_id: number;
  symbol: string;
  provider_symbol: string;
  /** Valuta di quotazione salvata. */
  stored: string;
  /** Valuta del listing sul provider (GBp → GBX). */
  provider: string;
  portfolio_count: number;
}

export interface QuoteCurrencySkipped {
  asset_id: number;
  symbol: string;
  provider_symbol: string | null;
  reason: string;
}

/** GET /admin/assets/quote-currency: nessuna scrittura. */
export interface QuoteCurrencyPreview {
  provider: string;
  candidates: number;
  changes: QuoteCurrencyChange[];
  skipped: QuoteCurrencySkipped[];
}

/** POST /admin/assets/quote-currency/apply. */
export interface QuoteCurrencyApplyResult {
  requested: number;
  applied: QuoteCurrencyChange[];
  applied_count: number;
  not_applied: { asset_id: number; reason: string }[];
  portfolios_affected: number;
  fx_days: number;
  fx_pairs_requested: string[];
  fx_pairs_updated: string[];
  fx_pairs_no_data: string[];
  fx_pairs_failed: string[];
}

export type MarketDataRunStatus = 'running' | 'success' | 'partial' | 'failed';

export interface MarketDataSyncStep {
  name: string;
  status: string;
  blocking?: boolean;
  requested?: number;
  updated?: number;
  failed?: number;
  lookback_days?: number;
  started_at?: string;
  finished_at?: string;
  errors?: string[];
}

export interface MarketDataSyncRun {
  run_id: number;
  trigger: string;
  status: MarketDataRunStatus | string;
  started_at: string | null;
  finished_at: string | null;
  assets_requested: number | null;
  assets_updated: number | null;
  assets_failed: number | null;
  error: string | null;
  steps: MarketDataSyncStep[];
}

/** GET /admin/market-data/rebuild-history: stato della sincronizzazione dei dati di mercato. */
export interface MarketDataSyncStatus {
  last_run: MarketDataSyncRun | null;
  running: MarketDataSyncRun | null;
  last_successful_price_sync: string | null;
  last_success_run_id?: number | null;
  needs_sync?: boolean;
  held_assets?: number;
  skipped_symbols?: string[];
  lagging?: { symbol: string; last_bar_date: string | null; missed_sessions: number | null; last_error: string | null }[];
}

/** 202 di POST /admin/market-data/rebuild-history (409 già in corso: ApiRequestError con details.run_id). */
export interface MarketDataRebuildStarted {
  run_id: number;
  status: 'running';
  lookback_days: number;
}

export const REBUILD_HISTORY_DAYS = 2000;

export const getQuoteCurrencyPreview = (): Promise<QuoteCurrencyPreview> =>
  apiFetch<QuoteCurrencyPreview>('/admin/assets/quote-currency');

export const applyQuoteCurrencyRealignment = (assetIds: number[]): Promise<QuoteCurrencyApplyResult> =>
  apiFetch<QuoteCurrencyApplyResult>('/admin/assets/quote-currency/apply', {
    method: 'POST',
    body: JSON.stringify({ asset_ids: assetIds }),
  });

export const startMarketDataRebuild = (days = REBUILD_HISTORY_DAYS): Promise<MarketDataRebuildStarted> =>
  apiFetch<MarketDataRebuildStarted>(`/admin/market-data/rebuild-history?days=${days}`, { method: 'POST' });

export const getMarketDataRebuildStatus = (): Promise<MarketDataSyncStatus> =>
  apiFetch<MarketDataSyncStatus>('/admin/market-data/rebuild-history');

/** True finché c'è una sincronizzazione in corso (da continuare a seguire). */
export const isMarketDataSyncRunning = (status: MarketDataSyncStatus | null | undefined): boolean =>
  Boolean(status && (status.running || status.last_run?.status === 'running'));
