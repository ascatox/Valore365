import { useMemo, useState } from 'react';
import { Paper, Stack, Text } from '@mantine/core';
import {
  useGainTimeseries,
  useHallOfFame,
  useMonthlyReturns,
  useMWRTimeseries,
  usePerformanceSummary,
  usePortfolioDrawdown,
  usePortfolioSummary,
  useRollingWindows,
  useTWRTimeseries,
  useYearlyReturns,
} from '../hooks/queries';
import { formatPct, getVariationColor } from '../formatters';
import { PerformanceChart } from '../summary/PerformanceChart';
import { PerformanceKpiSummary } from '../performance/PerformanceKpiSummary';
import { GainTwrChart } from '../performance/GainTwrChart';
import { MonthlyReturnsHeatmap } from '../performance/MonthlyReturnsHeatmap';
import { YearlyReturnsTable } from '../performance/YearlyReturnsTable';
import { DrawdownSection } from '../performance/DrawdownSection';
import { RollingWindowsSection } from '../performance/RollingWindowsSection';
import { HallOfFameSection } from '../performance/HallOfFameSection';
import { chartDatesNeedYear, formatChartDate, formatYearMonth, periodToStartDate } from '../performance/utils';
import type { PeriodKey, RollingWindowKey } from '../performance/utils';
import { useChartColors } from '../chartColors';
import { type PortfolioScopeInput } from '../../../scope/portfolioScope';

interface PerformanceMetricsProps {
  /** Portfolio or aggregate scope: every performance endpoint has an aggregate route. */
  scope: PortfolioScopeInput;
}

export function PerformanceMetrics({ scope }: PerformanceMetricsProps) {
  const [period, setPeriod] = useState<PeriodKey>('1y');
  const [rollingWindow, setRollingWindow] = useState<RollingWindowKey>('12');
  // Same window as the summary (fixed day counts, see periodToStartDate). The
  // summary's own start_date is not known yet when these requests start.
  const startDate = periodToStartDate(period);

  const { data: portfolioSummary } = usePortfolioSummary(scope);
  const { data: summary, isLoading: summaryLoading, error: summaryError } = usePerformanceSummary(scope, period);
  const { data: twrPoints = [], isLoading: twrLoading } = useTWRTimeseries(scope, startDate);
  const { data: gainPoints = [], isLoading: gainLoading } = useGainTimeseries(scope, startDate);
  const { data: mwrPoints = [], isLoading: mwrLoading } = useMWRTimeseries(scope, startDate);
  const { data: monthlyReturns, isLoading: monthlyLoading } = useMonthlyReturns(scope, startDate);
  const { data: yearly, isLoading: yearlyLoading } = useYearlyReturns(scope);
  const { data: drawdown, isLoading: drawdownLoading } = usePortfolioDrawdown(scope, startDate);
  const { data: rolling, isLoading: rollingLoading } = useRollingWindows(scope, Number(rollingWindow), 2, startDate);
  const { data: hallOfFame, isLoading: hallLoading } = useHallOfFame(scope, 5, startDate);

  const chartsLoading = twrLoading || gainLoading || mwrLoading;
  const error = summaryError instanceof Error ? summaryError.message : null;
  const currency = portfolioSummary?.base_currency ?? 'EUR';

  const dualChartData = useMemo(() => {
    const withYear = chartDatesNeedYear([...gainPoints, ...twrPoints].map((p) => p.date));
    const dateMap = new Map<string, { date: string; gain?: number; twr?: number }>();
    for (const p of gainPoints) {
      const entry = dateMap.get(p.date) ?? { date: formatChartDate(p.date, withYear) };
      entry.gain = p.absolute_gain;
      dateMap.set(p.date, entry);
    }
    for (const p of twrPoints) {
      const entry = dateMap.get(p.date) ?? { date: formatChartDate(p.date, withYear) };
      entry.twr = p.cumulative_twr_pct;
      dateMap.set(p.date, entry);
    }
    return Array.from(dateMap.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([, value]) => value);
  }, [gainPoints, twrPoints]);

  const lastGain = gainPoints.length ? gainPoints[gainPoints.length - 1].absolute_gain : null;
  const lastTwr = twrPoints.length ? twrPoints[twrPoints.length - 1].cumulative_twr_pct : null;

  const mwrChartData = useMemo(() => {
    const points = mwrPoints.filter((p) => p.cumulative_mwr_pct != null);
    const withYear = chartDatesNeedYear(points.map((p) => p.date));
    return points.map((p) => ({
      rawDate: p.date, date: formatChartDate(p.date, withYear), value: p.cumulative_mwr_pct as number,
    }));
  }, [mwrPoints]);

  const monthlyMatrix = useMemo(() => {
    const cells = monthlyReturns?.cells ?? [];
    // The yearly column comes from the whole-history yearly endpoint, not
    // monthlyReturns.yearly_returns: that one is scoped to the selected
    // period's window (e.g. from Sep 12th under "1y"), while this table's
    // "Anno" column must show the return of the full calendar year.
    const yearlyMap = new Map((yearly?.rows ?? []).map((row) => [row.year, row.twr_pct]));
    const rowsMap = new Map<number, Record<number, number>>();
    for (const cell of cells) {
      const yearRow = rowsMap.get(cell.year) ?? {};
      yearRow[cell.month] = cell.return_pct;
      rowsMap.set(cell.year, yearRow);
    }
    return Array.from(rowsMap.entries())
      .sort((a, b) => b[0] - a[0])
      .map(([year, months]) => ({ year, months, yearReturn: yearlyMap.get(year) ?? null }));
  }, [monthlyReturns, yearly]);

  const drawdownChartData = useMemo(() => {
    const points = drawdown?.points ?? [];
    const withYear = chartDatesNeedYear(points.map((point) => point.date));
    return points.map((point) => ({
      rawDate: point.date, date: formatChartDate(point.date, withYear), value: point.drawdown_pct,
    }));
  }, [drawdown]);

  const rollingCagrData = useMemo(
    () => (rolling?.points ?? []).filter((p) => p.cagr_pct != null)
      .map((p) => ({ rawDate: p.date, date: formatYearMonth(p.date), value: p.cagr_pct as number })),
    [rolling],
  );

  const rollingVolData = useMemo(
    () => (rolling?.points ?? []).filter((p) => p.volatility_pct != null)
      .map((p) => ({ rawDate: p.date, date: formatYearMonth(p.date), value: p.volatility_pct as number })),
    [rolling],
  );

  const rollingSharpeData = useMemo(
    () => (rolling?.points ?? []).filter((p) => p.sharpe_ratio != null)
      .map((p) => ({ rawDate: p.date, date: formatYearMonth(p.date), value: p.sharpe_ratio as number })),
    [rolling],
  );

  const rollingLatest = rolling?.points.length ? rolling.points[rolling.points.length - 1] : null;

  // The badge shows the series' final point, as the TWR one does: when that
  // point is null the MWR is not computable at the end of the period (N/D,
  // like the KPI), not the last earlier value that happened to be computable.
  const lastMwr = mwrPoints.length ? mwrPoints[mwrPoints.length - 1].cumulative_mwr_pct : null;

  const mwrStats = useMemo(() => {
    if (!mwrPoints.length) return undefined;
    if (lastMwr == null) return [{ label: 'MWR', value: 'N/D', color: 'gray' }];
    return [{ label: 'MWR', value: formatPct(lastMwr), color: getVariationColor(lastMwr) }];
  }, [mwrPoints.length, lastMwr]);

  const chartColors = useChartColors();
  const mwrColor = lastMwr != null ? chartColors.signed(lastMwr) : chartColors.primary;

  return (
    <Stack gap="md">
      <PerformanceKpiSummary
        summary={summary}
        loading={summaryLoading}
        error={error}
        currency={currency}
        period={period}
        onPeriodChange={setPeriod}
      />

      <GainTwrChart
        data={dualChartData}
        loading={chartsLoading}
        currency={currency}
        lastGain={lastGain}
        lastTwr={lastTwr}
      />

      <PerformanceChart
        title="Rendimento MWR (%)"
        data={mwrChartData}
        gradientId="mwrPerformanceGradient"
        color={mwrColor}
        stats={mwrStats}
        loading={chartsLoading}
        emptyMessage="Nessun dato MWR disponibile"
        subtitle="Money-Weighted Return ponderato sui flussi di cassa."
        tooltipContent={({ active, payload, label }: any) => {
          if (!active || !payload?.length) return null;
          const pct = Number(payload[0]?.value ?? 0);
          if (!Number.isFinite(pct)) return null;
          return (
            <Paper withBorder p="xs" radius="sm" shadow="xs">
              <Text size="xs" c="dimmed">{label}</Text>
              <Text size="sm" fw={600} c={getVariationColor(pct)}>{formatPct(pct)}</Text>
            </Paper>
          );
        }}
      />

      <YearlyReturnsTable data={yearly} loading={yearlyLoading} />

      <MonthlyReturnsHeatmap
        matrix={monthlyMatrix}
        loading={monthlyLoading}
        startDate={monthlyReturns?.start_date}
        endDate={monthlyReturns?.end_date}
      />

      <DrawdownSection
        drawdown={drawdown}
        chartData={drawdownChartData}
        loading={drawdownLoading}
        currency={currency}
      />

      <RollingWindowsSection
        rollingWindow={rollingWindow}
        onRollingWindowChange={setRollingWindow}
        cagrData={rollingCagrData}
        volData={rollingVolData}
        sharpeData={rollingSharpeData}
        latest={rollingLatest}
        loading={rollingLoading}
      />

      <HallOfFameSection hallOfFame={hallOfFame} loading={hallLoading} />
    </Stack>
  );
}
