"""Tests through Home Assistant itself. The HondaLink API is faked; no network or vehicle requests."""

import json
import time
from unittest.mock import AsyncMock, patch

import probatio
import pytest
from homeassistant.helpers import config_validation as cv
from pytest_homeassistant_custom_component.common import MockConfigEntry

VIN = "TESTVIN0000000001"
OPTIONS = {"scan_interval": 5, "lock_command": "alk", "unlock_command": "dulk"}
API = "custom_components.hondalink.api.HondaLinkAPI"


@pytest.fixture
def load(hass):
    """Factory: set up an entry whose dashboard is `dashboard`."""

    async def _load(*, data=None, options=None, dashboard=None):
        entry = MockConfigEntry(
            domain="hondalink",
            unique_id=VIN,
            data={
                "email": "car@example.invalid",
                "password": "pw-secret",
                "vin": VIN,
                "access_token": "token-secret",
                "expires_at": time.time() + 9999,
                "hidas_ident": "ident-secret",
                **(data or {}),
            },
            options=options or {},
        )
        entry.add_to_hass(hass)
        latest = AsyncMock(return_value=dashboard or {"status": "success", "responseBody": {}})
        with patch(f"{API}.async_get_dashboard_latest", latest):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
        return entry

    return _load


async def _pin_sent(hass, entry):
    """The PIN in the body of a lock command called as a user would, or None if it was refused."""
    command = AsyncMock()
    with (
        patch(f"{API}._async_cig_command", command),
        patch(f"{API}.async_get_dashboard_latest", AsyncMock(return_value={"status": "success"})),
    ):
        entity_id = hass.states.async_entity_ids("lock")[0]
        try:
            await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
        except Exception as err:
            assert "Remote PIN is required" in str(err)
            return None
    return command.await_args.args[2]["pin"]


@pytest.mark.parametrize(
    ("data", "options", "expected"),
    [
        ({"pin": "1111"}, {}, "1111"),
        ({}, {"pin": "2222"}, "2222"),
        ({"pin": "1111"}, {"pin": "2222"}, "2222"),
        ({}, {}, None),
        # An emptied PIN option turned remote commands off; the move must not bring the old PIN back.
        ({"pin": "1111"}, {"pin": ""}, None),
    ],
    ids=["data", "options", "both", "neither", "emptied"],
)
async def test_setup_moves_pin_out_of_options(hass, load, data, options, expected):
    entry = await load(data=data, options={**OPTIONS, **options})
    assert dict(entry.options) == OPTIONS
    assert (entry.data.get("pin") or None) == expected
    assert await _pin_sent(hass, entry) == expected


@pytest.mark.parametrize("stored_in", ["data", "options"])
async def test_options_form_never_returns_the_pin(hass, load, stored_in):
    entry = await load(**{stored_in: {"pin": "8642"}})
    form = await hass.config_entries.options.async_init(entry.entry_id)
    # The same serializer Home Assistant uses to send the form to a client.
    fields = probatio.to_field_list(form["data_schema"], custom_serializer=cv.custom_serializer)
    assert "pin" in {field["name"] for field in fields}
    assert "8642" not in json.dumps(fields, default=str)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [({"pin": "3333"}, "3333"), ({"pin": ""}, "1111"), ({"pin": "  "}, "1111"), ({}, "1111")],
    ids=["new", "blank", "spaces", "omitted"],
)
async def test_saving_options(hass, load, typed, expected):
    entry = await load(data={"pin": "1111"})
    form = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(form["flow_id"], {**OPTIONS, **typed})
    await hass.async_block_till_done()
    assert dict(entry.options) == OPTIONS
    assert entry.data["pin"] == expected
    assert await _pin_sent(hass, entry) == expected
