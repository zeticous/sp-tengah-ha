"""Unit tests for the API helpers and command delivery."""

import json

from custom_components.sp_tengah_aircon import api


def test_normalize_account():
    assert api.normalize_account("0012345678") == "12345678"
    assert api.normalize_account("00-1234-5678") == "00-1234-5678"
    assert api.normalize_account("12345678") == "12345678"


def test_build_ws_url():
    url = api.build_ws_url("0012345678", ["unitA", "unitB"])
    assert url == (
        "wss://sphc-gateway.api.spdigital.sg"
        "/gateway/authenticated/v2/fcu_status_and_control/ws"
        "?utility_account=12345678&thing_name=unitA&thing_name=unitB"
    )


def test_command_payloads():
    cmd = api.FcuCommand(
        "unitA",
        api.CommandState(
            on_off=api.OnOff.ON, operation_mode=api.OperationMode.COOL, temperature=22
        ),
    )
    assert json.loads(cmd.to_json()) == {
        "thing_name": "unitA",
        "state": {"set_onoff": "ON", "set_mode": "COOL", "set_temp": "22"},
    }
    fan = api.FcuCommand(
        "u1",
        api.CommandState(
            fan_speed=api.FanSpeed.HIGH,
            set_silent=api.OnOff.OFF,
            swing_setting=api.SwingSetting.FULL,
            set_turbo=api.OnOff.OFF,
            set_sleep=api.OnOff.ON,
        ),
    )
    assert fan.to_payload()["state"] == {
        "set_fan": "HIGH",
        "set_silent": "OFF",
        "set_swing": "FULL",
        "set_turbo": "OFF",
        "set_sleep": "ON",
    }


def test_parse_envelopes():
    env = api.parse_envelope(
        json.dumps(
            {
                "type": "shadow_state",
                "data": [
                    {
                        "thing_name": "u1",
                        "display_name": "Living Room",
                        "is_on": True,
                        "is_online": True,
                        "fan_speed": "LOW",
                        "operation_mode": "COOL",
                        "temperature": 23,
                        "room_temperature": 27,
                        "is_turbo_mode": False,
                        "is_silent_mode": False,
                        "is_sleep_mode": False,
                        "swing_setting": "STOP",
                        "enabled_fan_speeds": ["LOW", "HIGH"],
                        "enabled_operation_modes": ["COOL"],
                        "error_code": "",
                    }
                ],
            }
        )
    )
    assert env.type == "shadow_state" and len(env.statuses) == 1
    s = env.statuses[0]
    assert (
        s.thing_name,
        s.display_name,
        s.is_on,
        s.temperature,
        s.room_temperature,
        s.fan_speed,
        s.operation_mode,
    ) == ("u1", "Living Room", True, 23, 27, "LOW", "COOL")
    ack = api.parse_envelope(
        {
            "type": "fcu_control_success",
            "data": {"thing_name": "u1", "message": "success"},
        }
    )
    assert ack.type == "fcu_control_success" and ack.statuses == []
    err = api.parse_envelope(
        {
            "type": "error",
            "data": {
                "error": "authentication_error",
                "error_description": "requested FCU is either not paired or not owned by the user",
            },
        }
    )
    assert "not paired" in (err.error or "")


def test_rest_status_payload():
    s = api.FcuStatus.from_payload(
        {
            "thing_name": "u9",
            "is_on": True,
            "is_online": True,
            "operation_mode": "DRY",
            "fan_speed": "AUTO",
            "temperature": 24,
            "room_temperature": 28,
            "enabled_turbo_mode": True,
            "enabled_sleep": False,
        }
    )
    assert s.thing_name == "u9" and s.operation_mode == "DRY" and s.temperature == 24


def test_login_payloads_match_app():
    p = api.build_login_payload("user@example.com", "secret")
    assert p["grant_type"] == "http://auth0.com/oauth/grant-type/password-realm"
    assert p["realm"] == "Username-Password-Authentication"
    assert p["audience"] == "https://profile.up.spdigital.sg/"
    assert p["scope"] == "openid profile email user_metadata offline_access"
    c = api.build_mfa_challenge_payload("mfatok", "auth123")
    assert c == {
        "client_id": api.DEFAULT_CLIENT_ID,
        "challenge_type": "oob",
        "mfa_token": "mfatok",
        "authenticator_id": "auth123",
    }
    o = api.build_mfa_oob_payload("mfatok", "challenge-code", "654321")
    assert o == {
        "grant_type": "http://auth0.com/oauth/grant-type/mfa-oob",
        "mfa_token": "mfatok",
        "oob_code": "challenge-code",
        "binding_code": "654321",
        "client_id": api.DEFAULT_CLIENT_ID,
    }
    otp = api.build_mfa_otp_payload("mfatok", "123456")
    assert otp["grant_type"] == "http://auth0.com/oauth/grant-type/mfa-otp"
    assert otp["otp"] == "123456" and otp["mfa_token"] == "mfatok"


def test_cooling_account_discovery():
    payload = {
        "data": {
            "premiseDetails": {
                "premises": [
                    {
                        "accountNo": "12345",
                        "accounts": [
                            {
                                "accountNo": "12345",
                                "system": "EBS",
                                "premiseAddressFull": "1 Example Cres",
                                "activeServices": ["water", "cooling"],
                            },
                            {
                                "accountNo": "99999",
                                "system": "MSSL",
                                "activeServices": ["electricity"],
                            },
                        ],
                    }
                ]
            }
        }
    }
    out = api._cooling_accounts_from_payload(payload)
    assert out[0]["account_no"] == "12345" and out[0]["system"] == "EBS"
    assert out[0]["address"] == "1 Example Cres"
    assert out[0]["cooling_labelled"] is True
    # Unlabelled accounts and the premise number follow as probe candidates.
    assert [a["account_no"] for a in out] == ["12345", "99999"]
    payload2 = {
        "data": {
            "premiseDetails": {
                "premises": [
                    {
                        "accountNo": "777",
                        "accounts": [{"accountNo": "888", "activeServices": []}],
                    }
                ]
            }
        }
    }
    out2 = api._cooling_accounts_from_payload(payload2)
    assert [a["account_no"] for a in out2] == ["888", "777"]
    assert all(a["cooling_labelled"] is False for a in out2)


def test_envelope_error_code():
    env = api.parse_envelope(
        {
            "type": "error",
            "data": {
                "error": "timeout_error",
                "error_description": "Max timeout exceeded",
            },
        }
    )
    assert env.error_code == "timeout_error"
    assert env.error == "Max timeout exceeded"
    ok = api.parse_envelope({"type": "custom_ping", "data": {}})
    assert ok.error_code is None


def test_preset_and_temperature_helpers():
    turbo = api.preset_command_state("turbo")
    assert turbo is not None and turbo.to_payload() == {
        "set_turbo": "ON",
        "set_silent": "OFF",
    }
    silent = api.preset_command_state("silent")
    assert silent is not None and silent.to_payload() == {
        "set_turbo": "OFF",
        "set_silent": "ON",
    }
    sleep = api.preset_command_state("sleep")
    assert sleep is not None and sleep.to_payload() == {"set_sleep": "ON"}
    none = api.preset_command_state(None)
    assert none is not None and none.to_payload() == {
        "set_turbo": "OFF",
        "set_silent": "OFF",
        "set_sleep": "OFF",
    }
    assert api.preset_command_state("bogus") is None
    assert api.validate_temperature(22.4) == 22
    assert api.validate_temperature(22.5) == 23
    assert api.validate_temperature(16) == 16
    assert api.validate_temperature(30) == 30
    for bad in (15, 31):
        try:
            api.validate_temperature(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad}")


def test_token_expiry_helper():
    import base64

    def fake_jwt(exp):
        def enc(b):
            return base64.urlsafe_b64encode(b).decode().rstrip("=")

        return (
            enc(b'{"alg":"none"}')
            + "."
            + enc(json.dumps({"exp": exp}).encode())
            + ".sig"
        )

    assert api.token_expiry(fake_jwt(1234567890)) == 1234567890
    assert api.token_expiry("not-a-jwt") is None
    assert api.token_expiry(None) is None


def test_apply_command_to_status():
    s = api.FcuStatus(
        thing_name="u1",
        is_on=False,
        fan_speed="LOW",
        operation_mode="COOL",
        temperature=22,
        is_turbo_mode=False,
        is_silent_mode=False,
        is_sleep_mode=False,
        swing_setting="STOP",
    )
    out = api.apply_command_to_status(
        s,
        api.CommandState(
            on_off=api.OnOff.ON,
            fan_speed=api.FanSpeed.HIGH,
            set_silent=api.OnOff.OFF,
            temperature=25,
            swing_setting=api.SwingSetting.FULL,
        ),
    )
    assert out.is_on is True and out.fan_speed == "HIGH"
    assert out.temperature == 25 and out.swing_setting == "FULL"
    assert s.is_on is False  # original untouched (dataclasses.replace)
    same = api.apply_command_to_status(s, api.CommandState())
    assert same is s


def test_envelope_error_string_data():
    env = api.parse_envelope({"type": "error", "data": "plain failure"})
    assert env.error == "plain failure"
    env2 = api.parse_envelope({"type": "error", "data": {"error": "boom"}})
    assert env2.error == "boom"


def test_mfa_authenticator_classification():
    assert api.is_oob_authenticator({"type": "phone", "oob_channel": "sms"})
    assert api.is_oob_authenticator({"type": "email"})
    assert api.is_oob_authenticator({"type": "SMS"})
    assert api.is_oob_authenticator({"type": "oob"})
    assert not api.is_oob_authenticator({"type": "otp"})
    assert api.is_otp_authenticator({"type": "totp"})
    assert api.is_otp_authenticator({"type": "OTP"})
    assert not api.is_otp_authenticator({"type": "phone"})


def test_normalize_tokens_non_dict():
    out = api._normalize_tokens(["not", "a", "dict"])  # type: ignore[arg-type]
    assert out["access_token"] is None and out["mfa_required"] is False


def test_cooling_discovery_skips_none_account_no():
    payload = {
        "data": {
            "premiseDetails": {
                "premises": [
                    {
                        "accountNo": "12345",
                        "accounts": [
                            {
                                "accountNo": None,
                                "system": "EBS",
                                "activeServices": ["cooling"],
                            },
                            {
                                "accountNo": "67890",
                                "system": "EBS",
                                "activeServices": ["cooling"],
                            },
                        ],
                    }
                ]
            }
        }
    }
    out = api._cooling_accounts_from_payload(payload)
    assert [a["account_no"] for a in out] == ["67890", "12345"]
    assert out[0]["account_no"] == "67890"


def test_discovery_no_status_or_premise_gates():
    payload = {
        "data": {
            "premiseDetails": {
                "premises": [
                    {
                        "accountNo": "111",
                        "active": False,
                        "signedUp": False,
                        "accounts": [
                            {
                                "accountNo": "222",
                                "accountStatus": "REGISTERED",
                                "activeServices": ["CentralisedCooling"],
                            }
                        ],
                    }
                ]
            }
        }
    }
    out = api._cooling_accounts_from_payload(payload)
    assert out[0]["account_no"] == "222"
    assert out[0]["cooling_labelled"] is True


def test_discovery_ebs_number_and_string_services():
    payload = {
        "data": {
            "premiseDetails": {
                "premises": [
                    {
                        "accountNo": "111",
                        "accounts": [
                            {
                                "accountNo": None,
                                "ebsAccountNo": "555",
                                "activeServices": "cooling",
                            }
                        ],
                    }
                ]
            }
        }
    }
    out = api._cooling_accounts_from_payload(payload)
    assert out[0]["account_no"] == "555"
    assert out[0]["cooling_labelled"] is True


def test_discovery_ordering_and_dedup():
    payload = {
        "data": {
            "premiseDetails": {
                "premises": [
                    {
                        "accountNo": "111",
                        "accounts": [
                            {"accountNo": "111", "activeServices": ["electricity"]}
                        ],
                    },
                    {
                        "accountNo": "222",
                        "accounts": [
                            {"accountNo": "222", "activeServices": ["cooling"]},
                            {"accountNo": "222", "activeServices": ["cooling"]},
                        ],
                    },
                ]
            }
        }
    }
    out = api._cooling_accounts_from_payload(payload)
    assert [a["account_no"] for a in out] == ["222", "111"]


def test_discover_probes_paired_fcus():
    import asyncio

    api_obj = object.__new__(api.SpTengahApi)
    payload_data = {
        "premiseDetails": {
            "premises": [
                {
                    "accountNo": "111",
                    "accounts": [
                        {"accountNo": "111", "activeServices": ["electricity"]},
                        {"accountNo": "222", "activeServices": ["cooling"]},
                    ],
                }
            ]
        }
    }

    async def fake_graphql(url, query, variables, access_token, id_token=None):
        return payload_data

    calls = []

    async def fake_paired(access_token, account, id_token=None):
        calls.append(account)
        return [{"display_name": "x", "thing_name": "t"}] if account == "222" else []

    api_obj._graphql = fake_graphql
    api_obj.get_paired_fcus = fake_paired
    out = asyncio.run(api_obj.discover_cooling_accounts("tok"))
    assert [c["account_no"] for c in out] == ["222"]
    assert calls == ["222"]

    async def fake_paired_fallback(access_token, account, id_token=None):
        calls.append(account)
        return [{"display_name": "x", "thing_name": "t"}] if account == "111" else []

    api_obj.get_paired_fcus = fake_paired_fallback
    calls.clear()
    out = asyncio.run(api_obj.discover_cooling_accounts("tok"))
    assert [c["account_no"] for c in out] == ["111"]
    assert calls == ["222", "111"]


class _FakeWS:
    closed = False

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.close_calls = 0

    async def send_str(self, msg: str) -> None:
        self.sent.append(msg)

    async def close(self) -> None:
        self.close_calls += 1


def _fake_coordinator():
    import asyncio

    from custom_components.sp_tengah_aircon import coordinator as coord_mod

    coord = object.__new__(coord_mod.SpTengahCoordinator)
    coord._pending = {}
    coord._retry_tasks = {}
    coord._ack_timeouts = 0
    coord._ws = _FakeWS()
    coord._warn_last = {}
    coord._statuses = {
        "unit": api.FcuStatus(
            thing_name="unit",
            is_on=False,
            operation_mode="COOL",
            temperature=22,
            fan_speed="LOW",
            swing_setting="STOP",
            is_turbo_mode=False,
            is_silent_mode=False,
            is_sleep_mode=False,
        )
    }
    coord.updates = []
    coord.async_set_updated_data = coord.updates.append
    coord._ACK_TIMEOUT = 10.0
    coord._RETRY_WINDOW = 300.0
    coord._RETRY_PAUSE = 5.0
    coord._WS_POLL = 1.0
    coord._fast_reconnect = False
    coord._force_refresh_next = False
    coord._wake = asyncio.Event()
    coord._stop = asyncio.Event()
    coord._last_rx = 0.0
    coord._connected_at = 0.0
    coord._ws_generation = 0
    return coord


def _ack(coord, thing="unit"):
    coord._handle_envelope(
        json.dumps(
            {
                "type": "fcu_control_success",
                "data": {"thing_name": thing, "message": "ok"},
            }
        )
    )


def test_send_command_returns_immediately_and_delivers():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        state = api.CommandState(on_off=api.OnOff.ON)
        await asyncio.wait_for(coord.async_send_command("unit", state), timeout=0.2)
        assert coord._statuses["unit"].is_on is False
        assert not coord.updates
        await asyncio.sleep(0.15)
        assert len(coord._ws.sent) == 1
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" not in coord._pending
        assert coord._statuses["unit"].is_on is True
        assert coord.updates and coord.updates[-1]["unit"].is_on is True

    asyncio.run(run())


def test_send_command_coalesces_identical():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        state = api.CommandState(on_off=api.OnOff.ON)
        await coord.async_send_command("unit", state)
        await asyncio.sleep(0.1)
        await coord.async_send_command("unit", state)
        await asyncio.sleep(0.15)
        assert len(coord._ws.sent) == 1
        _ack(coord)
        await asyncio.sleep(0.05)

    asyncio.run(run())


def test_send_command_superseded_replaces_pending():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.1)
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.OFF))
        await asyncio.sleep(0.1)
        assert coord._statuses["unit"].is_on is False
        assert len(coord._ws.sent) == 2
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" in coord._pending
        assert coord._statuses["unit"].is_on is False
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" not in coord._pending

    asyncio.run(run())


def test_delivery_retries_until_ack():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        coord._ACK_TIMEOUT = 0.15
        coord._RETRY_PAUSE = 0.15
        coord._RETRY_WINDOW = 1.0
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.9)
        assert len(coord._ws.sent) >= 2
        assert coord._ws.close_calls >= 2
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" not in coord._pending
        assert not coord._retry_tasks

    asyncio.run(run())


def test_delivery_gives_up_quietly_after_window():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        coord._ACK_TIMEOUT = 0.1
        coord._RETRY_PAUSE = 0.1
        coord._RETRY_WINDOW = 0.35
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.8)
        assert "unit" not in coord._pending
        assert coord._statuses["unit"].is_on is False

    asyncio.run(run())


def test_delivery_requests_reconnect_when_socket_down():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        coord._ws = None
        coord._RETRY_WINDOW = 0.3
        coord._WS_POLL = 0.05
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.08)
        assert coord._fast_reconnect
        assert coord._wake.is_set()
        assert coord._statuses["unit"].is_on is False
        coord._pending["unit"].future.set_result(None)
        await asyncio.sleep(0.1)
        assert not coord._retry_tasks
        assert "unit" not in coord._pending
        assert not coord._statuses["unit"].is_on

    asyncio.run(run())


def test_watchdog_recycles_session():
    import asyncio
    import time

    async def run() -> None:
        coord = _fake_coordinator()
        coord._WATCHDOG_TICK = 0.01
        coord._MAX_SESSION = 0.05
        coord._SILENCE_TIMEOUT = 100.0
        coord._last_rx = time.monotonic()
        coord._connected_at = time.monotonic() - 1.0
        await asyncio.wait_for(coord._watchdog(), timeout=0.5)
        assert coord._fast_reconnect
        assert coord._ws.close_calls == 1
        assert not coord._force_refresh_next

    asyncio.run(run())


def test_watchdog_refreshes_after_silence():
    import asyncio
    import time

    async def run() -> None:
        coord = _fake_coordinator()
        coord._WATCHDOG_TICK = 0.01
        coord._MAX_SESSION = 100.0
        coord._SILENCE_TIMEOUT = 0.05
        coord._last_rx = time.monotonic() - 1.0
        coord._connected_at = time.monotonic()
        await asyncio.wait_for(coord._watchdog(), timeout=0.5)
        assert coord._fast_reconnect
        assert coord._force_refresh_next
        assert coord._ws.close_calls == 1

    asyncio.run(run())


def test_gateway_error_keeps_old_state():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.08)
        coord._handle_envelope(
            json.dumps(
                {
                    "type": "error",
                    "data": {"error": "device_offline", "thing_name": "unit"},
                }
            )
        )
        await asyncio.sleep(0.08)
        assert "unit" not in coord._pending
        assert not coord._retry_tasks
        assert coord._statuses["unit"].is_on is False
        assert not coord.updates

    asyncio.run(run())


def test_timeout_error_requests_fast_reconnect():
    coord = _fake_coordinator()
    action = coord._handle_envelope(
        json.dumps(
            {
                "type": "error",
                "data": {
                    "error": "timeout_error",
                    "error_description": "Max timeout exceeded",
                },
            }
        )
    )
    assert action == "reconnect"
    assert coord._fast_reconnect
    assert coord._wake.is_set()


def test_ack_before_send_does_not_complete_pending():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        _ack(coord)
        assert "unit" in coord._pending
        assert coord._statuses["unit"].is_on is False
        assert not coord.updates
        await asyncio.sleep(0.1)
        assert len(coord._ws.sent) == 1
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" not in coord._pending
        assert coord._statuses["unit"].is_on is True

    asyncio.run(run())


def test_stale_ack_does_not_apply_new_state():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.08)
        await coord.async_send_command("unit", api.CommandState(temperature=24))
        await asyncio.sleep(0.08)
        assert len(coord._ws.sent) == 2
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" in coord._pending
        assert coord._statuses["unit"].is_on is False
        assert coord._statuses["unit"].temperature == 22
        assert not coord.updates
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" not in coord._pending
        assert coord._statuses["unit"].is_on is False
        assert coord._statuses["unit"].temperature == 24
        assert coord.updates

    asyncio.run(run())


def test_socket_down_wakes_reconnect_once():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        coord._ws = None
        coord._WS_POLL = 0.02
        coord._RETRY_WINDOW = 0.3
        calls = []
        original = coord._request_fast_reconnect

        def counting():
            calls.append(1)
            original()

        coord._request_fast_reconnect = counting
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.12)
        assert len(calls) == 1
        assert not coord._ws
        coord._pending["unit"].future.set_result(None)
        await asyncio.sleep(0.05)
        assert not coord._retry_tasks

    asyncio.run(run())


def test_socket_reconnect_resends_pending():
    import asyncio

    async def run() -> None:
        coord = _fake_coordinator()
        coord._ACK_TIMEOUT = 5.0
        coord._WS_POLL = 0.02
        await coord.async_send_command("unit", api.CommandState(on_off=api.OnOff.ON))
        await asyncio.sleep(0.05)
        assert len(coord._ws.sent) == 1
        coord._ws_generation += 1
        await asyncio.sleep(0.1)
        assert len(coord._ws.sent) == 2
        assert coord._ws.close_calls == 0
        _ack(coord)
        await asyncio.sleep(0.05)
        assert "unit" not in coord._pending
        assert coord.updates and coord.updates[-1]["unit"].is_on is True

    asyncio.run(run())
