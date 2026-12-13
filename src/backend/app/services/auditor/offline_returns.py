"""Independent TWR / XIRR recomputation of a performance audit export (TASK-77).

Logic moved unchanged from ``scripts/audit/twr_mwr_offline_auditor.py`` (TASK-PERF-02),
which now delegates here, so the Auditor rule D-PERF-RECOMPUTE and the command-line
script share one implementation. Standard library only, no app imports.

Input: the JSON produced by ``build_performance_audit_export`` / the MCP tool
``get_aggregate_performance_audit``. Recomputes:

- TWR: product of the sub-period growth factors between consecutive flow
  dates, using ``valuation_on_flow_dates`` (end-of-day values) and the net
  flows of ``net_flows_by_date`` with ``in_twr_mwr`` true. Flows on the start
  day are inside the start value. A sub-period from flow day e to flow day d
  grows by (V_{d-1} / V_e) * (1 + r_d), r_d = (V_d - V_{d-1} - CF_d) /
  max(V_{d-1}, CF_d): the day's return is measured on the inflow when it
  exceeds the balance of the day before (a large deposit on a residual of a
  few euros). With V_{d-1} >= CF_d this is the plain (V_d - V_e - CF_d) / V_e,
  which is also used when the export has no valuation of d - 1 (older exports).
  A V_{d-1} <= 0 (value wiped out inside the sub-period) gives growth 0: the
  TWR of a window that includes a total loss stays -100%.
  Like the service, when the start value is <= 0 the chain starts on the
  first day with a positive net flow.
- XIRR: own bisection on the NPV, ACT/365, investor perspective
  (-start value, -deposits, +withdrawals, +end value), converted into the
  period return (1 + r) ** (days / 365) - 1. Same window rule as TWR (start
  moved to the first positive net flow when the start value is <= 0). When no
  annual rate in [-99%, +100000%] is a root (short windows: -2% in one day is
  ~ -99.94% a year), the search continues on the continuous rate
  delta = ln(1 + r) and the period return is exp(delta * days / 365) - 1.

``audit(export, tolerance_pp)`` compares both with ``service_results``.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

DEFAULT_TOLERANCE_PP = 0.01
RATE_LOW = -0.99
RATE_HIGH = 1000.0


def _d(value: str) -> date:
    return date.fromisoformat(value)


def valuations(export: dict[str, Any]) -> dict[date, float | None]:
    out: dict[date, float | None] = {}
    for row in export.get("valuation_on_flow_dates", []):
        v = row.get("value_eur")
        out[_d(row["date"])] = float(v) if v is not None else None
    return out


def net_flows(export: dict[str, Any]) -> dict[date, float]:
    """Net flow per date, portfolio perspective (+ money in), every flow of the window."""
    out: dict[date, float] = {}
    for row in export.get("net_flows_by_date", []):
        day = _d(row["date"])
        out[day] = out.get(day, 0.0) + float(row["amount_eur"])
    return out


def compute_twr(export: dict[str, Any]) -> dict[str, Any]:
    """Independent TWR (period %, None if not computable)."""
    start, end = _d(export["start_date"]), _d(export["end_date"])
    values = valuations(export)
    flows = net_flows(export)
    v_start = values.get(start)
    if v_start is None or v_start <= 0:
        first_in = next((d for d in sorted(flows) if start <= d <= end and flows[d] > 0), None)
        if first_in is not None:
            start = first_in
            v_start = values.get(start)
    if v_start is None or v_start <= 0:
        return {"twr_pct": None, "start_date": start.isoformat(), "subperiods": []}

    boundaries = sorted(d for d in flows if start < d <= end)
    if not boundaries or boundaries[-1] != end:
        boundaries.append(end)
    linked = 1.0
    prev_value = v_start
    prev_day = start
    subperiods = []
    for day in boundaries:
        value = values.get(day)
        if value is None:
            return {"twr_pct": None, "start_date": start.isoformat(), "subperiods": subperiods,
                    "error": f"valutazione mancante al {day.isoformat()}"}
        cf = flows.get(day, 0.0)
        if prev_value > 0:
            day_before = values.get(day - timedelta(days=1))
            if day_before is not None and day_before <= 0:
                # Value wiped out inside the sub-period: the daily chain has a
                # factor 0 on that day, whatever the flow of this day.
                growth = 0.0
            elif day_before is not None and day_before < cf:
                # Inflow larger than the balance of the day before: the day's
                # return is measured on the inflow (denominator floor).
                growth = (day_before / prev_value) * (1.0 + (value - day_before - cf) / cf)
            else:
                growth = 1.0 + (value - prev_value - cf) / prev_value
            r = growth - 1.0
            linked *= growth
            subperiods.append({"from": prev_day.isoformat(), "to": day.isoformat(), "flow": cf, "return": r})
        prev_value, prev_day = value, day
    return {"twr_pct": (linked - 1.0) * 100.0, "start_date": start.isoformat(), "subperiods": subperiods}


def xirr_start(export: dict[str, Any]) -> date:
    """Start of the XIRR window: the export start or, when its value is <= 0,
    the first day with a positive net flow (same rule as the TWR above)."""
    start, end = _d(export["start_date"]), _d(export["end_date"])
    v_start = valuations(export).get(start)
    if v_start is None or v_start <= 0:
        flows = net_flows(export)
        first_in = next((d for d in sorted(flows) if start <= d <= end and flows[d] > 0), None)
        if first_in is not None:
            return first_in
    return start


def xirr_cashflows(export: dict[str, Any]) -> list[tuple[float, float]]:
    """(years from the XIRR start ACT/365, investor amount) for the window."""
    start, end = xirr_start(export), _d(export["end_date"])
    values = valuations(export)
    out: list[tuple[float, float]] = []
    v_start = values.get(start) or 0.0
    if v_start != 0:
        out.append((0.0, -v_start))
    for day, amount in sorted(net_flows(export).items()):
        if start < day <= end and amount != 0:
            out.append(((day - start).days / 365.0, -amount))
    out.append(((end - start).days / 365.0, float(values.get(end) or 0.0)))
    return out


def npv(rate: float, cashflows: list[tuple[float, float]]) -> float:
    if rate <= -1.0:
        return math.inf
    return sum(cf / (1.0 + rate) ** t for t, cf in cashflows)


def rate_grid(low: float = RATE_LOW, high: float = RATE_HIGH) -> list[float]:
    grid = [low + i * 0.01 for i in range(int((min(high, 1.0) - low) / 0.01) + 1)]
    x = 1.0
    while x < high:
        x *= 1.1
        grid.append(min(x, high))
    return sorted(set(grid))


def find_brackets(cashflows: list[tuple[float, float]], grid: list[float] | None = None) -> list[tuple[float, float]]:
    """Intervals of the grid where the NPV changes sign (each holds a root)."""
    grid = grid or rate_grid()
    brackets = []
    prev_x, prev_f = grid[0], npv(grid[0], cashflows)
    for x in grid[1:]:
        f = npv(x, cashflows)
        if math.isfinite(prev_f) and math.isfinite(f):
            if prev_f == 0:
                brackets.append((prev_x, prev_x))
            elif prev_f * f < 0:
                brackets.append((prev_x, x))
        prev_x, prev_f = x, f
    if math.isfinite(prev_f) and prev_f == 0:
        brackets.append((prev_x, prev_x))
    return brackets


def npv_log(delta: float, cashflows: list[tuple[float, float]]) -> float:
    """NPV at the continuous annual rate delta = ln(1 + r); nan on overflow."""
    try:
        return sum(cf * math.exp(-delta * t) for t, cf in cashflows)
    except OverflowError:
        return math.nan


def log_rate_grid(cashflows: list[tuple[float, float]]) -> list[float]:
    """Continuous rates to scan, from 0 outwards (closest to 0 first).

    Log growth over the span of the flows (capped at one year) in [-25, 25]
    with step 0.01, so delta covers [-25, 25] on windows of a year or more and
    any period return between ~ -100% and e**25 on shorter ones.
    """
    span = max((t for t, _ in cashflows), default=0.0)
    if span <= 0:
        return []
    scale = min(span, 1.0)
    grid = [0.0]
    for i in range(1, 2501):
        grid.extend((i * 0.01 / scale, -i * 0.01 / scale))
    return grid


def find_log_root(cashflows: list[tuple[float, float]]) -> float | None:
    """Root of npv_log closest to delta = 0, bisected in delta."""
    grid = log_rate_grid(cashflows)
    if not grid:
        return None
    f0 = npv_log(0.0, cashflows)
    if not math.isfinite(f0):
        return None
    if f0 == 0:
        return 0.0
    last = {1: (0.0, f0), -1: (0.0, f0)}
    for x in grid[1:]:
        side = 1 if x > 0 else -1
        f = npv_log(x, cashflows)
        if not math.isfinite(f):
            continue
        if f == 0:
            return x
        prev_x, prev_f = last[side]
        if prev_f * f < 0:
            low, high, f_low = prev_x, x, prev_f
            for _ in range(300):
                mid = (low + high) / 2.0
                f_mid = npv_log(mid, cashflows)
                if f_mid == 0 or abs(high - low) < 1e-14:
                    return mid
                if f_low * f_mid < 0:
                    high = mid
                else:
                    low, f_low = mid, f_mid
            return (low + high) / 2.0
        last[side] = (x, f)
    return None


def bisect(cashflows: list[tuple[float, float]], low: float, high: float, iterations: int = 300) -> float:
    if low == high:
        return low
    f_low = npv(low, cashflows)
    for _ in range(iterations):
        mid = (low + high) / 2.0
        f_mid = npv(mid, cashflows)
        if f_mid == 0 or (high - low) < 1e-15:
            return mid
        if f_low * f_mid < 0:
            high = mid
        else:
            low, f_low = mid, f_mid
    return (low + high) / 2.0


def compute_xirr(export: dict[str, Any]) -> dict[str, Any]:
    """Independent XIRR: annual rate, period %, roots found, NPV residual."""
    start, end = xirr_start(export), _d(export["end_date"])
    days = max((end - start).days, 1)
    cashflows = xirr_cashflows(export)
    empty = {"annual_rate": None, "mwr_pct": None, "roots": [], "multiple_roots": False,
             "npv_residual": None, "cashflows": cashflows, "start_date": start.isoformat(), "days": days}
    if not (any(cf > 0 for _, cf in cashflows) and any(cf < 0 for _, cf in cashflows)):
        return empty
    roots = [bisect(cashflows, lo, hi) for lo, hi in find_brackets(cashflows)]
    if roots:
        # Several roots: report them all, use the one closest to 0 (most plausible).
        rate = min(roots, key=abs)
        mwr_pct = ((1.0 + rate) ** (days / 365.0) - 1.0) * 100.0
        residual = npv(rate, cashflows)
    else:
        # No annual rate in the grid: continuous rate (short windows).
        delta = find_log_root(cashflows)
        if delta is None:
            return empty
        try:
            mwr_pct = math.expm1(delta * days / 365.0) * 100.0
        except OverflowError:
            return empty
        try:
            rate = math.expm1(delta)
        except OverflowError:
            rate = math.inf
        roots = [rate]
        residual = npv_log(delta, cashflows)
    return {
        "annual_rate": rate,
        "mwr_pct": mwr_pct,
        "roots": roots,
        "multiple_roots": len(roots) > 1,
        "npv_residual": residual,
        "cashflows": cashflows,
        "start_date": start.isoformat(),
        "days": days,
    }


def service_rate_from_mwr_pct(mwr_pct: float | None, days: int) -> float | None:
    if mwr_pct is None:
        return None
    base = 1.0 + mwr_pct / 100.0
    if base <= 0:
        return None
    try:
        return base ** (365.0 / max(days, 1)) - 1.0
    except OverflowError:
        return None


def audit(export: dict[str, Any], tolerance_pp: float = DEFAULT_TOLERANCE_PP) -> dict[str, Any]:
    service = export.get("service_results") or {}
    s_twr = (service.get("twr") or {}).get("twr_pct")
    s_mwr = (service.get("mwr") or {}).get("mwr_pct")
    twr = compute_twr(export)
    xirr = compute_xirr(export)
    # Days of the XIRR window (the service MWR moves its start like the TWR).
    s_rate = service_rate_from_mwr_pct(s_mwr, xirr["days"])

    def row(name: str, service_value: float | None, auditor_value: float | None) -> dict[str, Any]:
        if service_value is None or auditor_value is None:
            delta = None
            ok = service_value is None and auditor_value is None
        else:
            delta = auditor_value - service_value
            ok = abs(delta) <= tolerance_pp
        return {"metric": name, "service": service_value, "auditor": auditor_value, "delta_pp": delta, "ok": ok}

    rows = [row("TWR %", s_twr, twr["twr_pct"]), row("MWR % (period)", s_mwr, xirr["mwr_pct"])]
    return {
        "rows": rows,
        "ok": all(r["ok"] for r in rows),
        "tolerance_pp": tolerance_pp,
        "twr": twr,
        "xirr": xirr,
        "service_annual_rate": s_rate,
        "service_npv_residual": npv(s_rate, xirr["cashflows"]) if s_rate is not None else None,
    }
