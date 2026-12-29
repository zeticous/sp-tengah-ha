"""Unit tests for the climate entity state and commands."""

import asyncio

from homeassistant.components.climate import HVACAction, HVACMode
from homeassistant.exceptions import HomeAssistantError

from custom_components.sp_tengah_aircon import api
from custom_components.sp_tengah_aircon.climate import SpTengahClimate


class _FakeCoordinator:
    def __init__(self, status):
        self.data = {"unit": status}
        self.sent = []

    def is_status_stale(self, thing_name):
        return False

    async def async_send_command(self, thing_name, state):
        self.sent.append((thing_name, state))


def _status(**kwargs):
    values = dict(
        thing_name="unit",
        is_online=True,
        is_on=True,
        operation_mode="COOL",
        temperature=24,
        room_temperature=27,
        fan_speed="HIGH",
        swing_setting="FULL",
        is_turbo_mode=False,
        is_silent_mode=False,
        is_sleep_mode=False,
        enabled_operation_modes=["COOL", "DRY"],
        enabled_fan_speeds=["LOW", "HIGH"],
    )
    values.update(kwargs)
    return api.FcuStatus(**values)


def test_climate_state_attributes():
    entity = SpTengahClimate(_FakeCoordinator(_status()), "unit", "Living")
    assert entity.available is True
    assert entity.hvac_mode == HVACMode.COOL
    assert entity.hvac_action == HVACAction.COOLING
    assert entity.hvac_modes == [HVACMode.OFF, HVACMode.COOL, HVACMode.DRY]
    assert entity.fan_mode == "high"
    assert entity.fan_modes == ["low", "high"]
    assert entity.swing_mode == "on"
    off = SpTengahClimate(_FakeCoordinator(_status(is_on=False)), "unit", None)
    assert off.hvac_mode == HVACMode.OFF
    assert off.hvac_action == HVACAction.OFF


def test_climate_commands():
    async def run():
        coord = _FakeCoordinator(_status(is_on=False))
        entity = SpTengahClimate(coord, "unit", None)
        await entity.async_set_hvac_mode(HVACMode.COOL)
        assert coord.sent[-1][1] == api.CommandState(
            operation_mode=api.OperationMode.COOL, on_off=api.OnOff.ON
        )
        await entity.async_turn_on(fan_mode="auto")
        state = coord.sent[-1][1]
        assert state.on_off == api.OnOff.ON
        assert state.fan_speed == api.FanSpeed.AUTO
        assert state.set_silent == api.OnOff.OFF
        await entity.async_set_fan_mode("low")
        state = coord.sent[-1][1]
        assert state.fan_speed == api.FanSpeed.LOW
        assert state.set_silent == api.OnOff.OFF
        await entity.async_set_temperature(temperature=22)
        assert coord.sent[-1][1].temperature == 22
        await entity.async_set_hvac_mode(HVACMode.OFF)
        assert coord.sent[-1][1] == api.CommandState(on_off=api.OnOff.OFF)
        await entity.async_set_preset_mode("turbo")
        assert coord.sent[-1][1] == api.CommandState(
            set_turbo=api.OnOff.ON, set_silent=api.OnOff.OFF
        )
        await entity.async_set_swing_mode("off")
        assert coord.sent[-1][1] == api.CommandState(
            swing_setting=api.SwingSetting.STOP
        )

    asyncio.run(run())


def test_climate_rejects_bad_input():
    async def run():
        coord = _FakeCoordinator(_status())
        entity = SpTengahClimate(coord, "unit", None)
        calls = (
            entity.async_set_temperature(temperature=10),
            entity.async_set_temperature(temperature=35),
            entity.async_set_fan_mode("turbo"),
            entity.async_set_preset_mode("bogus"),
            entity.async_turn_on(hvac_mode="bogus"),
        )
        for call in calls:
            try:
                await call
            except HomeAssistantError:
                pass
            else:
                raise AssertionError("expected HomeAssistantError")
        assert not coord.sent

    asyncio.run(run())
