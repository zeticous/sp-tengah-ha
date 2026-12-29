"""Minimal Home Assistant and aiohttp stubs for the tests."""

import importlib
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _module(name, **attrs):
    try:
        mod = importlib.import_module(name)
    except ImportError:
        mod = types.ModuleType(name)
        mod.__path__ = []
        sys.modules[name] = mod
    for key, value in attrs.items():
        if not hasattr(mod, key):
            setattr(mod, key, value)
    return mod


class _WsMsgType:
    TEXT = "TEXT"
    BINARY = "BINARY"
    PING = "PING"
    PONG = "PONG"
    CLOSED = "CLOSED"
    CLOSING = "CLOSING"
    ERROR = "ERROR"


_module(
    "aiohttp",
    ClientError=type("ClientError", (Exception,), {}),
    ClientSession=type("ClientSession", (), {}),
    ClientWebSocketResponse=type("ClientWebSocketResponse", (), {}),
    WSMsgType=_WsMsgType,
)

homeassistant = _module("homeassistant")
helpers = _module("homeassistant.helpers")
components = _module("homeassistant.components")
homeassistant.helpers = helpers
homeassistant.components = components


class _DataUpdateCoordinator:
    def __class_getitem__(cls, item):
        return cls


class _CoordinatorEntity:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, coordinator):
        self.coordinator = coordinator

    @property
    def available(self):
        return True


class _ClimateEntity:
    def __class_getitem__(cls, item):
        return cls


class _ClimateEntityFeature:
    TARGET_TEMPERATURE = 1
    TURN_ON = 2
    TURN_OFF = 4
    FAN_MODE = 8
    SWING_MODE = 16
    PRESET_MODE = 32


class _HVACMode:
    OFF = "off"
    COOL = "cool"
    DRY = "dry"
    FAN_ONLY = "fan_only"
    HEAT = "heat"
    AUTO = "auto"


class _HVACAction:
    OFF = "off"
    COOLING = "cooling"
    DRYING = "drying"
    FAN = "fan"
    HEATING = "heating"
    IDLE = "idle"


class _UnitOfTemperature:
    CELSIUS = "°C"


_module(
    "homeassistant.const",
    UnitOfTemperature=_UnitOfTemperature,
    Platform=type("Platform", (), {"CLIMATE": "climate"}),
)
_module(
    "homeassistant.config_entries",
    ConfigEntry=type("ConfigEntry", (), {}),
)
_module("homeassistant.core", HomeAssistant=type("HomeAssistant", (), {}))
_module(
    "homeassistant.exceptions",
    ConfigEntryAuthFailed=type("ConfigEntryAuthFailed", (Exception,), {}),
    HomeAssistantError=type("HomeAssistantError", (Exception,), {}),
)
_module(
    "homeassistant.helpers.update_coordinator",
    DataUpdateCoordinator=_DataUpdateCoordinator,
    CoordinatorEntity=_CoordinatorEntity,
    UpdateFailed=type("UpdateFailed", (Exception,), {}),
)
_module(
    "homeassistant.components.climate",
    ClimateEntity=_ClimateEntity,
    ClimateEntityFeature=_ClimateEntityFeature,
    HVACAction=_HVACAction,
    HVACMode=_HVACMode,
)
_module(
    "homeassistant.helpers.entity_platform",
    AddEntitiesCallback=type("AddEntitiesCallback", (), {}),
)
_module(
    "homeassistant.helpers.aiohttp_client",
    async_get_clientsession=lambda hass: None,
)
