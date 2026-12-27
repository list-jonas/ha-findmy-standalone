# Find My Standalone

Shows AirTags and other Find My trackers in Home Assistant. No Mac, add-on or MQTT broker.

Each tracker gets a `device_tracker` with GPS position, a "last seen" time and a battery level.

## Setup

1. Copy `custom_components/findmy_standalone` to `/config/custom_components` (or add this repository to HACS) and restart Home Assistant.
2. Settings > Devices & services > Add integration > **Find My Standalone**.
3. Sign in with your Apple ID, enter the verification code, then the screen passcode of one of your Apple devices.

Trackers are polled every 30 minutes. Change it under Configure; the minimum is 15. Use Reconfigure after pairing a new tracker; it asks for a device passcode, and for your password only if it was not stored.

## How it works

Find My locations are end-to-end encrypted. The integration recovers your trackers' keys from iCloud Keychain once, then downloads the encrypted reports and decrypts them locally. It never writes to your keychain.

Apple only serves its own devices, so Home Assistant signs in as an emulated Mac (`machoadi`, running a library downloaded from Apple). It shows up in your Apple device list with a serial starting `0HAFM`.

## Good to know

- This is unofficial. Apple has blocked similar tools several times in 2026 and can do so again.
- Repeated sign-ins or frequent polling can get an Apple ID locked. If Apple refuses a sign-in, wait instead of retrying.
- The Home Assistant configuration, and every backup, contains your trackers' keys and Apple session, plus the password if "Stay signed in" is on. Protect backups accordingly.
- A tracker nobody has seen for a week is looked for every 6 hours, and only among its most recent 30 days of keys.

## Development

```sh
uv venv -p 3.14 && uv pip install -r requirements-dev.txt
.venv/bin/pytest
```
