from __future__ import annotations

import logging
from contextlib import suppress
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import HondaLinkAPI, HondaLinkError, HondaLinkLoginError
from .const import CONF_SCAN_INTERVAL, CONF_VIN, DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


class HondaLinkDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: HondaLinkAPI) -> None:
        self.entry = entry
        self.api = api
        self.vin = entry.data[CONF_VIN]
        self.last_refresh_response: dict[str, Any] | None = None
        interval = max(
            1, min(1440, int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)))
        )
        super().__init__(
            hass,
            logging.getLogger(__name__),
            name=DOMAIN,
            update_interval=timedelta(minutes=interval),
        )

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.api.async_get_dashboard_latest(self.vin)
            auth_data = self.api.export_auth_data()
            if any(self.entry.data.get(k) != v for k, v in auth_data.items()):
                self.hass.config_entries.async_update_entry(
                    self.entry, data={**self.entry.data, **auth_data}
                )
            return data
        except HondaLinkLoginError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except HondaLinkError as err:
            raise UpdateFailed(str(err)) from err

    async def async_force_refresh(self) -> None:
        error: Exception | None = None
        try:
            result = await self.api.async_request_dashboard_update(self.vin)
            self.last_refresh_response = result.response
        except HondaLinkError as err:
            _LOGGER.warning("HondaLink live dashboard refresh request failed: %s", err)
            error = err
        # Read the cached state even after a failure. async_refresh records its errors, never raises.
        await self.async_refresh()
        if error is None and not self.last_update_success:
            error = self.last_exception
        if error is not None:
            raise HomeAssistantError(f"HondaLink refresh failed: {error}") from error

    async def async_start_engine(self) -> None:
        await self._run_command(self.api.async_start_engine, changes_state=True)

    async def async_stop_engine(self) -> None:
        await self._run_command(self.api.async_stop_engine, changes_state=True)

    async def async_lock(self) -> None:
        await self._run_command(self.api.async_lock, changes_state=True)

    async def async_unlock(self) -> None:
        await self._run_command(self.api.async_unlock, changes_state=True)

    async def async_horn(self) -> None:
        await self._run_command(self.api.async_horn)

    async def async_lights(self) -> None:
        await self._run_command(self.api.async_lights)

    async def async_stop_horn_lights(self) -> None:
        await self._run_command(self.api.async_stop_horn_lights)

    async def _run_command(self, command, *, changes_state: bool = False) -> None:
        try:
            await command()
        except HondaLinkError as err:
            _LOGGER.warning("HondaLink %s failed: %s", command.__name__, err)
            # The car may have acted anyway, so read the state before reporting the error.
            await self.async_request_refresh()
            raise HomeAssistantError(str(err)) from err
        if changes_state:
            # Honda's cached dashboard can keep the old state, so ask the car for a new one first.
            # The command itself worked: a failed update must not make it look failed.
            with suppress(HomeAssistantError):
                await self.async_force_refresh()
        else:
            await self.async_request_refresh()
