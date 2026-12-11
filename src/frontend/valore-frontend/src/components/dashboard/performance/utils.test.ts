import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import {
  chartDatesNeedYear,
  formatChartDate,
  heatmapCellColors,
  kpiColor,
  periodToStartDate,
  toLocalIsoDate,
} from './utils';

// Italy is east of UTC: a local midnight is the previous day in UTC, which is
// how toISOString() used to move every start date one day back.
const originalTz = process.env.TZ;
beforeAll(() => {
  process.env.TZ = 'Europe/Rome';
});
afterAll(() => {
  if (originalTz === undefined) delete process.env.TZ;
  else process.env.TZ = originalTz;
});

describe('periodToStartDate', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('runs with the timezone forced east of UTC', () => {
    expect(new Date(2026, 0, 1).getTimezoneOffset()).toBe(-60);
  });

  it('uses the local calendar date, not the UTC one (YTD is 1 January, not 31 December)', () => {
    const today = new Date(2026, 11, 11, 0, 30); // 00:30 in Rome = 23:30 UTC of the 10th
    expect(periodToStartDate('ytd', today)).toBe('2026-01-01');
    expect(periodToStartDate('1m', today)).toBe('2026-11-11');
  });

  it('mirrors the backend fixed day counts (_resolve_period_range)', () => {
    const today = new Date(2026, 11, 11, 12, 0);
    expect(periodToStartDate('1m', today)).toBe('2026-11-11'); // 30 days
    expect(periodToStartDate('3m', today)).toBe('2026-09-12'); // 90 days
    expect(periodToStartDate('6m', today)).toBe('2026-06-14'); // 180 days
    expect(periodToStartDate('1y', today)).toBe('2025-12-11'); // 365 days
    expect(periodToStartDate('3y', today)).toBe('2023-12-12'); // 1095 days (2024 is a leap year)
    expect(periodToStartDate('all', today)).toBeUndefined();
  });

  it('is not shifted by daylight saving time changes', () => {
    // 2026-04-05: the 30 days back cross the switch to CEST on 29 March.
    const today = new Date(2026, 3, 5, 0, 15);
    expect(periodToStartDate('1m', today)).toBe('2026-03-06');
  });

  it('defaults to the current date', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2027, 0, 1, 0, 5)); // just after midnight on New Year in Rome
    expect(periodToStartDate('ytd')).toBe('2027-01-01');
  });
});

describe('toLocalIsoDate', () => {
  it('formats the local date parts', () => {
    expect(toLocalIsoDate(new Date(2026, 0, 1, 0, 0))).toBe('2026-01-01');
    expect(toLocalIsoDate(new Date(2026, 8, 5, 23, 59))).toBe('2026-09-05');
  });
});

describe('chart date labels', () => {
  it('keeps dd/MM for ranges shorter than a year', () => {
    expect(chartDatesNeedYear(['2026-06-14', '2026-12-11'])).toBe(false);
    expect(chartDatesNeedYear(['2026-01-01', '2026-12-31'])).toBe(false);
    expect(formatChartDate('2026-12-11')).toBe('11/12');
  });

  it('adds the year from one year on', () => {
    expect(chartDatesNeedYear(['2025-12-11', '2026-12-11'])).toBe(true);
    expect(chartDatesNeedYear(['2026-12-11', '2023-12-12', '2025-01-01'])).toBe(true);
    expect(formatChartDate('2023-12-12', true)).toBe('12/12/23');
  });

  it('handles empty or invalid input', () => {
    expect(chartDatesNeedYear([])).toBe(false);
    expect(chartDatesNeedYear(['n/a'])).toBe(false);
    expect(formatChartDate('n/a')).toBe('n/a');
  });

  it('does not shift the calendar date with the timezone', () => {
    process.env.TZ = 'America/New_York';
    try {
      expect(formatChartDate('2026-01-01')).toBe('01/01');
    } finally {
      process.env.TZ = 'Europe/Rome';
    }
  });
});

describe('sign-based colours', () => {
  it('kpiColor is neutral for values displayed as zero', () => {
    expect(kpiColor(0)).toBe('var(--mantine-color-text)');
    expect(kpiColor(-0)).toBe('var(--mantine-color-text)');
    expect(kpiColor(-0.004)).toBe('var(--mantine-color-text)');
    expect(kpiColor(0.004)).toBe('var(--mantine-color-text)');
    expect(kpiColor(-0.006)).toBe('var(--mantine-color-red-7)');
    expect(kpiColor(0.006)).toBe('var(--mantine-color-green-7)');
    expect(kpiColor(null)).toBe('var(--mantine-color-dimmed)');
  });

  it('heatmap cells for values displayed as zero are neither green nor red', () => {
    for (const value of [0, -0, -0.004]) {
      const colors = heatmapCellColors(value, false);
      expect(colors.background).not.toMatch(/34, 197, 94|239, 68, 68/);
    }
    expect(heatmapCellColors(-0.5, false).background).toMatch(/239, 68, 68/);
    expect(heatmapCellColors(0.5, false).background).toMatch(/34, 197, 94/);
  });
});
