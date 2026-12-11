import { Alert, Card, Group, Loader, SegmentedControl, SimpleGrid, Text, Tooltip } from '@mantine/core';
import { IconAlertTriangle } from '@tabler/icons-react';
import type { PerformanceSummary } from '../../../services/api/types';
import { formatMoney, formatPct } from '../formatters';
import { kpiColor, PERIOD_OPTIONS } from './utils';
import type { PeriodKey } from './utils';
import { NdTooltip } from './NdTooltip';

interface PerformanceKpiSummaryProps {
  summary: PerformanceSummary | null | undefined;
  loading: boolean;
  error: string | null;
  currency: string;
  period: PeriodKey;
  onPeriodChange: (period: PeriodKey) => void;
}

/**
 * Annual rate under a period return. The backend sends it only for periods of
 * at least one year, where the period figure (e.g. 3Y or ALL) must not be read
 * as an annual one.
 */
function AnnualizedLine({ value }: { value: number | null | undefined }) {
  if (value == null || !Number.isFinite(value)) return null;
  return (
    <Text size="xs" c="dimmed">
      annualizzato {formatPct(value)}
    </Text>
  );
}

export function PerformanceKpiSummary({ summary, loading, error, currency, period, onPeriodChange }: PerformanceKpiSummaryProps) {
  const twr = summary?.twr;
  const mwr = summary?.mwr;

  return (
    <Card withBorder radius="md" p="md" shadow="sm">
      <Group justify="space-between" mb="sm" wrap="wrap" gap="xs">
        <Text fw={600}>Performance</Text>
        <SegmentedControl
          size="xs"
          value={period}
          onChange={(value) => onPeriodChange((value as PeriodKey) ?? '1y')}
          data={PERIOD_OPTIONS}
        />
      </Group>

      {error && <Alert color="red" mb="sm">{error}</Alert>}

      {loading && (
        <Group mb="sm" gap="xs">
          <Loader size="sm" />
          <Text size="sm" c="dimmed">Calcolo metriche in corso...</Text>
        </Group>
      )}

      <SimpleGrid cols={{ base: 2, md: 3 }} spacing="sm">
        <Card withBorder radius="md" p="sm">
          <Text size="sm" c="dimmed">Netto Investito</Text>
          <Text fw={700}>{summary ? formatMoney(summary.net_invested, currency) : (
            <NdTooltip label="Dati insufficienti per calcolare il netto investito">N/D</NdTooltip>
          )}</Text>
        </Card>

        <Card withBorder radius="md" p="sm">
          <Text size="sm" c="dimmed">Versato</Text>
          <Text fw={700}>{summary ? formatMoney(summary.total_deposits, currency) : (
            <NdTooltip label="Nessun deposito registrato nel periodo selezionato">N/D</NdTooltip>
          )}</Text>
        </Card>

        <Card withBorder radius="md" p="sm">
          <Text size="sm" c="dimmed">Prelevato</Text>
          <Text fw={700}>{summary ? formatMoney(summary.total_withdrawals, currency) : (
            <NdTooltip label="Nessun prelievo registrato nel periodo selezionato">N/D</NdTooltip>
          )}</Text>
        </Card>

        <Card withBorder radius="md" p="sm">
          <Text size="sm" c="dimmed">Guadagno Assoluto</Text>
          {summary?.absolute_gain != null ? (
            <Text fw={700} style={{ color: kpiColor(summary.absolute_gain) }}>
              {formatMoney(summary.absolute_gain, currency)}
            </Text>
          ) : (
            <NdTooltip label="Valore iniziale del periodo non disponibile (quotazioni assenti): il guadagno non è calcolabile">N/D</NdTooltip>
          )}
        </Card>

        <Card withBorder radius="md" p="sm">
          <Tooltip label="Time-Weighted Return — rendimento del portafoglio nel periodo, al netto dei flussi di cassa" multiline w={280} withArrow>
            <Text size="sm" c="dimmed" style={{ cursor: 'help' }}>TWR</Text>
          </Tooltip>
          {twr?.twr_pct != null ? (
            <>
              <Text fw={700} style={{ color: kpiColor(twr.twr_pct) }}>
                {formatPct(twr.twr_pct)}
              </Text>
              <AnnualizedLine value={twr.twr_annualized_pct} />
            </>
          ) : (
            <NdTooltip label="Dati insufficienti o assenza di prezzi giornalieri per il calcolo del Time-Weighted Return">N/D</NdTooltip>
          )}
        </Card>

        <Card withBorder radius="md" p="sm">
          <Tooltip label="Money-Weighted Return — rendimento del periodo ponderato per i flussi di cassa dell'investitore, confrontabile con il TWR" multiline w={280} withArrow>
            <Text size="sm" c="dimmed" style={{ cursor: 'help' }}>MWR</Text>
          </Tooltip>
          {mwr?.mwr_pct != null ? (
            <>
              <Group gap={4} wrap="nowrap" align="center">
                <Text fw={700} style={{ color: kpiColor(mwr.mwr_pct) }}>
                  {formatPct(mwr.mwr_pct)}
                </Text>
                {mwr.multiple_roots && (
                  <Tooltip label="IRR ambiguo: più soluzioni possibili. Il valore mostrato è una di esse." multiline w={240} withArrow>
                    <IconAlertTriangle
                      size={14}
                      color="var(--mantine-color-orange-6)"
                      aria-label="IRR ambiguo: più soluzioni possibili"
                      style={{ cursor: 'help', flexShrink: 0 }}
                    />
                  </Tooltip>
                )}
              </Group>
              <AnnualizedLine value={mwr.mwr_annualized_pct} />
            </>
          ) : (
            <NdTooltip label="Money-Weighted Return non calcolabile per il periodo: mancano valorizzazioni del portafoglio o flussi di cassa, oppure l'IRR non ha soluzione">N/D</NdTooltip>
          )}
        </Card>
      </SimpleGrid>
    </Card>
  );
}
