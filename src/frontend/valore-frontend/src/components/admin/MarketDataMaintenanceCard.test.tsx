import { MantineProvider } from '@mantine/core';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiRequestError } from '../../services/api/client';
import {
  applyQuoteCurrencyRealignment,
  getMarketDataRebuildStatus,
  getQuoteCurrencyPreview,
  startMarketDataRebuild,
  type MarketDataSyncRun,
  type MarketDataSyncStatus,
  type QuoteCurrencyApplyResult,
  type QuoteCurrencyPreview,
} from '../../services/api/adminMaintenance';
import { MarketDataMaintenanceCard } from './MarketDataMaintenanceCard';

vi.mock('../../services/api/adminMaintenance', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/api/adminMaintenance')>();
  return {
    ...actual,
    getQuoteCurrencyPreview: vi.fn(),
    applyQuoteCurrencyRealignment: vi.fn(),
    startMarketDataRebuild: vi.fn(),
    getMarketDataRebuildStatus: vi.fn(),
  };
});

const PREVIEW: QuoteCurrencyPreview = {
  provider: 'yfinance',
  candidates: 5,
  changes: [
    { asset_id: 1, symbol: 'AAPL', provider_symbol: 'AAPL', stored: 'EUR', provider: 'USD', portfolio_count: 1 },
    { asset_id: 2, symbol: 'SE15', provider_symbol: 'SE15.L', stored: 'EUR', provider: 'GBX', portfolio_count: 2 },
  ],
  skipped: [
    { asset_id: 4, symbol: 'BAD.L', provider_symbol: 'BAD.L', reason: 'errore del provider' },
    { asset_id: 5, symbol: 'IT0005398406', provider_symbol: 'IT0005398406', reason: 'solo ISIN, nessun simbolo del provider' },
  ],
};

const NOTHING_TO_DO: QuoteCurrencyPreview = { provider: 'yfinance', candidates: 5, changes: [], skipped: [] };

const APPLIED: QuoteCurrencyApplyResult = {
  requested: 2,
  applied: PREVIEW.changes,
  applied_count: 2,
  not_applied: [],
  portfolios_affected: 2,
  fx_days: 2000,
  fx_pairs_requested: ['GBP/EUR', 'USD/EUR'],
  fx_pairs_updated: ['USD/EUR'],
  fx_pairs_no_data: [],
  fx_pairs_failed: ['GBP/EUR'],
};

const syncRun = (overrides: Partial<MarketDataSyncRun> = {}): MarketDataSyncRun => ({
  run_id: 8,
  trigger: 'admin_rebuild',
  status: 'running',
  started_at: '2026-12-12T10:00:00+00:00',
  finished_at: null,
  assets_requested: 12,
  assets_updated: 0,
  assets_failed: 0,
  error: null,
  steps: [],
  ...overrides,
});

const status = (run: MarketDataSyncRun | null): MarketDataSyncStatus => ({
  last_run: run,
  running: run && run.status === 'running' ? run : null,
  last_successful_price_sync: null,
});

const IDLE = status(syncRun({ run_id: 5, trigger: 'external', status: 'success', finished_at: '2026-12-11T22:45:00+00:00', assets_updated: 12 }));
const RUNNING = status(syncRun({ steps: [{ name: 'quotes', status: 'ok', blocking: false, requested: 12, updated: 12, failed: 0 }] }));
const DONE = status(syncRun({
  status: 'partial',
  finished_at: '2026-12-12T10:04:00+00:00',
  assets_updated: 11,
  assets_failed: 1,
  error: 'asset non aggiornati: XAD1.DE',
  steps: [
    { name: 'quotes', status: 'ok', blocking: false, requested: 12, updated: 12, failed: 0 },
    { name: 'bars', status: 'partial', blocking: true, requested: 12, updated: 11, failed: 1, lookback_days: 2000 },
    { name: 'fx', status: 'ok', blocking: true, requested: 2, updated: 2, failed: 0 },
    { name: 'benchmarks', status: 'ok', blocking: false, requested: 4, updated: 4, failed: 0, lookback_days: 2000 },
  ],
}));

const mocked = {
  preview: vi.mocked(getQuoteCurrencyPreview),
  apply: vi.mocked(applyQuoteCurrencyRealignment),
  start: vi.mocked(startMarketDataRebuild),
  status: vi.mocked(getMarketDataRebuildStatus),
};

// Stato restituito dall'endpoint: i test lo cambiano per far avanzare la run.
let currentStatus: MarketDataSyncStatus = IDLE;

const renderCard = (pollIntervalMs = 10) => render(
  <MantineProvider>
    <MarketDataMaintenanceCard pollIntervalMs={pollIntervalMs} />
  </MantineProvider>,
);

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

beforeEach(() => {
  currentStatus = IDLE;
  mocked.status.mockImplementation(async () => currentStatus);
});

afterEach(() => {
  vi.resetAllMocks();
});

describe('MarketDataMaintenanceCard: valuta di quotazione', () => {
  it('Verifica lists the proposed changes and the skipped assets without writing', async () => {
    mocked.preview.mockResolvedValue(PREVIEW);
    renderCard();

    fireEvent.click(screen.getByRole('button', { name: 'Verifica' }));

    const table = await screen.findByTestId('admin-quote-currency-table');
    expect(within(table).getByText('Valuta salvata → valuta del provider')).toBeInTheDocument();
    const rows = within(table).getAllByTestId('admin-quote-currency-row');
    expect(rows).toHaveLength(2);
    expect(within(rows[1]).getByText('SE15')).toBeInTheDocument();
    expect(within(rows[1]).getByText('SE15.L')).toBeInTheDocument();
    expect(within(rows[1]).getByText('EUR → GBX')).toBeInTheDocument();
    expect(within(rows[1]).getByText('2')).toBeInTheDocument();
    expect(screen.getByTestId('admin-quote-currency-summary')).toHaveTextContent(
      '5 asset controllati · 2 modifiche proposte · 2 asset saltati',
    );

    const toggle = screen.getByRole('button', { name: 'Mostra gli asset saltati (2)' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: 'Nascondi gli asset saltati' })).toHaveAttribute('aria-expanded', 'true');
    const skipped = screen.getByTestId('admin-quote-currency-skipped');
    expect(within(skipped).getByText('BAD.L: errore del provider')).toBeInTheDocument();
    expect(within(skipped).getByText('IT0005398406: solo ISIN, nessun simbolo del provider')).toBeInTheDocument();

    expect(screen.getByRole('button', { name: 'Applica 2 modifiche' })).toBeEnabled();
    expect(mocked.apply).not.toHaveBeenCalled();
  });

  it('applies only after the confirmation, shows the result and refreshes the preview', async () => {
    mocked.preview.mockResolvedValueOnce(PREVIEW).mockResolvedValueOnce(NOTHING_TO_DO);
    mocked.apply.mockResolvedValue(APPLIED);
    renderCard();

    fireEvent.click(screen.getByRole('button', { name: 'Verifica' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Applica 2 modifiche' }));

    let dialog = await screen.findByRole('dialog', { name: 'Applica 2 modifiche?' });
    expect(dialog).toHaveTextContent('Cambia solo la valuta di quotazione degli asset elencati (assets.quote_currency)');
    expect(dialog).toHaveTextContent('Le transazioni restano invariate');
    expect(dialog).toHaveTextContent('storico dei cambi (2000 giorni) per le nuove valute');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Annulla' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mocked.apply).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Applica 2 modifiche' }));
    dialog = await screen.findByRole('dialog', { name: 'Applica 2 modifiche?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Applica' }));

    const result = await screen.findByTestId('admin-quote-currency-result');
    expect(mocked.apply).toHaveBeenCalledWith([1, 2]);
    expect(result).toHaveTextContent('2 valute aggiornate su 2 · 2 portafogli coinvolti');
    expect(result).toHaveTextContent('Cambi scaricati (2000 giorni): USD/EUR');
    expect(result).toHaveTextContent('Cambi non scaricati: GBP/EUR');
    await screen.findByTestId('admin-quote-currency-none');
    expect(mocked.preview).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('button', { name: /^Applica \d/ })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('reports the assets the server did not update', async () => {
    mocked.preview.mockResolvedValue(PREVIEW);
    mocked.apply.mockResolvedValue({
      ...APPLIED,
      applied: [PREVIEW.changes[0]],
      applied_count: 1,
      not_applied: [{ asset_id: 2, reason: 'valuta di quotazione cambiata nel frattempo' }],
      portfolios_affected: 1,
      fx_pairs_requested: ['USD/EUR'],
      fx_pairs_failed: [],
    });
    renderCard();

    fireEvent.click(screen.getByRole('button', { name: 'Verifica' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Applica 2 modifiche' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Applica' }));

    const result = await screen.findByTestId('admin-quote-currency-result');
    expect(result).toHaveTextContent('1 valuta aggiornata su 2 · 1 portafoglio coinvolto');
    expect(result).toHaveTextContent('SE15: non aggiornato (valuta di quotazione cambiata nel frattempo)');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('shows nothing to apply when every currency is aligned, and API errors', async () => {
    mocked.preview.mockResolvedValueOnce(NOTHING_TO_DO).mockRejectedValueOnce(
      new ApiRequestError({ message: 'Admin access required', status: 403, code: 'forbidden' }),
    );
    renderCard();

    fireEvent.click(screen.getByRole('button', { name: 'Verifica' }));
    expect(await screen.findByTestId('admin-quote-currency-none')).toHaveTextContent('Nessuna valuta di quotazione da correggere.');
    expect(screen.queryByRole('button', { name: /^Applica \d/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Verifica' }));
    expect(await screen.findByText('Admin access required')).toBeInTheDocument();
  });
});

describe('MarketDataMaintenanceCard: storico prezzi e cambi', () => {
  it('starts the rebuild after the confirmation and polls until the run is finished', async () => {
    mocked.start.mockImplementation(async () => {
      currentStatus = RUNNING;
      return { run_id: 8, status: 'running', lookback_days: 2000 };
    });
    renderCard();

    // Last run shown at load, no polling.
    expect(await screen.findByTestId('admin-history-rebuild-trigger')).toHaveTextContent('Sincronizzazione n. 5 · GitHub Actions');
    expect(screen.queryByTestId('admin-history-rebuild-polling')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Riscarica 2000 giorni' }));
    const dialog = await screen.findByRole('dialog', { name: 'Riscaricare 2000 giorni di prezzi e cambi?' });
    expect(dialog).toHaveTextContent('finestra di 2000 giorni per le chiusure giornaliere e i cambi');
    expect(dialog).toHaveTextContent('Le transazioni non cambiano.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Riscarica' }));

    expect(await screen.findByTestId('admin-history-rebuild-notice')).toHaveTextContent(
      'Ricostruzione dello storico avviata (sincronizzazione n. 8).',
    );
    expect(mocked.start).toHaveBeenCalledWith(2000);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByTestId('admin-history-rebuild-status')).toHaveTextContent('In corso'));
    expect(screen.getByTestId('admin-history-rebuild-trigger')).toHaveTextContent("Sincronizzazione n. 8 · Ricostruzione dall'area Admin");
    expect(screen.getByTestId('admin-history-rebuild-polling')).toBeInTheDocument();
    const callsWhileRunning = mocked.status.mock.calls.length;
    await waitFor(() => expect(mocked.status.mock.calls.length).toBeGreaterThan(callsWhileRunning + 1));

    currentStatus = DONE;
    await waitFor(() => expect(screen.getByTestId('admin-history-rebuild-status')).toHaveTextContent('Completata in parte'));
    expect(screen.getByTestId('admin-history-rebuild-assets')).toHaveTextContent('Asset richiesti 12 · aggiornati 11 · non aggiornati 1');
    const steps = screen.getAllByTestId('admin-history-rebuild-step');
    expect(steps.map((step) => step.textContent)).toEqual([
      'Quotazioni: 12 richiesti · 12 aggiornati · 0 non riuscitiOK',
      'Chiusure giornaliere: 12 richiesti · 11 aggiornati · 1 non riusciti · 2000 giorniParziale',
      'Cambi: 2 richiesti · 2 aggiornati · 0 non riuscitiOK',
      'Benchmark: 4 richiesti · 4 aggiornati · 0 non riusciti · 2000 giorniOK',
    ]);
    expect(screen.getByText('asset non aggiornati: XAD1.DE')).toBeInTheDocument();

    // Polling stopped once the run finished.
    await waitFor(() => expect(screen.queryByTestId('admin-history-rebuild-polling')).not.toBeInTheDocument());
    const callsAfterFinish = mocked.status.mock.calls.length;
    await sleep(60);
    expect(mocked.status.mock.calls.length).toBe(callsAfterFinish);
    expect(screen.getByRole('button', { name: 'Riscarica 2000 giorni' })).toBeEnabled();
  });

  it('409: a sync already running is reported and followed', async () => {
    mocked.start.mockImplementation(async () => {
      currentStatus = status(syncRun({ run_id: 7, trigger: 'external' }));
      throw new ApiRequestError({
        message: 'Sincronizzazione dei dati di mercato già in corso',
        status: 409,
        code: 'already_running',
        details: { run_id: 7 },
      });
    });
    renderCard();
    await screen.findByTestId('admin-history-rebuild-trigger');

    fireEvent.click(screen.getByRole('button', { name: 'Riscarica 2000 giorni' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Riscarica' }));

    const notice = await screen.findByTestId('admin-history-rebuild-notice');
    expect(notice).toHaveTextContent('già in corso (n. 7)');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await screen.findByTestId('admin-history-rebuild-polling');
    expect(screen.getByTestId('admin-history-rebuild-trigger')).toHaveTextContent('Sincronizzazione n. 7 · GitHub Actions');
    const calls = mocked.status.mock.calls.length;
    await waitFor(() => expect(mocked.status.mock.calls.length).toBeGreaterThan(calls));

    currentStatus = status(syncRun({ run_id: 7, trigger: 'external', status: 'success', finished_at: '2026-12-12T10:02:00+00:00' }));
    await waitFor(() => expect(screen.queryByTestId('admin-history-rebuild-polling')).not.toBeInTheDocument());
    expect(screen.getByTestId('admin-history-rebuild-status')).toHaveTextContent('Completata');
  });

  it('a failed start shows the error and does not poll', async () => {
    mocked.start.mockRejectedValue(new ApiRequestError({ message: 'Admin access required', status: 403, code: 'forbidden' }));
    renderCard();
    await screen.findByTestId('admin-history-rebuild-trigger');
    const calls = mocked.status.mock.calls.length;

    fireEvent.click(screen.getByRole('button', { name: 'Riscarica 2000 giorni' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Riscarica' }));

    expect(await screen.findByText('Admin access required')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await sleep(40);
    expect(mocked.status.mock.calls.length).toBe(calls);
    expect(screen.queryByTestId('admin-history-rebuild-polling')).not.toBeInTheDocument();
  });

  it('follows a run already in progress at load and stops polling on unmount', async () => {
    currentStatus = RUNNING;
    const view = renderCard();

    await screen.findByTestId('admin-history-rebuild-polling');
    await waitFor(() => expect(mocked.status.mock.calls.length).toBeGreaterThanOrEqual(3));
    view.unmount();
    const calls = mocked.status.mock.calls.length;
    await sleep(60);
    expect(mocked.status.mock.calls.length).toBe(calls);
    expect(mocked.start).not.toHaveBeenCalled();
  });
});
