import { MantineProvider } from '@mantine/core';
import { fireEvent, render, screen } from '@testing-library/react';
import { vi } from 'vitest';
import type { MarketCalendarEvent, MarketCalendarResponse, MarketClosure } from '../../../services/api';
import { MarketCalendarView } from './MarketCalendarCard';

const baseEvent: MarketCalendarEvent = {
  id: 'event',
  category: 'macro',
  importance: 'medium',
  title: 'Evento',
  description: null,
  day: '2026-10-28',
  starts_at: null,
  time_hint: null,
  region: null,
  tags: [],
  symbol: null,
  company: null,
  market_cap: null,
  eps_estimate: null,
  eps_actual: null,
  source_name: null,
  period: null,
  expected: null,
  previous: null,
  actual: null,
};

const event = (overrides: Partial<MarketCalendarEvent>): MarketCalendarEvent => ({ ...baseEvent, ...overrides });

const fed = event({
  id: 'fed-2026-10-28',
  category: 'central_bank',
  importance: 'high',
  title: 'Fed: decisione sui tassi',
  starts_at: '2026-10-28T18:00:00Z',
  region: 'US',
});
const microsoft = event({
  id: 'earnings-MSFT-2026-10-28',
  category: 'earnings',
  importance: 'high',
  title: 'Trimestrale Microsoft',
  starts_at: '2026-10-28T20:05:00Z',
  time_hint: 'Dopo la chiusura USA',
  region: 'US',
  tags: ['Big Tech'],
  symbol: 'MSFT',
  market_cap: 3.5e12,
  eps_estimate: 3.9,
});
const mediumEarnings = Array.from({ length: 6 }, (_, i) =>
  event({ id: `earnings-X${i}`, category: 'earnings', title: `Trimestrale Azienda ${i}`, symbol: `X${i}` }),
);

const data: MarketCalendarResponse = {
  start_date: '2026-10-26',
  end_date: '2026-10-28',
  timezone: 'Europe/Rome',
  generated_at: '2026-10-25T10:00:00Z',
  warnings: ['Calendario dei dati macroeconomici momentaneamente non disponibile.'],
  days: [
    { day: '2026-10-26', events: [] },
    { day: '2026-10-27', events: [] },
    { day: '2026-10-28', events: [fed, microsoft, ...mediumEarnings] },
  ],
};

function renderView(onSymbolClick = vi.fn(), view: MarketCalendarResponse = data) {
  render(
    <MantineProvider>
      <MarketCalendarView data={view} today="2026-10-26" onSymbolClick={onSymbolClick} />
    </MantineProvider>,
  );
  return { onSymbolClick };
}

describe('MarketCalendarView', () => {
  it('shows days, highlights in Italian time and provider warnings', () => {
    renderView();
    expect(screen.getByText('Lunedì 26 ottobre')).toBeInTheDocument();
    expect(screen.getByText('Oggi')).toBeInTheDocument();
    expect(screen.getAllByText('Nessun evento di rilievo in calendario.')).toHaveLength(2);
    // 18:00 UTC is 19:00 in Rome after the switch to CET.
    expect(screen.getByText('ore 19:00 · USA')).toBeInTheDocument();
    expect(screen.getByText('Dopo la chiusura USA · USA · MSFT')).toBeInTheDocument();
    expect(screen.getByText('Cap. 3.500 mld $ · EPS atteso 3,9')).toBeInTheDocument();
    expect(screen.getByText("Da tenere d'occhio")).toBeInTheDocument();
    expect(screen.getByText('Calendario dei dati macroeconomici momentaneamente non disponibile.')).toBeInTheDocument();
  });

  it('collapses the medium-impact tail of a busy day', () => {
    renderView();
    expect(screen.queryByText('Trimestrale Azienda 5')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Mostra altri 2'));
    expect(screen.getByText('Trimestrale Azienda 5')).toBeInTheDocument();
    expect(screen.getByText('Mostra meno')).toBeInTheDocument();
  });

  it('opens the symbol details for an earnings event', () => {
    const { onSymbolClick } = renderView();
    fireEvent.click(screen.getByLabelText('Dettagli MSFT'));
    expect(onSymbolClick).toHaveBeenCalledWith('MSFT');
  });

  const withClosures = (closures: (MarketClosure[] | null)[]): MarketCalendarResponse => ({
    ...data,
    warnings: [],
    days: closures.map((c, i) => ({ day: `2026-12-${24 + i}`, events: [], closures: c })),
  });

  it('lists closed exchanges and early closes in Italian time', () => {
    renderView(
      undefined,
      withClosures([
        [
          { market: 'Borsa Italiana', city: 'Milano', status: 'closed', reason: 'Vigilia di Natale', closes_at: null },
          {
            market: 'NYSE e Nasdaq',
            city: 'New York',
            status: 'early_close',
            reason: 'Vigilia di Natale',
            closes_at: '2026-12-24T18:00:00Z',
          },
          { market: 'Euronext', city: 'Parigi e Amsterdam', status: 'early_close', reason: 'Vigilia di Natale', closes_at: null },
        ],
        [],
      ]),
    );
    expect(screen.getByText('Chiusure di Borsa')).toBeInTheDocument();
    expect(screen.getByText(/^Borsa Italiana \(Milano\)/)).toHaveTextContent(
      'Borsa Italiana (Milano): chiusa · Vigilia di Natale',
    );
    // 18:00 UTC is 19:00 in Rome.
    expect(screen.getByText('chiude alle 19:00')).toBeInTheDocument();
    expect(screen.getByText('mezza giornata')).toBeInTheDocument();
    // The day column names full closures only.
    expect(screen.getByText('Borse chiuse: Borsa Italiana')).toBeInTheDocument();
  });

  it('says when no exchange closes in the window', () => {
    renderView(undefined, withClosures([[], [], []]));
    expect(screen.getByText('Nessuna chiusura di Borsa nei prossimi 3 giorni.')).toBeInTheDocument();
  });

  it('claims nothing about closures when they are unknown', () => {
    renderView(undefined, withClosures([[], null]));
    expect(screen.queryByText('Chiusure di Borsa')).not.toBeInTheDocument();
  });

  it('hides closures when the backend does not send them', () => {
    renderView();
    expect(screen.queryByText('Chiusure di Borsa')).not.toBeInTheDocument();
  });
});
