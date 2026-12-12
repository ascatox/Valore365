"""Portfolio snapshot builders for the Copilot context."""

from __future__ import annotations

from ..copilot_tools import PERFORMANCE_PERIODS
from ..services.performance_service import PerformanceService
from ..repository import PortfolioRepository
from ..services.portfolio_doctor import analyze_portfolio_health, compute_weighted_ter, run_monte_carlo_projection
from ..services.portfolio_doctor._holdings import _load_holdings
from ..services.rebalance import current_target_weights


def _target_drift_rows(positions, target_alloc, summary) -> list[dict]:
    """Drift rows on the same base as get_target_drift, the PAC and
    calculate_rebalance_orders: targeted holdings only, cash excluded (TASK-85/95)."""
    weights = current_target_weights(positions, target_alloc, float(summary.cash_balance or 0.0))
    rows = []
    for ta in target_alloc:
        current = weights.current_weight_pct(ta.asset_id)
        rows.append({
            "symbol": ta.symbol,
            "current_weight": round(current, 2),
            "target_weight": round(ta.weight_pct, 2),
            "drift": round(current - ta.weight_pct, 2),
        })
    return rows


_DEFAULT_LIGHT_SNAPSHOT_SCOPE: dict[str, object] = {
    "include_positions": True,
    "positions_limit": 15,
    "include_weighted_ter": True,
    "include_target_drift": True,
    "include_performance": True,
    "include_fire": True,
    "include_pac": True,
}

_LIGHT_SNAPSHOT_SCOPE_BY_PAGE: dict[str, dict[str, object]] = {
    "dashboard": {
        "include_positions": True,
        "positions_limit": 10,
        "include_weighted_ter": False,
        "include_target_drift": True,
        "include_performance": True,
        "include_fire": False,
        "include_pac": False,
    },
    "portfolio": {
        "include_positions": True,
        "positions_limit": 15,
        "include_weighted_ter": True,
        "include_target_drift": True,
        "include_performance": True,
        "include_fire": False,
        "include_pac": True,
    },
    "doctor": {
        "include_positions": True,
        "positions_limit": 12,
        "include_weighted_ter": True,
        "include_target_drift": False,
        "include_performance": False,
        "include_fire": False,
        "include_pac": False,
    },
    "fire": {
        "include_positions": True,
        "positions_limit": 10,
        "include_weighted_ter": False,
        "include_target_drift": False,
        "include_performance": True,
        "include_fire": True,
        "include_pac": False,
    },
    "xray": {
        "include_positions": True,
        "positions_limit": 12,
        "include_weighted_ter": False,
        "include_target_drift": False,
        "include_performance": False,
        "include_fire": False,
        "include_pac": False,
    },
    "transactions": {
        "include_positions": False,
        "positions_limit": 0,
        "include_weighted_ter": False,
        "include_target_drift": False,
        "include_performance": False,
        "include_fire": False,
        "include_pac": False,
    },
}


def _fire_planner_extras(user_settings) -> dict:
    """Optional FIRE planner inputs, included only when the user set them."""
    extras: dict = {}
    capital_floor = getattr(user_settings, "fire_capital_floor", 0) or 0
    contribution_growth = getattr(user_settings, "fire_contribution_growth_pct", 0) or 0
    pension_annual = getattr(user_settings, "fire_pension_annual", 0) or 0
    pension_start_age = getattr(user_settings, "fire_pension_start_age", None)
    one_off_expenses = getattr(user_settings, "fire_one_off_expenses", None) or []
    terminal_target_min = getattr(user_settings, "fire_terminal_target_min", 0) or 0
    terminal_target_max = getattr(user_settings, "fire_terminal_target_max", 0) or 0
    if capital_floor > 0:
        extras["capital_floor_today_eur"] = capital_floor
    if contribution_growth > 0:
        extras["contribution_growth_pct"] = contribution_growth
    if pension_annual > 0:
        extras["pension_annual"] = pension_annual
        if pension_start_age:
            extras["pension_start_age"] = pension_start_age
    if one_off_expenses:
        extras["one_off_expenses"] = [item.model_dump() for item in one_off_expenses]
    if terminal_target_min > 0:
        extras["terminal_capital_min_today_eur"] = terminal_target_min
    if terminal_target_max > 0:
        extras["terminal_capital_max_today_eur"] = terminal_target_max
    return extras


def doctor_snapshot(doctor) -> dict:
    """Compact Doctor section of a snapshot (single or aggregate health response)."""
    return {
        "score": doctor.score,
        "risk_level": doctor.summary.risk_level,
        "diversification": doctor.summary.diversification,
        "overlap": doctor.summary.overlap,
        "cost_efficiency": doctor.summary.cost_efficiency,
        "max_position_weight": round(doctor.metrics.max_position_weight, 2),
        "max_single_security_weight": round(doctor.metrics.max_single_security_weight, 2) if doctor.metrics.max_single_security_weight is not None else None,
        "overlap_score": round(doctor.metrics.overlap_score, 2),
        "portfolio_volatility": round(doctor.metrics.portfolio_volatility, 2) if doctor.metrics.portfolio_volatility is not None else None,
        "weighted_ter": round(doctor.metrics.weighted_ter, 2) if doctor.metrics.weighted_ter is not None else None,
        "top_alerts": [alert.message for alert in doctor.alerts[:5]],
        "top_suggestions": [suggestion.message for suggestion in doctor.suggestions[:5]],
    }


SNAPSHOT_PERFORMANCE_NOTE = (
    "twr_<periodo> e mwr_<periodo> sono rendimenti di PERIODO in percentuale (non annualizzati); "
    "TWR = time-weighted, MWR = money-weighted (XIRR, ACT/365). Solo i campi *_annualized sono "
    "annualizzati e compaiono solo per finestre di almeno 365 giorni. mwr_<periodo> nullo = MWR "
    "non calcolabile (es. non convergente o dati insufficienti), non zero."
)


def _round2(value) -> float | None:
    return round(float(value), 2) if value is not None else None


def performance_snapshot(perf_service, portfolio_id, user_id: str) -> dict:
    """Compact performance section: TWR/MWR per period from one summary per period.

    Same periods and values as the get_performance tool, so the copilot does not
    need to call it when this section is in the snapshot. A period whose summary
    fails is omitted; the note is added only when at least one period is present.
    """
    perf_data: dict = {}
    for period in PERFORMANCE_PERIODS:
        try:
            ps = perf_service.get_performance_summary(portfolio_id, user_id, period)
            twr = getattr(ps, "twr", None)
            mwr = getattr(ps, "mwr", None)
            row: dict = {
                f"twr_{period}": _round2(getattr(twr, "twr_pct", None)),
                f"mwr_{period}": _round2(getattr(mwr, "mwr_pct", None)),
            }
            twr_annualized = _round2(getattr(twr, "twr_annualized_pct", None))
            if twr_annualized is not None:
                row[f"twr_{period}_annualized"] = twr_annualized
            mwr_annualized = _round2(getattr(mwr, "mwr_annualized_pct", None))
            if mwr_annualized is not None:
                row[f"mwr_{period}_annualized"] = mwr_annualized
        except Exception:
            continue
        perf_data.update(row)
    if perf_data:
        perf_data["performance_note"] = SNAPSHOT_PERFORMANCE_NOTE
    return perf_data


def monte_carlo_snapshot(monte_carlo) -> dict:
    """Compact Monte Carlo section of a snapshot (single or aggregate projection)."""
    return {
        "annualized_mean_return_pct": round(monte_carlo.annualized_mean_return_pct, 2),
        "annualized_volatility_pct": round(monte_carlo.annualized_volatility_pct, 2),
        "return_assumption": "rendimento atteso di lungo periodo per classe di attivo (ipotesi prudenziale, non derivato dalla performance recente)",
        "horizons": monte_carlo.horizons,
        "projections": [
            {
                "year": projection.year,
                "p25": projection.p25,
                "p50": projection.p50,
                "p75": projection.p75,
            }
            for projection in monte_carlo.projections[:10]
            if projection.year > 0
        ],
    }


def _resolve_light_snapshot_scope(page_context: str | None) -> dict[str, object]:
    scope = dict(_DEFAULT_LIGHT_SNAPSHOT_SCOPE)
    if page_context and page_context in _LIGHT_SNAPSHOT_SCOPE_BY_PAGE:
        scope.update(_LIGHT_SNAPSHOT_SCOPE_BY_PAGE[page_context])
    return scope


# ---------------------------------------------------------------------------
# Lightweight snapshot builder (for agentic mode -- less tokens)
# ---------------------------------------------------------------------------

def build_portfolio_snapshot_light(
    repo: PortfolioRepository,
    portfolio_id: int,
    user_id: str,
    page_context: str | None = None,
) -> dict:
    """Build a compact snapshot for the agentic system prompt.

    Includes summary + positions + target drift so the model has enough
    context to give rich answers and decide which tools to call.
    Heavier data (doctor, monte carlo, transactions) is fetched on-demand.
    """
    scope = _resolve_light_snapshot_scope(page_context)
    summary = repo.get_summary(portfolio_id, user_id)
    positions = repo.get_positions(portfolio_id, user_id) if bool(scope["include_positions"]) or bool(scope["include_weighted_ter"]) else []

    snapshot: dict = {
        "portfolio": {
            "name": f"Portfolio #{portfolio_id}",
            "base_currency": summary.base_currency,
            "market_value": round(summary.market_value, 2),
            "cost_basis": round(summary.cost_basis, 2),
            "unrealized_pl": round(summary.unrealized_pl, 2),
            "unrealized_pl_pct": round(summary.unrealized_pl_pct, 2),
            "day_change": round(summary.day_change, 2),
            "day_change_pct": round(summary.day_change_pct, 2),
            "cash_balance": round(summary.cash_balance, 2),
        },
    }

    # Positions (page-scoped, compact)
    if bool(scope["include_positions"]):
        positions_limit = int(scope["positions_limit"])
        sorted_pos = sorted(positions, key=lambda p: p.weight, reverse=True)[:positions_limit]
        snapshot["positions"] = [
            {
                "symbol": p.symbol,
                "name": p.name,
                "weight": round(p.weight, 2),
                "market_value": round(p.market_value, 2),
                "unrealized_pl_pct": round(p.unrealized_pl_pct, 2),
                "day_change_pct": round(p.day_change_pct, 2) if p.day_change_pct else 0,
            }
            for p in sorted_pos
        ]

    # Enrichment: position count and weighted TER
    if positions:
        snapshot["portfolio"]["total_positions"] = len(positions)
    if bool(scope["include_weighted_ter"]):
        try:
            holdings = _load_holdings(repo, portfolio_id, user_id)
            wter = compute_weighted_ter(holdings, repo)
            if wter is not None:
                snapshot["portfolio"]["weighted_ter_pct"] = round(wter, 3)
        except Exception:
            pass

    # Target drift (if targets exist)
    if bool(scope["include_target_drift"]):
        try:
            target_alloc = repo.list_portfolio_target_allocations(portfolio_id, user_id)
            if target_alloc:
                snapshot["target_drift"] = _target_drift_rows(
                    positions or repo.get_positions(portfolio_id, user_id) or [], target_alloc, summary,
                )
        except Exception:
            pass

    # Performance summary (compact -- TWR/MWR period returns, annualized when >= 1 year)
    if bool(scope["include_performance"]):
        try:
            from ..services.performance_service import PerformanceService
            perf_service = PerformanceService(repo)
            perf_data = performance_snapshot(perf_service, portfolio_id, user_id)
            if perf_data:
                snapshot["performance"] = perf_data
        except Exception:
            pass

    # Resolve actual portfolio name
    try:
        portfolios = repo.list_portfolios(user_id)
        for p in portfolios:
            if p.id == portfolio_id:
                snapshot["portfolio"]["name"] = p.name
                break
    except Exception:
        pass

    # FIRE settings (if configured)
    if bool(scope["include_fire"]):
        try:
            user_settings = repo.get_user_settings(user_id)
            if user_settings.fire_annual_expenses > 0:
                swr = user_settings.fire_safe_withdrawal_rate or 4
                fire_target = user_settings.fire_annual_expenses / (swr / 100)
                coverage_pct = (summary.market_value / fire_target * 100) if fire_target > 0 else 0
                fire_data: dict = {
                    "annual_expenses": user_settings.fire_annual_expenses,
                    "annual_contribution": user_settings.fire_annual_contribution,
                    "expected_return_pct": user_settings.fire_expected_return_pct,
                    "safe_withdrawal_rate_pct": swr,
                    "capital_gains_tax_rate_pct": user_settings.fire_capital_gains_tax_rate,
                    "fire_target": round(fire_target, 0),
                    "coverage_pct": round(coverage_pct, 1),
                }
                if user_settings.fire_current_age:
                    fire_data["current_age"] = user_settings.fire_current_age
                if user_settings.fire_target_age:
                    fire_data["target_age"] = user_settings.fire_target_age
                fire_data.update(_fire_planner_extras(user_settings))
                snapshot["fire"] = fire_data
        except Exception:
            pass

    # Active PAC rules and pending executions
    if bool(scope["include_pac"]):
        try:
            pac_rules = repo.list_pac_rules(portfolio_id, user_id)
            active_rules = [r for r in pac_rules if r.active]
            if active_rules:
                pending_execs = repo.list_pending_pac_executions(portfolio_id, user_id)
                snapshot["pac_plans"] = {
                    "active_rules": [
                        {
                            "symbol": r.symbol,
                            "asset_name": r.asset_name,
                            "mode": r.mode,
                            "amount": r.amount,
                            "quantity": r.quantity,
                            "frequency": r.frequency,
                            "day_of_month": r.day_of_month,
                            "day_of_week": r.day_of_week,
                            "start_date": str(r.start_date),
                            "end_date": str(r.end_date) if r.end_date else None,
                        }
                        for r in active_rules
                    ],
                    "pending_executions_count": len(pending_execs),
                }
        except Exception:
            pass

    return snapshot


def build_aggregate_snapshot_light(
    repo: PortfolioRepository,
    portfolio_ids: list[int],
    user_id: str,
    page_context: str | None = None,
) -> dict:
    """Build a combined snapshot from multiple portfolios for the agentic system prompt."""
    scope = _resolve_light_snapshot_scope(page_context)
    all_positions: list[dict] = []
    total_market_value = 0.0
    total_cost_basis = 0.0
    total_unrealized_pl = 0.0
    total_day_change = 0.0
    total_cash = 0.0
    base_currency = "EUR"
    portfolio_names: list[str] = []

    try:
        portfolios = repo.list_portfolios(user_id)
        name_map = {p.id: p.name for p in portfolios}
    except Exception:
        name_map = {}

    for pid in portfolio_ids:
        try:
            s = repo.get_summary(pid, user_id)
            total_market_value += s.market_value
            total_cost_basis += s.cost_basis
            total_unrealized_pl += s.unrealized_pl
            total_day_change += s.day_change
            total_cash += s.cash_balance
            base_currency = s.base_currency
            portfolio_names.append(name_map.get(pid, f"Portfolio #{pid}"))

            if bool(scope["include_positions"]):
                positions = repo.get_positions(pid, user_id)
                for p in positions:
                    all_positions.append({
                        "symbol": p.symbol,
                        "name": p.name,
                        "market_value": p.market_value,
                        "weight": p.weight,
                        "unrealized_pl_pct": p.unrealized_pl_pct,
                        "day_change_pct": p.day_change_pct or 0,
                        "portfolio": name_map.get(pid, f"#{pid}"),
                    })
        except Exception:
            continue

    # Recalculate weights based on total market value
    if bool(scope["include_positions"]) and total_market_value > 0:
        for pos in all_positions:
            pos["weight"] = round(pos["market_value"] / total_market_value * 100, 2)

    sorted_pos: list[dict] = []
    if bool(scope["include_positions"]):
        sorted_pos = sorted(all_positions, key=lambda p: p["market_value"], reverse=True)[: int(scope["positions_limit"])]
        for pos in sorted_pos:
            pos["market_value"] = round(pos["market_value"], 2)
            pos["unrealized_pl_pct"] = round(pos["unrealized_pl_pct"], 2)
            pos["day_change_pct"] = round(pos["day_change_pct"], 2)

    unrealized_pl_pct = (total_unrealized_pl / total_cost_basis * 100) if total_cost_basis > 0 else 0
    day_change_pct = (total_day_change / (total_market_value - total_day_change) * 100) if (total_market_value - total_day_change) > 0 else 0

    snapshot: dict = {
        "aggregate_portfolio": {
            "portfolios": portfolio_names,
            "portfolio_count": len(portfolio_ids),
            "base_currency": base_currency,
            "market_value": round(total_market_value, 2),
            "cost_basis": round(total_cost_basis, 2),
            "unrealized_pl": round(total_unrealized_pl, 2),
            "unrealized_pl_pct": round(unrealized_pl_pct, 2),
            "day_change": round(total_day_change, 2),
            "day_change_pct": round(day_change_pct, 2),
            "cash_balance": round(total_cash, 2),
        },
    }
    if sorted_pos:
        snapshot["positions"] = sorted_pos

    # FIRE settings
    if bool(scope["include_fire"]):
        try:
            user_settings = repo.get_user_settings(user_id)
            if user_settings.fire_annual_expenses > 0:
                swr = user_settings.fire_safe_withdrawal_rate or 4
                fire_target = user_settings.fire_annual_expenses / (swr / 100)
                coverage_pct = (total_market_value / fire_target * 100) if fire_target > 0 else 0
                fire_data: dict = {
                    "annual_expenses": user_settings.fire_annual_expenses,
                    "annual_contribution": user_settings.fire_annual_contribution,
                    "expected_return_pct": user_settings.fire_expected_return_pct,
                    "safe_withdrawal_rate_pct": swr,
                    "capital_gains_tax_rate_pct": user_settings.fire_capital_gains_tax_rate,
                    "fire_target": round(fire_target, 0),
                    "coverage_pct": round(coverage_pct, 1),
                }
                if user_settings.fire_current_age:
                    fire_data["current_age"] = user_settings.fire_current_age
                if user_settings.fire_target_age:
                    fire_data["target_age"] = user_settings.fire_target_age
                fire_data.update(_fire_planner_extras(user_settings))
                snapshot["fire"] = fire_data
        except Exception:
            pass

    # Active PAC rules across all portfolios
    if bool(scope["include_pac"]):
        try:
            all_pac_rules: list[dict] = []
            total_pending = 0
            for pid in portfolio_ids:
                try:
                    pac_rules = repo.list_pac_rules(pid, user_id)
                    active_rules = [r for r in pac_rules if r.active]
                    if active_rules:
                        pending_execs = repo.list_pending_pac_executions(pid, user_id)
                        total_pending += len(pending_execs)
                        for r in active_rules:
                            all_pac_rules.append({
                                "symbol": r.symbol,
                                "asset_name": r.asset_name,
                                "portfolio": name_map.get(pid, f"#{pid}"),
                                "mode": r.mode,
                                "amount": r.amount,
                                "quantity": r.quantity,
                                "frequency": r.frequency,
                                "day_of_month": r.day_of_month,
                                "day_of_week": r.day_of_week,
                                "start_date": str(r.start_date),
                                "end_date": str(r.end_date) if r.end_date else None,
                            })
                except Exception:
                    continue
            if all_pac_rules:
                snapshot["pac_plans"] = {
                    "active_rules": all_pac_rules,
                    "pending_executions_count": total_pending,
                }
        except Exception:
            pass

    return snapshot


# ---------------------------------------------------------------------------
# Full snapshot builder (for non-agentic / fallback mode)
# ---------------------------------------------------------------------------

def build_portfolio_snapshot(
    repo: PortfolioRepository,
    perf_service: PerformanceService,
    portfolio_id: int,
    user_id: str,
) -> dict:
    """Build a compact JSON snapshot of the portfolio for the LLM context."""
    summary = repo.get_summary(portfolio_id, user_id)
    positions = repo.get_positions(portfolio_id, user_id)

    # Target allocation (may not exist)
    try:
        target_alloc = repo.list_portfolio_target_allocations(portfolio_id, user_id)
    except Exception:
        target_alloc = []

    # Best/worst performers
    try:
        target_perf = repo.get_portfolio_target_performance(portfolio_id, user_id)
        best = {"symbol": target_perf.best.symbol, "day_change_pct": target_perf.best.day_change_pct} if target_perf.best else None
        worst = {"symbol": target_perf.worst.symbol, "day_change_pct": target_perf.worst.day_change_pct} if target_perf.worst else None
    except Exception:
        best = worst = None

    # Performance summary (TWR/MWR period returns, annualized when >= 1 year)
    perf_data = performance_snapshot(perf_service, portfolio_id, user_id)

    # Limit positions to top 30 by weight
    sorted_positions = sorted(positions, key=lambda p: p.weight, reverse=True)[:30]
    pos_list = [
        {
            "symbol": p.symbol,
            "name": p.name,
            "weight": round(p.weight, 2),
            "market_value": round(p.market_value, 2),
            "unrealized_pl_pct": round(p.unrealized_pl_pct, 2),
            "day_change_pct": round(p.day_change_pct, 2) if p.day_change_pct else 0,
        }
        for p in sorted_positions
    ]

    # Target drift (same weights as get_target_drift, TASK-85)
    drift_list = _target_drift_rows(positions, target_alloc, summary) if target_alloc else []

    snapshot = {
        "portfolio": {
            "name": f"Portfolio #{portfolio_id}",
            "base_currency": summary.base_currency,
            "market_value": round(summary.market_value, 2),
            "cost_basis": round(summary.cost_basis, 2),
            "unrealized_pl": round(summary.unrealized_pl, 2),
            "unrealized_pl_pct": round(summary.unrealized_pl_pct, 2),
            "day_change": round(summary.day_change, 2),
            "day_change_pct": round(summary.day_change_pct, 2),
            "cash_balance": round(summary.cash_balance, 2),
        },
        "positions": pos_list,
        "performance": perf_data,
    }

    try:
        snapshot["doctor"] = doctor_snapshot(analyze_portfolio_health(repo, portfolio_id, user_id))
    except Exception:
        pass

    try:
        snapshot["doctor_monte_carlo"] = monte_carlo_snapshot(run_monte_carlo_projection(repo, portfolio_id, user_id))
    except Exception:
        pass

    if drift_list:
        snapshot["target_drift"] = drift_list
    if best:
        snapshot["best_performer"] = best
    if worst:
        snapshot["worst_performer"] = worst

    # Replace portfolio name with actual name
    try:
        portfolios = repo.list_portfolios(user_id)
        for p in portfolios:
            if p.id == portfolio_id:
                snapshot["portfolio"]["name"] = p.name
                break
    except Exception:
        pass

    # Active PAC rules and pending executions
    try:
        pac_rules = repo.list_pac_rules(portfolio_id, user_id)
        active_rules = [r for r in pac_rules if r.active]
        if active_rules:
            pending_execs = repo.list_pending_pac_executions(portfolio_id, user_id)
            snapshot["pac_plans"] = {
                "active_rules": [
                    {
                        "symbol": r.symbol,
                        "asset_name": r.asset_name,
                        "mode": r.mode,
                        "amount": r.amount,
                        "quantity": r.quantity,
                        "frequency": r.frequency,
                        "day_of_month": r.day_of_month,
                        "day_of_week": r.day_of_week,
                        "start_date": str(r.start_date),
                        "end_date": str(r.end_date) if r.end_date else None,
                    }
                    for r in active_rules
                ],
                "pending_executions_count": len(pending_execs),
            }
    except Exception:
        pass

    return snapshot
