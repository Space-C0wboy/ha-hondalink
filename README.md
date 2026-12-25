<p align="center">
  <img src="assets/logo.png" alt="HondaLink Home Assistant integration logo" width="180">
</p>

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/)
[![Version](https://img.shields.io/github/v/release/daviddelahoz/ha-hondalink)](https://github.com/daviddelahoz/ha-hondalink/releases)
[![License](https://img.shields.io/github/license/daviddelahoz/ha-hondalink)](LICENSE)
[![Maintenance](https://img.shields.io/maintenance/yes/2026.svg)](https://github.com/daviddelahoz/ha-hondalink)

# HondaLink for Home Assistant

Unofficial Home Assistant custom integration for HondaLink MY21 telematics vehicles.

This integration uses the HondaLink Android app API flow, observed while debugging the app, to discover vehicles, poll vehicle state, and expose supported remote commands in Home Assistant.

> This project is not affiliated with, endorsed by, or supported by Honda. HondaLink is a trademark of its respective owner.

## Features

- Fuel level, range, odometer, oil life, Maintenance Minder items, cabin temperature, 12V battery status, tire pressure, vehicle speed, and last update sensors. Range, odometer and speed use kilometres when Honda labels the value that way, and miles otherwise
- Door, hood, trunk, window (each door and window individually, plus any-open), lights, warning lamp, and remote engine binary sensors
- Lock and unlock entity for supported vehicles
- Buttons for engine start, engine stop, horn, lights, stop horn/lights, and refresh
- Device tracker from vehicle GPS data when returned by the HondaLink API, with Honda's photo of the vehicle
- Re-authentication prompt when the HondaLink password changes
- Redacted diagnostics download (only the fields the integration reads keep their values; credentials, tokens, VIN, email, GPS coordinates, and any field Honda adds are listed by name only)
- Configurable lock and unlock command codes for vehicles or markets that use alternate CIG command names

## Status

This is early custom-component work built from a validated HondaLink Android app flow observed during app debugging. It has been tested against a MY21 HondaLink telematics flow, but Honda can change these private endpoints at any time.

## Installation

### HACS

This repository is ready for HACS custom repository installation.

1. In Home Assistant, open HACS.
2. Go to Integrations.
3. Open Custom repositories.
4. Add this repository URL.
5. Choose category `Integration`.
6. Install `HondaLink`.
7. Restart Home Assistant.

### Manual

Copy the integration folder to Home Assistant:

```text
/config/custom_components/hondalink
```

Then restart Home Assistant.

## Setup

In Home Assistant, go to:

```text
Settings > Devices & services > Add integration > HondaLink
```

The config flow asks for:

- HondaLink email
- HondaLink password
- Remote PIN from the HondaLink app
- VIN, optional if the vehicle can be discovered automatically
- Name, optional display name

If auto-discovery returns no vehicles, enter the VIN manually.

## API Flow

The integration currently follows this sequence:

1. Register app client with HIDAS.
2. Generate a HIDAS bearer token.
3. Discover vehicles from `GET /REST/NGT/MyVehicle/1.0`.
4. Poll latest vehicle state from `POST /REST/NGT/CIG/dbd/latest/{VIN}`.
5. Send remote CIG commands through `POST /REST/NGT/CIG/{engine}/async/{command}`.
6. Poll command results from `GET /REST/NGT/CIG/{engine}/results/{request_id}`.
7. After a successful lock, unlock, engine start, or engine stop, ask the vehicle for a live update through `POST /REST/NGT/CIG/dbd/async`, then read the state again. The action finishes after this update, which can take up to about a minute longer. If the update fails, the command still counts as successful, a warning is logged, and the state can stay old until the next update.

### Token Generation

The live HIDAS token endpoint expects these form fields:

```text
username=<email>
password=<password>
description=Android
client_reg_key=<client_reg_key>
```

Earlier app-debugging notes may mention `email` and `device_description`, but those fields are not the confirmed working request shape for the live endpoint.

## Options

After setup, open the integration options to change:

- Remote PIN (never shown; leave blank to keep the current one)
- Remove the saved PIN (turns remote commands off until you enter one again)
- Polling interval
- Lock command code
- Unlock command code

The default lock command is `alk`; the default unlock command is `dulk`.

## Troubleshooting

### Could not connect to HondaLink

Restart Home Assistant after updating the custom component, then try setup again. The config flow logs a generic error and, where relevant, an allowlisted error code, so check Home Assistant logs for:

```text
HondaLink connection failed during config flow
```

### Invalid credentials or remote PIN

Confirm that the same email, password, and remote PIN work in the HondaLink mobile app. Some HondaLink accounts may require accepting updated terms or completing account verification in the app before API login succeeds.

### HondaLink authorization failed

HondaLink accepted the login but refused the request, or its gateway refused the login request itself, or the login reply had no status. A new password does not help, so the integration does not ask for one. It tries again at the next poll, and the entities are unavailable until a poll works. Home Assistant asks for the password only when HondaLink rejects the login. Any login status other than success counts as a rejection, so a fault that HondaLink reports that way still asks for the password. An automation that waits for the password prompt should also watch for unavailable entities.

### Command accepted, but the result is unknown

HondaLink accepted the command, but the integration could not confirm the result, for example because the status checks failed. The vehicle may still carry it out. Check the vehicle before you send the command again.

### HondaLink refresh failed

The Refresh button now reports an error when the vehicle did not send live data or the state could not be read afterwards. The values shown can be old. A script or automation that presses this button stops at that step, unless the step has `continue_on_error: true`.

### Warning lamp shows unknown

HondaLink sent no known warning lamp state. The sensor used to show OK in that case. It now shows OK only when HondaLink reports at least one lamp and none is on. An automation that waits for this sensor to turn `off` does not run when it changes to `unknown`.

### No vehicle discovered

Enter the VIN manually in the setup form. The integration will still try to fetch vehicle details by VIN after login. If Honda sends none, re-authentication does not require the car to be in your vehicle list.

## Security

- This integration stores your HondaLink email, password, and remote PIN in the Home Assistant config entry so it can re-authenticate after token expiry.
- The Honda app `CLIENT_ID` and `CLIENT_SECRET` values are app-level credentials observed from the HondaLink mobile app flow, not user-specific credentials. Honda ships and uses them as part of the mobile app authentication flow, which this integration mirrors.
- Honda may rotate or revoke those app-level credentials at any time. If that happens, authentication can stop working for all users until the integration is updated.
- Do not share logs or diagnostics that include tokens, remote PIN, VIN, or GPS coordinates.
- Remote commands can physically affect your vehicle. Use this only with your own HondaLink account and vehicle.
- While a remote PIN is saved, unlock and engine start have no extra confirmation or separate switch: any Home Assistant user, automation or assistant that can control these entities can use them. Do not expose them to voice assistants or to people who should not have that access. The "Remove the saved PIN" option turns all remote commands off.

## Support

<a href="https://www.buymeacoffee.com/daviddelahoz" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" style="height: 60px !important;width: 217px !important;" ></a>

## Known Limitations

- Tested against a MY21 telematics HondaLink flow.
- EV fields are exposed only when the Honda dashboard payload returns actual values.
- Lock and unlock command behavior may vary by vehicle, subscription, market, or Honda API changes.
- HondaLink is a private cloud API; reliability depends on Honda's service and endpoint compatibility.

## Credits

- [David De La Hoz](https://github.com/daviddelahoz): original integration ([daviddelahoz/ha-hondalink](https://github.com/daviddelahoz/ha-hondalink)).
- [Brian Crook (@bcrook)](https://github.com/bcrook): fix for 401 errors after the HondaLink 5.5.0 gateway update ([PR #5](https://github.com/daviddelahoz/ha-hondalink/pull/5)). His fork ([bcrook/ha-hondalink](https://github.com/bcrook/ha-hondalink)) also first explored diagnostics, cabin temperature, and the TrackerEntity import fix.
- [@berkman](https://github.com/berkman): options-flow crash fix and applying options without a restart ([PR #3](https://github.com/daviddelahoz/ha-hondalink/pull/3)), adapted by Costya-Y.
- [Constantine Yevdiukhin (@Costya-Y)](https://github.com/Costya-Y): security and reliability hardening, re-authentication flow, remote-command result handling, door lock-state logic, and the offline regression tests ([Costya-Y/ha-hondalink](https://github.com/Costya-Y/ha-hondalink)).

## Local Development

Useful validation commands:

```powershell
python -m py_compile .\api.py .\config_flow.py
```

HACS and hassfest workflow files are included under `.github/workflows/`.
