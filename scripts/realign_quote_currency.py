#!/usr/bin/env python3
"""
TASK-41: riallinea assets.quote_currency alla valuta del listing sul provider.

Gli asset creati prima della correzione hanno quote_currency = valuta base del
portafoglio (EUR) anche quando il provider li quota in GBP, USD o pence (GBp):
SE15.L a 87,73 GBP veniva letto come 87,73 EUR, sottostimando valore e TWR/MWR.

Per ogni asset usato in transazioni o allocazioni target legge la valuta dal
provider (get_asset_info sul simbolo provider, mapping asset_provider_symbols
come l'app), la normalizza (GBp -> GBX) ed elenca gli asset la cui
quote_currency salvata è diversa.

Default dry-run: non scrive nulla. --apply aggiorna SOLO assets.quote_currency
di quelle righe: transazioni, prezzi e cambi salvati non cambiano (le
transazioni restano nella loro trade_currency). Dopo --apply va eseguito il
backfill giornaliero di ogni portafoglio coinvolto, per scaricare lo storico
FX delle nuove coppie (lo script stampa le chiamate da fare).

Uso (con le stesse variabili d'ambiente del backend: DATABASE_URL, FINANCE_PROVIDER):

    python scripts/realign_quote_currency.py                 # dry-run
    python scripts/realign_quote_currency.py --asset-id 42   # un solo asset
    python scripts/realign_quote_currency.py --limit 20
    python scripts/realign_quote_currency.py --apply
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = ROOT / "src" / "backend"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from app.currency import normalize_provider_currency  # noqa: E402


@dataclass(frozen=True)
class QuoteCurrencyChange:
    asset_id: int
    symbol: str
    provider_symbol: str
    stored: str
    provider: str
    portfolio_ids: tuple[int, ...]

    @property
    def portfolios(self) -> int:
        return len(self.portfolio_ids)


def plan_realignment(
    assets: Iterable[Mapping],
    provider_currency_by_asset: Mapping[int, str | None],
) -> list[QuoteCurrencyChange]:
    """Asset la cui quote_currency salvata differisce dalla valuta del provider.

    ``assets``: righe con id, symbol, quote_currency e, facoltativi,
    provider_symbol e portfolio_ids. ``provider_currency_by_asset``: asset id
    -> valuta grezza del provider ('GBp', 'usd', None...). Nessuna modifica
    se la valuta del provider manca o non è valida (None, '', codici non a 3
    lettere) o coincide con quella salvata. Funzione pura: niente DB né rete.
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
            )
        )
    return changes


def affected_portfolios(changes: Iterable[QuoteCurrencyChange]) -> list[int]:
    return sorted({pid for change in changes for pid in change.portfolio_ids})


def backfill_instructions(portfolio_ids: Iterable[int]) -> list[str]:
    return [
        f"  POST /api/prices/backfill-daily?portfolio_id={pid}&days=2000&asset_scope=all"
        for pid in portfolio_ids
    ]


def _load_candidates(engine, provider: str, asset_id: int | None, limit: int) -> list[dict]:
    from sqlalchemy import text

    sql = """
        select a.id,
               a.symbol,
               a.quote_currency,
               coalesce(aps.provider_symbol, a.symbol) as provider_symbol,
               array_agg(distinct u.portfolio_id order by u.portfolio_id) as portfolio_ids
        from (
            select t.asset_id, t.portfolio_id from transactions t where t.asset_id is not null
            union
            select pta.asset_id, pta.portfolio_id from portfolio_target_allocations pta
        ) u
        join assets a on a.id = u.asset_id
        left join asset_provider_symbols aps
          on aps.asset_id = a.id
         and aps.provider = :provider
    """
    params: dict = {"provider": provider}
    if asset_id is not None:
        sql += " where a.id = :asset_id"
        params["asset_id"] = asset_id
    sql += " group by a.id, a.symbol, a.quote_currency, aps.provider_symbol order by a.id asc"
    if limit and limit > 0:
        sql += " limit :limit"
        params["limit"] = limit
    with engine.begin() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def main() -> int:
    parser = argparse.ArgumentParser(description="Riallinea assets.quote_currency alla valuta del provider (TASK-41)")
    parser.add_argument("--apply", action="store_true", help="Salva le modifiche (default: dry-run)")
    parser.add_argument("--asset-id", type=int, default=None, help="Solo questo asset")
    parser.add_argument("--limit", type=int, default=0, help="Numero massimo di asset candidati (0 = nessun limite)")
    args = parser.parse_args()

    from sqlalchemy import text

    from app.config import get_settings
    from app.db import engine
    from app.finance_client import is_unpriceable_on_yahoo, make_finance_client

    settings = get_settings()
    provider = settings.finance_provider.strip().lower()
    finance_client = make_finance_client(settings)

    rows = _load_candidates(engine, provider, args.asset_id, args.limit)
    if not rows:
        print("Nessun asset usato in transazioni o allocazioni target.")
        return 0

    print(f"Asset candidati: {len(rows)} (provider={provider})")
    provider_currency_by_asset: dict[int, str | None] = {}
    for row in rows:
        asset_id = int(row["id"])
        provider_symbol = str(row["provider_symbol"])
        if is_unpriceable_on_yahoo(provider, provider_symbol):
            print(f"[SKIP] asset_id={asset_id} symbol={row['symbol']} reason=solo_isin_senza_simbolo_provider")
            continue
        try:
            raw = finance_client.get_asset_info(provider_symbol).currency
        except Exception as exc:  # un asset in errore non ferma gli altri
            print(f"[SKIP] asset_id={asset_id} provider_symbol={provider_symbol} reason=errore_provider ({exc})")
            continue
        if normalize_provider_currency(raw) is None:
            print(f"[SKIP] asset_id={asset_id} provider_symbol={provider_symbol} reason=valuta_provider_assente ({raw!r})")
            continue
        provider_currency_by_asset[asset_id] = raw

    changes = plan_realignment(rows, provider_currency_by_asset)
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

    applied: list[QuoteCurrencyChange] = []
    with engine.begin() as conn:
        for change in changes:
            result = conn.execute(
                text(
                    """
                    update assets
                       set quote_currency = :new_ccy
                     where id = :asset_id
                       and upper(trim(quote_currency)) = :old_ccy
                    """
                ),
                {"new_ccy": change.provider, "asset_id": change.asset_id, "old_ccy": change.stored},
            )
            if result.rowcount:
                applied.append(change)
            else:
                print(f"[SKIP] asset_id={change.asset_id} reason=quote_currency_cambiata_nel_frattempo")

    portfolio_ids = affected_portfolios(applied)
    print(f"Done (APPLY). aggiornati={len(applied)} portafogli_coinvolti={len(portfolio_ids)}")
    if portfolio_ids:
        print(
            "Ora esegui il backfill giornaliero di ogni portafoglio coinvolto (come proprietario), "
            "per scaricare lo storico FX delle nuove coppie:"
        )
        for line in backfill_instructions(portfolio_ids):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
