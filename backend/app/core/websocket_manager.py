"""
WebSocket connection manager for real-time market data streaming.

Uses ONE shared Redis Pub/Sub connection per worker pod subscribed to both
``ws_broadcasts`` and ``prices.ticks``, fanning out directly to in-process
channel sets in O(subscribers of that symbol). This avoids creating one Redis
connection per WebSocket client.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.rate_limit import get_client_ip

logger = get_logger(__name__)

_MAX_CONSECUTIVE_TIMEOUTS = 3
_BROADCAST_CONCURRENCY = 64


class ConnectionManager:
    """Manages WebSocket connections grouped by channel across pods via Redis."""

    def __init__(self) -> None:
        self._channels: dict[str, set[WebSocket]] = defaultdict(set)
        self._subscriptions: dict[WebSocket, set[str]] = defaultdict(set)
        self._heartbeats: dict[WebSocket, asyncio.Task[Any]] = {}
        self._send_locks: dict[WebSocket, asyncio.Lock] = {}
        self._timeout_counts: dict[WebSocket, int] = defaultdict(int)
        self._ip_counts: dict[str, int] = defaultdict(int)
        self._ws_ips: dict[WebSocket, str] = {}
        self.MAX_CONNECTIONS_PER_IP = 30
        self._lock = asyncio.Lock()
        self._redis_task: asyncio.Task[Any] | None = None
        self._shutting_down = False

    async def startup(self) -> None:
        """Start the shared Redis subscriber loop."""
        self._shutting_down = False
        if self._redis_task is None or self._redis_task.done():
            self._redis_task = asyncio.create_task(
                self._redis_listener(), name="ws_redis_listener"
            )

    async def shutdown(self) -> None:
        """Stop the Redis subscriber loop, heartbeats, and close active sockets."""
        self._shutting_down = True
        if self._redis_task and not self._redis_task.done():
            self._redis_task.cancel()
            try:
                await self._redis_task
            except asyncio.CancelledError:
                pass
        self._redis_task = None

        async with self._lock:
            sockets = list(self._heartbeats.keys())
            tasks = list(self._heartbeats.values())
            self._heartbeats.clear()
            self._channels.clear()
            self._subscriptions.clear()
            self._send_locks.clear()
            self._timeout_counts.clear()
            self._ip_counts.clear()
            self._ws_ips.clear()

        for task in tasks:
            task.cancel()
        for ws in sockets:
            try:
                await ws.close(code=1001)
            except Exception:
                pass

    async def _redis_listener(self) -> None:
        """Maintain a resilient single Redis Pub/Sub connection per worker."""
        from app.database.redis_client import InMemoryCache, create_pubsub_client

        backoff = 1.0
        while not self._shutting_down:
            client = None
            pubsub = None
            is_dedicated = False
            try:
                client = await create_pubsub_client()
                is_dedicated = not isinstance(client, InMemoryCache)
                pubsub = client.pubsub()
                await pubsub.subscribe(
                    "ws_broadcasts",
                    "prices.ticks",
                    "system:safety:kill_switch",
                    "auth:ctx:invalidate",
                )
                backoff = 1.0
                logger.info(
                    "ws_redis_listener_subscribed channels=ws_broadcasts,prices.ticks,system:safety:kill_switch,auth:ctx:invalidate"
                )

                while not self._shutting_down:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True, timeout=1.0
                    )
                    if not message or message.get("type") != "message":
                        continue
                    try:
                        channel_name = message.get("channel")
                        if isinstance(channel_name, bytes):
                            channel_name = channel_name.decode("utf-8")
                        payload_raw = message.get("data")
                        payload = (
                            json.loads(payload_raw)
                            if isinstance(payload_raw, (str, bytes))
                            else payload_raw
                        )
                        if not isinstance(payload, dict):
                            continue

                        if channel_name == "prices.ticks":
                            symbol = str(payload.get("symbol", "")).upper().strip()
                            if symbol:
                                await self._fanout_tick(symbol, payload)
                        elif channel_name == "system:safety:kill_switch":
                            from app.core.safety import apply_kill_switch_broadcast

                            apply_kill_switch_broadcast(payload)
                        elif channel_name == "auth:ctx:invalidate":
                            from app.core.security import invalidate_auth_context_cache

                            invalidate_auth_context_cache(payload.get("sub"))
                        else:
                            target = payload.get("channel")
                            data = payload.get("data")
                            if target and data is not None:
                                await self._local_broadcast(target, data)
                    except Exception as exc:
                        logger.debug(f"Error processing Redis pubsub message: {exc}")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._shutting_down:
                    break
                logger.warning(f"ws_redis_listener_error retrying_in={backoff:.1f}s err={exc}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(
                            "ws_broadcasts",
                            "prices.ticks",
                            "system:safety:kill_switch",
                            "auth:ctx:invalidate",
                        )
                        await pubsub.close()
                    except Exception:
                        pass
                if is_dedicated and client is not None:
                    try:
                        await client.aclose()
                    except Exception:
                        pass

    async def _fanout_tick(self, symbol: str, payload: dict[str, Any]) -> None:
        """Fan out a market tick to exact and base-symbol subscribers without duplicates."""
        symbol_base = symbol.split(".", 1)[0]
        targets = {f"market:{symbol}", f"market:{symbol_base}"}
        async with self._lock:
            seen: set[WebSocket] = set()
            for ch in targets:
                conns = self._channels.get(ch)
                if conns:
                    seen.update(conns)
        if seen:
            await self._broadcast_to_sockets(list(seen), json.dumps(payload, default=str))

    async def connect(self, websocket: WebSocket) -> None:
        """Accept a WebSocket connection and start its heartbeat."""
        from fastapi import WebSocketException

        client_ip = get_client_ip(websocket)

        async with self._lock:
            if client_ip != "unknown" and self._ip_counts[client_ip] >= self.MAX_CONNECTIONS_PER_IP:
                raise WebSocketException(code=1008, reason="Too many connections from this IP")
            if client_ip != "unknown":
                self._ip_counts[client_ip] += 1

        try:
            await websocket.accept()
        except Exception:
            async with self._lock:
                if client_ip != "unknown" and self._ip_counts.get(client_ip, 0) > 0:
                    self._ip_counts[client_ip] -= 1
                    if self._ip_counts[client_ip] == 0:
                        del self._ip_counts[client_ip]
            raise

        logger.info("WebSocket connected")
        task = asyncio.create_task(self._heartbeat_loop(websocket))
        async with self._lock:
            self._heartbeats[websocket] = task
            self._send_locks[websocket] = asyncio.Lock()
            self._ws_ips[websocket] = client_ip

    async def _heartbeat_loop(self, websocket: WebSocket) -> None:
        """Periodic ping to ensure connection is alive."""
        interval = max(10, int(getattr(get_settings(), "WEBSOCKET_HEARTBEAT_INTERVAL", 30)))
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    await self.send_personal(
                        websocket,
                        {
                            "type": "heartbeat",
                            "symbol": None,
                            "payload": {"ping": True},
                            "ts": datetime.now(UTC).isoformat(),
                            "source": "system",
                        },
                    )
                except Exception:
                    break
        except asyncio.CancelledError:
            pass
        finally:
            await self.disconnect(websocket)

    async def subscribe(self, websocket: WebSocket, channel: str) -> None:
        """Subscribe a WebSocket to a specific channel."""
        async with self._lock:
            self._channels[channel].add(websocket)
            self._subscriptions[websocket].add(channel)

    async def unsubscribe(self, websocket: WebSocket, channel: str) -> None:
        """Unsubscribe a WebSocket from a specific channel."""
        async with self._lock:
            conns = self._channels.get(channel)
            if conns:
                conns.discard(websocket)
                if not conns:
                    del self._channels[channel]
            subs = self._subscriptions.get(websocket)
            if subs:
                subs.discard(channel)

    async def disconnect(self, websocket: WebSocket) -> None:
        """Idempotent teardown: remove from channels, cancel heartbeat, release IP slot."""
        async with self._lock:
            registered = websocket in self._heartbeats
            if registered:
                task = self._heartbeats.pop(websocket)
                if task is not asyncio.current_task():
                    task.cancel()

            for channel in list(self._subscriptions.pop(websocket, set())):
                conns = self._channels.get(channel)
                if conns:
                    conns.discard(websocket)
                    if not conns:
                        del self._channels[channel]

            self._send_locks.pop(websocket, None)
            self._timeout_counts.pop(websocket, None)
            client_ip = self._ws_ips.pop(websocket, "unknown")
            if registered and client_ip != "unknown" and self._ip_counts.get(client_ip, 0) > 0:
                self._ip_counts[client_ip] -= 1
                if self._ip_counts[client_ip] == 0:
                    del self._ip_counts[client_ip]

        if registered:
            logger.info("WebSocket disconnected cleanly")

    async def broadcast(self, channel: str, data: Any) -> None:
        """Publish a broadcast message to Redis so all workers receive it."""
        from app.database.redis_client import get_redis_client

        try:
            redis_client = await get_redis_client()
            payload = json.dumps({"channel": channel, "data": data}, default=str)
            await redis_client.publish("ws_broadcasts", payload)
        except Exception as e:
            logger.warning(f"Failed to publish broadcast to redis: {e}")
            await self._local_broadcast(channel, data)

    async def _local_broadcast(self, channel: str, data: Any) -> None:
        """Broadcast a JSON message concurrently to all connections on a channel."""
        message = json.dumps(data, default=str) if not isinstance(data, str) else data
        async with self._lock:
            connections = list(self._channels.get(channel, set()))
        if connections:
            await self._broadcast_to_sockets(connections, message)

    async def _broadcast_to_sockets(self, connections: list[WebSocket], message: str) -> None:
        sem = asyncio.Semaphore(_BROADCAST_CONCURRENCY)
        dead: list[WebSocket] = []

        async def _send_one(ws: WebSocket) -> None:
            async with sem:
                lock = self._send_locks.get(ws)
                if lock is None:
                    return
                try:
                    async with lock:
                        await asyncio.wait_for(ws.send_text(message), timeout=1.0)
                    self._timeout_counts.pop(ws, None)
                except TimeoutError:
                    count = self._timeout_counts[ws] + 1
                    self._timeout_counts[ws] = count
                    if count >= _MAX_CONSECUTIVE_TIMEOUTS:
                        dead.append(ws)
                    else:
                        logger.warning("Broadcast dropped frame due to client backpressure timeout")
                except Exception:
                    dead.append(ws)

        await asyncio.gather(*(_send_one(ws) for ws in connections), return_exceptions=True)

        if dead:
            for ws in dead:
                try:
                    await ws.close(code=1008)
                except Exception:
                    pass
                await self.disconnect(ws)

    async def send_personal(self, websocket: WebSocket, data: Any) -> None:
        """Send a JSON message to a specific WebSocket connection with send-lock serialization."""
        message = json.dumps(data, default=str) if not isinstance(data, str) else data
        lock = self._send_locks.get(websocket)
        try:
            if lock is not None:
                async with lock:
                    await asyncio.wait_for(websocket.send_text(message), timeout=1.0)
            else:
                await asyncio.wait_for(websocket.send_text(message), timeout=1.0)
            self._timeout_counts.pop(websocket, None)
        except TimeoutError:
            count = self._timeout_counts[websocket] + 1
            self._timeout_counts[websocket] = count
            logger.warning("send_personal dropped frame due to client backpressure timeout")
            if count >= _MAX_CONSECUTIVE_TIMEOUTS:
                raise

    @property
    def active_channels(self) -> list[str]:
        """Return snapshot of channels with active connections."""
        return list(self._channels.keys())

    def channel_count(self, channel: str) -> int:
        """Return the number of active connections on a channel."""
        return len(self._channels.get(channel, set()))


ws_manager = ConnectionManager()
