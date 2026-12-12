"""Letture e update condizionale per il riallineamento di assets.quote_currency (TASK-41).

Usati da services/quote_currency_realign.py (area Admin e
scripts/realign_quote_currency.py). Connessioni brevi: nessuna resta aperta
durante le chiamate al provider.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import text


class QuoteCurrencyMixin:
    def get_quote_currency_candidates(
        self, provider: str, *, asset_ids: Iterable[int] | None = None, limit: int = 0,
    ) -> list[dict]:
        """Asset usati in transazioni o allocazioni target, con simbolo provider e portafogli.

        Ogni riga: id, symbol, quote_currency, provider_symbol (mapping
        asset_provider_symbols del provider, altrimenti il simbolo),
        portfolio_ids e base_currencies (valute base di quei portafogli).
        ``asset_ids``: solo questi asset (lista vuota: nessuno).
        """
        sql = """
            select a.id,
                   a.symbol,
                   a.quote_currency,
                   coalesce(aps.provider_symbol, a.symbol) as provider_symbol,
                   array_agg(distinct u.portfolio_id order by u.portfolio_id) as portfolio_ids,
                   array_agg(distinct upper(p.base_currency) order by upper(p.base_currency)) as base_currencies
            from (
                select t.asset_id, t.portfolio_id from transactions t where t.asset_id is not null
                union
                select pta.asset_id, pta.portfolio_id from portfolio_target_allocations pta
            ) u
            join assets a on a.id = u.asset_id
            join portfolios p on p.id = u.portfolio_id
            left join asset_provider_symbols aps
              on aps.asset_id = a.id
             and aps.provider = :provider
        """
        params: dict = {"provider": provider.strip().lower()}
        if asset_ids is not None:
            ids = sorted({int(a) for a in asset_ids})
            if not ids:
                return []
            sql += " where a.id = any(:asset_ids)"
            params["asset_ids"] = ids
        sql += " group by a.id, a.symbol, a.quote_currency, aps.provider_symbol order by a.id asc"
        if limit and limit > 0:
            sql += " limit :limit"
            params["limit"] = int(limit)
        with self.engine.begin() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
        out = []
        for row in rows:
            item = dict(row)
            item["portfolio_ids"] = [int(pid) for pid in (item.get("portfolio_ids") or [])]
            item["base_currencies"] = [str(ccy) for ccy in (item.get("base_currencies") or []) if ccy]
            out.append(item)
        return out

    def apply_quote_currency_changes(self, changes: Iterable[tuple[int, str, str]]) -> list[int]:
        """(asset_id, valuta salvata, nuova valuta): update in una transazione, solo dove vale ancora la salvata.

        Restituisce gli id effettivamente aggiornati: un asset la cui
        quote_currency è cambiata dopo la lettura del piano resta com'è.
        """
        applied: list[int] = []
        items = list(changes)
        if not items:
            return applied
        with self.engine.begin() as conn:
            for asset_id, old_ccy, new_ccy in items:
                result = conn.execute(
                    text(
                        """
                        update assets
                           set quote_currency = :new_ccy
                         where id = :asset_id
                           and upper(trim(quote_currency)) = :old_ccy
                        """
                    ),
                    {
                        "new_ccy": str(new_ccy).strip().upper(),
                        "asset_id": int(asset_id),
                        "old_ccy": str(old_ccy).strip().upper(),
                    },
                )
                if result.rowcount:
                    applied.append(int(asset_id))
        return applied
