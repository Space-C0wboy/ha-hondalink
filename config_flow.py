from __future__ import annotations

import logging
import uuid
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import HondaLinkAPI, HondaLinkError, HondaLinkLoginError
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_CLIENT_REG_KEY,
    CONF_COUNTRY,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_EXPIRES_AT,
    CONF_HIDAS_IDENT,
    CONF_LANGUAGE,
    CONF_LOCK_COMMAND,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PIN,
    CONF_REFRESH_TOKEN,
    CONF_REMOVE_PIN,
    CONF_SCAN_INTERVAL,
    CONF_SESSION_ID,
    CONF_UNLOCK_COMMAND,
    CONF_VEHICLE_INFO,
    CONF_VIN,
    DEFAULT_LOCK_COMMAND,
    DEFAULT_NAME,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_UNLOCK_COMMAND,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _vehicle_title(vehicle: dict[str, Any] | None, vin: str, custom_name: str | None = None) -> str:
    if custom_name:
        return custom_name
    vehicle = vehicle or {}
    alias = vehicle.get("Alias Name") or vehicle.get("alias")
    if alias:
        return str(alias)
    year = vehicle.get("ModelYear")
    model = vehicle.get("ModelGroupNameFriendly") or vehicle.get("ModelCode")
    if year and model:
        return f"{year} Honda {model}"
    return f"{DEFAULT_NAME} {vin[-6:]}"


def _vehicle_label(vehicle: dict[str, Any]) -> str:
    vin = vehicle.get("VIN", "")
    title = _vehicle_title(vehicle, vin)
    return f"{title} ({vin})"


class HondaLinkConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._api: HondaLinkAPI | None = None
        self._base_data: dict[str, Any] = {}
        self._vehicles: list[dict[str, Any]] = []
        self._custom_name: str | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            pin = user_input[CONF_PIN].strip()
            vin = user_input.get(CONF_VIN, "").strip().upper()
            self._custom_name = user_input.get(CONF_NAME, "").strip() or None
            device_id = str(uuid.uuid4())
            session_id = str(uuid.uuid4())

            session = async_get_clientsession(self.hass)
            api = HondaLinkAPI(
                session,
                email=email,
                password=password,
                pin=pin,
                vin=vin or None,
                device_id=device_id,
                session_id=session_id,
            )

            try:
                await api.async_login()
                vehicles = await api.async_get_vehicles()
            except HondaLinkLoginError as err:
                _LOGGER.warning("HondaLink authentication failed during config flow: %s", err)
                errors["base"] = "invalid_auth"
            except HondaLinkError as err:
                _LOGGER.warning("HondaLink connection failed during config flow: %s", err)
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected HondaLink config flow error")
                errors["base"] = "unknown"
            else:
                vehicle_info: dict[str, Any] | None = None
                if vin:
                    vehicle_info = next((item for item in vehicles if item.get("VIN") == vin), None)
                    if vehicle_info is None:
                        try:
                            vehicle_info = await api.async_get_vehicle_by_vin(vin)
                        except HondaLinkError as err:
                            _LOGGER.warning(
                                "HondaLink VIN lookup failed during config flow: %s",
                                err,
                            )
                            vehicle_info = None
                elif len(vehicles) == 1:
                    vehicle_info = vehicles[0]
                    vin = str(vehicle_info.get("VIN", "")).upper()
                    api.vin = vin
                elif len(vehicles) > 1:
                    self._api = api
                    self._vehicles = vehicles
                    self._base_data = self._entry_data(api, email, password, pin, "", None)
                    return await self.async_step_vehicle()
                else:
                    errors["base"] = "vin_required"

                if not errors:
                    if not vin:
                        errors["base"] = "vin_required"
                    else:
                        api.vin = vin
                        return await self._async_create_vehicle_entry(
                            api, email, password, pin, vin, vehicle_info
                        )

        schema = vol.Schema(
            {
                vol.Required(CONF_EMAIL): str,
                vol.Required(CONF_PASSWORD): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Required(CONF_PIN): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_VIN, default=""): str,
                vol.Optional(CONF_NAME, default=""): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(self, entry_data: dict[str, Any]):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            return self.async_abort(reason="unknown")
        errors: dict[str, str] = {}
        if user_input is not None:
            api = HondaLinkAPI(
                async_get_clientsession(self.hass),
                email=entry.data[CONF_EMAIL],
                password=user_input[CONF_PASSWORD],
                pin=entry.data.get(CONF_PIN),
                vin=entry.data[CONF_VIN],
            )
            try:
                await api.async_login()
                vehicles = await api.async_get_vehicles()
                vin = entry.data[CONF_VIN].upper()
                # Setup accepts a typed VIN that Honda gave no details for, so only a car
                # with saved details can be reported as gone.
                if (
                    entry.data.get(CONF_VEHICLE_INFO)
                    and not any(v.get("VIN", "").upper() == vin for v in vehicles)
                    and not await api.async_get_vehicle_by_vin(vin)
                ):
                    errors["base"] = "vehicle_not_found"
            except HondaLinkLoginError:
                errors["base"] = "invalid_auth"
            except HondaLinkError:
                errors["base"] = "cannot_connect"
            if not errors:
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={
                        **entry.data,
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        **api.export_auth_data(),
                    },
                )
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_vehicle(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        vehicles_by_vin = {item["VIN"]: item for item in self._vehicles if item.get("VIN")}

        if user_input is not None:
            vin = user_input[CONF_VIN]
            vehicle_info = vehicles_by_vin.get(vin)
            if self._api is None:
                errors["base"] = "unknown"
            else:
                self._api.vin = vin
                data = {**self._base_data, CONF_VIN: vin, CONF_VEHICLE_INFO: vehicle_info or {}}
                await self.async_set_unique_id(vin)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=_vehicle_title(vehicle_info, vin, self._custom_name),
                    data=data,
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_VIN): vol.In(
                    {vin: _vehicle_label(vehicle) for vin, vehicle in vehicles_by_vin.items()}
                )
            }
        )
        return self.async_show_form(step_id="vehicle", data_schema=schema, errors=errors)

    async def _async_create_vehicle_entry(
        self,
        api: HondaLinkAPI,
        email: str,
        password: str,
        pin: str,
        vin: str,
        vehicle_info: dict[str, Any] | None,
    ):
        await self.async_set_unique_id(vin)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=_vehicle_title(vehicle_info, vin, self._custom_name),
            data=self._entry_data(api, email, password, pin, vin, vehicle_info),
        )

    def _entry_data(
        self,
        api: HondaLinkAPI,
        email: str,
        password: str,
        pin: str,
        vin: str,
        vehicle_info: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return {
            CONF_EMAIL: email,
            CONF_PASSWORD: password,
            CONF_PIN: pin,
            CONF_VIN: vin,
            CONF_VEHICLE_INFO: vehicle_info or {},
            CONF_CLIENT_REG_KEY: api.client_reg_key,
            CONF_ACCESS_TOKEN: api.access_token,
            CONF_REFRESH_TOKEN: api.refresh_token,
            CONF_EXPIRES_AT: api.expires_at,
            CONF_COUNTRY: api.country,
            CONF_LANGUAGE: api.language,
            CONF_HIDAS_IDENT: api.hidas_ident,
            CONF_DEVICE_ID: api.device_id,
            CONF_SESSION_ID: api.session_id,
        }

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return HondaLinkOptionsFlowHandler()


class HondaLinkOptionsFlowHandler(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        options = self.config_entry.options
        data = self.config_entry.data
        errors: dict[str, str] = {}
        if user_input is not None:
            # The PIN is kept with the other credentials in entry.data; blank keeps the current one.
            user_input = dict(user_input)
            pin = user_input.pop(CONF_PIN, "").strip()
            remove = user_input.pop(CONF_REMOVE_PIN, False)
            if pin and remove:
                errors[CONF_REMOVE_PIN] = "pin_and_remove"
                options = user_input  # Keep the other changes filled in.
            else:
                if not pin and not remove:
                    pin = options.get(CONF_PIN, data.get(CONF_PIN))
                self.hass.config_entries.async_update_entry(
                    self.config_entry, data={**data, CONF_PIN: pin}
                )
                return self.async_create_entry(title="", data=user_input)

        schema = vol.Schema(
            {
                # No default: Home Assistant sends form defaults to the client in clear.
                vol.Optional(CONF_PIN): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_REMOVE_PIN, default=False): bool,
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
                vol.Required(
                    CONF_LOCK_COMMAND, default=options.get(CONF_LOCK_COMMAND, DEFAULT_LOCK_COMMAND)
                ): vol.In([DEFAULT_LOCK_COMMAND, "lck"]),
                vol.Required(
                    CONF_UNLOCK_COMMAND,
                    default=options.get(CONF_UNLOCK_COMMAND, DEFAULT_UNLOCK_COMMAND),
                ): vol.In([DEFAULT_UNLOCK_COMMAND, "ulk"]),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
