# SP Tengah Aircon for Home Assistant

Unofficial Home Assistant integration for Tengah centralised cooling (CCS)
air-conditioning units. It talks to SP Group's cloud services, the same
backend the SP Utilities app uses, so there's no need to keep the phone app,
root, or a proxy involved at runtime. Log in with your SP username and
password (plus the usual SMS or email code at setup) and your paired units
show up as climate entities on their own.

> Unofficial community project. Not affiliated with Singapore Power or SP
> Group. Use with your own SP account only.

## Features

- Auto-discovery of your cooling utility account and paired FCU indoor units
  (unit names come from your SP app settings)
- Climate entity per unit:
  - Power on/off
  - HVAC modes offered by your unit (COOL / DRY / FAN, and HEAT/AUTO if enabled)
  - Target temperature (1 °C steps)
  - Fan speed (LOW / MEDIUM / HIGH / AUTO, as enabled)
  - Swing on/off
  - Presets: Turbo, Silent (quiet), Sleep
  - Current (room) temperature, online/error attributes
- Live state via SP's WebSocket channel, reconciled by periodic REST polls
- Tokens refresh on their own in the background (your password is only used
  when you log in, for setup or reauthentication, and it isn't stored. HA
  keeps the tokens it gets back, your username, the cooling account number,
  and your unit list in the config entry)

## Requirements

- Home Assistant 2024.11 or newer (tested on 2026.10.1 and 2026.12.2)
- An SP account with Tengah cooling units already paired in the SP Utilities app
- Outbound internet access from HA to `*.spdigital.sg`

## Installation

### Marketplace (Home Assistant 2026.12 or newer)

1. Open the Marketplace (`/marketplace`), add this repository URL as a custom
   repository, and accept the warning.
2. Install **SP Tengah Aircon**, then restart Home Assistant.
3. Beta versions are published as pre-releases. Pick the latest beta if you
   want to test one.

### HACS (older Home Assistant versions)

1. In HACS → Integrations → ⋮ → Custom repositories, add this repository URL
   with category **Integration**.
2. Install **SP Tengah Aircon**, then restart Home Assistant.

### Manual

1. Copy `custom_components/sp_tengah_aircon/` into your HA `config/custom_components/` folder.
2. Restart Home Assistant.

## Setup

1. Settings → Devices & services → **Add integration** → **SP Tengah Aircon**.
2. Enter the **same username/email and password** you use in the SP Utilities app.
3. If prompted, choose SMS (phone) or email for the one-time code and enter it fairly promptly. The session only lasts a few minutes.
4. If your login has multiple cooling accounts/premises, pick yours; otherwise setup finishes automatically and your units appear as climate entities.

Notes:

- Changing fan speed via this integration also turns Silent mode off, matching what the SP app does.
- Commands are retried in the background until SP confirms them, so a brief SP cloud outage does not fail the action. Entity state changes when SP confirms it, and is also checked against SP every minute.
- If you pair or unpair a unit in the SP app later, remove and re-add the integration to refresh the unit list. Reauthenticating also refreshes it.

## Apple Home / HomeKit

These entities work in the Home app through Home Assistant's HomeKit Bridge, but
Apple's accessory model is narrower than this integration's. The limitations
below come from HomeKit itself, not from this integration:

- **Only Off and Cool are offered.** HomeKit's thermostat service has just four
  states: Off, Heat, Cool and Auto. There is no Dry or Fan-only, so HA maps both
  onto Cool and drops them when Cool is also available. Use Home Assistant (or
  Assist / a dashboard) for Dry and Fan-only.
- **Auto fan speed isn't in the speed slider.** HomeKit's rotation speed is a
  percentage slider built from the named speeds (Low / Medium / High); Auto is a
  separate switch characteristic, which the Home app often doesn't show for a
  thermostat's linked fan.
- **Heat and Auto modes** appear only if your unit actually advertises them.

If you need Auto or the missing modes as tappable buttons in the Home app, add
helper entities (for example an `input_boolean` with an automation calling
`climate.set_fan_mode: auto`, or an `input_select` per mode) and bridge those.

## Troubleshooting

- **"Login failed"**: check you're using the same username and password as the SP app login.
- **OTP expired / MFA failed**: restart the config flow and enter the code quickly after requesting it.
- **"No Tengah cooling account found"**: no paired cooling units were found on any account on your SP login, so pair the units in the SP app first, then retry.
- **Integration asks to re-authenticate**: your refresh token was revoked (for example, the password changed). Run setup again with your current password.
- **Entity unavailable**: the unit is offline in SP's cloud (check the SP app). HA recovers automatically when it comes back.

Enable debug logging if needed:

```yaml
logger:
  logs:
    custom_components.sp_tengah_aircon: debug
```

## Security notes

- Your password is only sent when you log in (initial setup or reauthentication), to SP's Auth0 tenant (`identity.spdigital.sg`), just like the app sends it. This integration never stores it. The config entry stores your username, Auth0 refresh/id tokens and scope, cooling account number, and unit list.
- HA stores the Auth0 **refresh token** in its config-entry storage (`.storage/core.config_entries`), like other token-based integrations. Protect your HA instance and backups accordingly; treat the HA backup as sensitive.
- Never commit tokens or personal account/unit identifiers to git.

## How it works

I reverse-engineered the protocol from the SP Utilities Android app. In short:

1. Auth0 password-realm login (+ OOB SMS/email OTP challenge: `mfa_token` →
   `/mfa/challenge` → `mfa-oob` grant with the challenge `oob_code` and your
   entered code as `binding_code`; authenticator-app TOTP uses `mfa-otp`).
2. `premiseDetails` GraphQL (no variables) → candidate accounts (those
   advertising `cooling` first); `getPairedFCUs` decides — accounts with
   paired units win.
3. `getPairedFCUs` GraphQL → unit list (`displayName`, `thingName`).
4. WebSocket `sphc-gateway…/fcu_status_and_control/ws?utility_account=…&thing_name=…`
   (Bearer + id-token handshake) → `shadow_state` snapshots, `mqtt_update`
   pushes, `fcu_control_success` command acks, 10 s `custom_ping` keepalives.
   Commands are plain JSON: `{"thing_name": …, "state": {"set_onoff": …, "set_temp": "22", …}}`.
5. REST `GET /frosty/fcu_status` every minute as a reconcile fallback.

## Development

The tests run with plain pytest. They stub Home Assistant and aiohttp, so
no Home Assistant install is needed:

```bash
python -m pytest tests
```

## License

MIT
