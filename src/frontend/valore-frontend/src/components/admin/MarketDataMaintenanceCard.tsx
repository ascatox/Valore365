import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Badge, Button, Card, Collapse, Divider, Group, Loader, Modal, Paper, Stack, Table, Text, ThemeIcon } from '@mantine/core';
import { IconChevronDown, IconCurrencyEuro, IconDatabase, IconHistory } from '@tabler/icons-react';
import { ApiRequestError } from '../../services/api/client';
import {
  REBUILD_HISTORY_DAYS,
  applyQuoteCurrencyRealignment,
  getMarketDataRebuildStatus,
  getQuoteCurrencyPreview,
  isMarketDataSyncRunning,
  startMarketDataRebuild,
  type MarketDataSyncRun,
  type MarketDataSyncStatus,
  type MarketDataSyncStep,
  type QuoteCurrencyApplyResult,
  type QuoteCurrencyPreview,
} from '../../services/api/adminMaintenance';

// Manutenzione dei dati di mercato (TASK-41 / TASK-100): azioni una tantum dell'amministratore
// al posto degli script sul server. Ogni scrittura passa da una conferma esplicita.

const DEFAULT_POLL_INTERVAL_MS = 5000;

const errorMessage = (err: unknown, fallback: string) => (err instanceof Error && err.message ? err.message : fallback);

const formatCount = (value: number | null | undefined) => (value ?? 0).toLocaleString('it-IT');

const plural = (count: number, one: string, many: string) => (count === 1 ? `1 ${one}` : `${formatCount(count)} ${many}`);

const applyLabel = (count: number) => (count === 1 ? 'Applica 1 modifica' : `Applica ${formatCount(count)} modifiche`);

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('it-IT', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/** Tiene traccia del montaggio: nessun setState dopo lo smontaggio. */
function useMountedRef() {
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  return mounted;
}

// --- Valuta di quotazione degli asset --------------------------------------------------------

function ApplyResultView({ result, symbols }: { result: QuoteCurrencyApplyResult; symbols: Map<number, string> }) {
  const warn = result.fx_pairs_failed.length > 0 || result.not_applied.length > 0;
  const fxLine = result.fx_pairs_requested.length === 0
    ? 'Nessuna nuova coppia di cambi da scaricare.'
    : `Cambi scaricati (${result.fx_days} giorni): ${result.fx_pairs_updated.join(', ') || 'nessuno'}`;
  return (
    <Alert color={warn ? 'orange' : 'teal'} variant="light" title="Modifiche applicate" data-testid="admin-quote-currency-result">
      <Stack gap={4}>
        <Text size="sm">
          {`${plural(result.applied_count, 'valuta aggiornata', 'valute aggiornate')} su ${formatCount(result.requested)} · `
            + plural(result.portfolios_affected, 'portafoglio coinvolto', 'portafogli coinvolti')}
        </Text>
        <Text size="sm">{fxLine}</Text>
        {result.fx_pairs_no_data.length > 0 && (
          <Text size="sm">{`Nessun dato dal provider per: ${result.fx_pairs_no_data.join(', ')}`}</Text>
        )}
        {result.fx_pairs_failed.length > 0 && (
          <Text size="sm" c="red">{`Cambi non scaricati: ${result.fx_pairs_failed.join(', ')}`}</Text>
        )}
        {result.not_applied.map((item) => (
          <Text key={item.asset_id} size="xs" c="dimmed">
            {`${symbols.get(item.asset_id) ?? `Asset ${item.asset_id}`}: non aggiornato (${item.reason})`}
          </Text>
        ))}
      </Stack>
    </Alert>
  );
}

function QuoteCurrencySection() {
  const mounted = useMountedRef();
  const [preview, setPreview] = useState<QuoteCurrencyPreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showSkipped, setShowSkipped] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [applying, setApplying] = useState(false);
  const [result, setResult] = useState<{ data: QuoteCurrencyApplyResult; symbols: Map<number, string> } | null>(null);

  const loadPreview = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await getQuoteCurrencyPreview();
      if (mounted.current) setPreview(data);
    } catch (err) {
      if (mounted.current) setError(errorMessage(err, 'Impossibile verificare le valute di quotazione'));
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, [mounted]);

  const changes = preview?.changes ?? [];
  const skipped = preview?.skipped ?? [];

  const verify = () => {
    setResult(null);
    void loadPreview();
  };

  const apply = async () => {
    if (!changes.length) return;
    const symbols = new Map(changes.map((change) => [change.asset_id, change.symbol]));
    setApplying(true);
    setError(null);
    try {
      // Solo gli id: il server ricalcola il piano e rilegge le valute dal provider.
      const data = await applyQuoteCurrencyRealignment(changes.map((change) => change.asset_id));
      if (!mounted.current) return;
      setResult({ data, symbols });
      setConfirmOpen(false);
      await loadPreview();
    } catch (err) {
      if (!mounted.current) return;
      setError(errorMessage(err, 'Impossibile applicare le modifiche'));
      setConfirmOpen(false);
    } finally {
      if (mounted.current) setApplying(false);
    }
  };

  return (
    <Stack gap="sm" data-testid="admin-quote-currency">
      <Group gap="xs" wrap="nowrap">
        <IconCurrencyEuro size={16} aria-hidden="true" />
        <Text fw={600}>Valuta di quotazione degli asset</Text>
      </Group>
      <Text size="sm" c="dimmed">
        Confronta la valuta di quotazione salvata di ogni asset in portafoglio con quella del listing sul provider. Gli
        asset creati prima della correzione hanno la valuta base del portafoglio anche quando il provider li quota in
        un&apos;altra valuta (per esempio GBP o pence): prezzi, valore e rendimenti di quegli asset risultano sbagliati.
      </Text>
      <Group gap="sm">
        <Button variant="light" onClick={verify} loading={loading} disabled={applying}>
          Verifica
        </Button>
        {changes.length > 0 && (
          <Button color="orange" onClick={() => setConfirmOpen(true)} disabled={loading || applying}>
            {applyLabel(changes.length)}
          </Button>
        )}
      </Group>

      {error && <Alert color="red" variant="light">{error}</Alert>}
      {result && <ApplyResultView result={result.data} symbols={result.symbols} />}

      {preview && (
        <>
          <Text size="sm" data-testid="admin-quote-currency-summary">
            {`${plural(preview.candidates, 'asset controllato', 'asset controllati')} · `
              + `${plural(changes.length, 'modifica proposta', 'modifiche proposte')} · `
              + plural(skipped.length, 'asset saltato', 'asset saltati')}
          </Text>
          {changes.length === 0 ? (
            <Text size="sm" c="teal" data-testid="admin-quote-currency-none">Nessuna valuta di quotazione da correggere.</Text>
          ) : (
            <div style={{ overflowX: 'auto' }}>
              <Table striped highlightOnHover miw={420} data-testid="admin-quote-currency-table">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>Simbolo</Table.Th>
                    <Table.Th>Valuta salvata → valuta del provider</Table.Th>
                    <Table.Th ta="right">Portafogli</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {changes.map((change) => (
                    <Table.Tr key={change.asset_id} data-testid="admin-quote-currency-row">
                      <Table.Td>
                        <Text size="sm" fw={600}>{change.symbol}</Text>
                        {change.provider_symbol && change.provider_symbol !== change.symbol && (
                          <Text size="xs" c="dimmed">{change.provider_symbol}</Text>
                        )}
                      </Table.Td>
                      <Table.Td>
                        <Text size="sm">{`${change.stored} → ${change.provider}`}</Text>
                      </Table.Td>
                      <Table.Td ta="right">
                        <Text size="sm">{formatCount(change.portfolio_count)}</Text>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </div>
          )}

          {skipped.length > 0 && (
            <Stack gap={4}>
              <Button
                variant="subtle"
                size="xs"
                color="gray"
                onClick={() => setShowSkipped((value) => !value)}
                aria-expanded={showSkipped}
                aria-controls="admin-quote-currency-skipped"
                rightSection={(
                  <IconChevronDown
                    size={14}
                    aria-hidden="true"
                    style={{ transition: 'transform 150ms ease', transform: showSkipped ? 'rotate(180deg)' : undefined }}
                  />
                )}
                style={{ alignSelf: 'flex-start' }}
              >
                {showSkipped ? 'Nascondi gli asset saltati' : `Mostra gli asset saltati (${formatCount(skipped.length)})`}
              </Button>
              <Collapse in={showSkipped} id="admin-quote-currency-skipped">
                <Stack gap={2} data-testid="admin-quote-currency-skipped">
                  {skipped.map((item) => (
                    <Text key={item.asset_id} size="xs" c="dimmed" style={{ overflowWrap: 'anywhere' }}>
                      {`${item.symbol || item.provider_symbol || `Asset ${item.asset_id}`}: ${item.reason}`}
                    </Text>
                  ))}
                </Stack>
              </Collapse>
            </Stack>
          )}
        </>
      )}

      <Modal
        opened={confirmOpen}
        onClose={() => {
          if (!applying) setConfirmOpen(false);
        }}
        title={<Text fw={700}>{`${applyLabel(changes.length)}?`}</Text>}
        centered
      >
        <Stack gap="sm">
          <Text size="sm">
            Cambia solo la valuta di quotazione degli asset elencati (assets.quote_currency). Le transazioni restano
            invariate, ciascuna nella sua valuta.
          </Text>
          <Text size="sm">
            {`Subito dopo viene scaricato lo storico dei cambi (${REBUILD_HISTORY_DAYS} giorni) per le nuove valute dei portafogli coinvolti.`}
          </Text>
          <Text size="sm" c="dimmed">
            Le valute vengono ricontrollate sul provider al momento dell&apos;applicazione: un asset modificato nel
            frattempo non viene toccato.
          </Text>
          <Group justify="flex-end" gap="sm">
            <Button variant="default" onClick={() => setConfirmOpen(false)} disabled={applying}>
              Annulla
            </Button>
            <Button color="orange" onClick={() => void apply()} loading={applying}>
              Applica
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}

// --- Storico prezzi e cambi ---------------------------------------------------------------------

const RUN_STATUS: Record<string, { label: string; color: string }> = {
  running: { label: 'In corso', color: 'blue' },
  success: { label: 'Completata', color: 'teal' },
  partial: { label: 'Completata in parte', color: 'orange' },
  failed: { label: 'Fallita', color: 'red' },
};

const STEP_STATUS: Record<string, { label: string; color: string }> = {
  ok: { label: 'OK', color: 'teal' },
  partial: { label: 'Parziale', color: 'orange' },
  failed: { label: 'Fallito', color: 'red' },
};

const TRIGGER_LABELS: Record<string, string> = {
  admin_rebuild: "Ricostruzione dall'area Admin",
  external: 'GitHub Actions',
  startup: 'Avvio del backend',
  scheduler: 'Scheduler interno',
  manual: 'Manuale',
};

const STEP_LABELS: Record<string, string> = {
  quotes: 'Quotazioni',
  bars: 'Chiusure giornaliere',
  fx: 'Cambi',
  benchmarks: 'Benchmark',
};

function stepLine(step: MarketDataSyncStep): string {
  const parts = [
    `${formatCount(step.requested)} richiesti`,
    `${formatCount(step.updated)} aggiornati`,
    `${formatCount(step.failed)} non riusciti`,
  ];
  if (step.lookback_days) parts.push(`${step.lookback_days} giorni`);
  return `${STEP_LABELS[step.name] ?? step.name}: ${parts.join(' · ')}`;
}

function SyncRunView({ run }: { run: MarketDataSyncRun }) {
  const status = RUN_STATUS[run.status] ?? { label: run.status, color: 'gray' };
  const running = run.status === 'running';
  return (
    <Paper withBorder radius="md" p="sm" data-testid="admin-history-rebuild-run">
      <Stack gap={6}>
        <Group justify="space-between" align="flex-start" gap="xs">
          <Text size="sm" fw={600} data-testid="admin-history-rebuild-trigger">
            {`Sincronizzazione n. ${run.run_id} · ${TRIGGER_LABELS[run.trigger] ?? run.trigger}`}
          </Text>
          <Badge color={status.color} variant="light" data-testid="admin-history-rebuild-status">{status.label}</Badge>
        </Group>
        <Text size="xs" c="dimmed">
          {`Avviata ${formatDateTime(run.started_at)} · ${running ? 'non ancora conclusa' : `conclusa ${formatDateTime(run.finished_at)}`}`}
        </Text>
        <Text size="sm" data-testid="admin-history-rebuild-assets">
          {`Asset richiesti ${formatCount(run.assets_requested)} · aggiornati ${formatCount(run.assets_updated)} · `
            + `non aggiornati ${formatCount(run.assets_failed)}`}
        </Text>
        {run.steps.length > 0 && (
          <Stack gap={4}>
            {run.steps.map((step) => {
              const stepStatus = STEP_STATUS[step.status] ?? { label: step.status, color: 'gray' };
              return (
                <Group key={step.name} justify="space-between" gap="xs" wrap="nowrap" data-testid="admin-history-rebuild-step">
                  <Text size="xs">{stepLine(step)}</Text>
                  <Badge size="sm" color={stepStatus.color} variant="light" style={{ flexShrink: 0 }}>{stepStatus.label}</Badge>
                </Group>
              );
            })}
          </Stack>
        )}
        {run.error && (
          <Text size="xs" c={run.status === 'failed' ? 'red' : 'orange'} style={{ overflowWrap: 'anywhere' }}>
            {run.error}
          </Text>
        )}
      </Stack>
    </Paper>
  );
}

function HistoryRebuildSection({ pollIntervalMs }: { pollIntervalMs: number }) {
  const mounted = useMountedRef();
  const [status, setStatus] = useState<MarketDataSyncStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [polling, setPolling] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [starting, setStarting] = useState(false);

  const refresh = useCallback(async (): Promise<MarketDataSyncStatus | null> => {
    try {
      const data = await getMarketDataRebuildStatus();
      if (!mounted.current) return null;
      setStatus(data);
      setError(null);
      return data;
    } catch (err) {
      if (mounted.current) setError(errorMessage(err, 'Impossibile leggere lo stato della sincronizzazione'));
      return null;
    }
  }, [mounted]);

  // Stato iniziale: una sincronizzazione già in corso viene seguita.
  useEffect(() => {
    void refresh().then((data) => {
      if (data && isMarketDataSyncRunning(data)) setPolling(true);
    });
  }, [refresh]);

  // Polling finché la run è in corso: si ferma a fine run, su errore o allo smontaggio.
  useEffect(() => {
    if (!polling) return undefined;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      const data = await refresh();
      if (cancelled) return;
      if (!data || !isMarketDataSyncRunning(data)) {
        setPolling(false);
        return;
      }
      timer = setTimeout(() => void tick(), pollIntervalMs);
    };
    timer = setTimeout(() => void tick(), pollIntervalMs);
    return () => {
      cancelled = true;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [polling, pollIntervalMs, refresh]);

  const start = async () => {
    setStarting(true);
    setError(null);
    setNotice(null);
    try {
      const started = await startMarketDataRebuild(REBUILD_HISTORY_DAYS);
      if (!mounted.current) return;
      setNotice(`Ricostruzione dello storico avviata (sincronizzazione n. ${started.run_id}).`);
    } catch (err) {
      if (!mounted.current) return;
      if (err instanceof ApiRequestError && err.status === 409) {
        const runId = err.details?.run_id;
        setNotice(
          `Una sincronizzazione dei dati di mercato è già in corso${typeof runId === 'number' ? ` (n. ${runId})` : ''}: `
            + 'ne segue l’avanzamento qui sotto. Riprova a ricostruire lo storico quando è conclusa.',
        );
      } else {
        setError(errorMessage(err, 'Impossibile avviare la ricostruzione dello storico'));
        return;
      }
    } finally {
      if (mounted.current) {
        setStarting(false);
        setConfirmOpen(false);
      }
    }
    await refresh();
    if (mounted.current) setPolling(true);
  };

  const run = status?.running ?? status?.last_run ?? null;

  return (
    <Stack gap="sm" data-testid="admin-history-rebuild">
      <Group gap="xs" wrap="nowrap">
        <IconHistory size={16} aria-hidden="true" />
        <Text fw={600}>Storico prezzi e cambi</Text>
      </Group>
      <Text size="sm" c="dimmed">
        {`Riscarica ${REBUILD_HISTORY_DAYS} giorni di chiusure giornaliere per tutti gli asset in portafoglio e per i benchmark, `
          + 'sostituendo le chiusure rettificate per i dividendi salvate in passato con le chiusure effettive, '
          + `e ${REBUILD_HISTORY_DAYS} giorni di cambi per le valute in uso, nuove coppie comprese. `
          + 'Gira in background e può richiedere alcuni minuti.'}
      </Text>
      <Group gap="sm">
        {/* Abilitato anche con una run 'running': può essere una riga rimasta da un processo terminato,
            che il backend chiude all'avvio della run successiva; se è davvero in corso risponde 409. */}
        <Button color="orange" variant="light" onClick={() => setConfirmOpen(true)} disabled={starting}>
          {`Riscarica ${REBUILD_HISTORY_DAYS} giorni`}
        </Button>
        {polling ? (
          <Group gap={6} data-testid="admin-history-rebuild-polling">
            <Loader size="xs" />
            <Text size="xs" c="dimmed">Aggiornamento automatico dello stato…</Text>
          </Group>
        ) : (
          <Button variant="subtle" size="xs" color="gray" onClick={() => void refresh()}>
            Aggiorna lo stato
          </Button>
        )}
      </Group>

      {notice && <Alert color="blue" variant="light" data-testid="admin-history-rebuild-notice">{notice}</Alert>}
      {error && <Alert color="red" variant="light">{error}</Alert>}
      {run ? (
        <SyncRunView run={run} />
      ) : (
        status && <Text size="sm" c="dimmed">Nessuna sincronizzazione registrata.</Text>
      )}

      <Modal
        opened={confirmOpen}
        onClose={() => {
          if (!starting) setConfirmOpen(false);
        }}
        title={<Text fw={700}>{`Riscaricare ${REBUILD_HISTORY_DAYS} giorni di prezzi e cambi?`}</Text>}
        centered
      >
        <Stack gap="sm">
          <Text size="sm">
            {`La sincronizzazione dei dati di mercato riparte con una finestra di ${REBUILD_HISTORY_DAYS} giorni per le chiusure `
              + 'giornaliere e i cambi: i valori salvati vengono sovrascritti con quelli del provider. Le transazioni non cambiano.'}
          </Text>
          <Text size="sm" c="dimmed">
            Può richiedere alcuni minuti; nel frattempo le altre sincronizzazioni dei prezzi attendono la fine.
          </Text>
          <Group justify="flex-end" gap="sm">
            <Button variant="default" onClick={() => setConfirmOpen(false)} disabled={starting}>
              Annulla
            </Button>
            <Button color="orange" onClick={() => void start()} loading={starting}>
              Riscarica
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}

/** Card «Manutenzione dati di mercato» dell'area Admin. */
export function MarketDataMaintenanceCard({ pollIntervalMs = DEFAULT_POLL_INTERVAL_MS }: { pollIntervalMs?: number }) {
  return (
    <Card withBorder radius="xl" padding="lg" data-testid="admin-market-data">
      <Stack gap="lg">
        <Group gap="xs" wrap="nowrap">
          <ThemeIcon color="orange" variant="light" size="sm" radius="xl">
            <IconDatabase size={14} />
          </ThemeIcon>
          <Text fw={700}>Manutenzione dati di mercato</Text>
        </Group>
        <QuoteCurrencySection />
        <Divider />
        <HistoryRebuildSection pollIntervalMs={pollIntervalMs} />
      </Stack>
    </Card>
  );
}
