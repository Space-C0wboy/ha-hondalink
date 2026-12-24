from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DATA_COORDINATOR, DOMAIN
from .util import BATTERY_STATUS_PATHS, STATUS_NODE_KEYS, _looks_like_12v_battery_key

# Only the fields listed here keep their value. Honda can add personal fields to its responses at any
# time, so anything else is shown by name only. "*" stands for any name (a door, a window, a tire).
_VALUE = {"value": True}
_STATUS = dict.fromkeys(
    ("status", "state", "condition", "value", "code", "text", "message", "messageText"), True
)
# Markers, not strings, so that no key in a response can match them: where an object is expected, also
# show a plain value, or only a number or boolean. Without one, a value in place of an object is redacted.
_PLAIN = object()
_NUMBER = object()
_MESSAGE = {_PLAIN: True, **_STATUS}


def _status_node(marker: object) -> dict[Any, Any]:
    """The nested status objects that value_from_status_node reads, to any depth."""
    node: dict[Any, Any] = {marker: True}
    node.update(dict.fromkeys(STATUS_NODE_KEYS, node))
    return node


_BATTERY = _status_node(_PLAIN)
_BATTERY_GUESS = _status_node(_NUMBER)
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
        **{path.split(".")[0]: _BATTERY for path in BATTERY_STATUS_PATHS},
        "batteryStatus": {
            **_BATTERY,
            "batteryVoltageStatus": _BATTERY,
            "batteryChargeStatus": _BATTERY,
        },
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
        shown = (
            allowed is True
            or _PLAIN in allowed
            or (_NUMBER in allowed and isinstance(value, (bool, int, float)))
        )
        return value if shown else REDACTED
    if allowed is True:
        return REDACTED
    return {
        key: _only_allowed(
            item,
            allowed.get(key)
            or allowed.get("*")
            # The 12V battery sensor also searches the response body for names that look right. Those
            # can be anything, so their text stays hidden.
            or (_BATTERY_GUESS if in_body and _looks_like_12v_battery_key(str(key)) else None),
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
