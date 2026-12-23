from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, PrivateAttr


TransactionSide = Literal['buy', 'sell', 'deposit', 'withdrawal', 'dividend', 'fee', 'interest']


class ApiError(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    error: ApiError


class FireOneOffExpense(BaseModel):
    age: int = Field(ge=18, le=120)
    amount: float = Field(gt=0)
    label: str = Field(default="", max_length=80)


class UserSettingsRead(BaseModel):
    user_id: str
    broker_default_fee: float = Field(default=0, ge=0)
    copilot_provider: str = ""
    copilot_model: str = ""
    copilot_api_key_set: bool = False  # never expose the actual key
    fire_annual_expenses: float = Field(default=0, ge=0)
    fire_annual_contribution: float = Field(default=0, ge=0)
    fire_expected_return_pct: float = Field(default=5, gt=0, le=20)
    fire_safe_withdrawal_rate: float = Field(default=4, gt=0, le=20)
    fire_capital_gains_tax_rate: float = Field(default=26, ge=0, le=100)
    fire_current_age: int | None = Field(default=None, ge=18, le=100)
    fire_target_age: int | None = Field(default=None, ge=18, le=100)
    fire_capital_floor: float = Field(default=0, ge=0)
    fire_contribution_growth_pct: float = Field(default=0, ge=0, le=20)
    fire_pension_annual: float = Field(default=0, ge=0)
    fire_pension_start_age: int | None = Field(default=None, ge=18, le=100)
    fire_one_off_expenses: list[FireOneOffExpense] = Field(default_factory=list, max_length=50)
    fire_terminal_target_min: float = Field(default=0, ge=0)
    fire_terminal_target_max: float = Field(default=0, ge=0)


class UserSettingsUpdate(BaseModel):
    broker_default_fee: float | None = Field(default=None, ge=0)
    copilot_provider: str | None = None
    copilot_model: str | None = None
    copilot_api_key: str | None = None  # plaintext, encrypted before storage
    fire_annual_expenses: float | None = Field(default=None, ge=0)
    fire_annual_contribution: float | None = Field(default=None, ge=0)
    fire_expected_return_pct: float | None = Field(default=None, gt=0, le=20)
    fire_safe_withdrawal_rate: float | None = Field(default=None, gt=0, le=20)
    fire_capital_gains_tax_rate: float | None = Field(default=None, ge=0, le=100)
    fire_current_age: int | None = Field(default=None, ge=18, le=100)
    fire_target_age: int | None = Field(default=None, ge=18, le=100)
    fire_capital_floor: float | None = Field(default=None, ge=0)
    fire_contribution_growth_pct: float | None = Field(default=None, ge=0, le=20)
    fire_pension_annual: float | None = Field(default=None, ge=0)
    fire_pension_start_age: int | None = Field(default=None, ge=18, le=100)
    fire_one_off_expenses: list[FireOneOffExpense] | None = Field(default=None, max_length=50)
    fire_terminal_target_min: float | None = Field(default=None, ge=0)
    fire_terminal_target_max: float | None = Field(default=None, ge=0)


class AdminUsageSummary(BaseModel):
    registered_users: int = Field(ge=0)
    users_with_portfolios: int = Field(ge=0)
    users_with_transactions: int = Field(ge=0)
    users_with_imports: int = Field(ge=0)
    portfolios_total: int = Field(ge=0)
    transactions_total: int = Field(ge=0)
    csv_import_batches_total: int = Field(ge=0)
    portfolios_created_7d: int = Field(ge=0)
    imports_started_7d: int = Field(ge=0)
    analyzer_runs_total: int = Field(ge=0)
    analyzer_runs_7d: int = Field(ge=0)
    analyzer_unique_visitors_7d: int = Field(ge=0)
    public_instant_analyzer_tracked: bool = True


# --- Admin: manutenzione dei dati di mercato (TASK-41 / TASK-100) ---

class AdminQuoteCurrencyChange(BaseModel):
    asset_id: int
    symbol: str
    provider_symbol: str
    stored: str
    provider: str
    portfolio_count: int = Field(ge=0)


class AdminQuoteCurrencySkipped(BaseModel):
    asset_id: int
    symbol: str
    provider_symbol: str | None = None
    reason: str


class AdminQuoteCurrencyPreview(BaseModel):
    provider: str
    candidates: int = Field(ge=0)
    changes: list[AdminQuoteCurrencyChange]
    skipped: list[AdminQuoteCurrencySkipped]


class AdminQuoteCurrencyApplyRequest(BaseModel):
    # Solo id: il piano (valute comprese) viene ricalcolato lato server.
    asset_ids: list[PositiveInt] = Field(min_length=1, max_length=500)


class AdminQuoteCurrencyNotApplied(BaseModel):
    asset_id: int
    reason: str


class AdminQuoteCurrencyApplyResult(BaseModel):
    requested: int = Field(ge=0)
    applied: list[AdminQuoteCurrencyChange]
    applied_count: int = Field(ge=0)
    not_applied: list[AdminQuoteCurrencyNotApplied]
    portfolios_affected: int = Field(ge=0)
    fx_days: int = Field(ge=0)
    fx_pairs_requested: list[str]
    fx_pairs_updated: list[str]
    fx_pairs_no_data: list[str]
    fx_pairs_failed: list[str]


class PortfolioCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    base_currency: str = Field(min_length=3, max_length=3, pattern='^[A-Z]{3}$')
    timezone: str = Field(min_length=1, max_length=128)
    target_notional: float | None = Field(default=None, ge=0)
    cash_balance: float = Field(default=0.0, ge=0)


class PortfolioUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    base_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern='^[A-Z]{3}$')
    timezone: str | None = Field(default=None, min_length=1, max_length=128)
    target_notional: float | None = Field(default=None, ge=0)
    cash_balance: float | None = Field(default=None, ge=0)


class PortfolioRead(PortfolioCreate):
    id: int
    created_at: datetime
    current_cash_balance: float | None = None


class PortfolioCloneRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)


class PortfolioCloneResponse(BaseModel):
    portfolio: PortfolioRead
    target_allocations_copied: int = Field(ge=0)


class TransactionCreate(BaseModel):
    portfolio_id: int = Field(ge=1)
    asset_id: int | None = Field(default=None, ge=1)
    side: TransactionSide
    trade_at: datetime
    quantity: float = Field(gt=0)
    price: float = Field(ge=0)
    fees: float = Field(default=0, ge=0)
    taxes: float = Field(default=0, ge=0)
    trade_currency: str = Field(min_length=3, max_length=3, pattern='^[A-Z]{3}$')
    notes: str | None = None


class TransactionRead(TransactionCreate):
    id: int


class TransactionUpdate(BaseModel):
    trade_at: datetime | None = None
    quantity: float | None = Field(default=None, gt=0)
    price: float | None = Field(default=None, ge=0)
    fees: float | None = Field(default=None, ge=0)
    taxes: float | None = Field(default=None, ge=0)
    notes: str | None = None


class TransactionListItem(TransactionRead):
    symbol: str | None = None
    asset_name: str | None = None
    # Valorizzato solo nelle liste aggregate (piu' portafogli insieme).
    portfolio_name: str | None = None


class AssetLatestQuoteResponse(BaseModel):
    asset_id: int
    symbol: str
    provider: str
    provider_symbol: str
    price: float
    ts: datetime
    quote_source: str | None = None
    is_realtime: bool = True
    is_fallback: bool = False
    stale: bool = False
    warning: str | None = None


class AssetCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    name: str | None = Field(default=None, max_length=255)
    asset_type: Literal['stock', 'etf', 'crypto', 'bond', 'cash', 'fund']
    exchange_code: str | None = Field(default=None, max_length=16)
    exchange_name: str | None = Field(default=None, max_length=255)
    quote_currency: str = Field(min_length=3, max_length=3, pattern='^[A-Z]{3}$')
    isin: str | None = Field(default=None, min_length=12, max_length=12)
    active: bool = True
    supports_fractions: bool = True


class AssetRead(AssetCreate):
    id: int


class AssetProviderSymbolCreate(BaseModel):
    asset_id: int = Field(ge=1)
    provider: str = Field(min_length=1, max_length=64)
    provider_symbol: str = Field(min_length=1, max_length=64)


class AssetProviderSymbolRead(AssetProviderSymbolCreate):
    pass


class AssetMetadataRead(BaseModel):
    asset_id: int
    expense_ratio: float | None = None
    fund_family: str | None = None
    total_assets: float | None = None
    category: str | None = None
    sector: str | None = None
    industry: str | None = None
    country: str | None = None
    market_cap: float | None = None
    trailing_pe: float | None = None
    forward_pe: float | None = None
    dividend_yield: float | None = None
    dividend_rate: float | None = None
    beta: float | None = None
    fifty_two_week_high: float | None = None
    fifty_two_week_low: float | None = None
    avg_volume: float | None = None
    profit_margins: float | None = None
    return_on_equity: float | None = None
    revenue_growth: float | None = None
    earnings_growth: float | None = None
    description: str | None = None
    website: str | None = None
    logo_url: str | None = None
    raw_info: dict[str, Any] | None = None
    updated_at: datetime | None = None


class AssetDiscoverItem(BaseModel):
    key: str
    source: Literal['db', 'provider']
    asset_id: int | None = None
    symbol: str
    name: str | None = None
    exchange: str | None = None
    provider: str | None = None
    provider_symbol: str | None = None


class AssetDiscoverResponse(BaseModel):
    items: list[AssetDiscoverItem]


class AssetEnsureRequest(BaseModel):
    source: Literal['db', 'provider']
    asset_id: int | None = Field(default=None, ge=1)
    symbol: str = Field(min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=255)
    exchange: str | None = Field(default=None, max_length=255)
    provider: str = Field(default='yfinance', min_length=1, max_length=64)
    provider_symbol: str | None = Field(default=None, max_length=64)
    portfolio_id: int | None = Field(default=None, ge=1)
    isin: str | None = Field(default=None, max_length=12)


class AssetEnsureResponse(BaseModel):
    asset_id: int
    symbol: str
    created: bool


class AssetInfoPricePoint(BaseModel):
    date: str
    close: float


class AssetInfoResponse(BaseModel):
    asset_id: int
    symbol: str
    name: str | None = None
    asset_type: str | None = None
    quote_type: str | None = None
    sector: str | None = None
    industry: str | None = None
    country: str | None = None
    market_cap: float | None = None
    trailing_pe: float | None = None
    forward_pe: float | None = None
    dividend_yield: float | None = None  # percentage points (6.34 = 6.34%)
    beta: float | None = None
    fifty_two_week_high: float | None = None
    fifty_two_week_low: float | None = None
    avg_volume: float | None = None
    currency: str | None = None
    current_price: float | None = None
    previous_close: float | None = None
    day_change_pct: float | None = None
    description: str | None = None
    price_history_5y: list[AssetInfoPricePoint] = []
    # New fields from yFinance
    expense_ratio: float | None = None
    fund_family: str | None = None
    total_assets: float | None = None
    category: str | None = None
    dividend_rate: float | None = None
    profit_margins: float | None = None
    return_on_equity: float | None = None
    revenue_growth: float | None = None
    earnings_growth: float | None = None
    website: str | None = None
    current_price_source: str | None = None
    metadata_status: str = "complete"
    price_history_status: str = "available"
    warnings: list[str] = Field(default_factory=list)


class Position(BaseModel):
    asset_id: int
    symbol: str
    name: str
    asset_type: str = "stock"
    quantity: float
    avg_cost: float
    market_price: float
    market_value: float
    unrealized_pl: float
    unrealized_pl_pct: float
    weight: float
    day_change_pct: float = 0.0
    # True only when a previous close was found: without it day_change_pct is
    # the 0.0 default, not a flat day (TASK-44).
    previous_close_available: bool = False
    first_trade_at: datetime | None = None
    investment_focus: str | None = None
    price_stale: bool = False
    price_date: date | None = None
    # TASK-53: why price_stale is set (Italian, e.g. "ultima quotazione del
    # 30/10, 2 sedute fa") and the timestamp of the latest provider tick.
    stale_reason: str | None = None
    last_price_at: datetime | None = None
    # TASK-47: no silent fallbacks. 'avg_cost' when market_price is the average
    # cost (no price, or no FX rate for the quote currency): P/L is then 0.
    price_fallback: Literal['avg_cost'] | None = None
    # A needed FX rate (quote currency, or the currency of a trade for the cost
    # basis) had no rate on or before its date: the earliest stored rate was
    # used, or, with no series at all, 1.0 (cost basis) / the avg cost (price).
    fx_missing: bool = False
    fx_missing_currencies: list[str] = Field(default_factory=list)

    # Valore e costo di carico non arrotondati (non serializzati): i totali (riepilogo, vista
    # aggregata, righe dei tool) si sommano da qui e si arrotondano una volta sola. Con
    # quantity × avg_cost (avg_cost arrotondato a 4 decimali) l'errore cresce con la quantità
    # e la vista aggregata, che unisce i lotti prima di arrotondare, non tornava con la somma
    # dei portafogli (D-AGG-SUMS). None per le posizioni costruite altrove: vale il valore arrotondato.
    _exact_market_value: float | None = PrivateAttr(default=None)
    _exact_cost_basis: float | None = PrivateAttr(default=None)

    def with_exact_values(self, market_value: float, cost_basis: float) -> "Position":
        self._exact_market_value = market_value
        self._exact_cost_basis = cost_basis
        return self

    @property
    def exact_market_value(self) -> float:
        return self.market_value if self._exact_market_value is None else self._exact_market_value

    @property
    def exact_cost_basis(self) -> float:
        return self.quantity * self.avg_cost if self._exact_cost_basis is None else self._exact_cost_basis


def position_market_value(p: Any) -> float:
    """Valore di mercato non arrotondato di una posizione (``market_value`` se non è un ``Position``)."""
    if isinstance(p, Position):
        return p.exact_market_value
    return float(p.market_value)


def position_cost_basis(p: Any) -> float:
    """Costo di carico non arrotondato di una posizione (``quantity × avg_cost`` se non è un ``Position``)."""
    if isinstance(p, Position):
        return p.exact_cost_basis
    return float(p.quantity) * float(p.avg_cost)


class PeriodPerformer(BaseModel):
    asset_id: int
    symbol: str
    name: str
    return_pct: float
    start_date: date | None = None


class PortfolioSummary(BaseModel):
    portfolio_id: int
    # Vista aggregata: portfolio_id = 0 e qui gli id selezionati; None per un solo portafoglio.
    portfolio_ids: list[int] | None = None
    base_currency: str
    market_value: float
    cost_basis: float
    unrealized_pl: float
    unrealized_pl_pct: float
    day_change: float = 0.0
    day_change_pct: float = 0.0
    cash_balance: float = 0.0
    # TASK-47: currencies whose FX rate was missing on the date needed (the
    # earliest stored rate was used; with no series at all cash movements are
    # converted at 1.0, positions valued at avg cost / cost basis at 1.0) and
    # the positions whose price fell back to the average cost.
    fx_missing_currencies: list[str] = Field(default_factory=list)
    price_fallback_symbols: list[str] = Field(default_factory=list)
    # TASK-53: positions whose price is stale (see Position.stale_reason).
    stale_price_symbols: list[str] = Field(default_factory=list)
    # TASK-49: cash_balance follows the performance cash model (buys debit,
    # sells credit, cash floored at 0); this is the cumulative money that
    # entered implicitly to cover buys/outflows beyond the cash available.
    implicit_contributions_total: float = 0.0


class TimeSeriesPoint(BaseModel):
    date: str
    market_value: float


class CashFlowEntry(BaseModel):
    date: str
    side: TransactionSide
    amount: float


class TWRResult(BaseModel):
    twr_pct: float | None  # None = non calcolabile (valore iniziale assente)
    twr_annualized_pct: float | None
    period_days: int
    start_date: str
    end_date: str


class MWRResult(BaseModel):
    mwr_pct: float | None  # rendimento di periodo, come twr_pct
    mwr_annualized_pct: float | None = None  # valorizzato solo se period_days >= 365
    period_days: int
    start_date: str
    end_date: str
    converged: bool
    # True when the NPV has more than one root in [-99%, +1000%]: the returned
    # rate is one valid IRR but not the only one (mixed-sign cashflows).
    multiple_roots: bool = False


class PerformanceSummary(BaseModel):
    period: str
    period_label: str
    start_date: str
    end_date: str
    period_days: int
    twr: TWRResult
    mwr: MWRResult
    total_deposits: float
    total_withdrawals: float
    net_invested: float
    # Valore del portafoglio (liquidita' inclusa) a fine giornata precedente
    # all'inizio della finestra; 0 se la finestra parte dal primo movimento.
    # None = non affidabile (nessuna quotazione): absolute_gain e' allora None.
    initial_value: float | None = None
    current_value: float
    # current_value - initial_value - net_invested, stessa finestra e perimetro.
    absolute_gain: float | None
    # Parte di total_deposits non registrata come deposito: acquisti (o
    # prelievi/commissioni) oltre la liquidita' disponibile, coperti da un
    # apporto esterno implicito (TASK-46). Valuta base del portafoglio.
    implicit_contributions: float = 0.0


class TWRTimeseriesPoint(BaseModel):
    date: str
    cumulative_twr_pct: float
    portfolio_value: float


class GainTimeseriesPoint(BaseModel):
    date: str
    portfolio_value: float
    net_invested: float
    absolute_gain: float


class MWRTimeseriesPoint(BaseModel):
    date: str
    cumulative_mwr_pct: float | None


class AllocationItem(BaseModel):
    asset_id: int
    symbol: str
    market_value: float
    weight_pct: float


class PortfolioTargetAllocationUpsert(BaseModel):
    asset_id: int = Field(ge=1)
    weight_pct: float = Field(ge=0, le=100)


class PortfolioTargetAllocationItem(BaseModel):
    asset_id: int
    symbol: str
    name: str
    weight_pct: float


class PortfolioTargetDriftItem(BaseModel):
    """One targeted instrument: same values as the Copilot/MCP get_target_drift (TASK-88)."""

    asset_id: int
    symbol: str
    name: str
    target_weight_pct: float
    current_weight_pct: float
    drift_pct: float
    market_value: float


class PortfolioTargetDriftResponse(BaseModel):
    """Drift from target on the rebalancing base: targeted holdings + current cash (TASK-85/88)."""

    portfolio_id: int
    total_value: float
    cash_balance: float
    untargeted_holdings: list[str]
    weight_basis_note: str
    items: list[PortfolioTargetDriftItem]


class PortfolioTargetPerformancePoint(BaseModel):
    date: str
    weighted_index: float


class PortfolioTargetPerformer(BaseModel):
    asset_id: int
    symbol: str
    name: str
    return_pct: float
    as_of: datetime | None = None


class PortfolioTargetPerformanceResponse(BaseModel):
    portfolio_id: int
    points: list[PortfolioTargetPerformancePoint]
    last_updated_at: datetime | None = None
    best: PortfolioTargetPerformer | None = None
    worst: PortfolioTargetPerformer | None = None


class PortfolioTargetAssetPerformancePoint(BaseModel):
    date: str
    index_value: float


class PortfolioTargetAssetPerformanceSeries(BaseModel):
    asset_id: int
    symbol: str
    name: str
    weight_pct: float
    return_pct: float
    as_of: datetime | None = None
    points: list[PortfolioTargetAssetPerformancePoint]


class PortfolioTargetAssetPerformanceResponse(BaseModel):
    portfolio_id: int
    points_count: int
    assets: list[PortfolioTargetAssetPerformanceSeries]


class PortfolioTargetAssetIntradayPerformancePoint(BaseModel):
    ts: str
    weighted_index: float


class PortfolioTargetAssetIntradayPerformanceSeries(BaseModel):
    asset_id: int
    symbol: str
    name: str
    weight_pct: float
    return_pct: float
    as_of: datetime | None = None
    points: list[PortfolioTargetAssetIntradayPerformancePoint]


class PortfolioTargetAssetIntradayPerformanceResponse(BaseModel):
    portfolio_id: int
    date: str
    assets: list[PortfolioTargetAssetIntradayPerformanceSeries]


class PortfolioTargetIntradayPoint(BaseModel):
    ts: str
    weighted_index: float


class PortfolioTargetIntradayResponse(BaseModel):
    portfolio_id: int
    date: str
    points: list[PortfolioTargetIntradayPoint]


class IntradayTimeseriesPoint(BaseModel):
    ts: str
    market_value: float


class PriceRefreshItem(BaseModel):
    asset_id: int
    symbol: str
    provider_symbol: str
    price: float
    ts: datetime
    quote_source: str | None = None
    is_realtime: bool = True
    is_fallback: bool = False
    stale: bool = False
    warning: str | None = None


class PriceRefreshResponse(BaseModel):
    provider: str
    requested_assets: int
    refreshed_assets: int
    failed_assets: int
    items: list[PriceRefreshItem]
    errors: list[str]
    # TASK-53: assets whose quote came back with a market timestamp not newer
    # than the latest stored tick while their market was open (or for several
    # refreshes in a row): the price is not moving on the provider side.
    unchanged_ts_symbols: list[str] = Field(default_factory=list)


class DailyBackfillItem(BaseModel):
    asset_id: int
    symbol: str
    provider_symbol: str
    bars_saved: int
    bars_requested: int = 0
    bars_rejected: int = 0


class FxBackfillItem(BaseModel):
    from_currency: str
    to_currency: str
    rates_saved: int
    rates_requested: int = 0
    rates_rejected: int = 0


class DailyBackfillResponse(BaseModel):
    provider: str
    portfolio_id: int
    start_date: date
    end_date: date
    assets_requested: int
    assets_refreshed: int
    fx_pairs_refreshed: int
    asset_items: list[DailyBackfillItem]
    fx_items: list[FxBackfillItem]
    errors: list[str]


class AssetCoverageItem(BaseModel):
    asset_id: int
    symbol: str
    name: str
    bar_count: int
    first_bar: date | None
    last_bar: date | None
    expected_bars: int
    coverage_pct: float


class DataCoverageResponse(BaseModel):
    portfolio_id: int
    # Vista aggregata: portfolio_id = 0 e qui gli id selezionati; None per un solo portafoglio.
    portfolio_ids: list[int] | None = None
    days: int
    sufficient: bool
    threshold_pct: float
    assets: list[AssetCoverageItem]


class RebalancePreviewRequest(BaseModel):
    mode: Literal['buy_only', 'rebalance', 'sell_only'] = 'buy_only'
    max_transactions: int = Field(default=5, ge=1, le=100)
    cash_to_allocate: float | None = Field(default=None, ge=0)
    min_order_value: float = Field(default=0, ge=0)
    trade_at: datetime | None = None
    rounding: Literal['fractional', 'integer'] = 'fractional'
    selection_strategy: Literal['largest_drift'] = 'largest_drift'
    use_latest_prices: bool = True


class RebalancePreviewItem(BaseModel):
    asset_id: int
    symbol: str
    name: str
    target_weight_pct: float
    current_weight_pct: float
    drift_pct: float
    current_quantity: float
    side: Literal['buy', 'sell']
    trade_currency: str
    price: float
    quantity: float
    gross_total: float
    tradable: bool = True
    skip_reason: str | None = None


class RebalancePreviewSummary(BaseModel):
    proposed_buy_total: float
    proposed_sell_total: float
    cash_input: float
    estimated_cash_residual: float
    generated_count: int
    skipped_count: int


class RebalancePreviewResponse(BaseModel):
    portfolio_id: int
    base_currency: str
    mode: Literal['buy_only', 'rebalance', 'sell_only']
    trade_at: datetime | None = None
    summary: RebalancePreviewSummary
    items: list[RebalancePreviewItem]
    warnings: list[str]


class RebalanceCommitItemInput(BaseModel):
    asset_id: int = Field(ge=1)
    side: Literal['buy', 'sell']
    quantity: float = Field(gt=0)
    price: float = Field(ge=0)
    fees: float = Field(default=0, ge=0)
    taxes: float = Field(default=0, ge=0)
    notes: str | None = Field(default=None, max_length=500)


class RebalanceCommitRequest(BaseModel):
    trade_at: datetime
    items: list[RebalanceCommitItemInput] = Field(min_length=1, max_length=200)


class RebalanceCommitCreatedItem(BaseModel):
    transaction_id: int
    asset_id: int
    side: Literal['buy', 'sell']
    quantity: float
    price: float


class RebalanceCommitResponse(BaseModel):
    portfolio_id: int
    requested: int
    created: int
    failed: int
    items: list[RebalanceCommitCreatedItem]
    errors: list[str]


class MarketIntradayPoint(BaseModel):
    time: str
    price: float


class MarketQuoteItem(BaseModel):
    symbol: str
    name: str
    price: float | None = None
    previous_close: float | None = None
    change: float | None = None
    change_pct: float | None = None
    ts: datetime | None = None
    error: str | None = None
    intraday: list[MarketIntradayPoint] = []
    price_source: str | None = None
    is_realtime: bool = True
    is_fallback: bool = False
    stale: bool = False
    warning: str | None = None


class MarketCategory(BaseModel):
    category: str
    label: str
    items: list[MarketQuoteItem]


class MarketQuotesResponse(BaseModel):
    categories: list[MarketCategory]


class MarketNewsItem(BaseModel):
    title: str
    publisher: str | None = None
    link: str | None = None
    published: str | None = None
    related_symbol: str | None = None
    region: str | None = None
    summary: str | None = None


class MarketNewsResponse(BaseModel):
    items: list[MarketNewsItem]


MarketCalendarCategory = Literal['central_bank', 'earnings', 'macro']
MarketCalendarImportance = Literal['high', 'medium']


class MarketCalendarEvent(BaseModel):
    id: str
    category: MarketCalendarCategory
    importance: MarketCalendarImportance
    title: str
    description: str | None = None
    day: date
    # None when only the day is known (e.g. earnings with no announced slot).
    starts_at: datetime | None = None
    time_hint: str | None = None
    region: str | None = None
    tags: list[str] = []
    # Earnings
    symbol: str | None = None
    company: str | None = None
    market_cap: float | None = None
    eps_estimate: float | None = None
    eps_actual: float | None = None
    # Macro releases, in the provider's own units
    source_name: str | None = None
    period: str | None = None
    expected: float | None = None
    previous: float | None = None
    actual: float | None = None


class MarketClosure(BaseModel):
    market: str
    city: str
    status: Literal['closed', 'early_close']
    reason: str
    # End of trading on a shortened day; None when closed or not published yet.
    closes_at: datetime | None = None


class MarketCalendarDay(BaseModel):
    day: date
    events: list[MarketCalendarEvent]
    # None when the exchange calendars do not cover the day, unlike [] (all open).
    closures: list[MarketClosure] | None = None


class MarketCalendarResponse(BaseModel):
    start_date: date
    end_date: date
    timezone: str
    days: list[MarketCalendarDay]
    warnings: list[str] = []
    generated_at: datetime


# --- Feature 2: Cash Movements ---

class CashMovementCreate(BaseModel):
    portfolio_id: int = Field(ge=1)
    side: Literal['deposit', 'withdrawal', 'dividend', 'fee', 'interest']
    trade_at: datetime
    quantity: float = Field(gt=0)
    trade_currency: str = Field(min_length=3, max_length=3, pattern='^[A-Z]{3}$')
    asset_id: int | None = Field(default=None, ge=1)
    notes: str | None = None


class CashCurrencyBreakdown(BaseModel):
    currency: str
    balance: float


class CashBreakdown(BaseModel):
    """TASK-49: components of total_cash in base currency (trade-date FX).

    All amounts are positive; total_cash = opening_balance + deposits
    - withdrawals + dividends + interest - fees - buys + sells
    + implicit_contributions (up to rounding).
    """

    opening_balance: float = 0.0
    deposits: float = 0.0
    withdrawals: float = 0.0
    dividends: float = 0.0
    interest: float = 0.0
    fees: float = 0.0
    buys: float = 0.0
    sells: float = 0.0
    implicit_contributions: float = 0.0


class CashBalanceResponse(BaseModel):
    portfolio_id: int
    total_cash: float
    currency_breakdown: list[CashCurrencyBreakdown]
    recent_movements: list[TransactionListItem]
    # TASK-47: currencies with no FX rate on or before a movement's trade date
    # (converted at the earliest stored rate, or at 1.0 with no series at all).
    fx_missing_currencies: list[str] = Field(default_factory=list)
    # TASK-49: same cash model as the performance (see CASH_MODEL_NOTE).
    implicit_contributions_total: float = 0.0
    cash_breakdown: CashBreakdown | None = None
    cash_model_note: str | None = None


class CashFlowTimelinePoint(BaseModel):
    date: str
    cumulative_cash: float
    deposits: float = 0.0
    withdrawals: float = 0.0
    dividends: float = 0.0
    fees: float = 0.0
    interest: float = 0.0


class CashFlowTimelineResponse(BaseModel):
    portfolio_id: int
    points: list[CashFlowTimelinePoint]


# --- Feature 3: CSV Import ---

class CsvImportPreviewRow(BaseModel):
    row_number: int
    valid: bool
    errors: list[str]
    trade_at: str | None = None
    isin: str | None = None
    titolo: str | None = None
    side: str | None = None
    quantity: float | None = None
    price: float | None = None
    fees: float | None = None
    taxes: float | None = None
    trade_currency: str | None = None
    notes: str | None = None
    asset_id: int | None = None
    asset_name: str | None = None
    # Ids of existing portfolio transactions this row repeats (same asset, type,
    # day, quantity, price, fees, currency). Such rows are skipped on commit
    # unless explicitly included.
    duplicate_of: list[int] = Field(default_factory=list)


CsvDateFormat = Literal['DD/MM/YYYY', 'MM/DD/YYYY', 'YYYY-MM-DD', 'DD-MM-YYYY', 'DD.MM.YYYY', 'YYYY/MM/DD']


class CsvColumnMapping(BaseModel):
    """Which file column feeds each transaction field (values are column names as they appear in the file)."""

    model_config = ConfigDict(extra='forbid')

    trade_at: str = Field(min_length=1)
    isin: str = Field(min_length=1)
    side: str = Field(min_length=1)
    quantity: str = Field(min_length=1)
    price: str = Field(min_length=1)
    trade_currency: str | None = None
    fees: str | None = None
    name: str | None = None
    date_format: CsvDateFormat = 'DD/MM/YYYY'


class CsvImportMappingInfo(BaseModel):
    source: Literal['ai', 'user']
    mapping: CsvColumnMapping
    columns: list[str]


class CsvImportPreviewResponse(BaseModel):
    batch_id: int
    filename: str | None = None
    total_rows: int
    valid_rows: int
    error_rows: int
    rows: list[CsvImportPreviewRow]
    column_mapping: CsvImportMappingInfo | None = None
    # Valid rows already present in the portfolio (excluded from the commit by default).
    duplicate_rows: int = 0
    # Non-blocking notices, e.g. the same file was already imported into this portfolio.
    warnings: list[str] = Field(default_factory=list)


class CsvImportCommitRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    # Import also the rows flagged as already present in the portfolio.
    include_duplicates: bool = False
    # Row numbers of flagged rows to import anyway (ignored when include_duplicates is true).
    include_row_numbers: list[int] = Field(default_factory=list, max_length=10000)


class CsvImportCommitResponse(BaseModel):
    batch_id: int
    committed_transactions: int
    # Rows not imported because already present in the portfolio.
    skipped_duplicates: int = 0
    skipped_duplicate_rows: list[int] = Field(default_factory=list)
    # Rows invalid in the preview (never imported).
    skipped_invalid: int = 0
    errors: list[str]


# --- Feature 4: PAC ---

class PacRuleCreate(BaseModel):
    portfolio_id: int = Field(ge=1)
    asset_id: int = Field(ge=1)
    mode: Literal['amount', 'quantity'] = 'amount'
    amount: float | None = Field(default=None, gt=0)
    quantity: float | None = Field(default=None, gt=0)
    frequency: Literal['weekly', 'biweekly', 'monthly']
    day_of_month: int | None = Field(default=None, ge=1, le=28)
    day_of_week: int | None = Field(default=None, ge=0, le=6)
    start_date: date
    end_date: date | None = None
    auto_execute: bool = False


class PacRuleRead(BaseModel):
    id: int
    portfolio_id: int
    asset_id: int
    symbol: str | None = None
    asset_name: str | None = None
    mode: Literal['amount', 'quantity']
    amount: float | None = None
    quantity: float | None = None
    frequency: Literal['weekly', 'biweekly', 'monthly']
    day_of_month: int | None = None
    day_of_week: int | None = None
    start_date: date
    end_date: date | None = None
    auto_execute: bool
    active: bool
    created_at: datetime
    updated_at: datetime


class PacRuleUpdate(BaseModel):
    mode: Literal['amount', 'quantity'] | None = None
    amount: float | None = Field(default=None, gt=0)
    quantity: float | None = Field(default=None, gt=0)
    frequency: Literal['weekly', 'biweekly', 'monthly'] | None = None
    day_of_month: int | None = Field(default=None, ge=1, le=28)
    day_of_week: int | None = Field(default=None, ge=0, le=6)
    end_date: date | None = None
    auto_execute: bool | None = None
    active: bool | None = None


class PacExecutionRead(BaseModel):
    id: int
    pac_rule_id: int
    scheduled_date: date
    status: Literal['pending', 'executed', 'skipped', 'failed']
    transaction_id: int | None = None
    executed_price: float | None = None
    executed_quantity: float | None = None
    error_message: str | None = None
    created_at: datetime
    executed_at: datetime | None = None


class AssetPricePoint(BaseModel):
    date: str
    close: float


class BenchmarkItem(BaseModel):
    asset_id: int
    symbol: str
    name: str
    # Short display name of the tracked index (e.g. "S&P 500").
    label: str | None = None


class PacExecutionConfirm(BaseModel):
    price: float = Field(gt=0)
    trade_currency: str = Field(min_length=3, max_length=3, pattern='^[A-Z]{3}$')
    fees: float = Field(default=0, ge=0)
    taxes: float = Field(default=0, ge=0)
    notes: str | None = None


# --- Advanced Performance Analytics ---

class MonthlyReturnCell(BaseModel):
    year: int
    month: int = Field(ge=1, le=12)
    return_pct: float


class YearlyReturnItem(BaseModel):
    year: int
    return_pct: float


class MonthlyReturnsResponse(BaseModel):
    portfolio_id: int
    # Vista aggregata: portfolio_id = 0 e qui gli id selezionati; None per un solo portafoglio.
    portfolio_ids: list[int] | None = None
    cells: list[MonthlyReturnCell]
    yearly_returns: list[YearlyReturnItem]
    start_date: str
    end_date: str


class YearlyPerformanceRow(BaseModel):
    year: int
    twr_pct: float | None           # None = non calcolabile (nessuna quotazione)
    mwr_pct: float | None           # rendimento di periodo, come twr_pct
    mwr_annualized_pct: float | None = None
    converged: bool                 # stesso nome e significato di MWRResult.converged
    is_partial: bool                # anno di inizio o anno in corso
    has_prices: bool                # False = buco nello storico prezzi
    start_date: str
    end_date: str
    period_days: int


class YearlyPerformanceResponse(BaseModel):
    portfolio_id: int
    # Vista aggregata: portfolio_id = 0 e qui gli id selezionati; None per un solo portafoglio.
    portfolio_ids: list[int] | None = None
    rows: list[YearlyPerformanceRow]          # crescente, come yearly_returns
    start_date: str
    end_date: str
    cashflow_basis: Literal['investor', 'trades']


class DrawdownPoint(BaseModel):
    date: str
    drawdown_pct: float


class DrawdownResponse(BaseModel):
    portfolio_id: int
    # Vista aggregata: portfolio_id = 0 e qui gli id selezionati; None per un solo portafoglio.
    portfolio_ids: list[int] | None = None
    points: list[DrawdownPoint]
    max_drawdown_pct: float
    max_drawdown_start: str | None = None
    max_drawdown_end: str | None = None
    current_drawdown_pct: float
    peak_date: str | None = None
    peak_value: float | None = None


class RollingWindowPoint(BaseModel):
    date: str
    cagr_pct: float | None = None
    volatility_pct: float | None = None
    sharpe_ratio: float | None = None


class RollingWindowsResponse(BaseModel):
    portfolio_id: int
    # Vista aggregata: portfolio_id = 0 e qui gli id selezionati; None per un solo portafoglio.
    portfolio_ids: list[int] | None = None
    window_months: int
    risk_free_rate_pct: float
    points: list[RollingWindowPoint]


class RankedPeriod(BaseModel):
    year: int
    month: int | None = None
    return_pct: float
    label: str


class HallOfFameResponse(BaseModel):
    portfolio_id: int
    # Vista aggregata: portfolio_id = 0 e qui gli id selezionati; None per un solo portafoglio.
    portfolio_ids: list[int] | None = None
    best_months: list[RankedPeriod]
    worst_months: list[RankedPeriod]
    best_years: list[RankedPeriod]
    worst_years: list[RankedPeriod]
