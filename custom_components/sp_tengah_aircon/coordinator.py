"""Data coordinator: REST polling reconcile + WebSocket push + token refresh."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress
from datetime import timedelta

from aiohttp import ClientWebSocketResponse, WSMsgType
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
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


class _Superseded(Exception):
    def __init__(self, next_future: asyncio.Future[None]) -> None:
        super().__init__("superseded")
        self.next_future = next_future


def _consume_future(fut: asyncio.Future[None]) -> None:
    if not fut.cancelled():
        fut.exception()


def get_coordinator(entry: ConfigEntry) -> SpTengahCoordinator:
    """Return the coordinator stored on the config entry at setup."""
    return entry.runtime_data.coordinator


class SpTengahCoordinator(DataUpdateCoordinator[dict[str, FcuStatus]]):
    _ACK_TIMEOUT = 10.0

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
        self._pending: dict[str, tuple[CommandState, float, asyncio.Future[None]]] = {}
        self._ack_timeouts = 0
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

    # -- token management -------------------------------------------------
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

    # -- REST polling (DataUpdateCoordinator) ------------------------------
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

    # -- WebSocket push -----------------------------------------------------
    def start_websocket(self) -> None:
        self._setup_complete = True
        if self._ws_task is None or self._ws_task.done():
            self._ws_task = self.hass.async_create_background_task(
                self._ws_loop(), name=f"{DOMAIN}_websocket"
            )

    async def async_stop_websocket(self) -> None:
        self._stop.set()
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
                    access = await self._ensure_access_token(force=force_next)
                    force_next = False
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
                        _LOGGER.debug("Tengah WebSocket connected")
                        async for msg in ws:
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
                    self._fail_pending("SP Tengah connection closed")
                if not self._stop.is_set():
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
        finally:
            if self._ws_task is asyncio.current_task():
                self._ws_task = None

    def _fail_pending(self, message: str) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for _state, _sent_at, future in pending:
            if not future.done():
                future.set_exception(HomeAssistantError(message))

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
            pending_entry = self._pending.pop(thing, None)
            self._ack_timeouts = 0
            if pending_entry is not None:
                pending, sent_at, future = pending_entry
                if not future.done():
                    future.set_result(None)
                if thing in self._statuses and time.monotonic() - sent_at <= 10:
                    self._statuses[thing] = apply_command_to_status(
                        self._statuses[thing], pending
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
                return "reconnect"
            data = env.raw.get("data")
            thing = None
            if isinstance(data, dict):
                thing = data.get("thing_name") or data.get("thingName")
            if thing:
                entry = self._pending.pop(str(thing), None)
                if entry is not None and not entry[2].done():
                    entry[2].set_exception(
                        HomeAssistantError(env.error or "gateway error")
                    )
            self._warn_throttled(
                f"gateway:{code}", f"Tengah gateway error: {env.error}"
            )
        return None

    # -- commands ------------------------------------------------------------
    async def _await_pending(self, future: asyncio.Future[None]) -> None:
        while True:
            try:
                await asyncio.wait_for(
                    asyncio.shield(future), timeout=self._ACK_TIMEOUT
                )
                return
            except _Superseded as sup:
                future = sup.next_future

    async def _close_websocket(self) -> None:
        ws = self._ws
        if ws is not None and not ws.closed:
            with suppress(Exception):
                await ws.close()

    def _note_ack_timeout(self) -> None:
        self._ack_timeouts = getattr(self, "_ack_timeouts", 0) + 1
        if self._ack_timeouts >= 2:
            self._ack_timeouts = 0
            _LOGGER.warning(
                "Repeated SP Tengah acknowledgement timeouts; "
                "closing websocket to reconnect"
            )
            asyncio.get_running_loop().create_task(self._close_websocket())

    async def async_send_command(self, thing_name: str, state: CommandState) -> None:
        if self._ws is None or self._ws.closed:
            raise HomeAssistantError(
                "SP Tengah connection is not ready yet. Please try again in a few seconds."
            )
        existing = self._pending.get(thing_name)
        if existing is not None and not existing[2].done() and existing[0] == state:
            try:
                await self._await_pending(existing[2])
            except TimeoutError:
                self._note_ack_timeout()
                raise HomeAssistantError(
                    "Timed out waiting for SP Tengah acknowledgement"
                ) from None
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        future.add_done_callback(_consume_future)
        if existing is not None and not existing[2].done():
            existing[2].set_exception(_Superseded(future))
        self._pending[thing_name] = (state, time.monotonic(), future)
        try:
            await self._ws.send_str(FcuCommand(thing_name, state).to_json())
        except asyncio.CancelledError:
            entry = self._pending.get(thing_name)
            if entry is not None and entry[2] is future:
                del self._pending[thing_name]
            if not future.done():
                future.cancel()
            raise
        except Exception as err:
            entry = self._pending.get(thing_name)
            if entry is not None and entry[2] is future:
                del self._pending[thing_name]
            if not future.done():
                future.set_exception(
                    HomeAssistantError(f"Failed to send command: {err}")
                )
            raise HomeAssistantError(f"Failed to send command: {err}") from err
        try:
            await self._await_pending(future)
        except TimeoutError:
            entry = self._pending.get(thing_name)
            if entry is not None and entry[2] is future:
                del self._pending[thing_name]
            self._note_ack_timeout()
            raise HomeAssistantError(
                "Timed out waiting for SP Tengah acknowledgement"
            ) from None
        except HomeAssistantError:
            entry = self._pending.get(thing_name)
            if entry is not None and entry[2] is future:
                del self._pending[thing_name]
            raise
        except asyncio.CancelledError:
            entry = self._pending.get(thing_name)
            if entry is not None and entry[2] is future:
                del self._pending[thing_name]
            raise
