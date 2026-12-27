"""Setup: sign in, verification code, device passcode, trackers."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_CODE, CONF_DEVICE, CONF_METHOD, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .client import AppleClient, AppleError, AuthError
from .const import (
    CONF_ACCESSORIES,
    CONF_INTERVAL,
    CONF_REMEMBER,
    CONF_SESSION,
    DEFAULT_INTERVAL,
    DOMAIN,
    MAX_INTERVAL,
    MIN_INTERVAL,
)
from .coordinator import get_worker, machine_path
from .entity import tracker_name

_LOGGER = logging.getLogger(__name__)
CONF_PASSCODE = "passcode"

PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)
PASSCODE = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off"))


def _choices(labels: list[str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=str(i), label=text) for i, text in enumerate(labels)],
            mode=SelectSelectorMode.LIST,
        )
    )


APPLE_DEVICE = re.compile(r"(iPhone|iPad|iPod|iMac|Mac|Watch)[A-Za-z]*\d+,\d+")


class FindMyConfigFlow(ConfigFlow, domain=DOMAIN):
    """The setup dialog. Secrets are only kept while it is open."""

    VERSION = 1

    def __init__(self) -> None:
        """Start empty."""
        self._client: AppleClient | None = None
        self._username = ""
        self._remember = True
        self._stored = False  # Using the stored sign-in rather than a new one.
        self._devices: list[str] = []
        self._found: dict[str, dict[str, Any]] = {}

    @property
    def client(self) -> AppleClient:
        """The account being set up."""
        if self._client is None:
            self._client = AppleClient(get_worker(self.hass), machine_path(self.hass))
        return self._client

    @callback
    def async_remove(self) -> None:
        """Close the connection however the dialog ends."""
        if self._client:
            self.hass.async_create_task(self._client.close(), "findmy close setup")

    @property
    def _existing(self) -> ConfigEntry | None:
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Apple ID and password."""
        errors: dict[str, str] = {}
        detail = ""
        existing = self._existing
        if user_input:
            # Apple computes the password proof over the lowercase name.
            self._username = (
                (existing.data[CONF_USERNAME] if existing else user_input[CONF_USERNAME])
                .strip()
                .lower()
            )
            self._remember = user_input[CONF_REMEMBER]
            if not existing:
                await self.async_set_unique_id(self._username)
                self._abort_if_unique_id_configured()
            try:
                if await self.client.login(self._username, user_input[CONF_PASSWORD]):
                    return await self._signed_in()
                return await self.async_step_method()
            except AuthError as err:
                errors["base"], detail = err.reason, str(err)
            except AppleError as err:
                errors["base"], detail = "cannot_connect", str(err)

        fields: dict[Any, Any] = {}
        if not existing:
            fields[vol.Required(CONF_USERNAME, default=self._username)] = TextSelector(
                TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
            )
        fields[vol.Required(CONF_PASSWORD)] = PASSWORD
        fields[vol.Required(CONF_REMEMBER, default=self._remember)] = bool
        return self._form("user", fields, errors, detail)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Apple ended the session."""
        return await self.async_step_user()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add or remove trackers, with the stored sign-in if it can open the keychain."""
        entry = self._get_reconfigure_entry()
        session = entry.data[CONF_SESSION]
        self._remember = bool(session["account"]["password"])
        if not self._remember:
            return await self.async_step_user()
        self._username = entry.data[CONF_USERNAME]
        self._client = AppleClient(get_worker(self.hass), machine_path(self.hass), session)
        self._stored = True
        return await self.async_step_passcode()

    async def async_step_method(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Where to send the verification code."""
        errors: dict[str, str] = {}
        detail = ""
        methods = self.client.code_methods
        if not methods:
            return self.async_abort(reason="no_code_method")
        if user_input:
            try:
                await self.client.request_code(int(user_input[CONF_METHOD]))
                return await self.async_step_code()
            except AppleError as err:
                errors["base"], detail = "cannot_connect", str(err)
        labels = [f"SMS {number}" if number else "iPhone / iPad / Mac" for number in methods]
        return self._form(
            "method", {vol.Required(CONF_METHOD, default="0"): _choices(labels)}, errors, detail
        )

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The verification code."""
        errors: dict[str, str] = {}
        detail = ""
        if user_input:
            try:
                await self.client.submit_code(user_input[CONF_CODE].strip())
                return await self._signed_in()
            except AuthError as err:
                errors["base"], detail = err.reason, str(err)
            except AppleError as err:
                errors["base"], detail = "code_failed", str(err)
        field = TextSelector(TextSelectorConfig(autocomplete="one-time-code"))
        return self._form("code", {vol.Required(CONF_CODE): field}, errors, detail)

    async def _signed_in(self) -> ConfigFlowResult:
        if self.source == SOURCE_REAUTH:
            return self._finish(self._get_reauth_entry().data[CONF_ACCESSORIES])
        return await self.async_step_passcode()

    async def async_step_keychain(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Try opening the keychain again."""
        return await self.async_step_passcode()

    async def async_step_passcode(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The passcode that unlocks the tracker keys."""
        errors: dict[str, str] = {}
        detail = ""
        try:
            if not self._devices:
                self._devices = await self.client.recovery_devices()
        except AppleError as err:
            if self._stored and isinstance(err, AuthError):
                self._stored = False
                return await self.async_step_user()
            # Offer another try: starting over would cost another sign-in and code.
            return self._form("keychain", {}, {"base": "keychain_failed"}, str(err))
        if not self._devices:
            return self.async_abort(reason="no_recovery_device")
        if user_input:
            try:
                items = await self.client.unlock(
                    int(user_input[CONF_DEVICE]), user_input[CONF_PASSCODE]
                )
            except AppleError as err:
                errors["base"], detail = "passcode_failed", str(err)
            else:
                self._found = {item["identifier"]: item for item in items if item["identifier"]}
                if not self._found:
                    return self.async_abort(reason="no_trackers")
                return await self.async_step_trackers()
        return self._form(
            "passcode",
            {
                vol.Required(CONF_DEVICE): _choices(self._devices),
                vol.Required(CONF_PASSCODE): PASSCODE,
            },
            errors,
            detail,
        )

    async def async_step_trackers(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which trackers to add."""
        if user_input and user_input[CONF_ACCESSORIES]:
            return self._finish([self._found[key] for key in user_input[CONF_ACCESSORIES]])
        # Phones and computers are listed but not ticked; the iCloud integration has those.
        default = [
            key for key, item in self._found.items() if not APPLE_DEVICE.match(item["model"] or "")
        ]
        if existing := self._existing:
            current = {item["identifier"] for item in existing.data[CONF_ACCESSORIES]}
            default = [key for key in self._found if key in current]
        selector = SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value=key, label=tracker_name(item))
                    for key, item in self._found.items()
                ],
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        )
        errors = {"base": "none_selected"} if user_input else {}
        return self._form(
            "trackers", {vol.Required(CONF_ACCESSORIES, default=default): selector}, errors, ""
        )

    def _finish(self, accessories: list[dict[str, Any]]) -> ConfigFlowResult:
        data = {
            CONF_USERNAME: self._username,
            CONF_SESSION: self.client.export_session(keep_password=self._remember),
            CONF_ACCESSORIES: list(accessories),
        }
        if existing := self._existing:
            return self.async_update_reload_and_abort(existing, data=data)
        return self.async_create_entry(title=self._username, data=data)

    def _form(
        self, step: str, fields: dict[Any, Any], errors: dict[str, str], detail: str
    ) -> ConfigFlowResult:
        if detail:
            _LOGGER.warning("Find My setup, step %s: %s", step, detail)
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"detail": detail, "username": self._username},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> FindMyOptionsFlow:
        """Polling options."""
        return FindMyOptionsFlow()


class FindMyOptionsFlow(OptionsFlowWithReload):
    """How often to poll."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the interval."""
        if user_input:
            return self.async_create_entry(data={CONF_INTERVAL: int(user_input[CONF_INTERVAL])})
        current = self.config_entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL)
        selector = NumberSelector(
            NumberSelectorConfig(
                min=MIN_INTERVAL,
                max=MAX_INTERVAL,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="min",
            )
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required(CONF_INTERVAL, default=current): selector}),
        )
