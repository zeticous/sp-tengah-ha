"""Config flow: SP username/password login (+ SMS/email OTP), then
auto-discovery of the cooling account and paired units."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    SpApiError,
    SpAuthError,
    SpMfaRequired,
    SpTengahApi,
    is_oob_authenticator,
    is_otp_authenticator,
    normalize_account,
)
from .const import (
    CONF_ACCOUNT_NO,
    CONF_AUTHENTICATOR_ID,
    CONF_ID_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_SCOPE,
    CONF_UNITS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_CODE_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))


_USERNAME_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))
_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class SpTengahConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._username: str | None = None
        self._tokens: dict | None = None
        self._mfa_token: str | None = None
        self._challenge_oob_code: str | None = None
        self._authenticators: list[dict] = []
        self._selected_authenticator: dict | None = None
        self._accounts: list[dict] = []
        self._is_reauth = False
        self._origin_step = "user"

    # -- helpers ---------------------------------------------------------
    def _api(self) -> SpTengahApi:
        return SpTengahApi(async_get_clientsession(self.hass))

    def _login_form(self, step_id: str, errors: dict, default_user: str = "") -> dict:
        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME, default=default_user): _USERNAME_SELECTOR,
                vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
            }
        )
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=errors)

    async def _handle_password_login(
        self, username: str, password: str, origin_step: str
    ) -> ConfigFlowResult:
        self._origin_step = origin_step
        self._username = username
        api = self._api()
        try:
            tokens = await api.login_password(username, password)
        except SpMfaRequired as err:
            if not err.mfa_token:
                return self._login_form(origin_step, {"base": "mfa_failed"}, username)
            self._mfa_token = err.mfa_token
            return await self.async_step_mfa_select()
        except SpAuthError:
            return self._login_form(origin_step, {"base": "invalid_auth"}, username)
        except SpApiError:
            _LOGGER.exception("SP login connection failure")
            return self._login_form(origin_step, {"base": "cannot_connect"}, username)
        return await self._after_auth(tokens)

    async def _after_auth(self, tokens: dict) -> ConfigFlowResult:
        self._tokens = tokens
        api = self._api()
        try:
            accounts = await api.discover_cooling_accounts(
                tokens["access_token"], tokens.get("id_token")
            )
        except SpAuthError:
            return self._login_form(
                self._origin_step, {"base": "invalid_auth"}, self._username or ""
            )
        except SpApiError:
            _LOGGER.exception("Cooling account discovery failed")
            return self._login_form(
                self._origin_step, {"base": "cannot_connect"}, self._username or ""
            )
        if not accounts:
            return self.async_abort(reason="no_cooling_account")
        self._accounts = accounts
        if len(accounts) > 1:
            return await self.async_step_select_account()
        return await self._create_entry(accounts[0])

    async def _create_entry(self, account: dict) -> ConfigFlowResult:
        api = self._api()
        tokens = self._tokens or {}
        account_no = account["account_no"]
        if self._is_reauth:
            original = self._reauth_entry.data.get(CONF_ACCOUNT_NO)
            if original and normalize_account(str(original)) != normalize_account(
                str(account_no)
            ):
                return self.async_abort(reason="account_mismatch")
        else:
            await self.async_set_unique_id(
                f"{(self._username or '').lower()}:{account_no}"
            )
            self._abort_if_unique_id_configured()
        try:
            paired = await api.get_paired_fcus(
                tokens["access_token"], account_no, tokens.get("id_token")
            )
        except SpAuthError:
            return self._login_form(
                self._origin_step, {"base": "invalid_auth"}, self._username or ""
            )
        except SpApiError:
            _LOGGER.exception("getPairedFCUs failed")
            return self._login_form(
                self._origin_step, {"base": "cannot_connect"}, self._username or ""
            )
        if not paired:
            return self.async_abort(reason="no_units")
        data = {
            CONF_USERNAME: self._username or "",
            CONF_REFRESH_TOKEN: tokens.get("refresh_token"),
            CONF_ID_TOKEN: tokens.get("id_token"),
            CONF_SCOPE: tokens.get("scope"),
            CONF_ACCOUNT_NO: account["account_no"],
            CONF_UNITS: paired,
        }
        if self._is_reauth:
            return self.async_update_reload_and_abort(
                self._reauth_entry, data_updates=data
            )
        return self.async_create_entry(title="SP Tengah Aircon", data=data)

    # -- steps -------------------------------------------------------------
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return await self._handle_password_login(
                user_input[CONF_USERNAME], user_input[CONF_PASSWORD], "user"
            )
        return self._login_form("user", {})

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        # entry_data is a dict copy; entry via _get_reauth_entry().
        self._reauth_entry = self._get_reauth_entry()
        self._is_reauth = True
        self._username = entry_data.get(CONF_USERNAME) or self._reauth_entry.data.get(
            CONF_USERNAME, ""
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return await self._handle_password_login(
                user_input[CONF_USERNAME], user_input[CONF_PASSWORD], "reauth_confirm"
            )
        return self._login_form(
            "reauth_confirm", {}, self._reauth_entry.data.get(CONF_USERNAME, "")
        )

    async def async_step_mfa_select(
        self,
        user_input: dict[str, Any] | None = None,
        _errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        api = self._api()
        errors = _errors or {}
        if user_input is not None:
            auth_id = user_input[CONF_AUTHENTICATOR_ID]
            selected = next(
                (a for a in self._authenticators if a.get("id") == auth_id), None
            )
            if selected is None:
                return await self.async_step_mfa_select(_errors={"base": "mfa_failed"})
            self._selected_authenticator = selected
            if is_oob_authenticator(selected):
                try:
                    challenge = await api.mfa_challenge(self._mfa_token or "", auth_id)
                except SpApiError:
                    _LOGGER.exception("MFA challenge failed")
                    return await self.async_step_mfa_select(
                        _errors={"base": "mfa_failed"}
                    )
                self._challenge_oob_code = challenge.get("oob_code")
                if not self._challenge_oob_code:
                    return await self.async_step_mfa_select(
                        _errors={"base": "mfa_failed"}
                    )
            return await self.async_step_mfa_code()
        try:
            authenticators = await api.get_authenticators(self._mfa_token or "")
        except SpApiError:
            _LOGGER.exception("Listing authenticators failed")
            return self._login_form(
                self._origin_step, {"base": "mfa_failed"}, self._username or ""
            )
        options = {}
        usable = []
        for a in authenticators:
            atype = str(a.get("type") or "")
            if atype.lower() == "recovery-code" or not a.get("id"):
                continue
            if a.get("active") is False:
                continue
            if not (is_oob_authenticator(a) or is_otp_authenticator(a)):
                continue
            usable.append(a)
            channel = a.get("oob_channel") or atype
            label = f"{channel}"
            if a.get("name"):
                label += f" ({a['name']})"
            options[a["id"]] = label
        self._authenticators = usable
        if not options:
            return self.async_abort(reason="no_mfa_authenticators")
        return self.async_show_form(
            step_id="mfa_select",
            data_schema=vol.Schema(
                {vol.Required(CONF_AUTHENTICATOR_ID): vol.In(options)}
            ),
            errors=errors,
        )

    async def async_step_mfa_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            code = str(user_input.get("code", "")).strip()
            api = self._api()
            selected = self._selected_authenticator or {}
            try:
                if is_otp_authenticator(selected):
                    tokens = await api.login_mfa_otp(self._mfa_token or "", code)
                else:
                    if not self._challenge_oob_code:
                        return await self.async_step_mfa_select(
                            _errors={"base": "mfa_failed"}
                        )
                    tokens = await api.login_mfa_oob(
                        self._mfa_token or "", self._challenge_oob_code, code
                    )
            except SpAuthError:
                errors["base"] = "mfa_failed"
                tokens = None
            except SpApiError:
                _LOGGER.exception("MFA code exchange failed")
                errors["base"] = "cannot_connect"
                tokens = None
            if tokens:
                return await self._after_auth(tokens)
        return self.async_show_form(
            step_id="mfa_code",
            data_schema=vol.Schema({vol.Required("code"): _CODE_SELECTOR}),
            errors=errors,
        )

    async def async_step_select_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            chosen = next(
                (
                    a
                    for a in self._accounts
                    if a.get("account_no") == user_input[CONF_ACCOUNT_NO]
                ),
                self._accounts[0] if self._accounts else None,
            )
            if chosen is not None:
                return await self._create_entry(chosen)
        options = {}
        for a in self._accounts:
            if not a.get("account_no"):
                continue
            label = a.get("address") or a.get("system") or "Cooling account"
            acct = str(a.get("account_no") or "")
            if acct:
                label += f" (…{acct[-4:]})"
            options[a.get("account_no")] = label
        return self.async_show_form(
            step_id="select_account",
            data_schema=vol.Schema({vol.Required(CONF_ACCOUNT_NO): vol.In(options)}),
        )
