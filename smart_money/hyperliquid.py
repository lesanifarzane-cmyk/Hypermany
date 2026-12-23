"""Official public Hyperliquid REST/WebSocket client for Smart Money Radar."""
from __future__ import annotations

import json
import logging
import random
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from decimal import Decimal
from typing import Any, Callable, Iterable, Mapping

from runtime_cost_guard import cost_span, record_cost_event
from smart_money.ids import fill_identity
from smart_money.models import (
    FillRecord, MarketKind, PositionState, decimal_value, normalize_wallet,
)


logger = logging.getLogger("smart_money.hyperliquid")


def fill_order_key(row: Mapping[str, Any]) -> tuple[int, int, str]:
    """Chronological fallback key; same-ms transitions need chain ordering."""
    try:
        trade_id = int(row.get("tid") or 0)
    except (TypeError, ValueError):
        trade_id = 0
    return (int(row.get("time") or 0), trade_id,
            str(row.get("hash") or row.get("oid") or ""))


def order_fill_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Order same-ms fills by their official startPosition transition chain.

    Hyperliquid ``tid`` is an identity, not a monotonic execution sequence.
    Multiple fills can share a timestamp/hash while their numeric tids sort in
    the wrong state order. Across timestamps we use time; within one asset and
    millisecond, startPosition -> newPosition is the authoritative chain.
    Unchainable input remains deterministic so analytics can detect and block
    the genuine contradiction rather than silently discarding it.
    """
    indexed = [(index, dict(row)) for index, row in enumerate(rows)]
    by_time: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    for item in indexed:
        by_time.setdefault(int(item[1].get("time") or 0), []).append(item)
    expected: dict[str, Decimal] = {}
    output: list[dict[str, Any]] = []
    for stamp in sorted(by_time):
        by_asset: dict[str, list[tuple[int, dict[str, Any], Decimal | None,
                                            Decimal | None]]] = {}
        for index, row in by_time[stamp]:
            asset = str(row.get("coin") or "")
            try:
                start = Decimal(str(row.get("startPosition")))
                size = Decimal(str(row.get("sz")))
                side = str(row.get("side") or "").upper()
                if side not in {"A", "B"}:
                    raise ValueError("invalid side")
                end = start + (size if side == "B" else -size)
            except Exception:
                start, end = None, None
            by_asset.setdefault(asset, []).append((index, row, start, end))
        for asset in sorted(by_asset):
            pending = list(by_asset[asset])
            current = expected.get(asset)
            while pending:
                candidates = [item for item in pending
                              if current is not None and item[2] == current]
                if not candidates and current is None:
                    out_degree: dict[Decimal, int] = {}
                    in_degree: dict[Decimal, int] = {}
                    for _index, _row, start, end in pending:
                        if start is None or end is None:
                            continue
                        out_degree[start] = out_degree.get(start, 0) + 1
                        in_degree[end] = in_degree.get(end, 0) + 1
                    roots = {node for node, count in out_degree.items()
                             if count - in_degree.get(node, 0) == 1}
                    candidates = [item for item in pending
                                  if item[2] in roots]
                pool = candidates or pending
                chosen = min(pool, key=lambda item: (
                    fill_order_key(item[1]), item[0]))
                pending.remove(chosen)
                output.append(chosen[1])
                if chosen[3] is not None:
                    current = chosen[3]
            if current is not None:
                expected[asset] = current
    return output


class HyperliquidError(RuntimeError):
    pass


class WeightedRateLimiter:
    """Conservative local limiter below the documented aggregate allowance."""
    def __init__(self, budget_per_minute: int = 600):
        self.budget = max(20, int(budget_per_minute))
        self._uses: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def acquire(self, weight: int, *, reserve: int = 0) -> None:
        need = max(1, int(weight))
        # Background discovery may consume only the non-reserved portion.
        # Foreground lifecycle reconciliation uses reserve=0 and can consume
        # the full configured budget when correctness/recovery needs it.
        ceiling = max(need, self.budget - max(0, int(reserve)))
        while True:
            with self._lock:
                now = time.monotonic()
                while self._uses and now - self._uses[0][0] >= 60.0:
                    self._uses.popleft()
                used = sum(item[1] for item in self._uses)
                if used + need <= ceiling:
                    self._uses.append((now, need))
                    return
                wait = max(0.05, 60.0 - (now - self._uses[0][0]))
            time.sleep(min(wait, 2.0))


class HyperliquidPublicClient:
    def __init__(self, *, info_url: str = "https://api.hyperliquid.xyz/info",
                 websocket_url: str = "wss://api.hyperliquid.xyz/ws",
                 weight_per_minute: int = 600, timeout_seconds: float = 12.0,
                 opener: Callable[..., Any] | None = None,
                 limiter: WeightedRateLimiter | None = None,
                 background_reserve: int = 0,
                 max_retries: int = 3):
        self.info_url = str(info_url)
        self.websocket_url = str(websocket_url)
        self.timeout_seconds = float(timeout_seconds)
        self.limiter = limiter or WeightedRateLimiter(weight_per_minute)
        self.background_reserve = max(0, int(background_reserve))
        self.max_retries = max(0, min(5, int(max_retries)))
        self._opener = opener or urllib.request.urlopen
        self._spot_maps_lock = threading.Lock()
        self._spot_maps_cache: tuple[dict[str, str], dict[str, str]] | None = None
        self._resource_lock = threading.Lock()
        self._resource_totals = {
            "rest_attempts": 0,
            "rest_successes": 0,
            "rest_retries": 0,
            "rest_request_bytes": 0,
            "rest_response_bytes": 0,
            "ws_connections": 0,
            "ws_messages": 0,
            "ws_request_bytes": 0,
            "ws_response_bytes": 0,
        }

    def _add_resources(self, **deltas: int) -> None:
        with self._resource_lock:
            for name, value in deltas.items():
                self._resource_totals[name] = max(
                    0, int(self._resource_totals.get(name, 0)) + int(value or 0))

    def resource_snapshot(self) -> dict[str, int]:
        """Return non-secret byte/request totals owned by this Radar client."""
        with self._resource_lock:
            return dict(self._resource_totals)

    def info(self, payload: Mapping[str, Any], *, weight: int = 20) -> Any:
        operation = str(payload.get("type") or "info")[:64]
        with cost_span(
                "network_fetch", lane="smart_money", operation=operation):
            return self._info_unprofiled(
                payload, weight=weight, operation=operation)

    def _info_unprofiled(self, payload: Mapping[str, Any], *,
                         weight: int, operation: str) -> Any:
        body = json.dumps(dict(payload), separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.info_url, data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "User-Agent": "VIVA-Smart-Money-Radar/1"})
        for attempt in range(self.max_retries + 1):
            self.limiter.acquire(weight, reserve=self.background_reserve)
            self._add_resources(
                rest_attempts=1, rest_request_bytes=len(body))
            try:
                with self._opener(request, timeout=self.timeout_seconds) as response:
                    raw = response.read()
                self._add_resources(
                    rest_successes=1, rest_response_bytes=len(raw))
                record_cost_event(
                    "network_fetch", lane="smart_money", operation=operation,
                    count=0, units=len(raw))
            except urllib.error.HTTPError as exc:
                retry_after_raw = (
                    exc.headers.get("Retry-After", "") if exc.headers else "")
                retryable = exc.code == 429 or exc.code >= 500
                if retryable and attempt < self.max_retries:
                    try:
                        retry_after = float(retry_after_raw)
                    except (TypeError, ValueError):
                        retry_after = 0.0
                    base = (retry_after if retry_after > 0 else
                            (10.0 * (2 ** attempt) if exc.code == 429
                             else 2.0 * (2 ** attempt)))
                    self._add_resources(rest_retries=1)
                    record_cost_event(
                        "network_fetch", lane="smart_money",
                        operation=operation, count=0, retries=1)
                    time.sleep(min(120.0, base) + random.uniform(0.0, 1.0))
                    continue
                raise HyperliquidError(
                    f"Hyperliquid HTTP {exc.code}; "
                    f"retry_after={retry_after_raw}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    self._add_resources(rest_retries=1)
                    record_cost_event(
                        "network_fetch", lane="smart_money",
                        operation=operation, count=0, retries=1)
                    time.sleep(min(10.0, 1.5 * (2 ** attempt))
                               + random.uniform(0.0, 0.5))
                    continue
                raise HyperliquidError(
                    f"Hyperliquid request failed: {exc}") from exc
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception as exc:
                raise HyperliquidError(
                    "Hyperliquid returned invalid JSON") from exc
        raise HyperliquidError("Hyperliquid retry budget exhausted")

    def clearinghouse_state(self, wallet: str, *, dex: str = "") -> Mapping[str, Any]:
        payload: dict[str, Any] = {
            "type": "clearinghouseState", "user": normalize_wallet(wallet)}
        if dex:
            payload["dex"] = str(dex)
        value = self.info(payload, weight=2)
        if not isinstance(value, Mapping):
            raise HyperliquidError("clearinghouseState response is not an object")
        return value

    def spot_clearinghouse_state(self, wallet: str) -> Mapping[str, Any]:
        value = self.info({"type": "spotClearinghouseState",
                           "user": normalize_wallet(wallet)}, weight=2)
        if not isinstance(value, Mapping):
            raise HyperliquidError("spotClearinghouseState response is not an object")
        return value

    def spot_meta(self) -> Mapping[str, Any]:
        value = self.info({"type": "spotMeta"}, weight=20)
        if not isinstance(value, Mapping):
            raise HyperliquidError("spotMeta response is not an object")
        return value

    def _spot_maps(self, *, force_refresh: bool = False) \
            -> tuple[dict[str, str], dict[str, str]]:
        if self._spot_maps_cache is not None and not force_refresh:
            return self._spot_maps_cache
        with self._spot_maps_lock:
            if force_refresh:
                self._spot_maps_cache = None
            if self._spot_maps_cache is not None:
                return self._spot_maps_cache
            meta = self.spot_meta()
            tokens = {}
            for token in meta.get("tokens", []) or []:
                if isinstance(token, Mapping):
                    tokens[int(token.get("index") or 0)] = str(token.get("name") or "")
            raw_to_pair: dict[str, str] = {}
            base_to_pair: dict[str, str] = {}
            for fallback_index, pair in enumerate(meta.get("universe", []) or []):
                if not isinstance(pair, Mapping):
                    continue
                indices = list(pair.get("tokens") or [])
                name = str(pair.get("name") or "").strip()
                if not name and len(indices) >= 2:
                    base = tokens.get(int(indices[0]), str(indices[0]))
                    quote = tokens.get(int(indices[1]), str(indices[1]))
                    name = f"{base}/{quote}"
                if not name:
                    continue
                pair_index = int(pair.get("index") if pair.get("index") is not None
                                 else fallback_index)
                raw_to_pair[f"@{pair_index}"] = name
                base = name.split("/")[0].upper()
                if base and (base not in base_to_pair or name.upper().endswith("/USDC")):
                    base_to_pair[base] = name
            self._spot_maps_cache = (raw_to_pair, base_to_pair)
            return self._spot_maps_cache

    def normalize_fill_payload(self, payload: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
        row = dict(payload)
        coin = str(row.get("coin") or "").strip()
        market = MarketKind.PERP.value
        if coin.startswith("@") or "/" in coin:
            market = MarketKind.SPOT.value
            if coin.startswith("@"):
                raw_to_pair, _base = self._spot_maps()
                mapped = str(raw_to_pair.get(coin) or "").strip()
                if not mapped:
                    # Metadata can gain a newly listed pair after the process
                    # cache was built; refresh once before failing closed.
                    raw_to_pair, _base = self._spot_maps(force_refresh=True)
                    mapped = str(raw_to_pair.get(coin) or "").strip()
                if not mapped:
                    # Never create a second position/fill identity from an
                    # opaque @index that may map to BASE/QUOTE on the next call.
                    raise HyperliquidError(
                        f"spotMeta omitted mapping for opaque asset {coin}")
                row["coin"] = mapped
        return row, market

    def portfolio(self, wallet: str) -> Any:
        return self.info({"type": "portfolio", "user": normalize_wallet(wallet)}, weight=20)

    def user_fills(self, wallet: str, *, aggregate_by_time: bool = True) -> list[dict[str, Any]]:
        value = self.info({"type": "userFills", "user": normalize_wallet(wallet),
                           "aggregateByTime": bool(aggregate_by_time)}, weight=20)
        if not isinstance(value, list):
            raise HyperliquidError("userFills response is not a list")
        return [dict(item) for item in value if isinstance(item, Mapping)]

    def user_fills_by_time(self, wallet: str, *, start_time_ms: int,
                           end_time_ms: int | None = None,
                           aggregate_by_time: bool = True) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "type": "userFillsByTime", "user": normalize_wallet(wallet),
            "startTime": int(start_time_ms), "aggregateByTime": bool(aggregate_by_time)}
        if end_time_ms is not None:
            payload["endTime"] = int(end_time_ms)
        value = self.info(payload, weight=20)
        if not isinstance(value, list):
            raise HyperliquidError("userFillsByTime response is not a list")
        return [dict(item) for item in value if isinstance(item, Mapping)]

    def user_funding(self, wallet: str, *, start_time_ms: int,
                     end_time_ms: int | None = None) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "type": "userFunding", "user": normalize_wallet(wallet),
            "startTime": int(start_time_ms)}
        if end_time_ms is not None:
            payload["endTime"] = int(end_time_ms)
        value = self.info(payload, weight=20)
        if not isinstance(value, list):
            raise HyperliquidError("userFunding response is not a list")
        return [dict(item) for item in value if isinstance(item, Mapping)]

    def historical_funding(self, wallet: str, *, start_time_ms: int,
                           end_time_ms: int | None = None,
                           max_pages: int = 5) -> tuple[list[dict[str, Any]], bool]:
        end = int(end_time_ms or int(time.time() * 1000))
        cursor = int(start_time_ms)
        output: list[dict[str, Any]] = []
        seen: set[str] = set()
        for _page in range(max(1, int(max_pages))):
            rows = self.user_funding(
                wallet, start_time_ms=cursor, end_time_ms=end)
            if not rows:
                return output, True
            rows.sort(key=lambda row: (
                int(row.get("time") or 0),
                str((row.get("delta") or {}).get("coin")
                    if isinstance(row.get("delta"), Mapping) else "")))
            latest = cursor
            before = len(output)
            for row in rows:
                identity = json.dumps(row, sort_keys=True, separators=(",", ":"))
                if identity in seen:
                    continue
                seen.add(identity)
                output.append(row)
                latest = max(latest, int(row.get("time") or cursor))
            # Official info responses cap this endpoint at 500 records.
            if len(rows) < 500 or latest >= end:
                return output, True
            if latest < cursor or (latest == cursor and len(output) == before):
                return output, False
            # Keep the boundary timestamp inclusive. Advancing by one
            # millisecond can silently skip additional records sharing the
            # capped page's final timestamp. Deduplication handles overlap; a
            # repeated full boundary page will exhaust the bound and fail
            # closed rather than claiming completeness.
            cursor = latest
        return output, False

    def historical_fills(self, wallet: str, *, start_time_ms: int,
                         end_time_ms: int | None = None,
                         max_pages: int = 5) -> tuple[list[dict[str, Any]], bool]:
        """Fetch bounded history once, with a strictly advancing timestamp cursor.

        The completeness flag is false if the page cap is reached or the API
        repeats a cursor. Ranking must then remain low confidence.
        """
        end = int(end_time_ms or int(time.time() * 1000))
        cursor = int(start_time_ms)
        output: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        complete = True
        for _page in range(max(1, int(max_pages))):
            # Official aggregation coalesces one crossing order's counterparty
            # fragments into a coherent startPosition transition. Treating the
            # raw fragments as independent fills creates false position
            # mismatches and inflates win/sample counts.
            rows = self.user_fills_by_time(
                wallet, start_time_ms=cursor, end_time_ms=end,
                aggregate_by_time=True)
            if not rows:
                return output, complete
            rows.sort(key=fill_order_key)
            latest = cursor
            before = len(output)
            for row in rows:
                identity = fill_identity(normalize_wallet(wallet), row)
                if identity in seen_ids:
                    continue
                seen_ids.add(identity)
                output.append(row)
                latest = max(latest, int(row.get("time") or cursor))
            if len(rows) < 2000 or latest >= end:
                return output, complete
            if latest < cursor or (latest == cursor and len(output) == before):
                complete = False
                break
            # Inclusive boundary prevents loss when more fills share the last
            # millisecond than fit in the preceding capped response.
            cursor = latest
        else:
            complete = False
        return output, complete

    def positions_from_spot_state(self, wallet: str, state: Mapping[str, Any], *,
                                  observed_at_ms: int | None = None) -> list[PositionState]:
        observed = int(observed_at_ms or int(time.time() * 1000))
        address = normalize_wallet(wallet)
        output = []
        _raw_to_pair, base_to_pair = self._spot_maps()
        for balance in state.get("balances", []) or []:
            if not isinstance(balance, Mapping):
                continue
            base_asset = str(balance.get("coin") or "").strip()
            size = decimal_value(balance.get("total"))
            if not base_asset or base_asset.upper() in {"USDC", "USDT", "USDH"} or size <= 0:
                continue
            asset = str(base_to_pair.get(base_asset.upper()) or "").strip()
            if not asset:
                _raw_to_pair, base_to_pair = self._spot_maps(
                    force_refresh=True)
                asset = str(
                    base_to_pair.get(base_asset.upper()) or "").strip()
            if not asset:
                raise HyperliquidError(
                    f"spotMeta omitted pair mapping for balance {base_asset}")
            output.append(PositionState(
                wallet=address, asset=asset, market=MarketKind.SPOT.value,
                signed_size=size, entry_price=Decimal("0"),
                mark_price=Decimal("0"), leverage=Decimal("1"),
                position_value=Decimal("0"), unrealized_pnl=Decimal("0"),
                opened_at_ms=observed, updated_at_ms=observed,
                source_fill_id="REST_SPOT_SNAPSHOT", position_id="",
                last_event_id=""))
        return output

    def positions_from_state(self, wallet: str, state: Mapping[str, Any], *,
                             observed_at_ms: int | None = None) -> list[PositionState]:
        observed = int(observed_at_ms or int(time.time() * 1000))
        address = normalize_wallet(wallet)
        output = []
        for wrapper in state.get("assetPositions", []) or []:
            if not isinstance(wrapper, Mapping):
                continue
            position = wrapper.get("position", wrapper)
            if not isinstance(position, Mapping):
                continue
            size = decimal_value(position.get("szi"))
            if size == 0:
                continue
            asset = str(position.get("coin") or "").strip()
            if not asset:
                continue
            leverage = position.get("leverage") or {}
            leverage_value = (leverage.get("value") if isinstance(leverage, Mapping)
                              else leverage)
            output.append(PositionState(
                wallet=address, asset=asset, market=MarketKind.PERP.value,
                signed_size=size,
                entry_price=decimal_value(position.get("entryPx")),
                mark_price=decimal_value(position.get("markPx") or position.get("entryPx")),
                leverage=decimal_value(leverage_value),
                position_value=abs(decimal_value(position.get("positionValue"))),
                unrealized_pnl=decimal_value(position.get("unrealizedPnl")),
                opened_at_ms=observed, updated_at_ms=observed,
                source_fill_id="REST_SNAPSHOT", position_id="",
                last_event_id=""))
        return output

    def run_user_fill_stream(self, wallets: Iterable[str], *,
                             on_payload: Callable[[dict[str, Any]], None],
                             on_reconnect: Callable[[], None] | None,
                             stop_event: threading.Event,
                             reconnect_base_seconds: float = 1.0,
                             reconnect_max_seconds: float = 60.0,
                             heartbeat_seconds: float = 25.0) -> None:
        """Reuse one connection for up to ten user subscriptions."""
        addresses = tuple(dict.fromkeys(normalize_wallet(item) for item in wallets))
        if not addresses:
            return
        if len(addresses) > 10:
            raise ValueError("one Hyperliquid stream may monitor at most 10 unique users")
        try:
            import websocket
        except ImportError as exc:
            raise HyperliquidError("websocket-client is unavailable") from exc

        heartbeat_interval = max(0.01, float(heartbeat_seconds))
        attempt = 0
        while not stop_event.is_set():
            opened_at = [0.0]
            connection_done = threading.Event()
            heartbeat_started = threading.Event()

            def _heartbeat(ws):
                # Hyperliquid requires an application message within each
                # 60-second window; protocol-level ping frames do not satisfy
                # that contract. A pong arrives on channel="pong" and is safely
                # ignored by the userFills-only message handler below.
                while not connection_done.wait(heartbeat_interval):
                    if stop_event.is_set():
                        return
                    try:
                        heartbeat = '{"method":"ping"}'
                        ws.send(heartbeat)
                        self._add_resources(
                            ws_request_bytes=len(heartbeat.encode("utf-8")))
                    except Exception:
                        logger.warning("smart_money_ws_heartbeat_failed")
                        return

            def _on_open(ws):
                opened_at[0] = time.monotonic()
                self._add_resources(ws_connections=1)
                # Subscribe first so the server buffers any fills that happen
                # while the synchronous REST reconciliation closes the gap.
                for address in addresses:
                    subscription = json.dumps({
                        "method": "subscribe",
                        "subscription": {"type": "userFills", "user": address},
                    }, separators=(",", ":"))
                    ws.send(subscription)
                    self._add_resources(
                        ws_request_bytes=len(subscription.encode("utf-8")))
                if not heartbeat_started.is_set():
                    heartbeat_started.set()
                    threading.Thread(
                        target=_heartbeat, args=(ws,), daemon=True,
                        name="smart-money-ws-heartbeat").start()
                if on_reconnect is not None:
                    try:
                        on_reconnect()
                    except Exception:
                        logger.exception("smart_money_reconnect_callback_failed")

            def _on_message(_ws, raw):
                try:
                    raw_bytes = len(raw.encode("utf-8")) if isinstance(
                        raw, str) else len(raw or b"")
                    self._add_resources(
                        ws_messages=1, ws_response_bytes=raw_bytes)
                    record_cost_event(
                        "network_fetch", lane="smart_money",
                        operation="ws_userfills", count=0, units=raw_bytes)
                    envelope = json.loads(raw)
                    if not isinstance(envelope, Mapping):
                        return
                    channel = str(envelope.get("channel") or "")
                    if channel != "userFills":
                        return
                    data = envelope.get("data") or {}
                    if not isinstance(data, Mapping):
                        return
                    user = str(data.get("user") or "")
                    snapshot = bool(data.get("isSnapshot", False))
                    fills = [dict(item) for item in (data.get("fills", []) or [])
                             if isinstance(item, Mapping)]
                    fills = order_fill_rows(fills)
                    for item in fills:
                        on_payload({"wallet": user, "is_snapshot": snapshot,
                                    "fill": item, "received_at_ms": int(time.time() * 1000)})
                except Exception:
                    logger.exception("smart_money_ws_message_rejected")

            def _on_error(_ws, error):
                logger.warning("smart_money_ws_error error=%s", str(error)[:200])

            def _on_close(_ws, status, reason):
                logger.info("smart_money_ws_closed status=%s reason=%s",
                            status, str(reason)[:120])

            app = websocket.WebSocketApp(
                self.websocket_url, on_open=_on_open, on_message=_on_message,
                on_error=_on_error, on_close=_on_close)
            def _watch_stop():
                while not connection_done.wait(0.25):
                    if stop_event.is_set():
                        app.close()
                        return

            watcher = threading.Thread(
                target=_watch_stop, daemon=True, name="smart-money-ws-stop")
            watcher.start()
            try:
                app.run_forever()
            except Exception:
                logger.exception("smart_money_ws_loop_failed")
            finally:
                connection_done.set()
            if stop_event.is_set():
                break
            lived = (time.monotonic() - opened_at[0]) if opened_at[0] else 0.0
            attempt = 1 if lived >= 30.0 else attempt + 1
            cap = min(float(reconnect_max_seconds),
                      float(reconnect_base_seconds)
                      * (2 ** min(max(0, attempt - 1), 8)))
            delay = random.uniform(max(0.1, cap * 0.5), max(0.2, cap))
            stop_event.wait(delay)


def parse_fill(wallet: str, payload: Mapping[str, Any], *,
               market: str | None = None) -> FillRecord:
    return FillRecord.from_hyperliquid(wallet, payload, market=market)
