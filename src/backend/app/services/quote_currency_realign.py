"""TASK-41 / TASK-100: riallinea assets.quote_currency alla valuta del listing sul provider.

Gli asset creati prima della correzione hanno quote_currency = valuta base del
portafoglio (EUR) anche quando il provider li quota in GBP, USD o pence (GBp):
SE15.L a 87,73 GBP veniva letto come 87,73 EUR, sottostimando valore e TWR/MWR.

Per ogni asset usato in transazioni o allocazioni target si legge la valuta dal
provider (get_asset_info sul simbolo provider, mapping asset_provider_symbols
come l'app), la si normalizza (GBp -> GBX) e si elencano gli asset la cui
quote_currency salvata è diversa.

Nessuna riscrittura silenziosa dello storico (TASK-41): l'anteprima non scrive
nulla; l'applicazione ricalcola il piano lato server sui soli id scelti e
aggiorna SOLO assets.quote_currency, dove vale ancora il valore letto (update
condizionale). Transazioni, prezzi e cambi salvati non cambiano: le
transazioni restano nella loro trade_currency. Dopo l'aggiornamento si scarica
lo storico FX delle coppie richieste dalle nuove valute.

Usato dall'area Admin (api/routes_admin_maintenance.py) e da
scripts/realign_quote_currency.py.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..currency import normalize_provider_currency
from ..repository._market_data_sync import fx_pairs_from_currencies

logger = logging.getLogger(__name__)

# Storico FX scaricato per le coppie delle nuove valute (come il backfill lungo).
FX_HISTORY_DAYS = 2000

SKIP_NO_PROVIDER_SYMBOL = "solo ISIN, nessun simbolo del provider"
SKIP_PROVIDER_ERROR = "errore del provider"
SKIP_NO_PROVIDER_CURRENCY = "valuta del provider assente o non valida"
NOT_APPLIED_CHANGED = "valuta di quotazione cambiata nel frattempo"
NOT_APPLIED_NO_CHANGE = "nessuna modifica necessaria"


@dataclass(frozen=True)
class QuoteCurrencyChange:
    asset_id: int
    symbol: str
    provider_symbol: str
    stored: str
    provider: str
    portfolio_ids: tuple[int, ...]
    # Valute base dei portafogli che usano l'asset (coppie FX da scaricare).
    base_currencies: tuple[str, ...] = ()

    @property
    def portfolios(self) -> int:
        return len(self.portfolio_ids)


@dataclass(frozen=True)
class SkippedAsset:
    asset_id: int
    symbol: str
    provider_symbol: str
    reason: str


@dataclass
class RealignmentPlan:
    provider: str
    candidates: int
    changes: list[QuoteCurrencyChange] = field(default_factory=list)
    skipped: list[SkippedAsset] = field(default_factory=list)


@dataclass
class FxDownload:
    days: int
    pairs: list[tuple[str, str]] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    no_data: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


@dataclass
class RealignmentResult:
    requested: list[int]
    applied: list[QuoteCurrencyChange]
    not_applied: list[dict[str, Any]]
    fx: FxDownload

    @property
    def portfolio_ids(self) -> list[int]:
        return affected_portfolios(self.applied)


# --- funzioni pure ------------------------------------------------------------


def plan_realignment(
    assets: Iterable[Mapping],
    provider_currency_by_asset: Mapping[int, str | None],
) -> list[QuoteCurrencyChange]:
    """Asset la cui quote_currency salvata differisce dalla valuta del provider.

    ``assets``: righe con id, symbol, quote_currency e, facoltativi,
    provider_symbol, portfolio_ids e base_currencies. ``provider_currency_by_asset``:
    asset id -> valuta grezza del provider ('GBp', 'usd', None...). Nessuna
    modifica se la valuta del provider manca o non è valida (None, '', codici
    non a 3 lettere) o coincide con quella salvata. Funzione pura: niente DB né rete.
    """
    changes: list[QuoteCurrencyChange] = []
    for asset in assets:
        asset_id = int(asset["id"])
        provider_ccy = normalize_provider_currency(provider_currency_by_asset.get(asset_id))
        if provider_ccy is None:
            continue
        stored = str(asset.get("quote_currency") or "").strip().upper()
        if provider_ccy == stored:
            continue
        symbol = str(asset.get("symbol") or "")
        changes.append(
            QuoteCurrencyChange(
                asset_id=asset_id,
                symbol=symbol,
                provider_symbol=str(asset.get("provider_symbol") or symbol),
                stored=stored,
                provider=provider_ccy,
                portfolio_ids=tuple(sorted({int(pid) for pid in (asset.get("portfolio_ids") or [])})),
                base_currencies=tuple(sorted({
                    str(ccy).strip().upper() for ccy in (asset.get("base_currencies") or []) if ccy
                })),
            )
        )
    return changes


def affected_portfolios(changes: Iterable[QuoteCurrencyChange]) -> list[int]:
    return sorted({pid for change in changes for pid in change.portfolio_ids})


def fx_pairs_for_changes(changes: Iterable[QuoteCurrencyChange]) -> list[tuple[str, str]]:
    """(from, to) FX pairs the new quote currencies need, one per portfolio base currency.

    Through fx_series_currency (fx_pairs_from_currencies): GBX into EUR asks
    for GBP/EUR, GBX into GBP or the base currency itself for nothing.
    """
    return fx_pairs_from_currencies(
        (change.provider, base) for change in changes for base in change.base_currencies
    )


# --- servizio -------------------------------------------------------------------


class QuoteCurrencyRealignService:
    """Anteprima e applicazione del riallineamento (DB via repository, provider via finance client)."""

    def __init__(
        self,
        settings,
        repository,
        historical_service=None,
        *,
        client_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.historical_service = historical_service
        self._client_factory = client_factory

    @property
    def provider(self) -> str:
        return str(getattr(self.settings, "finance_provider", "yfinance") or "yfinance").strip().lower()

    def _client(self):
        if self._client_factory is not None:
            return self._client_factory(self.settings)
        from ..finance_client import make_finance_client

        return make_finance_client(self.settings)

    def provider_currencies(self, rows: Iterable[Mapping]) -> tuple[dict[int, str | None], list[SkippedAsset]]:
        """Valuta grezza del provider per asset e asset saltati (con il motivo).

        Le chiamate al provider girano su price_backfill_max_workers thread: un
        asset in errore non ferma gli altri. Gli asset con solo ISIN (nessun
        simbolo Yahoo) vengono saltati senza chiamata.
        """
        from ..finance_client import is_unpriceable_on_yahoo

        provider = self.provider
        currencies: dict[int, str | None] = {}
        skipped: list[SkippedAsset] = []
        lookups: list[tuple[int, str, str]] = []
        for row in rows:
            asset_id = int(row["id"])
            symbol = str(row.get("symbol") or "")
            provider_symbol = str(row.get("provider_symbol") or symbol).strip()
            if not provider_symbol or is_unpriceable_on_yahoo(provider, provider_symbol):
                skipped.append(SkippedAsset(asset_id, symbol, provider_symbol, SKIP_NO_PROVIDER_SYMBOL))
                continue
            lookups.append((asset_id, symbol, provider_symbol))
        if not lookups:
            return currencies, skipped

        client = self._client()
        workers = max(1, int(getattr(self.settings, "price_backfill_max_workers", 4) or 1))
        with ThreadPoolExecutor(max_workers=min(workers, len(lookups))) as pool:
            futures = [(item, pool.submit(client.get_asset_info, item[2])) for item in lookups]
            for (asset_id, symbol, provider_symbol), future in futures:
                try:
                    raw = future.result().currency
                except Exception as exc:  # un asset in errore non ferma gli altri
                    # Solo il tipo dell'eccezione: il messaggio può contenere URL con chiavi API.
                    logger.warning(
                        "quote_currency_realign provider_error asset_id=%s provider_symbol=%s error_type=%s",
                        asset_id, provider_symbol, type(exc).__name__,
                    )
                    skipped.append(SkippedAsset(asset_id, symbol, provider_symbol, SKIP_PROVIDER_ERROR))
                    continue
                if normalize_provider_currency(raw) is None:
                    shown = str(raw).strip()[:16] if raw is not None else ""
                    reason = f"{SKIP_NO_PROVIDER_CURRENCY} ({shown})" if shown else SKIP_NO_PROVIDER_CURRENCY
                    skipped.append(SkippedAsset(asset_id, symbol, provider_symbol, reason))
                    continue
                currencies[asset_id] = raw
        return currencies, skipped

    def preview(self, asset_ids: Iterable[int] | None = None, *, limit: int = 0) -> RealignmentPlan:
        """Piano di riallineamento, senza scritture. ``asset_ids``: solo questi asset."""
        ids = None if asset_ids is None else sorted({int(a) for a in asset_ids})
        if ids is not None and not ids:
            return RealignmentPlan(provider=self.provider, candidates=0)
        rows = list(self.repository.get_quote_currency_candidates(self.provider, asset_ids=ids, limit=limit))
        currencies, skipped = self.provider_currencies(rows)
        return RealignmentPlan(
            provider=self.provider,
            candidates=len(rows),
            changes=plan_realignment(rows, currencies),
            skipped=sorted(skipped, key=lambda s: s.asset_id),
        )

    def apply_changes(self, changes: list[QuoteCurrencyChange]) -> list[QuoteCurrencyChange]:
        """Update condizionale (solo dove quote_currency vale ancora ``stored``): le modifiche salvate."""
        if not changes:
            return []
        applied_ids = set(
            self.repository.apply_quote_currency_changes([(c.asset_id, c.stored, c.provider) for c in changes])
        )
        applied: list[QuoteCurrencyChange] = []
        for change in changes:
            if change.asset_id in applied_ids:
                applied.append(change)
                logger.info(
                    "quote_currency_realign applied asset_id=%s symbol=%s quote_currency=%s->%s portfolios=%s",
                    change.asset_id, change.symbol, change.stored, change.provider, change.portfolios,
                )
            else:
                logger.warning(
                    "quote_currency_realign not_applied asset_id=%s symbol=%s reason=changed_in_the_meantime",
                    change.asset_id, change.symbol,
                )
        return applied

    def download_fx_history(
        self, changes: Iterable[QuoteCurrencyChange], *, days: int = FX_HISTORY_DAYS, now: datetime | None = None,
    ) -> FxDownload:
        """Storico FX (``days`` giorni) delle coppie richieste dalle nuove valute di quotazione."""
        pairs = fx_pairs_for_changes(changes)
        out = FxDownload(days=days, pairs=pairs)
        if not pairs:
            return out
        labels = [f"{f}/{t}" for f, t in pairs]
        if self.historical_service is None:
            out.failed = labels
            return out
        try:
            result = self.historical_service.refresh_recent_fx_rates(pairs, days=days, now=now)
        except Exception as exc:
            logger.warning(
                "quote_currency_realign fx_download_failed pairs=%s error_type=%s", ",".join(labels), type(exc).__name__,
            )
            out.failed = labels
            return out
        out.updated = list(result.updated)
        out.no_data = list(result.no_data)
        out.failed = list(result.failed)
        logger.info(
            "quote_currency_realign fx_download days=%s pairs=%s updated=%s no_data=%s failed=%s",
            days, ",".join(labels), len(out.updated), len(out.no_data), len(out.failed),
        )
        return out

    def apply(
        self, asset_ids: Iterable[int], *, fx_days: int = FX_HISTORY_DAYS, now: datetime | None = None,
    ) -> RealignmentResult:
        """Ricalcola il piano sui soli ``asset_ids`` (mai le valute del client), lo applica, scarica i cambi.

        Gli id che non risultano da modificare (stessa valuta, provider in
        errore, non usati in portafogli, inesistenti) finiscono in not_applied
        con il motivo, senza scritture.
        """
        requested = sorted({int(a) for a in asset_ids})
        plan = self.preview(requested)
        wanted = set(requested)
        changes = [c for c in plan.changes if c.asset_id in wanted]
        applied = self.apply_changes(changes)
        applied_ids = {c.asset_id for c in applied}
        planned_ids = {c.asset_id for c in changes}
        skipped_reason = {s.asset_id: s.reason for s in plan.skipped}
        not_applied: list[dict[str, Any]] = []
        for asset_id in requested:
            if asset_id in applied_ids:
                continue
            if asset_id in planned_ids:
                reason = NOT_APPLIED_CHANGED
            else:
                reason = skipped_reason.get(asset_id, NOT_APPLIED_NO_CHANGE)
            not_applied.append({"asset_id": asset_id, "reason": reason})
        fx = self.download_fx_history(applied, days=fx_days, now=now)
        logger.info(
            "quote_currency_realign apply requested=%s applied=%s not_applied=%s portfolios=%s",
            len(requested), len(applied), len(not_applied), len(affected_portfolios(applied)),
        )
        return RealignmentResult(requested=requested, applied=applied, not_applied=not_applied, fx=fx)
