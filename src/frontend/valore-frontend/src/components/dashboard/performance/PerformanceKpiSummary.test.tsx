import { MantineProvider } from '@mantine/core';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { PerformanceSummary } from '../../../services/api/types';
import { PerformanceKpiSummary } from './PerformanceKpiSummary';

// SegmentedControl measures itself; jsdom has no ResizeObserver.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
vi.stubGlobal('ResizeObserver', ResizeObserverStub);

const baseSummary: PerformanceSummary = {
  period: '3y',
  period_label: '3 anni',
  start_date: '2023-12-12',
  end_date: '2026-12-11',
  period_days: 1095,
  twr: {
    twr_pct: 25.5,
    twr_annualized_pct: 7.84,
    period_days: 1095,
    start_date: '2023-12-12',
    end_date: '2026-12-11',
  },
  mwr: {
    mwr_pct: 21.2,
    mwr_annualized_pct: 6.63,
    period_days: 1095,
    start_date: '2023-12-12',
    end_date: '2026-12-11',
    converged: true,
    multiple_roots: false,
  },
  total_deposits: 10000,
  total_withdrawals: 0,
  net_invested: 10000,
  initial_value: 0,
  current_value: 12500,
  absolute_gain: 2500,
  implicit_contributions: 0,
};

function renderSummary(summary: PerformanceSummary | undefined) {
  return render(
    <MantineProvider>
      <PerformanceKpiSummary
        summary={summary}
        loading={false}
        error={null}
        currency="EUR"
        period="3y"
        onPeriodChange={() => {}}
      />
    </MantineProvider>,
  );
}

describe('PerformanceKpiSummary', () => {
  it('shows the annualized rate under multi-year period returns', () => {
    renderSummary(baseSummary);
    expect(screen.getByText('+25,50%')).toBeInTheDocument();
    expect(screen.getByText('annualizzato +7,84%')).toBeInTheDocument();
    expect(screen.getByText('+21,20%')).toBeInTheDocument();
    expect(screen.getByText('annualizzato +6,63%')).toBeInTheDocument();
    expect(screen.queryByLabelText('IRR ambiguo: più soluzioni possibili')).not.toBeInTheDocument();
  });

  it('omits the annualized line for periods shorter than a year', () => {
    renderSummary({
      ...baseSummary,
      twr: { ...baseSummary.twr, twr_annualized_pct: null },
      mwr: { ...baseSummary.mwr, mwr_annualized_pct: null },
    });
    expect(screen.queryByText(/annualizzato/)).not.toBeInTheDocument();
  });

  it('flags an ambiguous IRR', () => {
    renderSummary({ ...baseSummary, mwr: { ...baseSummary.mwr, multiple_roots: true } });
    expect(screen.getByLabelText('IRR ambiguo: più soluzioni possibili')).toBeInTheDocument();
  });

  it('shows N/D when the MWR is not computable', () => {
    renderSummary({
      ...baseSummary,
      mwr: { ...baseSummary.mwr, mwr_pct: null, mwr_annualized_pct: null, converged: false },
    });
    expect(screen.getByText('N/D')).toBeInTheDocument();
    expect(screen.queryByText('annualizzato +6,63%')).not.toBeInTheDocument();
  });
});
