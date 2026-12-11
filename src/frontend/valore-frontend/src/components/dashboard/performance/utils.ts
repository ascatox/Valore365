import { formatNum, isZeroAtPrecision } from '../formatters';

export type PeriodKey = '1m' | '3m' | '6m' | 'ytd' | '1y' | '3y' | 'all';
export type RollingWindowKey = '12' | '36';

export const PERIOD_OPTIONS: Array<{ label: string; value: PeriodKey }> = [
  { label: '1M', value: '1m' },
  { label: '3M', value: '3m' },
  { label: '6M', value: '6m' },
  { label: 'YTD', value: 'ytd' },
  { label: '1Y', value: '1y' },
  { label: '3Y', value: '3y' },
  { label: 'ALL', value: 'all' },
];

export const ROLLING_WINDOW_OPTIONS: Array<{ label: string; value: RollingWindowKey }> = [
  { label: '12M', value: '12' },
  { label: '36M', value: '36' },
];

export const MONTH_LABELS = ['Gen', 'Feb', 'Mar', 'Apr', 'Mag', 'Giu', 'Lug', 'Ago', 'Set', 'Ott', 'Nov', 'Dic'];

export function kpiColor(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'var(--mantine-color-dimmed)';
  // Values displayed as 0,00 (0, -0, -0.004...) are neither a gain nor a loss.
  if (isZeroAtPrecision(value)) return 'var(--mantine-color-text)';
  return value > 0 ? 'var(--mantine-color-green-7)' : 'var(--mantine-color-red-7)';
}

/**
 * Day counts of the fixed-length periods. They mirror `_PERIOD_TO_DAYS` /
 * `PerformanceService._resolve_period_range` in
 * src/backend/app/services/performance_service.py: the backend resolves every
 * period as a fixed number of days back from today (not calendar months or
 * years), `ytd` as 1 January of the current year and `all` as inception.
 * Keep them in sync, or the charts cover a different window than the KPIs.
 */
export const PERIOD_DAYS: Record<Exclude<PeriodKey, 'ytd' | 'all'>, number> = {
  '1m': 30,
  '3m': 90,
  '6m': 180,
  '1y': 365,
  '3y': 1095,
};

const pad2 = (value: number) => String(value).padStart(2, '0');

/** YYYY-MM-DD of `date` in the local calendar (toISOString would shift it to UTC). */
export function toLocalIsoDate(date: Date): string {
  return `${String(date.getFullYear()).padStart(4, '0')}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

/**
 * Start date (YYYY-MM-DD) sent to the timeseries endpoints for `period`, the
 * same window the performance summary uses (see `_resolve_period_range`);
 * `undefined` for `all` (from inception). `today` is injectable for tests.
 */
export function periodToStartDate(period: PeriodKey, today: Date = new Date()): string | undefined {
  if (period === 'all') return undefined;
  if (period === 'ytd') return toLocalIsoDate(new Date(today.getFullYear(), 0, 1));
  const days = PERIOD_DAYS[period];
  if (days == null) return undefined;
  // Local calendar arithmetic: the Date constructor normalises day underflow
  // across months/years and is not affected by DST changes.
  return toLocalIsoDate(new Date(today.getFullYear(), today.getMonth(), today.getDate() - days));
}

const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})/;

/** Calendar day number (days since epoch) of a YYYY-MM-DD string, or null. */
function isoDayNumber(isoDate: string): number | null {
  const match = ISO_DATE_RE.exec(isoDate);
  if (!match) return null;
  const time = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return Number.isNaN(time) ? null : Math.round(time / 86_400_000);
}

/**
 * From one year on the same dd/MM can appear twice on the axis (e.g. 11/12 at
 * both ends of a 1Y chart), so the labels need the year.
 */
const CHART_YEAR_LABEL_MIN_SPAN_DAYS = 365;

/** Whether the dates (YYYY-MM-DD) span at least a year, so chart labels need the year. */
export function chartDatesNeedYear(isoDates: readonly string[]): boolean {
  let min = Infinity;
  let max = -Infinity;
  for (const isoDate of isoDates) {
    const day = isoDayNumber(isoDate);
    if (day == null) continue;
    if (day < min) min = day;
    if (day > max) max = day;
  }
  return Number.isFinite(min) && max - min >= CHART_YEAR_LABEL_MIN_SPAN_DAYS;
}

/**
 * Chart label for a backend date (YYYY-MM-DD): dd/MM, or dd/MM/yy when
 * `withYear` (long ranges, see `chartDatesNeedYear`). The calendar date is
 * read as is, without a timezone shift.
 */
export function formatChartDate(isoDate: string, withYear = false): string {
  const match = ISO_DATE_RE.exec(isoDate);
  if (match) {
    const [, year, month, day] = match;
    return withYear ? `${day}/${month}/${year.slice(-2)}` : `${day}/${month}`;
  }
  const dt = new Date(isoDate);
  if (Number.isNaN(dt.getTime())) return isoDate;
  return dt.toLocaleDateString('it-IT', withYear
    ? { day: '2-digit', month: '2-digit', year: '2-digit' }
    : { day: '2-digit', month: '2-digit' });
}

export function formatYearMonth(value: string): string {
  const [year, month] = value.split('-');
  const monthIndex = Number(month) - 1;
  if (!Number.isFinite(monthIndex) || monthIndex < 0 || monthIndex > 11) return value;
  return `${MONTH_LABELS[monthIndex]} ${year.slice(-2)}`;
}

export function formatPctPlain(value: number, decimals = 2): string {
  return `${formatNum(value, decimals)}%`;
}

export function heatmapCellColors(value: number | null, isDark: boolean) {
  if (value == null || !Number.isFinite(value)) {
    return {
      background: isDark ? 'rgba(255,255,255,0.03)' : '#f8fafc',
      color: 'var(--mantine-color-dimmed)',
      border: isDark ? '1px solid rgba(255,255,255,0.05)' : '1px solid rgba(15,23,42,0.06)',
    };
  }

  if (isZeroAtPrecision(value)) {
    return {
      background: isDark ? 'rgba(255,255,255,0.06)' : '#f1f5f9',
      color: 'var(--mantine-color-text)',
      border: isDark ? '1px solid rgba(255,255,255,0.08)' : '1px solid rgba(15,23,42,0.08)',
    };
  }

  const intensity = Math.min(Math.abs(value) / 12, 1);
  if (value > 0) {
    return {
      background: `rgba(34, 197, 94, ${0.16 + intensity * 0.28})`,
      color: isDark ? '#dcfce7' : '#166534',
      border: '1px solid rgba(34,197,94,0.22)',
    };
  }

  return {
    background: `rgba(239, 68, 68, ${0.16 + intensity * 0.28})`,
    color: isDark ? '#fee2e2' : '#991b1b',
    border: '1px solid rgba(239,68,68,0.22)',
  };
}
