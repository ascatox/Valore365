from types import SimpleNamespace

import app.copilot.snapshot as snapshot_module
from app.copilot.snapshot import build_portfolio_snapshot, build_portfolio_snapshot_light
from app.copilot.streaming import _build_snapshot_guidance_block
from app.copilot_tools import format_tools_for_provider, get_allowed_tool_names_for_page_context


class _FakePerformanceService:
    def __init__(self, repo):
        self.repo = repo

    def get_performance_summary(self, portfolio_id: int, user_id: str, period: str):
        return SimpleNamespace(twr=SimpleNamespace(twr_pct=12.34))


class _FakeRepo:
    def get_summary(self, portfolio_id: int, user_id: str):
        return SimpleNamespace(
            base_currency="EUR",
            market_value=10000.0,
            cost_basis=8000.0,
            unrealized_pl=2000.0,
            unrealized_pl_pct=25.0,
            day_change=120.0,
            day_change_pct=1.2,
            cash_balance=500.0,
        )

    def get_positions(self, portfolio_id: int, user_id: str):
        return [
            SimpleNamespace(
                asset_id=1,
                symbol="VWCE",
                name="Vanguard FTSE All-World",
                weight=60.0,
                market_value=6000.0,
                unrealized_pl_pct=10.0,
                day_change_pct=0.5,
            ),
            SimpleNamespace(
                asset_id=2,
                symbol="AGGH",
                name="iShares Core Global Aggregate Bond",
                weight=40.0,
                market_value=4000.0,
                unrealized_pl_pct=4.0,
                day_change_pct=0.1,
            ),
        ]

    def get_allocation(self, portfolio_id: int, user_id: str):
        return [
            SimpleNamespace(asset_id=1, weight_pct=60.0),
            SimpleNamespace(asset_id=2, weight_pct=40.0),
        ]

    def list_portfolio_target_allocations(self, portfolio_id: int, user_id: str):
        return [
            SimpleNamespace(asset_id=1, symbol="VWCE", weight_pct=70.0),
            SimpleNamespace(asset_id=2, symbol="AGGH", weight_pct=30.0),
        ]

    def list_portfolios(self, user_id: str):
        return [SimpleNamespace(id=1, name="Core Portfolio")]

    def get_user_settings(self, user_id: str):
        return SimpleNamespace(
            fire_annual_expenses=24000.0,
            fire_annual_contribution=12000.0,
            fire_expected_return_pct=5.0,
            fire_safe_withdrawal_rate=4.0,
            fire_capital_gains_tax_rate=26.0,
            fire_current_age=35,
            fire_target_age=50,
        )

    def list_pac_rules(self, portfolio_id: int, user_id: str):
        return [
            SimpleNamespace(
                active=True,
                symbol="VWCE",
                asset_name="Vanguard FTSE All-World",
                mode="amount",
                amount=300.0,
                quantity=None,
                frequency="monthly",
                day_of_month=5,
                day_of_week=None,
                start_date="2026-01-01",
                end_date=None,
            )
        ]

    def list_pending_pac_executions(self, portfolio_id: int, user_id: str):
        return [SimpleNamespace(id=1)]


def test_dashboard_snapshot_stays_page_scoped(monkeypatch):
    monkeypatch.setattr("app.services.performance_service.PerformanceService", _FakePerformanceService)
    monkeypatch.setattr(snapshot_module, "_load_holdings", lambda repo, portfolio_id, user_id: ["holding"])
    monkeypatch.setattr(snapshot_module, "compute_weighted_ter", lambda holdings, repo: 0.22)

    snapshot = build_portfolio_snapshot_light(_FakeRepo(), 1, "user-1", page_context="dashboard")

    assert "positions" in snapshot
    assert "target_drift" in snapshot
    assert "performance" in snapshot
    assert "fire" not in snapshot
    assert "pac_plans" not in snapshot
    assert snapshot["portfolio"].get("weighted_ter_pct") is None


def test_fire_snapshot_includes_fire_but_not_target_or_pac(monkeypatch):
    monkeypatch.setattr("app.services.performance_service.PerformanceService", _FakePerformanceService)
    monkeypatch.setattr(snapshot_module, "_load_holdings", lambda repo, portfolio_id, user_id: ["holding"])
    monkeypatch.setattr(snapshot_module, "compute_weighted_ter", lambda holdings, repo: 0.22)

    snapshot = build_portfolio_snapshot_light(_FakeRepo(), 1, "user-1", page_context="fire")

    assert "fire" in snapshot
    assert "performance" in snapshot
    assert "target_drift" not in snapshot
    assert "pac_plans" not in snapshot
    assert snapshot["portfolio"].get("weighted_ter_pct") is None


def test_fire_snapshot_includes_planner_extras(monkeypatch):
    monkeypatch.setattr("app.services.performance_service.PerformanceService", _FakePerformanceService)
    monkeypatch.setattr(snapshot_module, "_load_holdings", lambda repo, portfolio_id, user_id: ["holding"])
    monkeypatch.setattr(snapshot_module, "compute_weighted_ter", lambda holdings, repo: 0.22)

    class _RepoWithPlannerExtras(_FakeRepo):
        def get_user_settings(self, user_id: str):
            settings = super().get_user_settings(user_id)
            settings.fire_capital_floor = 700000.0
            settings.fire_pension_annual = 18000.0
            settings.fire_pension_start_age = 67
            settings.fire_terminal_target_min = 200000.0
            return settings

    snapshot = build_portfolio_snapshot_light(_RepoWithPlannerExtras(), 1, "user-1", page_context="fire")

    assert snapshot["fire"]["capital_floor_today_eur"] == 700000.0
    assert snapshot["fire"]["pension_annual"] == 18000.0
    assert snapshot["fire"]["pension_start_age"] == 67
    assert "contribution_growth_pct" not in snapshot["fire"]
    assert snapshot["fire"]["terminal_capital_min_today_eur"] == 200000.0
    assert "terminal_capital_max_today_eur" not in snapshot["fire"]


def test_page_context_filters_available_tools():
    dashboard_tools = format_tools_for_provider(
        "openai",
        allowed_tool_names=get_allowed_tool_names_for_page_context("dashboard"),
    )
    fire_tools = format_tools_for_provider(
        "openai",
        allowed_tool_names=get_allowed_tool_names_for_page_context("fire"),
    )

    dashboard_names = {tool["function"]["name"] for tool in dashboard_tools}
    fire_names = {tool["function"]["name"] for tool in fire_tools}

    assert "get_monte_carlo" not in dashboard_names
    assert "get_monte_carlo" in fire_names
    assert "get_day_movers" in dashboard_names


class _FullPerformanceService:
    """One summary per period: 1y has a >= 365-day window (annualized values),
    3m has a non-computable MWR, ytd fails entirely."""

    def __init__(self, repo=None):
        self.repo = repo
        self.calls: list[str] = []

    def get_performance_summary(self, portfolio_id: int, user_id: str, period: str):
        self.calls.append(period)
        if period == "ytd":
            raise RuntimeError("no data")
        if period == "1y":
            return SimpleNamespace(
                twr=SimpleNamespace(twr_pct=8.456, twr_annualized_pct=8.401),
                mwr=SimpleNamespace(mwr_pct=9.123, mwr_annualized_pct=9.051, converged=True),
            )
        if period == "3m":
            return SimpleNamespace(
                twr=SimpleNamespace(twr_pct=2.5, twr_annualized_pct=None),
                mwr=SimpleNamespace(mwr_pct=None, mwr_annualized_pct=None, converged=False),
            )
        return SimpleNamespace(
            twr=SimpleNamespace(twr_pct=1.234, twr_annualized_pct=None),
            mwr=SimpleNamespace(mwr_pct=1.5, mwr_annualized_pct=None, converged=True),
        )


def _assert_full_performance_section(perf: dict) -> None:
    assert perf["twr_1m"] == 1.23
    assert perf["mwr_1m"] == 1.5
    assert perf["twr_3m"] == 2.5
    assert perf["mwr_3m"] is None
    assert perf["twr_1y"] == 8.46
    assert perf["mwr_1y"] == 9.12
    assert perf["twr_1y_annualized"] == 8.4
    assert perf["mwr_1y_annualized"] == 9.05
    # Annualized values only exist for windows >= 365 days.
    for key in ("twr_1m_annualized", "mwr_1m_annualized", "twr_3m_annualized", "mwr_3m_annualized"):
        assert key not in perf
    # A failed period is omitted.
    assert not any(key.endswith("ytd") or "_ytd_" in key for key in perf)
    note = perf["performance_note"]
    assert "PERIODO" in note and "non annualizzati" in note
    assert "365 giorni" in note
    assert "non calcolabile" in note


def test_light_snapshot_performance_has_twr_mwr_annualized_and_note(monkeypatch):
    services: list[_FullPerformanceService] = []

    def _factory(repo):
        service = _FullPerformanceService(repo)
        services.append(service)
        return service

    monkeypatch.setattr("app.services.performance_service.PerformanceService", _factory)
    monkeypatch.setattr(snapshot_module, "_load_holdings", lambda repo, portfolio_id, user_id: ["holding"])
    monkeypatch.setattr(snapshot_module, "compute_weighted_ter", lambda holdings, repo: 0.22)

    snapshot = build_portfolio_snapshot_light(_FakeRepo(), 1, "user-1", page_context="dashboard")

    _assert_full_performance_section(snapshot["performance"])
    # One summary per period, no extra calls.
    assert services[0].calls == ["1m", "3m", "ytd", "1y"]


def test_full_snapshot_performance_has_twr_mwr_annualized_and_note(monkeypatch):
    monkeypatch.setattr(snapshot_module, "doctor_snapshot", lambda doctor: {})
    monkeypatch.setattr(snapshot_module, "analyze_portfolio_health", lambda repo, pid, uid: None)
    perf_service = _FullPerformanceService()

    snapshot = build_portfolio_snapshot(_FakeRepo(), perf_service, 1, "user-1")

    _assert_full_performance_section(snapshot["performance"])
    assert perf_service.calls == ["1m", "3m", "ytd", "1y"]


def test_performance_section_without_mwr_attributes_keeps_twr():
    perf = snapshot_module.performance_snapshot(_FakePerformanceService(None), 1, "user-1")

    assert perf["twr_1y"] == 12.34
    assert perf["mwr_1y"] is None
    assert "twr_1y_annualized" not in perf
    assert "performance_note" in perf


def test_performance_section_empty_when_all_periods_fail():
    class _FailingService:
        def get_performance_summary(self, portfolio_id, user_id, period):
            raise RuntimeError("boom")

    assert snapshot_module.performance_snapshot(_FailingService(), 1, "user-1") == {}


def test_snapshot_guidance_skips_get_performance_when_performance_present():
    guidance = _build_snapshot_guidance_block({"performance": {"twr_1m": 1.0, "mwr_1m": 1.2}})

    assert "get_performance" in guidance
    assert "MWR" in guidance

    assert "get_performance" not in _build_snapshot_guidance_block({"positions": []})
