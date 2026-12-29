"""Data coordinator: REST polling reconcile + WebSocket push + token refresh."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta

from aiohttp import ClientWebSocketResponse, WSMsgType
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    CommandState,
    FcuCommand,
    FcuStatus,
    SpApiError,
    SpAuthError,
    SpTengahApi,
    apply_command_to_status,
    auth_headers,
    build_ws_url,
    parse_envelope,
    token_expiry,
)
from .const import (
    CONF_ACCOUNT_NO,
    CONF_ID_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_SCOPE,
    CONF_UNITS,
    DOMAIN,
    LOGIN_SCOPE,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class _PendingCommand:
    state: CommandState
    future: asyncio.Future[None]
    sent: bool = False
    stale_acks: int = 0


def _consume_future(fut: asyncio.Future[None]) -> None:
    if not fut.cancelled():
        fut.exception()


def get_coordinator(entry: ConfigEntry) -> SpTengahCoordinator:
    """Return the coordinator stored on the config entry at setup."""
    return entry.runtime_data.coordinator


class SpTengahCoordinator(DataUpdateCoordinator[dict[str, FcuStatus]]):
    _ACK_TIMEOUT = 10.0
    _SILENCE_TIMEOUT = 45.0
    _MAX_SESSION = 600.0
    _RETRY_WINDOW = 600.0
    _RETRY_PAUSE = 5.0
    _WS_POLL = 1.0
    _WATCHDOG_TICK = 15.0

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: SpTengahApi
    ) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=60)
        )
        self._entry = entry
        self._api = api
        self._account: str = entry.data[CONF_ACCOUNT_NO]
        self.units: list[dict] = list(entry.data.get(CONF_UNITS) or [])
        self._refresh_token: str = entry.data[CONF_REFRESH_TOKEN]
        self._id_token: str | None = entry.data.get(CONF_ID_TOKEN)
        self._scope: str = entry.data.get(CONF_SCOPE) or LOGIN_SCOPE
        self._access_token: str | None = None
        self._access_exp: float | None = None
        self._id_exp: float | None = token_expiry(self._id_token)
        self._token_lock = asyncio.Lock()
        self._setup_complete = False
        self._statuses: dict[str, FcuStatus] = {}
        self._last_success: dict[str, float] = {}
        self._warn_last: dict[str, float] = {}
        self._pending: dict[str, _PendingCommand] = {}
        self._retry_tasks: dict[str, asyncio.Task] = {}
        self._ack_timeouts = 0
        self._last_rx = 0.0
        self._connected_at = 0.0
        self._ws_generation = 0
        self._fast_reconnect = False
        self._force_refresh_next = False
        self._wake = asyncio.Event()
        self._ws: ClientWebSocketResponse | None = None
        self._ws_task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def _warn_throttled(self, key: str, message: str) -> None:
        now = time.monotonic()
        if now - self._warn_last.get(key, float("-inf")) > 900:
            self._warn_last[key] = now
            _LOGGER.warning(message)

    def is_status_stale(self, thing_name: str) -> bool:
        """True if no successful status update for a unit in the last 5 minutes."""
        last = self._last_success.get(thing_name)
        return last is None or time.monotonic() - last > 300

    def _access_token_valid(self) -> bool:
        return bool(
            self._access_token
            and self._access_exp
            and self._access_exp - time.time() > 120
        )

    async def _ensure_access_token(self, force: bool = False) -> str:
        if not force and self._access_token_valid():
            return self._access_token  # type: ignore[return-value]
        async with self._token_lock:
            if not force and self._access_token_valid():
                return self._access_token  # type: ignore[return-value]
            try:
                toks = await self._api.refresh_tokens(self._refresh_token, self._scope)
            except SpAuthError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except SpApiError as err:
                raise UpdateFailed(str(err)) from err
            self._access_token = toks["access_token"]
            if toks.get("refresh_token"):
                self._refresh_token = toks["refresh_token"]
            if toks.get("scope"):
                self._scope = toks["scope"]
            new_id = toks.get("id_token")
            if new_id:
                self._id_token = new_id
                self._id_exp = token_expiry(new_id)
            self._access_exp = token_expiry(self._access_token)
            if self._access_exp is None and toks.get("expires_in"):
                self._access_exp = time.time() + float(toks["expires_in"])
            updates = {
                CONF_REFRESH_TOKEN: self._refresh_token,
                CONF_SCOPE: self._scope,
            }
            if new_id:
                updates[CONF_ID_TOKEN] = new_id
            if any(self._entry.data.get(k) != v for k, v in updates.items()):
                self.hass.config_entries.async_update_entry(
                    self._entry, data={**self._entry.data, **updates}
                )
            if not new_id and self._id_exp is not None and self._id_exp < time.time():
                raise ConfigEntryAuthFailed(
                    "id_token expired and refresh did not return a new one"
                )
            return self._access_token

    async def _async_update_data(self) -> dict[str, FcuStatus]:
        auth_failed = False
        results: dict[str, FcuStatus] = {}
        errors = 0
        for _attempt in range(2):
            await self._ensure_access_token(force=auth_failed)
            auth_failed = False
            for unit in self.units:
                thing = unit["thing_name"]
                try:
                    results[thing] = await self._api.get_fcu_status(
                        self._access_token, self._account, thing, self._id_token
                    )
                    self._last_success[thing] = time.monotonic()
                except SpAuthError as err:
                    auth_failed = True
                    errors += 1
                    self._warn_throttled(
                        f"rest-auth:{thing}", f"REST auth error for {thing}: {err}"
                    )
                except SpApiError as err:
                    errors += 1
                    self._warn_throttled(
                        f"rest:{thing}", f"REST status failed for {thing}: {err}"
                    )
            if not auth_failed:
                break
        if auth_failed and not results:
            raise ConfigEntryAuthFailed(
                "REST requests unauthorized after token refresh"
            )
        if auth_failed:
            self._warn_throttled(
                "rest-auth-persist",
                "REST auth failures persist for some units; returning partial data",
            )
        if not results and errors:
            raise UpdateFailed("all REST status requests failed")
        merged = {**self._statuses, **results}
        self._statuses = merged
        if (
            self._setup_complete
            and (self._ws_task is None or self._ws_task.done())
            and not self._stop.is_set()
            and self.units
        ):
            self.start_websocket()
        return dict(merged)

    def start_websocket(self) -> None:
        self._setup_complete = True
        if self._ws_task is None or self._ws_task.done():
            self._ws_task = self.hass.async_create_background_task(
                self._ws_loop(), name=f"{DOMAIN}_websocket"
            )

    async def async_stop_websocket(self) -> None:
        self._stop.set()
        for task in list(self._retry_tasks.values()):
            task.cancel()
        self._retry_tasks.clear()
        for entry in self._pending.values():
            if not entry.future.done():
                entry.future.cancel()
        self._pending.clear()
        if self._ws_task is not None:
            task = self._ws_task
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _ws_loop(self) -> None:
        backoff = 5
        force_next = False
        auth_failures = 0
        exit_loop = False
        try:
            while not self._stop.is_set():
                try:
                    access = await self._ensure_access_token(
                        force=force_next or self._force_refresh_next
                    )
                    force_next = False
                    self._force_refresh_next = False
                    url = build_ws_url(
                        self._account, [u["thing_name"] for u in self.units]
                    )
                    async with self._api.session.ws_connect(
                        url,
                        headers=auth_headers(access, self._id_token),
                        heartbeat=60,
                        timeout=120,
                    ) as ws:
                        self._ws = ws
                        self._ws_generation += 1
                        self._last_rx = time.monotonic()
                        self._connected_at = self._last_rx
                        _LOGGER.debug("Tengah WebSocket connected")
                        watchdog = asyncio.get_running_loop().create_task(
                            self._watchdog()
                        )
                        try:
                            async for msg in ws:
                                self._last_rx = time.monotonic()
                                if msg.type == WSMsgType.TEXT:
                                    action = self._handle_envelope(msg.data)
                                    if action == "reconnect_auth":
                                        auth_failures += 1
                                        force_next = True
                                        if auth_failures >= 3:
                                            _LOGGER.error(
                                                "Tengah WebSocket authentication_error "
                                                "repeatedly; stopping loop"
                                            )
                                            exit_loop = True
                                        break
                                    if action == "reconnect":
                                        break
                                    auth_failures = 0
                                    backoff = 5
                                elif msg.type in (
                                    WSMsgType.CLOSED,
                                    WSMsgType.CLOSING,
                                    WSMsgType.ERROR,
                                ):
                                    break
                        finally:
                            watchdog.cancel()
                            with suppress(asyncio.CancelledError):
                                await watchdog
                    if exit_loop:
                        break
                except asyncio.CancelledError:
                    raise
                except ConfigEntryAuthFailed:
                    _LOGGER.error(
                        "Tengah WebSocket authentication failed; stopping loop "
                        "(reauth will be triggered by the status poll)"
                    )
                    break
                except Exception as err:  # noqa: BLE001
                    if getattr(err, "status", None) in (401, 403):
                        auth_failures += 1
                        if auth_failures >= 2:
                            _LOGGER.error(
                                "Tengah WebSocket handshake unauthorized repeatedly; stopping loop"
                            )
                            break
                        force_next = True
                        _LOGGER.warning(
                            "Tengah WebSocket handshake unauthorized; forcing token refresh"
                        )
                    else:
                        _LOGGER.debug("Tengah WebSocket error: %s", err)
                finally:
                    self._ws = None
                    for entry in self._pending.values():
                        entry.stale_acks = 0
                if not self._stop.is_set():
                    if self._fast_reconnect:
                        self._fast_reconnect = False
                        backoff = 5
                        delay = 1.0
                    else:
                        delay = backoff
                        backoff = min(backoff * 2, 60)
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=delay)
                    except asyncio.TimeoutError:
                        pass
        finally:
            if self._ws_task is asyncio.current_task():
                self._ws_task = None

    def _handle_envelope(self, raw: str) -> str | None:
        try:
            env = parse_envelope(raw)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Unparseable WS envelope: %s", err)
            return
        # custom_ping needs no reply.
        if env.type in ("shadow_state", "mqtt_update"):
            for status in env.statuses:
                if status.thing_name:
                    self._statuses[status.thing_name] = status
                    self._last_success[status.thing_name] = time.monotonic()
            if env.statuses:
                self.async_set_updated_data(dict(self._statuses))
        elif env.type == "fcu_control_success":
            data = env.raw.get("data")
            if not isinstance(data, dict):
                return None
            thing = str(data.get("thing_name") or data.get("thingName") or "")
            entry = self._pending.get(thing)
            self._ack_timeouts = 0
            if entry is not None and entry.stale_acks:
                entry.stale_acks -= 1
                return None
            if entry is None or not entry.sent:
                return None
            self._pending.pop(thing, None)
            if not entry.future.done():
                entry.future.set_result(None)
            if thing in self._statuses:
                self._statuses[thing] = apply_command_to_status(
                    self._statuses[thing], entry.state
                )
                self.async_set_updated_data(dict(self._statuses))
        elif env.type == "error":
            code = env.error_code
            if code == "authentication_error":
                self._warn_throttled(
                    "gateway:authentication_error",
                    f"Tengah gateway authentication_error: {env.error}",
                )
                return "reconnect_auth"
            if code == "timeout_error":
                self._warn_throttled(
                    "gateway:timeout_error",
                    f"Tengah gateway timeout_error: {env.error}",
                )
                self._request_fast_reconnect()
                return "reconnect"
            data = env.raw.get("data")
            thing = None
            if isinstance(data, dict):
                thing = data.get("thing_name") or data.get("thingName")
            if thing:
                entry = self._pending.pop(str(thing), None)
                if entry is not None and not entry.future.done():
                    entry.future.set_result(None)
            self._warn_throttled(
                f"gateway:{code}", f"Tengah gateway error: {env.error}"
            )
        return None

    async def _close_websocket(self) -> None:
        ws = self._ws
        if ws is not None and not ws.closed:
            with suppress(Exception):
                await ws.close()

    def _request_fast_reconnect(self) -> None:
        self._fast_reconnect = True
        self._wake.set()

    async def _watchdog(self) -> None:
        while not self._stop.is_set() and self._ws is not None:
            await asyncio.sleep(self._WATCHDOG_TICK)
            now = time.monotonic()
            last = getattr(self, "_last_rx", 0.0)
            if last and now - last >= self._SILENCE_TIMEOUT:
                self._warn_throttled(
                    "gateway:silence",
                    f"No data from SP Tengah gateway for {now - last:.0f}s; "
                    "forcing token refresh and reconnecting",
                )
                self._force_refresh_next = True
                self._request_fast_reconnect()
                await self._close_websocket()
                return
            if now - self._connected_at >= self._MAX_SESSION:
                _LOGGER.debug(
                    "Recycling SP Tengah gateway connection after %.0fs",
                    now - self._connected_at,
                )
                self._request_fast_reconnect()
                await self._close_websocket()
                return

    def _ws_ready(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def _try_send(self, thing_name: str, state: CommandState) -> bool:
        if not self._ws_ready():
            return False
        try:
            await self._ws.send_str(FcuCommand(thing_name, state).to_json())
            return True
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Tengah send failed: %s", err)
            return False

    async def _wait_or_done(self, future: asyncio.Future[None], delay: float) -> None:
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(future), timeout=delay)

    async def _deliver(
        self, thing_name: str, state: CommandState, future: asyncio.Future[None]
    ) -> None:
        started = time.monotonic()
        attempts = 0
        reconnect_requested = False
        try:
            while not future.done() and time.monotonic() - started < self._RETRY_WINDOW:
                entry = self._pending.get(thing_name)
                if entry is None or entry.future is not future:
                    return
                entry.sent = True
                generation = self._ws_generation
                if not await self._try_send(thing_name, state):
                    if self._pending.get(thing_name) is entry:
                        entry.sent = False
                    if not reconnect_requested:
                        self._request_fast_reconnect()
                        reconnect_requested = True
                    await self._wait_or_done(future, self._WS_POLL)
                    continue
                reconnect_requested = False
                attempts += 1
                deadline = time.monotonic() + self._ACK_TIMEOUT
                while not future.done():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    await self._wait_or_done(future, min(remaining, self._WS_POLL))
                    if self._ws_generation != generation:
                        break
                if future.done():
                    return
                if self._ws_generation != generation:
                    continue
                self._ack_timeouts += 1
                if self._ack_timeouts % 2 == 0:
                    self._force_refresh_next = True
                self._warn_throttled(
                    f"deliver:{thing_name}",
                    f"SP Tengah not acknowledging {thing_name}; "
                    "reconnecting and retrying in background",
                )
                self._request_fast_reconnect()
                await self._close_websocket()
                await self._wait_or_done(future, self._RETRY_PAUSE)
            if not future.done():
                entry = self._pending.get(thing_name)
                if entry is not None and entry.future is future:
                    del self._pending[thing_name]
                future.set_result(None)
                self._warn_throttled(
                    f"deliver-giveup:{thing_name}",
                    f"Gave up delivering command to {thing_name} after "
                    f"{attempts} attempts; state will be corrected by polling",
                )
        except asyncio.CancelledError:
            raise
        finally:
            entry = self._pending.get(thing_name)
            if entry is not None and entry.future is future:
                del self._pending[thing_name]

    async def async_send_command(self, thing_name: str, state: CommandState) -> None:
        existing = self._pending.get(thing_name)
        if (
            existing is not None
            and not existing.future.done()
            and existing.state == state
        ):
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        future.add_done_callback(_consume_future)
        stale_acks = 0
        if existing is not None and not existing.future.done():
            stale_acks = existing.stale_acks + (1 if existing.sent else 0)
            existing.future.set_result(None)
        old_task = self._retry_tasks.get(thing_name)
        if old_task is not None and not old_task.done():
            old_task.cancel()
        self._pending[thing_name] = _PendingCommand(
            state, future, stale_acks=stale_acks
        )
        task = asyncio.get_running_loop().create_task(
            self._deliver(thing_name, state, future)
        )
        self._retry_tasks[thing_name] = task
        task.add_done_callback(lambda t, n=thing_name: self._retry_done(n, t))

    def _retry_done(self, thing_name: str, task: asyncio.Task) -> None:
        if self._retry_tasks.get(thing_name) is task:
            del self._retry_tasks[thing_name]
