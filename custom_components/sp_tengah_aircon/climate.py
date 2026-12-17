"""Climate entities for SP Tengah FCUs (one per paired indoor unit)."""

from __future__ import annotations

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import (
    CommandState,
    FanSpeed,
    FcuStatus,
    OnOff,
    OperationMode,
    SwingSetting,
    TEMP_MAX,
    TEMP_MIN,
    preset_command_state,
    validate_temperature,
)
from .const import DOMAIN
from .coordinator import SpTengahCoordinator, get_coordinator

_HVAC_FROM_MODE = {
    "COOL": HVACMode.COOL,
    "FAN": HVACMode.FAN_ONLY,
    "DRY": HVACMode.DRY,
    "HEAT": HVACMode.HEAT,
    "AUTO": HVACMode.AUTO,
}
_MODE_FROM_HVAC = {v: OperationMode(k) for k, v in _HVAC_FROM_MODE.items()}
_FAN_FROM_HA = {
    "low": FanSpeed.LOW,
    "medium": FanSpeed.MEDIUM,
    "high": FanSpeed.HIGH,
    "auto": FanSpeed.AUTO,
}

# Daikin FCU typical setpoint range; the app slider step is 1 degree.
MIN_TEMP = TEMP_MIN
MAX_TEMP = TEMP_MAX


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: SpTengahCoordinator = get_coordinator(entry)
    async_add_entities(
        SpTengahClimate(coordinator, u["thing_name"], u.get("display_name"))
        for u in coordinator.units
    )


_HAS_NATIVE_TEMP_API = hasattr(ClimateEntity, "native_current_temperature")


class SpTengahClimate(CoordinatorEntity[SpTengahCoordinator], ClimateEntity):
    """One climate entity per FCU."""

    _attr_has_entity_name = True
    if _HAS_NATIVE_TEMP_API:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_target_temperature_step = 1
    _attr_precision = 1.0
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.PRESET_MODE
    )

    def __init__(
        self,
        coordinator: SpTengahCoordinator,
        thing_name: str,
        display_name: str | None,
    ) -> None:
        super().__init__(coordinator)
        self._thing_name = thing_name
        self._attr_name = None
        self._attr_unique_id = thing_name
        self._attr_device_info = {
            "identifiers": {(DOMAIN, thing_name)},
            "name": display_name or thing_name,
            "manufacturer": "Daikin",
            "model": "Tengah FCU",
        }

    # -- state -------------------------------------------------------------
    @property
    def _status(self) -> FcuStatus | None:
        return (self.coordinator.data or {}).get(self._thing_name)

    @property
    def available(self) -> bool:
        status = self._status
        return (
            super().available
            and status is not None
            and status.is_online is not False
            and not self.coordinator.is_status_stale(self._thing_name)
        )

    @property
    def hvac_mode(self) -> HVACMode | None:
        status = self._status
        if status is None:
            return None
        if status.is_on is False:
            return HVACMode.OFF
        if not status.operation_mode:
            return None
        return _HVAC_FROM_MODE.get(status.operation_mode.upper())

    @property
    def hvac_modes(self) -> list[HVACMode]:
        status = self._status
        enabled_raw = (status.enabled_operation_modes if status else None) or []
        enabled = {str(raw).upper() for raw in enabled_raw}
        modes = [HVACMode.OFF]
        for raw_name, mapped in _HVAC_FROM_MODE.items():
            if raw_name in enabled:
                modes.append(mapped)
        if len(modes) == 1:
            modes.append(HVACMode.COOL)
        return modes

    if _HAS_NATIVE_TEMP_API:

        @property
        def native_current_temperature(self) -> float | None:
            status = self._status
            return (
                float(status.room_temperature)
                if status and status.room_temperature is not None
                else None
            )

        @property
        def native_target_temperature(self) -> float | None:
            status = self._status
            return (
                float(status.temperature)
                if status and status.temperature is not None
                else None
            )
    else:

        @property
        def current_temperature(self) -> float | None:
            status = self._status
            return (
                float(status.room_temperature)
                if status and status.room_temperature is not None
                else None
            )

        @property
        def target_temperature(self) -> float | None:
            status = self._status
            return (
                float(status.temperature)
                if status and status.temperature is not None
                else None
            )

    @property
    def hvac_action(self) -> HVACAction | None:
        """Current activity, so bridges (HomeKit, Google, Alexa) show the right state."""
        status = self._status
        if status is None:
            return None
        if status.is_on is False:
            return HVACAction.OFF
        mode = (status.operation_mode or "").upper()
        if mode == "COOL":
            return HVACAction.COOLING
        if mode == "HEAT":
            return HVACAction.HEATING
        if mode == "DRY":
            return HVACAction.DRYING
        if mode == "FAN":
            return HVACAction.FAN
        if mode == "AUTO":
            if status.room_temperature is None or status.temperature is None:
                return HVACAction.IDLE
            if status.room_temperature > status.temperature:
                return HVACAction.COOLING
            if status.room_temperature < status.temperature:
                return HVACAction.HEATING
            return HVACAction.IDLE
        return HVACAction.IDLE

    @property
    def fan_mode(self) -> str | None:
        status = self._status
        if not status or not status.fan_speed:
            return None
        fan = status.fan_speed.lower()
        return fan if fan in _FAN_FROM_HA else None

    @property
    def fan_modes(self) -> list[str]:
        status = self._status
        enabled = (status.enabled_fan_speeds if status else None) or []
        modes = [str(f).lower() for f in enabled if str(f).lower() in _FAN_FROM_HA]
        return modes or ["low", "medium", "high", "auto"]

    @property
    def swing_mode(self) -> str | None:
        status = self._status
        if not status or not status.swing_setting:
            return None
        return {"FULL": "on", "STOP": "off"}.get(status.swing_setting.upper())

    @property
    def swing_modes(self) -> list[str]:
        return ["off", "on"]

    @property
    def preset_mode(self) -> str | None:
        status = self._status
        if status is None:
            return None
        if status.is_turbo_mode:
            return "turbo"
        if status.is_silent_mode:
            return "silent"
        if status.is_sleep_mode:
            return "sleep"
        return None

    @property
    def preset_modes(self) -> list[str]:
        status = self._status
        modes = ["silent"]
        if status is None or status.enabled_turbo_mode is not False:
            modes.append("turbo")
        if status is None or status.enabled_sleep is not False:
            modes.append("sleep")
        return modes

    @property
    def extra_state_attributes(self) -> dict:
        status = self._status
        if status is None:
            return {}
        return {
            "online": status.is_online,
            "operation_mode": status.operation_mode,
            "fan_speed": status.fan_speed,
            "swing_setting": status.swing_setting,
            "room_temperature": status.room_temperature,
            "turbo": status.is_turbo_mode,
            "silent": status.is_silent_mode,
            "sleep": status.is_sleep_mode,
            "error_code": status.error_code or None,
            "fcu_not_paired": status.fcu_not_paired,
            "updated_on": status.updated_on,
        }

    # -- commands ------------------------------------------------------------
    async def _send(self, state: CommandState) -> None:
        await self.coordinator.async_send_command(self._thing_name, state)

    @staticmethod
    def _validated_temperature(value: float) -> int:
        try:
            return validate_temperature(value)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

    @staticmethod
    def _preset_state(preset_mode: str | None) -> CommandState:
        state = preset_command_state(preset_mode)
        if state is None:
            raise HomeAssistantError(f"Unsupported preset mode: {preset_mode}")
        return state

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._send(CommandState(on_off=OnOff.OFF))
            return
        mode = _MODE_FROM_HVAC.get(hvac_mode)
        if mode is None:
            raise HomeAssistantError(f"Unsupported HVAC mode: {hvac_mode}")
        state = CommandState(operation_mode=mode)
        if self._status is not None and not self._status.is_on:
            state.on_off = OnOff.ON
        await self._send(state)

    async def async_turn_on(self, hvac_mode: HVACMode | None = None, **kwargs) -> None:
        state = CommandState(on_off=OnOff.ON)
        if hvac_mode is not None and hvac_mode != HVACMode.OFF:
            mode = _MODE_FROM_HVAC.get(hvac_mode)
            if mode is not None:
                state.operation_mode = mode
        if kwargs.get("preset_mode") is not None:
            preset_state = self._preset_state(kwargs["preset_mode"])
            state.set_turbo = preset_state.set_turbo
            state.set_silent = preset_state.set_silent
            state.set_sleep = preset_state.set_sleep
        if kwargs.get("fan_mode") is not None:
            fan = _FAN_FROM_HA.get(str(kwargs["fan_mode"]).lower())
            if fan is None:
                raise HomeAssistantError(f"Unsupported fan mode: {kwargs['fan_mode']}")
            state.fan_speed = fan
            if state.set_silent is None:
                state.set_silent = OnOff.OFF
        if kwargs.get("swing_mode") is not None:
            state.swing_setting = (
                SwingSetting.FULL
                if str(kwargs["swing_mode"]).lower() == "on"
                else SwingSetting.STOP
            )
        if kwargs.get("temperature") is not None:
            state.temperature = self._validated_temperature(kwargs["temperature"])
        await self._send(state)

    async def async_turn_off(self, **kwargs) -> None:
        await self._send(CommandState(on_off=OnOff.OFF))

    async def async_set_temperature(self, **kwargs) -> None:
        temperature = kwargs.get("temperature")
        hvac_mode = kwargs.get("hvac_mode")
        if temperature is None and hvac_mode is None:
            return
        state = CommandState()
        if hvac_mode is not None:
            if hvac_mode == HVACMode.OFF:
                state.on_off = OnOff.OFF
            else:
                mode = _MODE_FROM_HVAC.get(hvac_mode)
                if mode is None:
                    raise HomeAssistantError(f"Unsupported HVAC mode: {hvac_mode}")
                state.operation_mode = mode
                if self._status is not None and not self._status.is_on:
                    state.on_off = OnOff.ON
        if temperature is not None:
            state.temperature = self._validated_temperature(temperature)
        await self._send(state)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        fan = _FAN_FROM_HA.get(str(fan_mode).lower())
        if fan is None:
            raise HomeAssistantError(f"Unsupported fan mode: {fan_mode}")
        # The SP app always clears silent mode when fan speed changes.
        await self._send(CommandState(fan_speed=fan, set_silent=OnOff.OFF))

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        swing = (
            SwingSetting.FULL if str(swing_mode).lower() == "on" else SwingSetting.STOP
        )
        await self._send(CommandState(swing_setting=swing))

    async def async_set_preset_mode(self, preset_mode: str | None) -> None:
        await self._send(self._preset_state(preset_mode))
