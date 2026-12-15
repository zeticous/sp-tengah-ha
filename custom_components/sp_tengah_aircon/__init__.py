"""SP Tengah Aircon integration setup."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SpTengahApi
from .coordinator import SpTengahCoordinator, get_coordinator

PLATFORMS: list[Platform] = [Platform.CLIMATE]


@dataclass
class SpTengahRuntimeData:
    coordinator: SpTengahCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = SpTengahApi(async_get_clientsession(hass))
    coordinator = SpTengahCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = SpTengahRuntimeData(coordinator=coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Start the WebSocket only after platforms are forwarded successfully.
    # No update listener: token writes must not reload the entry.
    coordinator.start_websocket()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator: SpTengahCoordinator = get_coordinator(entry)
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await coordinator.async_stop_websocket()
        await coordinator.async_shutdown()
    return unloaded
