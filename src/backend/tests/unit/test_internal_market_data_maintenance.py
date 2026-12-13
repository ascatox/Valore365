"""TASK-100: manutenzione dei dati di mercato con il token della sincronizzazione (GitHub Actions).

- GET/POST /api/internal/maintenance/quote-currency[/apply]: stesse risposte degli
  endpoint admin, stesso servizio (piano ricalcolato lato server), stesso token e
  rate limit di /api/internal/market-data/sync;
- POST /api/internal/market-data/sync?lookback_days=N: ricostruzione dello storico
  (trigger 'admin_rebuild', finestra forzata); senza il parametro nulla cambia;
- workflow .github/workflows/market-data-maintenance.yml: YAML, sintassi bash e,
  con jq disponibile, esecuzione dei passi con un curl finto.

Nessun database né rete: repository, client del provider e storico sono fake.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.api.routes_internal import register_internal_routes
from tests.unit.test_admin_market_data_maintenance import (
    APPLY as ADMIN_APPLY,
    PREVIEW as ADMIN_PREVIEW,
    _client as _admin_client,
    _realign,
    _sync_repo,
)
from tests.unit.test_task54_market_data_sync import (
    TOKEN,
    TUESDAY_NIGHT,
    FakeHistorical,
    SharedAdvisoryLock,
    _auth,
    _service,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "market-data-maintenance.yml"
PREVIEW = "/api/internal/maintenance/quote-currency"
APPLY = "/api/internal/maintenance/quote-currency/apply"
SYNC = "/api/internal/market-data/sync"
STATUS = "/api/internal/market-data/sync/status"


class _NoSync:
    def __getattr__(self, name):
        raise AssertionError(f"market_data_sync.{name} must not be called")


class _NoRealign:
    def __getattr__(self, name):
        raise AssertionError(f"realign_service.{name} must not be called")


def _client(*, realign_service=None, market_data_sync=None, **settings):
    values = dict(
        market_data_sync_token=TOKEN, trusted_proxy_ips_list=[],
        market_data_sync_rate_limit_requests=10, market_data_sync_status_rate_limit_requests=240,
        market_data_sync_auth_failure_limit_requests=30, market_data_sync_rate_limit_window_seconds=3600,
    )
    values.update(settings)
    app = FastAPI()
    router = APIRouter()
    register_internal_routes(
        router,
        settings=SimpleNamespace(**values),
        market_data_sync=market_data_sync or _NoSync(),
        realign_service=realign_service or _NoRealign(),
    )
    app.include_router(router, prefix="/api")
    return TestClient(app), app


def _calls(client, headers):
    return [
        client.get(PREVIEW, headers=headers).status_code,
        client.post(APPLY, json={"asset_ids": [1]}, headers=headers).status_code,
        # Invalid body and query: the token is checked first.
        client.post(APPLY, content=b"not json", headers=headers).status_code,
        client.post(f"{SYNC}?lookback_days=2000", headers=headers).status_code,
        client.post(f"{SYNC}?lookback_days=5", headers=headers).status_code,
    ]


# --- token ------------------------------------------------------------------------------


def test_maintenance_endpoints_disabled_without_token():
    client, _ = _client(market_data_sync_token="")

    assert _calls(client, _auth()) == [404] * 5
    response = client.get(PREVIEW, headers=_auth())
    assert response.json()["error"]["code"] == "not_found"


def test_maintenance_endpoints_reject_missing_or_wrong_token():
    client, _ = _client()

    assert _calls(client, _auth("wrong")) == [401] * 5
    assert _calls(client, {}) == [401] * 5
    response = client.post(APPLY, json={"asset_ids": [1]}, headers=_auth("wrong"))
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert TOKEN not in response.text


def test_maintenance_endpoints_share_the_sync_rate_limit():
    service, _, _, _ = _realign()
    repo = _sync_repo()
    client, _ = _client(
        realign_service=service, market_data_sync=_service(repo), market_data_sync_rate_limit_requests=2,
    )

    assert client.get(PREVIEW, headers=_auth()).status_code == 200
    assert client.get(PREVIEW, headers=_auth()).status_code == 200
    limited = client.post(f"{SYNC}?lookback_days=2000", headers=_auth())
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1
    assert client.post(APPLY, json={"asset_ids": [1]}, headers=_auth()).status_code == 429
    assert repo.runs == []
    # Status keeps its own budget.
    assert client.get(STATUS, headers=_auth()).status_code == 200


# --- valuta di quotazione ------------------------------------------------------------------


def test_preview_returns_the_admin_payload_without_writes(caplog):
    internal_service, repo, info, historical = _realign()
    admin_service, _, _, _ = _realign()
    client, _ = _client(realign_service=internal_service)
    admin, _ = _admin_client(realign_service=admin_service)

    with caplog.at_level("INFO"):
        response = client.get(PREVIEW, headers=_auth())

    assert response.status_code == 200
    assert response.json() == admin.get(ADMIN_PREVIEW).json()
    assert [c["asset_id"] for c in response.json()["changes"]] == [1, 2]
    assert repo.candidate_calls == [{"provider": "yfinance", "asset_ids": None, "limit": 0}]
    assert repo.update_calls == [] and historical.calls == []
    assert "internal quote_currency preview" in caplog.text and TOKEN not in caplog.text


def test_apply_returns_the_admin_payload_and_recomputes_the_plan():
    internal_service, repo, info, historical = _realign()
    admin_service, admin_repo, _, admin_historical = _realign()
    client, _ = _client(realign_service=internal_service)
    admin, _ = _admin_client(realign_service=admin_service)
    # Currencies sent by the caller are ignored: only the ids count.
    body = {"asset_ids": [2, 1, 3, 99, 1], "changes": [{"asset_id": 1, "provider": "JPY"}]}

    response = client.post(APPLY, json=body, headers=_auth())

    assert response.status_code == 200
    assert response.json() == admin.post(ADMIN_APPLY, json=body).json()
    payload = response.json()
    assert payload["applied_count"] == 2 and payload["requested"] == 4
    assert [(c["asset_id"], c["provider"]) for c in payload["applied"]] == [(1, "USD"), (2, "GBX")]
    # Plan recomputed server side for the requested ids only, conditional update, 2000 days of FX.
    assert repo.candidate_calls == [{"provider": "yfinance", "asset_ids": [1, 2, 3, 99], "limit": 0}]
    assert sorted(info.calls) == ["AAPL", "SE15.L", "VWCE.MI"]
    assert repo.update_calls == [[(1, "EUR", "USD"), (2, "EUR", "GBX")]] == admin_repo.update_calls
    assert historical.calls == [{"pairs": [("GBP", "EUR"), ("USD", "EUR")], "days": 2000}] == admin_historical.calls
    assert repo.rows[1]["quote_currency"] == "USD" and repo.rows[2]["quote_currency"] == "GBX"


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"asset_ids": []}), json.dumps({"asset_ids": list(range(1, 502))}), json.dumps({"asset_ids": [0]}),
        json.dumps({"asset_ids": [-3]}), json.dumps({"asset_ids": ["x"]}), json.dumps({}), "", "not json", "[1, 2]",
    ],
)
def test_apply_rejects_invalid_bodies(content):
    service, repo, info, _ = _realign()
    client, _ = _client(realign_service=service)

    response = client.post(APPLY, content=content.encode(), headers={**_auth(), "Content-Type": "application/json"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert repo.candidate_calls == [] and info.calls == []


def test_apply_accepts_the_maximum_number_of_ids():
    service, repo, _, _ = _realign()
    client, _ = _client(realign_service=service)

    response = client.post(APPLY, json={"asset_ids": list(range(1, 501))}, headers=_auth())

    assert response.status_code == 200
    assert len(repo.candidate_calls[-1]["asset_ids"]) == 500


# --- ricostruzione dello storico ------------------------------------------------------------


@pytest.mark.parametrize("value", ["29", "2001", "0", "-5", "abc", "30.5", "", "1e3"])
def test_sync_rejects_lookback_days_out_of_range(value):
    repo = _sync_repo()
    client, _ = _client(market_data_sync=_service(repo))

    response = client.post(f"{SYNC}?lookback_days={value}", headers=_auth())

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert repo.runs == []


def test_sync_with_lookback_days_starts_a_forced_rebuild_even_when_up_to_date(caplog):
    repo = _sync_repo()
    bars = {"VWCE.MI": date(2026, 11, 3), "AAPL": date(2026, 11, 3), "SPY": date(2026, 11, 3), "QQQ": date(2026, 11, 3)}
    historical = FakeHistorical(repo, bars=bars)
    sync = _service(repo, historical=historical)
    client, _ = _client(market_data_sync=sync)
    assert client.post(SYNC, headers=_auth()).status_code == 202  # normal run: data up to date now
    assert client.post(SYNC, headers=_auth()).json()["status"] == "up_to_date"
    historical.bar_calls.clear()
    historical.fx_calls.clear()

    with caplog.at_level("INFO"):
        response = client.post(f"{SYNC}?lookback_days=2000&force=false", headers=_auth())

    assert response.status_code == 202
    assert response.json() == {"run_id": 2, "status": "running", "lookback_days": 2000}
    run = repo.runs[1]
    assert run["trigger"] == "admin_rebuild" and run["status"] == "success"
    assert [c["days"] for c in historical.bar_calls] == [2000, 2000]  # bars + benchmarks
    assert historical.bar_calls[0]["now"] == TUESDAY_NIGHT
    assert historical.fx_calls == [{"pairs": [("USD", "EUR")], "days": 2000}]
    assert [s["name"] for s in run["steps"]] == ["quotes", "bars", "fx", "benchmarks"]
    assert "external rebuild accepted run_id=2 lookback_days=2000" in caplog.text
    assert TOKEN not in caplog.text
    # The status endpoint reports the rebuild.
    status = client.get(STATUS, headers=_auth()).json()
    assert status["last_run"]["run_id"] == 2 and status["last_run"]["trigger"] == "admin_rebuild"


def test_sync_lookback_days_follows_the_parameter():
    repo = _sync_repo()
    historical = FakeHistorical(repo)
    client, _ = _client(market_data_sync=_service(repo, historical=historical))

    response = client.post(f"{SYNC}?lookback_days=30", headers=_auth())

    assert response.status_code == 202 and response.json()["lookback_days"] == 30
    assert historical.bar_calls[0]["days"] == 30 and historical.fx_calls[0]["days"] == 30


def test_sync_with_lookback_days_answers_409_with_the_run_id_when_running():
    repo = _sync_repo()
    lock = SharedAdvisoryLock()
    client, _ = _client(market_data_sync=_service(repo, lock=lock))
    repo.create_market_data_sync_run("external")  # another process is syncing
    lock.held = True

    response = client.post(f"{SYNC}?lookback_days=2000", headers=_auth())

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "already_running" and body["run_id"] == 1
    assert body["error"]["code"] == "already_running"
    assert len(repo.runs) == 1


class _RecordingSync:
    def __init__(self, needs=True) -> None:
        self.needs = needs
        self.calls: list[tuple] = []

    def needs_sync(self):
        return self.needs

    def overview(self):
        return {"last_success": None}

    def start_in_background(self, trigger, **kwargs):
        from app.services.market_data_sync import SyncStarted

        self.calls.append((trigger, kwargs))
        return SyncStarted(run_id=5)


def test_sync_without_lookback_days_is_unchanged():
    sync = _RecordingSync()
    client, _ = _client(market_data_sync=sync)

    response = client.post(SYNC, headers=_auth())

    assert response.status_code == 202 and response.json() == {"run_id": 5, "status": "running"}
    assert sync.calls == [("external", {})]

    sync.needs = False
    up_to_date = client.post(SYNC, headers=_auth())
    assert up_to_date.status_code == 200 and up_to_date.json()["status"] == "up_to_date"
    assert client.post(f"{SYNC}?force=true", headers=_auth()).status_code == 202
    assert sync.calls == [("external", {}), ("external", {})]

    client.post(f"{SYNC}?lookback_days=365", headers=_auth())
    assert sync.calls[-1] == ("admin_rebuild", {"lookback_days": 365})


# --- app vera ------------------------------------------------------------------------------------


def test_main_app_registers_the_internal_maintenance_endpoints(monkeypatch):
    import app.main as api_main

    client = TestClient(api_main.app)
    assert api_main.settings.market_data_sync_token == ""
    response = client.get(PREVIEW, headers=_auth())
    # The guard's own 404 (the workflow tells it apart from a missing route: {"detail": "Not Found"}).
    assert response.status_code == 404 and response.json()["error"]["code"] == "not_found"
    assert client.post(APPLY, json={"asset_ids": [1]}, headers=_auth()).status_code == 404
    assert client.get("/api/internal/maintenance/missing", headers=_auth()).json() == {"detail": "Not Found"}

    monkeypatch.setattr(api_main.settings, "market_data_sync_token", TOKEN)
    assert client.get(PREVIEW, headers=_auth("wrong")).status_code == 401
    assert client.post(APPLY, json={"asset_ids": [1]}, headers=_auth("wrong")).status_code == 401
    # Out of range lookback_days: the internal 422, not the app-wide validation handler.
    bad = client.post(f"{SYNC}?lookback_days=1", headers=_auth())
    assert bad.status_code == 422 and "lookback_days" in bad.json()["error"]["message"]

    paths = api_main.app.openapi().get("paths", {})
    assert not any("internal" in path for path in paths)


# --- workflow ---------------------------------------------------------------------------------------


def _workflow():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return workflow, workflow.get("on", workflow.get(True))


def test_workflow_file_is_valid_and_never_prints_the_token():
    workflow, triggers = _workflow()
    sync_workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "market-data-sync.yml").read_text())

    assert set(triggers) == {"workflow_dispatch"}
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["mode"]["type"] == "choice" and inputs["mode"]["options"] == ["preview", "apply"]
    assert inputs["mode"]["default"] == "preview"
    assert inputs["asset_ids"]["default"] == "" and inputs["rebuild_days"]["default"] == "0"
    # Never overlaps the daily sync.
    assert workflow["concurrency"] == sync_workflow["concurrency"]
    job = workflow["jobs"]["maintenance"]
    assert "secrets.MARKET_DATA_SYNC_TOKEN" in job["env"]["SYNC_TOKEN"]
    assert "secrets.VALORE365_API_BASE_URL" in job["env"]["API_BASE_URL"]
    assert job["timeout-minutes"] >= 60
    steps = job["steps"]
    assert not any("uses" in step for step in steps)
    scripts = [step["run"] for step in steps]
    script = "\n".join(scripts)
    # Inputs reach the scripts only through env, never interpolated.
    assert not any("${{" in s for s in scripts)
    for path in ("/api/health", PREVIEW, APPLY, "/api/internal/market-data/sync?lookback_days=", STATUS):
        assert path in script
    assert "sleep 20" in script and "SECONDS + 2400" in script
    assert 'echo "${SYNC_TOKEN}' not in script and "echo $SYNC_TOKEN" not in script
    assert "-H \"Authorization" not in script and script.count("curl -sS -K -") == 4
    assert "Endpoint non ancora presente: il deploy su Render con questa versione non è ancora attivo" in script


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash non disponibile")
def test_workflow_scripts_are_valid_bash():
    workflow, _ = _workflow()
    for step in workflow["jobs"]["maintenance"]["steps"]:
        result = subprocess.run(["bash", "-n"], input=step["run"], text=True, capture_output=True)
        assert result.returncode == 0, f"{step['name']}: {result.stderr}"


# Esecuzione dei passi con un curl finto: risposte dalla tabella, chiamate registrate.
FAKE_CURL = r'''
import json, os, sys
args = sys.argv[1:]
out, method, data, url, i = None, "GET", None, None, 0
while i < len(args):
    a = args[i]
    if a in ("-o", "-w", "-X", "--max-time", "--data-binary", "-K"):
        value = args[i + 1]
        if a == "-o": out = value
        if a == "-X": method = value
        if a == "--data-binary": data = value
        i += 2
        continue
    if not a.startswith("-"): url = a
    i += 1
config = sys.stdin.read() if "-K" in args else ""
path = "/" + url.split("://", 1)[1].split("/", 1)[1]
routes = json.load(open(os.environ["FAKE_ROUTES"]))
code, payload = routes.get(f"{method} {path}") or routes.get(f"{method} {path.split('?')[0]}") or (404, {"detail": "Not Found"})
with open(os.environ["FAKE_LOG"], "a") as log:
    body = open(data[1:]).read() if data else None
    log.write(json.dumps({"call": f"{method} {path}", "argv": args, "config": config, "body": body}) + "\n")
if out and out != "/dev/null":
    open(out, "w").write(json.dumps(payload))
sys.stdout.write(str(code))
'''


def _routes(changes=2, skipped=1, rebuild=(202, {"run_id": 7, "status": "running", "lookback_days": 2000})):
    preview = {
        "provider": "yfinance", "candidates": changes + skipped,
        "changes": [
            {"asset_id": i, "symbol": f"S{i}", "provider_symbol": f"S{i}.L", "stored": "EUR", "provider": "GBX",
             "portfolio_count": 1}
            for i in range(1, changes + 1)
        ],
        "skipped": [
            {"asset_id": 100 + i, "symbol": f"K{i}%", "provider_symbol": None, "reason": "errore del provider"}
            for i in range(skipped)
        ],
    }
    apply = {
        "requested": 3, "applied": preview["changes"][:2], "applied_count": 2,
        "not_applied": [{"asset_id": 99, "reason": "nessuna modifica necessaria"}], "portfolios_affected": 1,
        "fx_days": 2000, "fx_pairs_requested": ["GBP/EUR"], "fx_pairs_updated": [], "fx_pairs_no_data": [],
        "fx_pairs_failed": ["GBP/EUR"],
    }
    run = {
        "run_id": 7, "trigger": "admin_rebuild", "status": "success", "assets_requested": 3, "assets_updated": 3,
        "assets_failed": 0, "error": None,
        "steps": [{"name": n, "status": "ok", "requested": 3, "updated": 3, "failed": 0} for n in
                  ("quotes", "bars", "fx", "benchmarks")],
    }
    return {
        "GET /api/health": [200, {}],
        f"GET {PREVIEW}": [200, preview],
        f"POST {APPLY}": [200, apply],
        f"POST {SYNC}": list(rebuild),
        f"GET {STATUS}": [200, {"last_run": run, "running": None, "lagging": []}],
    }


def _run_workflow(tmp_path, routes, *, mode="preview", asset_ids="", rebuild_days="0"):
    """Run the steps like the runner (bash -e, GITHUB_OUTPUT per step, if: conditions): {step: output}, calls."""
    workflow, _ = _workflow()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(f"#!{sys.executable}\n{FAKE_CURL}")
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    for tool in ("curl", "sleep"):
        (bin_dir / tool).chmod(0o755)
    (tmp_path / "routes.json").write_text(json.dumps(routes))
    summary = tmp_path / "summary.md"
    summary.touch()
    env = dict(
        os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", FAKE_ROUTES=str(tmp_path / "routes.json"),
        FAKE_LOG=str(tmp_path / "calls.log"), GITHUB_STEP_SUMMARY=str(summary),
        API_BASE_URL="https://api.example.test/", SYNC_TOKEN=TOKEN,
        MODE=mode, ASSET_IDS_INPUT=asset_ids, REBUILD_DAYS_INPUT=rebuild_days,
    )
    outputs: dict[str, dict] = {}

    def value(expr: str) -> str:
        _, step_id, _, name = expr.strip()[3:-2].strip().split(".")
        return outputs.get(step_id, {}).get(name, "")

    def enabled(condition: str | None) -> bool:
        if condition is None:
            return True
        if condition == "inputs.mode == 'apply'":
            return mode == "apply"
        left, op, right = condition.split(" ")
        _, step_id, _, name = left.split(".")
        actual = outputs.get(step_id, {}).get(name, "")
        return (actual == right.strip("'")) == (op == "==")

    logs: dict[str, str] = {}
    for step in workflow["jobs"]["maintenance"]["steps"]:
        if not enabled(step.get("if")):
            continue
        out_file = tmp_path / "output.txt"
        out_file.write_text("")
        step_env = {**env, "GITHUB_OUTPUT": str(out_file)}
        step_env.update({k: value(v) for k, v in (step.get("env") or {}).items()})
        result = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", step["run"]], cwd=tmp_path, env=step_env, capture_output=True, text=True,
        )
        logs[step["name"]] = result.stdout + result.stderr
        outputs[step.get("id", step["name"])] = dict(
            line.split("=", 1) for line in out_file.read_text().splitlines() if "=" in line
        )
        if result.returncode != 0:
            logs["failed"] = step["name"]
            break
    calls_file = tmp_path / "calls.log"
    calls = [json.loads(line) for line in calls_file.read_text().splitlines()] if calls_file.exists() else []
    return logs, calls, summary.read_text()


def _annotations(log: str, kind: str = "notice") -> list[str]:
    return [line for line in log.splitlines() if line.startswith(f"::{kind}::")]


needs_jq = pytest.mark.skipif(
    shutil.which("jq") is None or shutil.which("bash") is None or os.name == "nt", reason="jq/bash non disponibili",
)


@needs_jq
def test_workflow_preview_apply_and_rebuild(tmp_path):
    logs, calls, summary = _run_workflow(tmp_path, _routes(), mode="apply", asset_ids=" 2, 1,99,", rebuild_days="2000")

    assert "failed" not in logs
    preview = _annotations(logs["Quote currency preview"])
    assert preview[0] == "::notice::ANTEPRIMA provider=yfinance candidati=3 da cambiare=2 saltati=1 (nessuna scrittura)"
    assert "::notice::CAMBIO id=1 simbolo=S1 provider_symbol=S1.L EUR -> GBX portafogli=1" in preview
    assert "::notice::SALTATO id=100 simbolo=K0%25 motivo=errore del provider" in preview
    apply = logs["Apply quote currency changes"]
    assert "::notice::APPLICA richiesti=3 applicati=2 non applicati=1 portafogli coinvolti=1" in apply
    assert "::notice::NON APPLICATO id=99 simbolo=- motivo=nessuna modifica necessaria" in apply
    assert "::warning::CAMBI non scaricati (errore): GBP/EUR" in apply
    wait = logs["Wait for the rebuild to finish"]
    assert "::notice::Ricostruzione completata (run 7)" in wait
    assert "::notice::PASSO bars=ok richiesti=3 aggiornati=3 falliti=0" in wait
    assert [c["call"] for c in calls] == [
        "GET /api/health", f"GET {PREVIEW}", f"POST {APPLY}", f"POST {SYNC}?lookback_days=2000", f"GET {STATUS}",
    ]
    assert json.loads(calls[2]["body"]) == {"asset_ids": [1, 2, 99]}
    # Token only through stdin (-K -), never on the command line.
    assert all(TOKEN not in " ".join(c["argv"]) for c in calls)
    assert all(TOKEN in c["config"] for c in calls[1:])
    assert "| 1 | S1 | S1.L | EUR | GBX | 1 |" in summary


@needs_jq
def test_workflow_respects_the_runner_annotation_limit(tmp_path):
    # The runner records at most 10 annotations per type and step: the rest go to one notice.
    logs, _, summary = _run_workflow(tmp_path, _routes(changes=30, skipped=5), mode="apply")

    first = _annotations(logs["Quote currency preview"])
    more = _annotations(logs["Quote currency preview (more assets)"])
    assert len(first) == 10 and len(more) == 10
    assert more[-1].startswith("::notice::ALTRI 17 asset") and "CAMBIO id 19,20" in more[-1]
    assert all(len(line) <= 210 for name in logs if name != "failed" for line in _annotations(logs[name]))
    assert all(len(_annotations(logs[name])) <= 10 for name in logs if name != "failed")
    # Full tables in the job summary.
    assert "| 30 | S30 | S30.L | EUR | GBX | 1 |" in summary and "| 104 | K4% | - | errore del provider |" in summary


@needs_jq
@pytest.mark.parametrize(
    ("response", "message"),
    [
        ({"detail": "Not Found"}, "::error::Endpoint non ancora presente: il deploy su Render con questa versione"),
        ({"error": {"code": "not_found", "message": "Not Found"}}, "::error::Endpoint disattivato (404)"),
    ],
)
def test_workflow_tells_a_missing_route_from_a_disabled_endpoint(tmp_path, response, message):
    routes = {**_routes(), f"GET {PREVIEW}": [404, response]}

    logs, calls, _ = _run_workflow(tmp_path, routes, mode="apply", rebuild_days="2000")

    assert logs["failed"] == "Quote currency preview"
    assert _annotations(logs["Quote currency preview"], "error")[0].startswith(message)
    # Nothing applied nor started on an old backend.
    assert [c["call"] for c in calls] == ["GET /api/health", f"GET {PREVIEW}"]


@needs_jq
def test_workflow_rejects_a_backend_that_ignored_lookback_days(tmp_path):
    routes = _routes(rebuild=(202, {"run_id": 8, "status": "running"}))

    logs, _, _ = _run_workflow(tmp_path, routes, rebuild_days="2000")

    assert logs["failed"] == "Trigger history rebuild"
    assert "sincronizzazione normale" in _annotations(logs["Trigger history rebuild"], "error")[0]


@needs_jq
def test_workflow_attaches_to_a_running_sync_on_409(tmp_path):
    routes = _routes(rebuild=(409, {"code": "already_running", "run_id": 7}))

    logs, calls, _ = _run_workflow(tmp_path, routes, rebuild_days="365")

    assert "failed" not in logs
    assert "::notice::Sincronizzazione già in corso (run_id=7): attendo quella" in logs["Trigger history rebuild"]
    assert calls[-1]["call"] == f"GET {STATUS}"


@needs_jq
@pytest.mark.parametrize(
    ("inputs", "error"),
    [
        ({"rebuild_days": "29"}, "rebuild_days=29 fuori intervallo"),
        ({"rebuild_days": "abc"}, "rebuild_days non valido"),
        ({"mode": "apply", "asset_ids": "1,x"}, "asset_ids non valido"),
        ({"mode": "apply", "asset_ids": "0"}, "asset_ids non valido"),
    ],
)
def test_workflow_validates_its_inputs(tmp_path, inputs, error):
    logs, calls, _ = _run_workflow(tmp_path, _routes(), **inputs)

    assert logs["failed"] == "Check configuration and inputs"
    assert error in _annotations(logs["Check configuration and inputs"], "error")[0]
    assert calls == []
