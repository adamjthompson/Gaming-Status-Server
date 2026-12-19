# Changelog

## 0.1.2

- For Gaming Status Agent's upcoming Server support: the Server tells a device whether a command was stored on the broker or sent just now, so a leftover Install command can't update the Agent, and it reports its version to connected devices.

## 0.1.1

- The web UI shows "Now" as a connected device's last seen time, instead of when it connected.

## 0.1.0

- First release. Remote devices connect through your tunnel with a one-time invite link or code, and report to your MQTT broker on the same topics as Gaming Status Agent, so Gaming Status sees the same sensors.
- A web UI to create invites (with a QR code) and to approve, rename, or revoke devices.
- Devices that lose their connection are shown Offline, including when the Server itself stops.
- Gaming Status Agent and Gaming Status for Decky support is coming in their next releases.
