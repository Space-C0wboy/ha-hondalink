from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DATA_COORDINATOR, DOMAIN
from .util import _looks_like_12v_battery_key

# Only the fields listed here keep their value. Honda can add personal fields to its responses at any
# time, so anything else is shown by name only. "*" stands for any name (a door, a window, a tire).
_VALUE = {"value": True}
_STATUS = dict.fromkeys(
    ("status", "state", "condition", "value", "code", "text", "message", "messageText"), True
)
# These two come as an object or as plain text. Anywhere else, text in place of an object is redacted.
_PLAIN = "(plain value)"
_BATTERY = _MESSAGE = {_PLAIN: True, **_STATUS}
_RESPONSE = {
    "status": True,
    "Header": {"ErrorCode": True},
    "responseBody": {
        "status": True,
        "commandStatus": True,
        "timestamp": True,
        "fuelLevel": {"currentLevel": _VALUE, "driveRange": _VALUE},
        "odometer": _VALUE,
        "oilLife": _VALUE,
        "maintenanceMinder": {"messages": _MESSAGE, "data": {"messages": _MESSAGE}},
        "tireStatus": {"*": {"pressureData": _VALUE}},
        "temperature": {"cabin": _VALUE},
        "gpsData": {"velocity": _VALUE, "accuracy": {"radius": True}},
        "remoteEngineStart": {"vehicleStartEvent": {"resStatus": True}},
        "doorStatus": {"*": {"openState": True, "lockState": True}},
        "windowStatus": {"*": {"closeState": True}},
        "lightStatus": {"*": {"lightState": True}},
        "warningLamps": {"data": {"messages": _STATUS}},
    },
}
_ALLOWED = {
    "entry_data": {
        "country": True,
        "language": True,
        "expires_at": True,
        "vehicle_info": {
            "ModelYear": True,
            "ModelGroupNameFriendly": True,
            "ModelCode": True,
            "ModelTrimTypeCode": True,
            "DivisionName": True,
        },
    },
    "entry_options": {"scan_interval": True, "lock_command": True, "unlock_command": True},
    "dashboard_latest": _RESPONSE,
    "last_live_refresh": _RESPONSE,
}


def _only_allowed(
    value: Any, allowed: dict[str, Any] | bool | None, *, in_body: bool = False
) -> Any:
    """`value` with everything outside `allowed` redacted. A list is treated like each of its items."""
    if value is None:
        return None
    if not allowed:
        return REDACTED
    if isinstance(value, list):
        return [_only_allowed(item, allowed, in_body=in_body) for item in value]
    if not isinstance(value, dict):
        return value if allowed is True or _PLAIN in allowed else REDACTED
    if allowed is True:
        return REDACTED
    return {
        key: _only_allowed(
            item,
            allowed.get(key)
            or allowed.get("*")
            # The 12V battery sensor searches the response body, so its field's name is not fixed.
            or (_BATTERY if in_body and _looks_like_12v_battery_key(str(key)) else None),
            in_body=in_body or key == "responseBody",
        )
        for key, item in value.items()
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    return _only_allowed(
        {
            "entry_data": dict(entry.data),
            "entry_options": dict(entry.options),
            "dashboard_latest": coordinator.data,
            "last_live_refresh": coordinator.last_refresh_response,
        },
        _ALLOWED,
    )
