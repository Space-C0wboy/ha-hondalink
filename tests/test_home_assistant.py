"""Tests through Home Assistant itself. The HondaLink API is faked; no network or vehicle requests."""

import json
import time
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import probatio
import pytest
from custom_components.hondalink.api import (
    HondaLinkAuthError,
    HondaLinkCommandError,
    HondaLinkError,
)
from custom_components.hondalink.coordinator import HondaLinkDataUpdateCoordinator
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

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
        patch(f"{API}.async_request_dashboard_update", AsyncMock()),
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
    rest = {key: value for key, value in form.items() if key != "data_schema"}
    assert "8642" not in json.dumps([fields, rest], default=str)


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


async def test_blank_pin_keeps_an_option_never_moved_by_setup(hass):
    """A disabled entry has never been set up by this version, so its PIN is still in the options."""
    entry = MockConfigEntry(
        domain="hondalink",
        data={"vin": VIN, "pin": "1111"},
        options={**OPTIONS, "pin": "2222"},
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(form["flow_id"], OPTIONS)
    assert dict(entry.options) == OPTIONS
    assert entry.data["pin"] == "2222"


@pytest.mark.parametrize("error", [HondaLinkError, HondaLinkCommandError])
async def test_failed_command_refreshes_the_state_before_it_reports(error):
    """The car may have acted although the command looks failed."""

    async def unlock():
        raise error("result unknown")

    coordinator = Mock(async_request_refresh=AsyncMock())
    with pytest.raises(HomeAssistantError, match="result unknown"):
        await HondaLinkDataUpdateCoordinator._run_command(coordinator, unlock)
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.parametrize(
    ("domain", "service", "entity", "live"),
    [
        ("lock", "unlock", "lock", True),
        ("lock", "lock", "lock", True),
        ("button", "press", "start_engine", True),
        ("button", "press", "stop_engine", True),
        ("button", "press", "horn", False),
    ],
)
@pytest.mark.parametrize("error", [None, HondaLinkError("car unreachable")], ids=["ok", "failed"])
async def test_state_commands_get_live_data_before_reading_the_cache(
    hass, load, domain, service, entity, live, error
):
    entry = await load(data={"pin": "1111"})
    unique_id = f"{VIN}_{'doors_lock' if domain == 'lock' else entity}"
    entity_id = er.async_get(hass).async_get_entity_id(domain, "hondalink", unique_id)
    calls = Mock()
    calls.command = AsyncMock()
    calls.live = AsyncMock(side_effect=error)
    calls.cached = AsyncMock(return_value={"status": "success", "responseBody": {"new": 1}})
    with (
        patch(f"{API}._async_cig_command", calls.command),
        patch(f"{API}.async_request_dashboard_update", calls.live),
        patch(f"{API}.async_get_dashboard_latest", calls.cached),
    ):
        # A failed live update must not make the command look failed.
        await hass.services.async_call(domain, service, {"entity_id": entity_id}, blocking=True)
    names = [call[0] for call in calls.mock_calls]
    assert names == ["command", *(["live"] if live else []), "cached"]
    coordinator = hass.data["hondalink"][entry.entry_id]["coordinator"]
    assert coordinator.data["responseBody"] == {"new": 1}


@pytest.mark.parametrize(
    ("live_error", "cached_error"),
    [
        (None, None),
        (HondaLinkError("car unreachable"), None),
        (HondaLinkCommandError("car unreachable"), None),
        (None, HondaLinkError("car unreachable")),
    ],
    ids=["ok", "request_failed", "command_failed", "cached_read_failed"],
)
async def test_refresh_button_reports_a_failed_refresh(hass, load, live_error, cached_error):
    entry = await load()
    entity_id = er.async_get(hass).async_get_entity_id("button", "hondalink", f"{VIN}_refresh")
    cached = AsyncMock(
        return_value={"status": "success", "responseBody": {"new": 1}}, side_effect=cached_error
    )
    press = hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    with (
        patch(f"{API}.async_request_dashboard_update", AsyncMock(side_effect=live_error)),
        patch(f"{API}.async_get_dashboard_latest", cached),
    ):
        if live_error or cached_error:
            with pytest.raises(HomeAssistantError, match="refresh failed: car unreachable"):
                await press
        else:
            await press
    cached.assert_awaited_once()
    if not cached_error:
        coordinator = hass.data["hondalink"][entry.entry_id]["coordinator"]
        assert coordinator.data["responseBody"] == {"new": 1}


@pytest.mark.parametrize(
    "reply",
    [
        {"status": "success", "responseBody": ["text"]},
        {"status": "success", "responseBody": "text"},
        {"status": "success"},
        {"status": "in_progress", "responseBody": {}},
        {"status": "success", "responseBody": {}},
        {"status": "success", "responseBody": {"commandStatus": "failed"}},
        {"status": "success", "responseBody": {"status": "failure"}},
    ],
    ids=[
        "list",
        "string",
        "missing",
        "pending_without_id",
        "success_outside_only",
        "failed_inside",
        "failure_inside",
    ],
)
async def test_unusable_live_reply_is_a_failed_refresh_not_a_failed_unlock(hass, load, reply):
    entry = await load(data={"pin": "1111"})
    registry = er.async_get(hass)
    lock = registry.async_get_entity_id("lock", "hondalink", f"{VIN}_doors_lock")
    refresh = registry.async_get_entity_id("button", "hondalink", f"{VIN}_refresh")
    coordinator = hass.data["hondalink"][entry.entry_id]["coordinator"]
    cached = AsyncMock(return_value={"status": "success", "responseBody": {"new": 1}})

    async def request(method, path, **kwargs):
        return reply if "/dbd/" in path else {"status": "success", "responseBody": {}}

    with (
        patch(f"{API}._request_api", side_effect=request),
        patch(f"{API}.async_get_dashboard_latest", cached),
    ):
        await hass.services.async_call("lock", "unlock", {"entity_id": lock}, blocking=True)
        cached.assert_awaited_once()
        assert coordinator.data["responseBody"] == {"new": 1}
        with pytest.raises(HomeAssistantError, match="refresh failed"):
            await hass.services.async_call("button", "press", {"entity_id": refresh}, blocking=True)
    assert cached.await_count == 2


async def test_refresh_button_accepts_a_live_reply_that_is_already_complete(hass, load):
    await load()
    refresh = er.async_get(hass).async_get_entity_id("button", "hondalink", f"{VIN}_refresh")
    reply = {"status": "success", "responseBody": {"commandStatus": "completed"}}
    with (
        patch(f"{API}._request_api", AsyncMock(return_value=reply)),
        patch(f"{API}.async_get_dashboard_latest", AsyncMock(return_value=reply)),
    ):
        await hass.services.async_call("button", "press", {"entity_id": refresh}, blocking=True)


LOGIN_OK = {
    "request_status": "success",
    "token": {"access_token": "new-token", "expires_in": 3600},
    "user": {"hidas_ident": "ident"},
}


def _honda(*, api, login=LOGIN_OK, register=None):
    """A fake _send: each argument is the reply, or the HTTP status refused, for that endpoint."""

    async def send(method, url, **kwargs):
        if url.endswith("/client/register"):
            reply = register or {"clientregistrationkey": {"client_reg_key": "key"}}
        else:
            reply = login if url.endswith("/token/generate") else api
        if isinstance(reply, int):
            raise HondaLinkAuthError("HondaLink authorization failed", status=reply)
        return reply

    return patch(f"{API}._send", side_effect=send)


REFUSALS = pytest.mark.parametrize(
    ("replies", "asks_password"),
    [
        ({"api": 403}, False),
        ({"api": 401}, False),
        ({"api": {"Header": {"ErrorCode": "401"}}}, False),
        ({"api": 401, "register": 401}, False),
        ({"api": 401, "login": 403}, False),
        ({"api": 401, "login": {}}, False),
        ({"api": 401, "login": {"request_status": " "}}, False),
        ({"api": 401, "login": 401}, True),
        ({"api": 401, "login": {"request_status": "failure"}}, True),
    ],
    ids=[
        "403",
        "401",
        "body_401",
        "register_401",
        "login_403",
        "login_empty",
        "login_blank_status",
        "login_401",
        "login_refused",
    ],
)


@REFUSALS
async def test_only_a_refused_login_stops_polling(hass, load, replies, asks_password):
    entry = await load()
    coordinator = hass.data["hondalink"][entry.entry_id]["coordinator"]
    with _honda(**replies):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert not coordinator.last_update_success
    assert bool(hass.config_entries.flow.async_progress()) is asks_password
    # Honda works again: the next scheduled poll must find out by itself.
    with _honda(api={"status": "success", "responseBody": {}}):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(days=1))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success is not asks_password


@REFUSALS
async def test_only_a_refused_login_asks_for_the_password_at_setup(hass, replies, asks_password):
    entry = MockConfigEntry(
        domain="hondalink", data={"email": "car@example.invalid", "password": "pw", "vin": VIN}
    )
    entry.add_to_hass(hass)
    with _honda(**replies):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    expected = ConfigEntryState.SETUP_ERROR if asks_password else ConfigEntryState.SETUP_RETRY
    assert entry.state is expected
    assert bool(hass.config_entries.flow.async_progress()) is asks_password


@REFUSALS
async def test_password_form_names_the_real_problem(hass, load, replies, asks_password):
    entry = await load()
    form = await entry.start_reauth_flow(hass)
    with _honda(**replies):
        form = await hass.config_entries.flow.async_configure(form["flow_id"], {"password": "pw"})
    assert form["errors"] == {"base": "invalid_auth" if asks_password else "cannot_connect"}


async def test_removing_the_pin_turns_remote_commands_off(hass, load):
    entry = await load(data={"pin": "1111"})
    form = await hass.config_entries.options.async_init(entry.entry_id)
    fields = probatio.to_field_list(form["data_schema"], custom_serializer=cv.custom_serializer)
    assert [field["default"] for field in fields if field["name"] == "remove_pin"] == [False]
    await hass.config_entries.options.async_configure(
        form["flow_id"], {**OPTIONS, "remove_pin": True}
    )
    await hass.async_block_till_done()
    assert dict(entry.options) == OPTIONS
    assert not entry.data["pin"]
    assert await _pin_sent(hass, entry) is None


async def test_new_pin_and_remove_pin_together_are_refused(hass, load):
    entry = await load(data={"pin": "1111"}, options=OPTIONS)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    typed = {**OPTIONS, "scan_interval": 9, "pin": "3333", "remove_pin": True}
    form = await hass.config_entries.options.async_configure(form["flow_id"], typed)
    assert form["type"] == "form"
    assert form["errors"] == {"remove_pin": "pin_and_remove"}
    fields = probatio.to_field_list(form["data_schema"], custom_serializer=cv.custom_serializer)
    assert "3333" not in json.dumps(fields, default=str)
    # The other changes stay filled in.
    assert [field["default"] for field in fields if field["name"] == "scan_interval"] == [9]
    assert entry.data["pin"] == "1111"
    assert dict(entry.options) == OPTIONS


@pytest.mark.parametrize("where", ["gpsData", "odometer", "doorStatus", "warningLamps"])
async def test_diagnostics_hide_text_where_an_object_belongs(hass, hass_client, load, where):
    entry = await load(
        data={"batteryStatus": "SECRET-battery"},
        dashboard={"status": "success", "responseBody": {where: "SECRET-text"}},
    )
    assert await async_setup_component(hass, "diagnostics", {})
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert "SECRET" not in json.dumps(diag)
    assert diag["dashboard_latest"]["responseBody"][where] == "**REDACTED**"


async def test_diagnostics_battery_fields(hass, hass_client, load):
    known = {
        "12VBattery": {"status": {"text": "good"}},
        "batteryStatus": {"batteryVoltageStatus": "normal", "batteryChargeStatus": "ok"},
        "auxBatteryStatus": "normal",
    }
    # Names that only look like a battery field: numbers and switches are shown, text is not.
    guessed = {
        "voltageState": "SECRET-1",
        "auxState": {"value": "SECRET-2", "status": 12.4, "owner": 7},
        "powerSupplyOwner": ["SECRET-3", True, {"status": {"text": "SECRET-4"}}],
        "(plain value)": "SECRET-5",
    }
    body = {**known, **guessed, "maintenanceMinder": {"messages": [{"(plain value)": "SECRET-6"}]}}
    entry = await load(dashboard={"status": "success", "responseBody": body})
    assert await async_setup_component(hass, "diagnostics", {})
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert "SECRET" not in json.dumps(diag)
    shown = diag["dashboard_latest"]["responseBody"]
    assert {key: shown[key] for key in known} == known
    hidden = "**REDACTED**"
    assert shown["voltageState"] == hidden
    assert shown["auxState"] == {"value": hidden, "status": 12.4, "owner": hidden}
    assert shown["powerSupplyOwner"] == [hidden, True, {"status": {"text": hidden}}]


async def test_diagnostics_show_only_known_fields(hass, hass_client, load):
    body = {
        "odometer": {"value": "12000", "unit": "miles"},
        "fuelLevel": {"currentLevel": {"value": "55"}, "driveRange": {"value": "210"}},
        "doorStatus": {"firstRowDriver": {"openState": "closed", "lockState": "locked"}},
        "warningLamps": {
            "data": [{"messages": [{"condition": "ON", "messageText": "12V battery low"}]}]
        },
        "maintenanceMinder": {"messages": [{"code": "A1"}, "B2"]},
        "batteryStatus": {"batteryVoltageStatus": "normal"},
        "temperature": None,
        "gpsData": {
            "velocity": {"value": "0"},
            "coordinate": {"latitude": "SECRET-lat", "longitude": "SECRET-lon"},
            "address": "SECRET-street",
        },
        # Honda adds fields without notice; these stand for ones nobody has seen yet.
        "customer": {"contactName": "SECRET-name", "status": "SECRET-status"},
        "vehicleIdentifier": "SECRET-vin",
        "homeDealer": [{"phone": "SECRET-phone"}],
    }
    dashboard = {
        "status": "success",
        "message": "SECRET-message",
        "Header": {"ErrorCode": "0", "userId": "SECRET-user"},
        "responseBody": body,
    }
    entry = await load(
        data={
            "pin": "SECRET-pin",
            "country": "US",
            "vehicle_info": {
                "VIN": VIN,
                "ModelYear": "2023",
                "Alias Name": "SECRET-alias",
                "LicensePlate": "SECRET-plate",
            },
        },
        options=OPTIONS,
        dashboard=dashboard,
    )
    coordinator = hass.data["hondalink"][entry.entry_id]["coordinator"]
    coordinator.last_refresh_response = {
        "status": "success",
        "responseBody": {"commandStatus": "success", "requestedBy": "SECRET-requester"},
    }
    assert await async_setup_component(hass, "diagnostics", {})
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    text = json.dumps(diag)
    for secret in ("SECRET", VIN, "car@example.invalid", "pw-secret", "token-secret", "ident-sec"):
        assert secret not in text
    shown = diag["dashboard_latest"]["responseBody"]
    assert shown["odometer"]["value"] == "12000"
    assert shown["fuelLevel"] == body["fuelLevel"]
    assert shown["doorStatus"] == body["doorStatus"]
    assert shown["warningLamps"] == body["warningLamps"]
    assert shown["maintenanceMinder"] == body["maintenanceMinder"]
    assert shown["batteryStatus"] == body["batteryStatus"]
    assert shown["temperature"] is None
    assert shown["gpsData"]["velocity"] == {"value": "0"}
    # A field the integration does not know still shows that it exists.
    assert shown["customer"] == shown["odometer"]["unit"] == "**REDACTED**"
    assert diag["dashboard_latest"]["Header"]["ErrorCode"] == "0"
    assert diag["last_live_refresh"]["responseBody"]["commandStatus"] == "success"
    assert diag["entry_options"] == OPTIONS
    assert diag["entry_data"]["country"] == "US"
    assert diag["entry_data"]["vehicle_info"]["ModelYear"] == "2023"


@pytest.mark.parametrize(
    ("info", "found", "result"),
    [
        ({}, None, "reauth_successful"),
        ({"VIN": VIN}, {"VIN": VIN}, "reauth_successful"),
        ({"VIN": VIN}, None, "vehicle_not_found"),
    ],
    ids=["typed_vin", "found_by_vin", "car_gone"],
)
async def test_reauth_of_a_car_that_discovery_does_not_list(hass, load, info, found, result):
    entry = await load(data={"vehicle_info": info})
    form = await entry.start_reauth_flow(hass)
    with (
        _honda(api={"status": "success", "responseBody": {}}),
        patch(f"{API}.async_get_vehicles", AsyncMock(return_value=[])),
        patch(f"{API}.async_get_vehicle_by_vin", AsyncMock(return_value=found)),
    ):
        done = await hass.config_entries.flow.async_configure(form["flow_id"], {"password": "new"})
        await hass.async_block_till_done()
    assert (done.get("reason") or done["errors"]["base"]) == result


@pytest.mark.parametrize(
    ("unit", "in_km"), [("km", 1), ("Kilometer", 1), ("mile", 1.609344), (None, 1.609344)]
)
async def test_distances_and_speed_use_the_unit_honda_sends(hass, load, unit, in_km):
    """The test instance is metric, so a value taken as miles shows converted to kilometres."""
    reading = {"value": "100"} if unit is None else {"value": "100", "unit": unit}
    body = {"odometer": reading, "fuelLevel": {"driveRange": reading}}
    body["gpsData"] = {"velocity": reading}
    await load(dashboard={"status": "success", "responseBody": body})
    registry = er.async_get(hass)
    for key in ("odometer", "range", "vehicle_speed"):
        entity_id = registry.async_get_entity_id("sensor", "hondalink", f"{VIN}_{key}")
        state = hass.states.get(entity_id)
        assert float(state.state) == pytest.approx(100 * in_km, abs=0.5), key


@pytest.mark.parametrize("accuracy", [{}, {"radius": "unknown"}], ids=["missing", "unknown"])
async def test_location_updates_without_an_accuracy(hass, load, accuracy):
    coordinate = {"latitude": "33,30,0", "longitude": "-86,48,0"}
    body = {"gpsData": {"coordinate": coordinate, "accuracy": accuracy}}
    await load(dashboard={"status": "success", "responseBody": body})
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("device_tracker", "hondalink", f"{VIN}_location")
    state = hass.states.get(entity_id)
    assert (state.attributes["latitude"], state.attributes["gps_accuracy"]) == (33.5, 0)


@pytest.mark.parametrize("fails_at", [None, "login", "first_refresh"])
async def test_home_assistant_releases_the_session_itself(hass, caplog, fails_at):
    """Home Assistant detaches its sessions on unload; calling close() only logs a misuse report."""
    entry = MockConfigEntry(
        domain="hondalink",
        data={"email": "car@example.invalid", "password": "pw", "vin": VIN},
    )
    entry.add_to_hass(hass)
    sessions = []

    async def _login(api):
        sessions.append(api.session)
        if fails_at == "login":
            raise HondaLinkError("down")

    latest = AsyncMock(return_value={"status": "success", "responseBody": {}})
    if fails_at == "first_refresh":
        latest.side_effect = HondaLinkError("down")
    with (
        patch(f"{API}.async_ensure_login", _login),
        patch(f"{API}.async_get_dashboard_latest", latest),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is (fails_at is None)
        await hass.async_block_till_done()
        if fails_at is None:
            assert await hass.config_entries.async_unload(entry.entry_id)
    assert sessions[0].closed
    assert "closes the Home Assistant aiohttp session" not in caplog.text
