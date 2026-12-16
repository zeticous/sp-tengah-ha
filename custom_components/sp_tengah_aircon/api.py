"""Async client for SP's Tengah (centralised cooling) FCU services.

See the README's "How it works" section for the protocol outline.
"""

from __future__ import annotations

import base64
import json
import math
import urllib.parse
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from aiohttp import ClientError, ClientSession

from .const import (
    DEFAULT_AUDIENCE,
    DEFAULT_CLIENT_ID,
    FCU_STATUS_URL,
    FCU_WS_BASE,
    FROSTY_GRAPHQL_URL,
    GET_PAIRED_FCUS_QUERY,
    LOGIN_SCOPE,
    MFA_AUTHENTICATORS_URL,
    MFA_CHALLENGE_URL,
    PREMISE_DETAILS_QUERY,
    TOKEN_URL,
    YGGDRASIL_GRAPHQL_URL,
)


class SpApiError(Exception):
    """Generic SP/Auth0 API failure."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class SpAuthError(SpApiError):
    """Authentication/authorisation failure (bad credentials or token)."""


class SpMfaRequired(SpAuthError):
    """Password login needs one-time-code completion."""

    def __init__(self, mfa_token: str) -> None:
        super().__init__("mfa_required")
        self.mfa_token = mfa_token


class OnOff(str, Enum):
    ON = "ON"
    OFF = "OFF"


class FanSpeed(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    AUTO = "AUTO"


class OperationMode(str, Enum):
    COOL = "COOL"
    FAN = "FAN"
    DRY = "DRY"
    HEAT = "HEAT"
    AUTO = "AUTO"


class SwingSetting(str, Enum):
    STOP = "STOP"
    FULL = "FULL"


def normalize_account(account: str) -> str:
    """App rule: no '-' and starts with '00' -> drop the leading two chars."""
    account = str(account).strip()
    if "-" not in account and account.startswith("00"):
        return account[2:]
    return account


def build_ws_url(account: str, thing_names: list[str]) -> str:
    params = [("utility_account", normalize_account(account))]
    params += [("thing_name", t) for t in thing_names]
    https_url = FCU_WS_BASE + "?" + urllib.parse.urlencode(params)
    return "wss://" + https_url[len("https://") :]


def auth_headers(access_token: str, id_token: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {access_token}"}
    if id_token:
        headers["X-id-token"] = id_token
    return headers


def token_expiry(token: str | None) -> float | None:
    """JWT `exp` (epoch seconds) without signature verification, or None."""
    if not token:
        return None
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return float(json.loads(base64.urlsafe_b64decode(part))["exp"])
    except (ValueError, KeyError, IndexError, AttributeError, TypeError):
        return None


@dataclass
class CommandState:
    """FcuCommandState: every field optional; None = leave unchanged."""

    on_off: OnOff | None = None
    fan_speed: FanSpeed | None = None
    operation_mode: OperationMode | None = None
    temperature: int | None = None  # wire format is a string int, e.g. "22"
    set_turbo: OnOff | None = None
    set_silent: OnOff | None = None
    set_sleep: OnOff | None = None
    swing_setting: SwingSetting | None = None

    def to_payload(self) -> dict:
        out: dict = {}
        if self.on_off is not None:
            out["set_onoff"] = self.on_off.value
        if self.fan_speed is not None:
            out["set_fan"] = self.fan_speed.value
        if self.operation_mode is not None:
            out["set_mode"] = self.operation_mode.value
        if self.temperature is not None:
            out["set_temp"] = str(int(self.temperature))
        if self.set_turbo is not None:
            out["set_turbo"] = self.set_turbo.value
        if self.set_silent is not None:
            out["set_silent"] = self.set_silent.value
        if self.set_sleep is not None:
            out["set_sleep"] = self.set_sleep.value
        if self.swing_setting is not None:
            out["set_swing"] = self.swing_setting.value
        return out


@dataclass
class FcuCommand:
    thing_name: str
    state: CommandState

    def to_payload(self) -> dict:
        # The gateway accepts commands without the app's dd_header.
        return {"thing_name": self.thing_name, "state": self.state.to_payload()}

    def to_json(self) -> str:
        return json.dumps(self.to_payload())


@dataclass
class FcuStatus:
    thing_name: str | None = None
    display_name: str | None = None
    is_online: bool | None = None
    is_on: bool | None = None
    fan_speed: str | None = None
    operation_mode: str | None = None
    temperature: int | None = None
    room_temperature: int | None = None
    is_turbo_mode: bool | None = None
    is_silent_mode: bool | None = None
    is_sleep_mode: bool | None = None
    swing_setting: str | None = None
    enabled_fan_speeds: list | None = None
    enabled_operation_modes: list | None = None
    enabled_turbo_mode: bool | None = None
    enabled_sleep: bool | None = None
    updated_on: str | None = None
    error_code: str | None = None
    fcu_not_paired: bool | None = None

    @classmethod
    def from_payload(cls, d: dict) -> FcuStatus:
        def g(*keys):
            for k in keys:
                if k in d:
                    return d[k]
            return None

        return cls(
            thing_name=g("thing_name", "thingName"),
            display_name=g("display_name", "displayName"),
            is_online=g("is_online", "isOnline"),
            is_on=g("is_on", "isOn"),
            fan_speed=g("fan_speed", "fanSpeed"),
            operation_mode=g("operation_mode", "operationMode"),
            temperature=g("temperature"),
            room_temperature=g("room_temperature", "roomTemperature"),
            is_turbo_mode=g("is_turbo_mode", "isTurboMode"),
            is_silent_mode=g("is_silent_mode", "isSilentMode"),
            is_sleep_mode=g("is_sleep_mode", "isSleepMode"),
            swing_setting=g("swing_setting", "swingSetting"),
            enabled_fan_speeds=g("enabled_fan_speeds", "enabledFanSpeeds"),
            enabled_operation_modes=g(
                "enabled_operation_modes", "enabledOperationModes"
            ),
            enabled_turbo_mode=g("enabled_turbo_mode", "enabledTurboMode"),
            enabled_sleep=g("enabled_sleep", "enabledSleep"),
            updated_on=g("updated_on", "updatedOn"),
            error_code=g("error_code", "errorCode"),
            fcu_not_paired=g("fcu_not_paired", "fcuNotPaired"),
        )


@dataclass
class Envelope:
    type: str
    statuses: list[FcuStatus] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def error(self) -> str | None:
        if self.type == "error":
            data = self.raw.get("data")
            if isinstance(data, dict):
                return str(data.get("error_description") or data.get("error") or data)
            return str(data) if data is not None else "error"
        return None

    @property
    def error_code(self) -> str | None:
        data = self.raw.get("data")
        if isinstance(data, dict) and data.get("error"):
            return str(data["error"])
        return None


def parse_envelope(text: str | bytes | dict) -> Envelope:
    env = json.loads(text) if isinstance(text, (str, bytes)) else text
    etype = str(env.get("type", ""))
    data = env.get("data")
    statuses: list[FcuStatus] = []
    if etype == "shadow_state" and isinstance(data, list):
        statuses = [FcuStatus.from_payload(d) for d in data if isinstance(d, dict)]
    elif (
        etype == "mqtt_update"
        and isinstance(data, dict)
        and ("thing_name" in data or "thingName" in data)
    ):
        statuses = [FcuStatus.from_payload(data)]
    # fcu_control_success data is {thing_name, message}: an ack, not a status update.
    return Envelope(type=etype, statuses=statuses, raw=env)


def apply_command_to_status(status: FcuStatus, state: CommandState) -> FcuStatus:
    """Optimistic local update once the gateway acks a command (pure helper)."""
    changes = {}
    if state.on_off is not None:
        changes["is_on"] = state.on_off is OnOff.ON
    if state.fan_speed is not None:
        changes["fan_speed"] = state.fan_speed.value
    if state.operation_mode is not None:
        changes["operation_mode"] = state.operation_mode.value
    if state.temperature is not None:
        changes["temperature"] = state.temperature
    if state.set_turbo is not None:
        changes["is_turbo_mode"] = state.set_turbo is OnOff.ON
    if state.set_silent is not None:
        changes["is_silent_mode"] = state.set_silent is OnOff.ON
    if state.set_sleep is not None:
        changes["is_sleep_mode"] = state.set_sleep is OnOff.ON
    if state.swing_setting is not None:
        changes["swing_setting"] = state.swing_setting.value
    return replace(status, **changes) if changes else status


TEMP_MIN = 16
TEMP_MAX = 30


def validate_temperature(value: float) -> int:
    temp = math.floor(float(value) + 0.5)
    if temp < TEMP_MIN or temp > TEMP_MAX:
        raise ValueError(f"Temperature {temp} out of range {TEMP_MIN}-{TEMP_MAX}")
    return temp


def preset_command_state(preset_mode: str | None) -> CommandState | None:
    # The app pairs turbo/silent; sleep is sent on its own.
    if preset_mode == "turbo":
        return CommandState(set_turbo=OnOff.ON, set_silent=OnOff.OFF)
    if preset_mode == "silent":
        return CommandState(set_turbo=OnOff.OFF, set_silent=OnOff.ON)
    if preset_mode == "sleep":
        return CommandState(set_sleep=OnOff.ON)
    if preset_mode is None:
        return CommandState(
            set_turbo=OnOff.OFF, set_silent=OnOff.OFF, set_sleep=OnOff.OFF
        )
    return None


def _cooling_accounts_from_payload(payload: dict) -> list[dict]:
    """premiseDetails payload -> candidate accounts, cooling-labelled first.

    No status/premise gates (the app's picker applies none); whether a
    candidate really has paired FCUs is decided by probing getPairedFCUs.
    """
    premises = (((payload or {}).get("data") or {}).get("premiseDetails") or {}).get(
        "premises"
    ) or []
    labelled: list[dict] = []
    others: list[dict] = []
    premise_cands: list[dict] = []
    seen: set[str] = set()

    def _add(bucket: list[dict], cand: dict) -> None:
        key = normalize_account(str(cand["account_no"]))
        if key in seen:
            return
        seen.add(key)
        bucket.append(cand)

    for p in premises:
        if not isinstance(p, dict):
            continue
        for a in p.get("accounts") or []:
            if not isinstance(a, dict):
                continue
            number = a.get("accountNo") or a.get("ebsAccountNo")
            if not number:
                continue
            raw_services = a.get("activeServices")
            if isinstance(raw_services, str):
                services = [raw_services]
            elif isinstance(raw_services, list):
                services = [str(s) for s in raw_services]
            else:
                services = []
            is_labelled = any("cooling" in s.strip().lower() for s in services)
            _add(
                labelled if is_labelled else others,
                {
                    "account_no": number,
                    "premise_account_no": p.get("accountNo"),
                    "address": a.get("premiseAddressFull")
                    or p.get("premiseAddressFull"),
                    "system": a.get("system"),
                    "active_services": a.get("activeServices"),
                    "cooling_labelled": is_labelled,
                },
            )
        if p.get("accountNo"):
            _add(
                premise_cands,
                {
                    "account_no": p.get("accountNo"),
                    "premise_account_no": p.get("accountNo"),
                    "address": p.get("premiseAddressFull"),
                    "system": None,
                    "active_services": None,
                    "cooling_labelled": False,
                },
            )
    return labelled + others + premise_cands


def is_oob_authenticator(auth: dict) -> bool:
    """True for SMS/email out-of-band authenticators (any casing/naming)."""
    atype = str(auth.get("type") or "").lower()
    channel = str(auth.get("oob_channel") or auth.get("oobChannel") or "").lower()
    return atype in ("oob", "phone", "email", "sms") or channel in ("sms", "email")


def is_otp_authenticator(auth: dict) -> bool:
    """True for authenticator-app TOTP authenticators."""
    return str(auth.get("type") or "").lower() in ("otp", "totp")


def _normalize_tokens(data: dict) -> dict:
    if not isinstance(data, dict):
        data = {}
    return {
        "access_token": data.get("access_token") or data.get("accessToken"),
        "id_token": data.get("id_token") or data.get("idToken"),
        "refresh_token": data.get("refresh_token") or data.get("refreshToken"),
        "scope": data.get("scope"),
        "expires_in": data.get("expires_in") or data.get("expiresIn"),
        "mfa_required": bool(data.get("mfa_required"))
        or data.get("error") == "mfa_required",
        "mfa_token": data.get("mfa_token"),
    }


def build_login_payload(username: str, password: str) -> dict:
    return {
        "client_id": DEFAULT_CLIENT_ID,
        "audience": DEFAULT_AUDIENCE,
        "username": username,
        "password": password,
        "scope": LOGIN_SCOPE,
        "grant_type": "http://auth0.com/oauth/grant-type/password-realm",
        "realm": "Username-Password-Authentication",
    }


def build_mfa_challenge_payload(
    mfa_token: str, authenticator_id: str, challenge_type: str = "oob"
) -> dict:
    return {
        "client_id": DEFAULT_CLIENT_ID,
        "challenge_type": challenge_type,
        "mfa_token": mfa_token,
        "authenticator_id": authenticator_id,
    }


def build_mfa_oob_payload(mfa_token: str, oob_code: str, binding_code: str) -> dict:
    """oob_code comes from the /mfa/challenge response; binding_code is the
    6-digit code the user received by SMS/email."""
    return {
        "grant_type": "http://auth0.com/oauth/grant-type/mfa-oob",
        "mfa_token": mfa_token,
        "oob_code": oob_code,
        "binding_code": binding_code,
        "client_id": DEFAULT_CLIENT_ID,
    }


def build_mfa_otp_payload(mfa_token: str, otp: str) -> dict:
    return {
        "grant_type": "http://auth0.com/oauth/grant-type/mfa-otp",
        "mfa_token": mfa_token,
        "otp": otp,
        "client_id": DEFAULT_CLIENT_ID,
    }


class SpTengahApi:
    """Async SP Tengah API client wrapping an aiohttp ClientSession."""

    def __init__(self, session: ClientSession) -> None:
        self._session = session

    @property
    def session(self):
        return self._session

    async def _request_json(
        self, method: str, url: str, headers=None, payload=None, params=None
    ) -> tuple[int, Any]:
        try:
            async with self._session.request(
                method, url, headers=headers, json=payload, params=params, timeout=15
            ) as resp:
                text = await resp.text()
                try:
                    data = json.loads(text) if text else {}
                except ValueError:
                    data = {"raw_text": text}
                return resp.status, data
        except (ClientError, TimeoutError) as err:
            raise SpApiError(f"transport error: {err}") from err

    # -- Auth ------------------------------------------------------------
    async def _post_token(self, payload: dict) -> dict:
        status, data = await self._request_json("POST", TOKEN_URL, payload=payload)
        tokens = _normalize_tokens(data if isinstance(data, dict) else {})
        if status >= 400:
            if tokens.get("mfa_required"):
                return tokens
            desc = (
                (data.get("error_description") or data.get("error"))
                if isinstance(data, dict)
                else None
            ) or f"HTTP {status}"
            if status in (400, 401, 403):
                raise SpAuthError(str(desc), status=status)
            raise SpApiError(str(desc), status=status)
        return tokens

    async def login_password(self, username: str, password: str) -> dict:
        tokens = await self._post_token(build_login_payload(username, password))
        if tokens.get("mfa_required"):
            raise SpMfaRequired(tokens.get("mfa_token") or "")
        if not tokens.get("access_token"):
            raise SpAuthError("no access_token in login response")
        if not tokens.get("refresh_token"):
            raise SpAuthError("no refresh_token in login response")
        return tokens

    async def get_authenticators(self, mfa_token: str) -> list[dict]:
        status, data = await self._request_json(
            "GET",
            MFA_AUTHENTICATORS_URL,
            headers={"Authorization": f"Bearer {mfa_token}"},
        )
        if status >= 400:
            raise SpAuthError(f"authenticators HTTP {status}", status=status)
        items = data.get("authenticators", data) if isinstance(data, dict) else data
        out = []
        for a in items or []:
            if isinstance(a, dict):
                out.append(
                    {
                        "id": a.get("id"),
                        "type": a.get("type"),
                        "oob_channel": a.get("oob_channel") or a.get("oobChannel"),
                        "name": a.get("name"),
                        "active": a.get("active"),
                    }
                )
        return out

    async def mfa_challenge(
        self, mfa_token: str, authenticator_id: str, challenge_type: str = "oob"
    ) -> dict:
        """Send the SMS/email OTP. Returns challenge dict incl. oob_code."""
        status, data = await self._request_json(
            "POST",
            MFA_CHALLENGE_URL,
            payload=build_mfa_challenge_payload(
                mfa_token, authenticator_id, challenge_type
            ),
        )
        if status >= 400:
            desc = (
                data.get("error_description") or data.get("error")
                if isinstance(data, dict)
                else f"HTTP {status}"
            )
            raise SpApiError(str(desc), status=status)
        return data if isinstance(data, dict) else {}

    async def login_mfa_oob(
        self, mfa_token: str, oob_code: str, binding_code: str
    ) -> dict:
        tokens = await self._post_token(
            build_mfa_oob_payload(mfa_token, oob_code, binding_code)
        )
        if (
            tokens.get("mfa_required")
            or not tokens.get("access_token")
            or not tokens.get("refresh_token")
        ):
            raise SpAuthError("mfa-oob exchange did not return tokens")
        return tokens

    async def login_mfa_otp(self, mfa_token: str, otp: str) -> dict:
        tokens = await self._post_token(build_mfa_otp_payload(mfa_token, otp))
        if (
            tokens.get("mfa_required")
            or not tokens.get("access_token")
            or not tokens.get("refresh_token")
        ):
            raise SpAuthError("mfa-otp exchange did not return tokens")
        return tokens

    async def refresh_tokens(self, refresh_token: str, scope: str) -> dict:
        tokens = await self._post_token(
            {
                "client_id": DEFAULT_CLIENT_ID,
                "refresh_token": refresh_token,
                "scope": scope,
                "grant_type": "refresh_token",
            }
        )
        if not tokens.get("access_token"):
            raise SpAuthError("refresh did not return an access token")
        return tokens

    # -- GraphQL / REST ----------------------------------------------------
    async def _graphql(
        self, url: str, query: str, variables, access_token: str, id_token: str | None
    ) -> dict:
        payload: dict = {"query": query}
        if variables is not None:
            payload["variables"] = variables
        status, data = await self._request_json(
            "POST", url, headers=auth_headers(access_token, id_token), payload=payload
        )
        if status in (401, 403):
            raise SpAuthError("unauthorized", status=status)
        if status >= 400:
            desc = (
                data.get("error_description") or data.get("error")
                if isinstance(data, dict)
                else None
            )
            raise SpApiError(str(desc or f"HTTP {status}"), status=status)
        if isinstance(data, dict) and data.get("errors"):
            raise SpApiError(str(data["errors"])[:300], status=status)
        return (data.get("data") or {}) if isinstance(data, dict) else {}

    async def discover_cooling_accounts(
        self, access_token: str, id_token: str | None = None
    ) -> list[dict]:
        data = await self._graphql(
            YGGDRASIL_GRAPHQL_URL, PREMISE_DETAILS_QUERY, None, access_token, id_token
        )
        candidates = _cooling_accounts_from_payload({"data": data})
        tiers = (
            [c for c in candidates if c.get("cooling_labelled")],
            [c for c in candidates if not c.get("cooling_labelled")],
        )
        for tier in tiers:
            found = []
            for cand in tier:
                try:
                    units = await self.get_paired_fcus(
                        access_token, str(cand["account_no"]), id_token
                    )
                except SpAuthError:
                    raise
                except SpApiError:
                    continue
                if units:
                    found.append(cand)
            if found:
                return found
        return []

    async def get_paired_fcus(
        self, access_token: str, account: str, id_token: str | None = None
    ) -> list[dict]:
        data = await self._graphql(
            FROSTY_GRAPHQL_URL,
            GET_PAIRED_FCUS_QUERY,
            {"utilityAccountNumber": normalize_account(account)},
            access_token,
            id_token,
        )
        units = data.get("getPairedFCUs") or []
        return [
            {
                "display_name": u.get("displayName") or u.get("display_name"),
                "thing_name": u.get("thingName") or u.get("thing_name"),
            }
            for u in units
            if isinstance(u, dict)
        ]

    async def get_fcu_status(
        self,
        access_token: str,
        account: str,
        thing_name: str,
        id_token: str | None = None,
    ) -> FcuStatus:
        status, data = await self._request_json(
            "GET",
            FCU_STATUS_URL,
            headers=auth_headers(access_token, id_token),
            params={
                "thingName": thing_name,
                "utility_acc_id": normalize_account(account),
            },
        )
        if status in (401, 403):
            raise SpAuthError("unauthorized", status=status)
        if status >= 400:
            desc = (
                data.get("error_description") or data.get("error")
                if isinstance(data, dict)
                else None
            )
            raise SpApiError(str(desc or f"HTTP {status}"), status=status)
        body = (
            data.get("data")
            if isinstance(data, dict) and isinstance(data.get("data"), dict)
            else data
        )
        if not isinstance(body, dict):
            raise SpApiError("unexpected status response")
        return FcuStatus.from_payload(body)
