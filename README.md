<div align="center">

<img src="custom_components/findmy_standalone/brand/icon@2x.png" alt="" width="128">

# Find My Standalone

AirTags and other Find My trackers in Home Assistant.<br>
No Mac, add-on or MQTT broker.

[![Release](https://img.shields.io/github/v/release/list-jonas/ha-findmy-standalone)](https://github.com/list-jonas/ha-findmy-standalone/releases)
[![HACS custom repository](https://img.shields.io/badge/HACS-Custom-41BDF5)](https://hacs.xyz)
[![License: GPL-2.0](https://img.shields.io/badge/License-GPL--2.0-blue)](LICENSE)

</div>

Each tracker gets a `device_tracker` with GPS position, a "last seen" time and a battery level.

## Setup

1. Install it with [HACS](https://hacs.xyz), then restart Home Assistant.

   [![Open this repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=list-jonas&repository=ha-findmy-standalone&category=integration)

   Without HACS: copy `custom_components/findmy_standalone` to `/config/custom_components`.
2. Add the integration.

   [![Add the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=findmy_standalone)

   Or: Settings > Devices & services > Add integration > **Find My Standalone**.
3. Sign in with your Apple ID, enter the verification code, then the screen passcode of one of your Apple devices.

Trackers are polled every 30 minutes. Change it under Configure; the minimum is 15. Use Reconfigure after pairing a new tracker; it asks for a device passcode, and for your password only if it was not stored.

## How it works

Find My locations are end-to-end encrypted. The integration recovers your trackers' keys from iCloud Keychain once, then downloads the encrypted reports and decrypts them locally. It never writes to your keychain.

Apple only serves its own devices, so Home Assistant signs in as an emulated Mac (`machoadi`, running a library downloaded from Apple). It shows up in your Apple device list with a serial starting `0HAFM`.

## Good to know

- This is unofficial and not affiliated with Apple. Apple has blocked similar tools several times in 2026 and can do so again.
- Repeated sign-ins or frequent polling can get an Apple ID locked. If Apple refuses a sign-in, wait instead of retrying.
- The Home Assistant configuration, and every backup, contains your trackers' keys and Apple session, plus the password if "Stay signed in" is on. Protect backups accordingly.
- A tracker nobody has seen for a week is looked for every 6 hours, and only among its most recent 30 days of keys.

## Development

```sh
uv venv -p 3.14 && uv pip install -r requirements-dev.txt
.venv/bin/pytest
```

## License

[GPL-2.0-only](LICENSE). Bundled code keeps its own license, see [THIRD_PARTY.md](THIRD_PARTY.md).
