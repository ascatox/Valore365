#!/usr/bin/env python3
"""
TASK-41: riallinea assets.quote_currency alla valuta del listing sul provider.

Alternativa da terminale all'area Admin (Admin → Manutenzione dati di mercato →
Valuta di quotazione degli asset): stessa logica, in
src/backend/app/services/quote_currency_realign.py.

Gli asset creati prima della correzione hanno quote_currency = valuta base del
portafoglio (EUR) anche quando il provider li quota in GBP, USD o pence (GBp):
SE15.L a 87,73 GBP veniva letto come 87,73 EUR, sottostimando valore e TWR/MWR.

Per ogni asset usato in transazioni o allocazioni target legge la valuta dal
provider (get_asset_info sul simbolo provider, mapping asset_provider_symbols
come l'app), la normalizza (GBp -> GBX) ed elenca gli asset la cui
quote_currency salvata è diversa.

Default dry-run: non scrive nulla. --apply aggiorna SOLO assets.quote_currency
di quelle righe (dove vale ancora il valore letto): transazioni, prezzi e cambi
salvati non cambiano (le transazioni restano nella loro trade_currency). Poi
scarica 2000 giorni di storico FX delle coppie richieste dalle nuove valute.
Le chiusure giornaliere si riscaricano da Admin → "Riscarica 2000 giorni"
(oppure con il backfill giornaliero di ogni portafoglio: lo script stampa le chiamate).

Uso (con le stesse variabili d'ambiente del backend: DATABASE_URL, FINANCE_PROVIDER):

    python scripts/realign_quote_currency.py                 # dry-run
    python scripts/realign_quote_currency.py --asset-id 42   # un solo asset
    python scripts/realign_quote_currency.py --limit 20
    python scripts/realign_quote_currency.py --apply
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = ROOT / "src" / "backend"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from app.services.quote_currency_realign import (  # noqa: E402
    FX_HISTORY_DAYS,
    QuoteCurrencyChange,
    QuoteCurrencyRealignService,
    affected_portfolios,
    plan_realignment,
)

__all__ = ["QuoteCurrencyChange", "affected_portfolios", "backfill_instructions", "plan_realignment"]


def backfill_instructions(portfolio_ids: Iterable[int]) -> list[str]:
    return [
        f"  POST /api/prices/backfill-daily?portfolio_id={pid}&days=2000&asset_scope=all"
        for pid in portfolio_ids
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Riallinea assets.quote_currency alla valuta del provider (TASK-41)")
    parser.add_argument("--apply", action="store_true", help="Salva le modifiche (default: dry-run)")
    parser.add_argument("--asset-id", type=int, default=None, help="Solo questo asset")
    parser.add_argument("--limit", type=int, default=0, help="Numero massimo di asset candidati (0 = nessun limite)")
    args = parser.parse_args()

    from app.config import get_settings
    from app.db import engine
    from app.repository import PortfolioRepository
    from app.services.historical_service import HistoricalIngestionService

    settings = get_settings()
    repo = PortfolioRepository(engine)
    service = QuoteCurrencyRealignService(settings, repo, HistoricalIngestionService(settings, repo))

    plan = service.preview([args.asset_id] if args.asset_id is not None else None, limit=args.limit)
    if not plan.candidates:
        print("Nessun asset usato in transazioni o allocazioni target.")
        return 0

    print(f"Asset candidati: {plan.candidates} (provider={plan.provider})")
    for skipped in plan.skipped:
        print(
            f"[SKIP] asset_id={skipped.asset_id} symbol={skipped.symbol} "
            f"provider_symbol={skipped.provider_symbol} reason={skipped.reason}"
        )

    changes = plan.changes
    if not changes:
        print("Nessuna quote_currency da riallineare.")
        return 0

    for change in changes:
        print(
            f"[PLAN] asset_id={change.asset_id} symbol={change.symbol} provider_symbol={change.provider_symbol} "
            f"quote_currency: {change.stored} -> {change.provider} portafogli={change.portfolios}"
        )

    portfolio_ids = affected_portfolios(changes)
    if not args.apply:
        print(f"Done (DRY-RUN). da_riallineare={len(changes)} portafogli_coinvolti={len(portfolio_ids)}")
        print("Rilancia con --apply per salvare.")
        return 0

    applied = service.apply_changes(changes)
    applied_ids = {c.asset_id for c in applied}
    for change in changes:
        if change.asset_id not in applied_ids:
            print(f"[SKIP] asset_id={change.asset_id} reason=quote_currency_cambiata_nel_frattempo")

    portfolio_ids = affected_portfolios(applied)
    print(f"Done (APPLY). aggiornati={len(applied)} portafogli_coinvolti={len(portfolio_ids)}")
    fx = service.download_fx_history(applied, days=FX_HISTORY_DAYS)
    if fx.pairs:
        print(
            f"Storico FX ({fx.days} giorni): coppie={','.join(f'{f}/{t}' for f, t in fx.pairs)} "
            f"aggiornate={len(fx.updated)} senza_dati={len(fx.no_data)} fallite={len(fx.failed)}"
        )
    if portfolio_ids:
        print(
            "Per riscrivere anche le chiusure giornaliere: Admin → Manutenzione dati di mercato → "
            "Riscarica 2000 giorni, oppure il backfill giornaliero di ogni portafoglio coinvolto (come proprietario):"
        )
        for line in backfill_instructions(portfolio_ids):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
