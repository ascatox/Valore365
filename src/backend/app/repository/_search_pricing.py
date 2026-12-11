from datetime import date, datetime

from sqlalchemy import text

from ._base import PricingAsset


class SearchPricingMixin:
    def get_asset_price_timeseries(
        self, asset_id: int, start_date: date | None = None, end_date: date | None = None,
    ) -> list[dict]:
        clauses = ["asset_id = :asset_id"]
        params: dict = {"asset_id": asset_id}
        if start_date:
            clauses.append("price_date >= :start_date")
            params["start_date"] = start_date
        if end_date:
            clauses.append("price_date <= :end_date")
            params["end_date"] = end_date
        where = " and ".join(clauses)
        with self.engine.begin() as conn:
            rows = conn.execute(
                text(f"select price_date, close::float8 as close from price_bars_1d where {where} order by price_date asc"),
                params,
            ).mappings().all()
        return [{"date": str(r["price_date"]), "close": r["close"]} for r in rows]

    def get_asset_by_symbol(self, symbol: str) -> dict | None:
        base = symbol.split(".")[0].upper()
        with self.engine.begin() as conn:
            row = conn.execute(
                text(
                    "select id, symbol, coalesce(name, '') as name from assets "
                    "where upper(symbol) = upper(:symbol) or upper(symbol) = :base or upper(symbol) like :pattern "
                    "order by id asc limit 1"
                ),
                {"symbol": symbol, "base": base, "pattern": f"{base}.%"},
            ).mappings().first()
        if not row:
            return None
        return {"id": int(row["id"]), "symbol": row["symbol"], "name": row["name"]}

    def search_assets(self, query: str) -> list[dict[str, str]]:
        q = f"%{query.lower().strip()}%"
        with self.engine.begin() as conn:
            rows = conn.execute(
                text(
                    """
                    select id, symbol, coalesce(name, '') as name, coalesce(isin, '') as isin
                    from assets
                    where lower(symbol) like :q
                       or lower(coalesce(name, '')) like :q
                       or lower(coalesce(isin, '')) like :q
                    order by symbol asc
                    limit 25
                    """
                ),
                {"q": q},
            ).mappings().all()

        return [{"id": str(r["id"]), "symbol": r["symbol"], "name": r["name"], "isin": r["isin"]} for r in rows]

    def find_asset_by_symbol(self, symbol: str) -> dict | None:
        """Exact case-insensitive match on symbol, ignoring exchange_code. Returns first by id or None."""
        with self.engine.begin() as conn:
            row = conn.execute(
                text(
                    """
                    select id, symbol, coalesce(name, '') as name
                    from assets
                    where lower(symbol) = lower(:symbol)
                    order by id asc
                    limit 1
                    """
                ),
                {"symbol": symbol.strip()},
            ).mappings().first()
        if not row:
            return None
        return {"id": int(row["id"]), "symbol": row["symbol"], "name": row["name"]}

    def get_latest_close_price(self, asset_id: int) -> float | None:
        """Return the most recent close price for an asset, or None."""
        with self.engine.begin() as conn:
            row = conn.execute(
                text(
                    """
                    select close
                    from price_bars_1d
                    where asset_id = :asset_id
                    order by price_date desc
                    limit 1
                    """
                ),
                {"asset_id": asset_id},
            ).mappings().first()
        if not row:
            return None
        return float(row["close"])

    def get_assets_for_price_refresh(
        self,
        provider: str,
        portfolio_id: int | None = None,
        asset_scope: str = "target",
        user_id: str | None = None,
        prefer_symbol_then_isin: bool = False,
    ) -> list[PricingAsset]:
        provider_value = provider.strip().lower()
        scope = (asset_scope or "target").strip().lower()
        if scope not in {"target", "transactions", "all"}:
            raise ValueError("asset_scope non supportato")
        provider_symbol_expr = (
            "coalesce(nullif(a.symbol, ''), nullif(a.isin, ''), coalesce(aps.provider_symbol, a.symbol))"
            if prefer_symbol_then_isin
            else "coalesce(aps.provider_symbol, a.symbol)"
        )
        with self.engine.begin() as conn:
            if portfolio_id is None:
                rows = conn.execute(
                    text(
                        f"""
                        select a.id as asset_id,
                               a.symbol,
                               {provider_symbol_expr} as provider_symbol,
                               coalesce(aps.provider_symbol, a.symbol) as market_symbol
                        from assets a
                        left join asset_provider_symbols aps
                          on aps.asset_id = a.id and aps.provider = :provider
                        where a.active = true
                        order by a.symbol asc
                        """
                    ),
                    {"provider": provider_value},
                ).mappings().all()
            else:
                if user_id and self._get_portfolio_for_user(conn, portfolio_id, user_id) is None:
                    raise ValueError("Portfolio non trovato")
                if scope == "all":
                    # Everything this portfolio holds or targets. Used to return
                    # every active asset in the database, so each refresh priced
                    # all users' assets, not just this portfolio's.
                    rows = conn.execute(
                        text(
                            f"""
                            select a.id as asset_id,
                                   a.symbol,
                                   {provider_symbol_expr} as provider_symbol,
                                   coalesce(aps.provider_symbol, a.symbol) as market_symbol
                            from assets a
                            left join asset_provider_symbols aps
                              on aps.asset_id = a.id and aps.provider = :provider
                            where a.active = true
                              and a.id in (
                                  select t.asset_id from transactions t
                                  where t.portfolio_id = :portfolio_id and t.asset_id is not null
                                  union
                                  select pta.asset_id from portfolio_target_allocations pta
                                  where pta.portfolio_id = :portfolio_id
                              )
                            order by a.symbol asc
                            """
                        ),
                        {"provider": provider_value, "portfolio_id": portfolio_id},
                    ).mappings().all()
                elif scope == "transactions":
                    rows = conn.execute(
                        text(
                            f"""
                            select distinct a.id as asset_id,
                                   a.symbol,
                                   {provider_symbol_expr} as provider_symbol,
                                   coalesce(aps.provider_symbol, a.symbol) as market_symbol
                            from transactions t
                            join assets a on a.id = t.asset_id
                            left join asset_provider_symbols aps
                              on aps.asset_id = a.id and aps.provider = :provider
                            where t.portfolio_id = :portfolio_id
                            order by a.symbol asc
                            """
                        ),
                        {"provider": provider_value, "portfolio_id": portfolio_id},
                    ).mappings().all()
                else:  # target
                    rows = conn.execute(
                        text(
                            f"""
                            select distinct a.id as asset_id,
                                   a.symbol,
                                   {provider_symbol_expr} as provider_symbol,
                                   coalesce(aps.provider_symbol, a.symbol) as market_symbol
                            from portfolio_target_allocations pta
                            join assets a on a.id = pta.asset_id
                            left join asset_provider_symbols aps
                              on aps.asset_id = a.id and aps.provider = :provider
                            where pta.portfolio_id = :portfolio_id and a.active = true
                            order by a.symbol asc
                            """
                        ),
                        {"provider": provider_value, "portfolio_id": portfolio_id},
                    ).mappings().all()

        return [
            PricingAsset(
                asset_id=int(r["asset_id"]),
                symbol=str(r["symbol"]),
                provider_symbol=str(r["provider_symbol"]),
                market_symbol=str(r["market_symbol"]) if r["market_symbol"] else None,
            )
            for r in rows
        ]

    def get_held_assets_for_daily_bars(self, provider: str) -> list[PricingAsset]:
        """Active assets held in any portfolio (transactions or target allocations), for the daily bars job.

        provider_symbol is the mapped listing first (asset_provider_symbols, the
        same symbol backfill_daily and backfill_single_asset write bars with),
        then the asset symbol, then the ISIN: bars must keep coming from the
        listing the stored history comes from.
        """
        provider_value = provider.strip().lower()
        with self.engine.begin() as conn:
            rows = conn.execute(
                text(
                    """
                    select a.id as asset_id,
                           a.symbol,
                           coalesce(aps.provider_symbol, nullif(a.symbol, ''), a.isin) as provider_symbol,
                           coalesce(aps.provider_symbol, a.symbol) as market_symbol
                    from assets a
                    left join asset_provider_symbols aps
                      on aps.asset_id = a.id and aps.provider = :provider
                    where a.active = true
                      and a.id in (
                          select t.asset_id from transactions t where t.asset_id is not null
                          union
                          select pta.asset_id from portfolio_target_allocations pta
                      )
                    order by a.symbol asc
                    """
                ),
                {"provider": provider_value},
            ).mappings().all()
        return [
            PricingAsset(
                asset_id=int(r["asset_id"]),
                symbol=str(r["symbol"]),
                provider_symbol=str(r["provider_symbol"]),
                market_symbol=str(r["market_symbol"]) if r["market_symbol"] else None,
            )
            for r in rows
            if r["provider_symbol"]
        ]

    def get_latest_daily_bars(self, asset_ids: list[int]) -> dict[int, tuple[date, float]]:
        """Latest (price_date, close) per asset, in one short query."""
        if not asset_ids:
            return {}
        with self.engine.begin() as conn:
            return self._get_latest_daily_prices(conn, list(asset_ids))

    def get_latest_tick_ts(self, asset_ids: list[int], provider: str) -> dict[int, datetime]:
        """Latest stored tick timestamp per asset for a provider."""
        if not asset_ids:
            return {}
        with self.engine.begin() as conn:
            rows = conn.execute(
                text(
                    """
                    select asset_id, max(ts) as ts
                    from price_ticks
                    where asset_id = any(:asset_ids) and provider = :provider
                    group by asset_id
                    """
                ),
                {"asset_ids": list(asset_ids), "provider": provider.strip().lower()},
            ).mappings().all()
        return {int(r["asset_id"]): r["ts"] for r in rows if r["ts"] is not None}

    def save_price_tick(
        self,
        *,
        asset_id: int,
        provider: str,
        ts,
        last: float,
        bid: float | None,
        ask: float | None,
        volume: float | None,
        previous_close: float | None = None,
    ) -> None:
        self.save_price_ticks([
            {
                "asset_id": asset_id,
                "provider": provider,
                "ts": ts,
                "last": last,
                "bid": bid,
                "ask": ask,
                "volume": volume,
                "previous_close": previous_close,
            }
        ])

    def save_price_ticks(self, ticks: list[dict]) -> None:
        """Write many price ticks in one transaction.

        The refresh loop used to save each asset's tick as its own transaction,
        so a run over 33 assets took a connection 33 times, interleaved with
        blocking provider calls. That let a slow refresh hold the pool open for
        as long as the network took.
        """
        if not ticks:
            return
        # ts is the provider's market timestamp, not now(), so a quote that has
        # not moved since the last run repeats the (asset_id, provider, ts) key
        # — routine outside market hours. Upsert like the sibling price_bars_1d
        # and fx_rates_1d writers, so one repeated quote cannot discard the
        # whole batch.
        params = [
            {
                "asset_id": tick["asset_id"],
                "provider": str(tick["provider"]).strip().lower(),
                "ts": tick["ts"],
                "last": tick["last"],
                "bid": tick.get("bid"),
                "ask": tick.get("ask"),
                "volume": tick.get("volume"),
                "previous_close": tick.get("previous_close"),
            }
            for tick in ticks
        ]
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    insert into price_ticks (asset_id, provider, ts, last, bid, ask, volume, previous_close)
                    values (:asset_id, :provider, :ts, :last, :bid, :ask, :volume, :previous_close)
                    on conflict (asset_id, provider, ts)
                    do update set
                      last = excluded.last,
                      bid = excluded.bid,
                      ask = excluded.ask,
                      volume = excluded.volume,
                      previous_close = excluded.previous_close
                    """
                ),
                params,
            )

    def batch_upsert_price_bars_1d(
        self,
        *,
        asset_id: int,
        provider: str,
        rows: list[dict],
    ) -> None:
        """Insert or overwrite daily bars.

        ``close`` is the raw (split-adjusted, not dividend-adjusted) close used
        for valuation; ``adj_close`` is the provider's dividend-adjusted close,
        null for rows without it (e.g. TwelveData). Both are overwritten on
        conflict, so a backfill replaces adjusted history stored earlier.
        """
        if not rows:
            return
        provider_value = provider.strip().lower()
        payload = [
            {
                "asset_id": asset_id,
                "provider": provider_value,
                "price_date": row["price_date"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
                "adj_close": row.get("adj_close"),
                "volume": row["volume"],
            }
            for row in rows
        ]
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    insert into price_bars_1d (asset_id, provider, price_date, open, high, low, close, adj_close, volume)
                    values (:asset_id, :provider, :price_date, :open, :high, :low, :close, :adj_close, :volume)
                    on conflict (asset_id, provider, price_date)
                    do update set
                      open = excluded.open,
                      high = excluded.high,
                      low = excluded.low,
                      close = excluded.close,
                      adj_close = excluded.adj_close,
                      volume = excluded.volume
                    """
                ),
                payload,
            )

    def upsert_price_bar_1d(
        self,
        *,
        asset_id: int,
        provider: str,
        price_date: date,
        open_value: float,
        high_value: float,
        low_value: float,
        close_value: float,
        volume: float | None,
    ) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    insert into price_bars_1d (asset_id, provider, price_date, open, high, low, close, volume)
                    values (:asset_id, :provider, :price_date, :open, :high, :low, :close, :volume)
                    on conflict (asset_id, provider, price_date)
                    do update set
                      open = excluded.open,
                      high = excluded.high,
                      low = excluded.low,
                      close = excluded.close,
                      volume = excluded.volume
                    """
                ),
                {
                    "asset_id": asset_id,
                    "provider": provider.strip().lower(),
                    "price_date": price_date,
                    "open": open_value,
                    "high": high_value,
                    "low": low_value,
                    "close": close_value,
                    "volume": volume,
                },
            )

    def upsert_fx_rate_1d(
        self,
        *,
        from_ccy: str,
        to_ccy: str,
        provider: str,
        price_date: date,
        rate: float,
    ) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    insert into fx_rates_1d (from_ccy, to_ccy, provider, price_date, rate)
                    values (:from_ccy, :to_ccy, :provider, :price_date, :rate)
                    on conflict (from_ccy, to_ccy, provider, price_date)
                    do update set rate = excluded.rate
                    """
                ),
                {
                    "from_ccy": from_ccy.upper(),
                    "to_ccy": to_ccy.upper(),
                    "provider": provider.strip().lower(),
                    "price_date": price_date,
                    "rate": rate,
                },
            )

    def batch_upsert_fx_rates_1d(
        self,
        *,
        from_ccy: str,
        to_ccy: str,
        provider: str,
        rows: list[dict],
    ) -> None:
        if not rows:
            return
        provider_value = provider.strip().lower()
        payload = [
            {
                "from_ccy": from_ccy.upper(),
                "to_ccy": to_ccy.upper(),
                "provider": provider_value,
                "price_date": row["price_date"],
                "rate": row["rate"],
            }
            for row in rows
        ]
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    insert into fx_rates_1d (from_ccy, to_ccy, provider, price_date, rate)
                    values (:from_ccy, :to_ccy, :provider, :price_date, :rate)
                    on conflict (from_ccy, to_ccy, provider, price_date)
                    do update set rate = excluded.rate
                    """
                ),
                payload,
            )
