# Product

<!-- impeccable:product-schema 1 -->

## Platform

linux-desktop

## Stack

delegated: Python 3 with GTK 4 and Libadwaita. The target machine already provides
these runtime libraries, so the utility stays native, lightweight, and dependency-free.

## Users

The primary user is a Linux desktop user (currently Pop!_OS with COSMIC) who listens
through a paired Ultimate Ears BOOM 4 and wants its battery state without opening the
phone app. The utility may also work with other Bluetooth audio devices that expose a
standard battery service.

## Product Purpose

Show the connected speaker's battery percentage in one glance, identify which speaker
was read, and make a fresh reading easy when the device is reconnected. Success means a
real percentage appears without root access, an official mobile app, or a cloud account.

## Positioning

Battery is read directly from BlueZ or the Bluetooth GATT battery characteristic, using
the actual connected speaker rather than an estimate derived from playback time.

## Operating Context

The speaker normally remains connected as the PipeWire/Bluetooth audio sink. A second
Bluetooth adapter may exist, so the utility discovers devices across controllers and
tries a free adapter before the one carrying classic audio. A terminal mode is useful
for scripts and quick checks.

## Capabilities and Constraints

- Native GTK 4 window with manual and periodic refresh.
- Native `libcosmic` panel applet with an interactive popup for battery, history,
  audio, and power controls.
- Seven-day local history sampled at most once every five minutes.
- BOOM 4 charging state from CPC (`not_charging`, `slow_charging`, `fast_charging`,
  `fully_charged`, or `charging_error`).
- Conservative time-to-full estimate only after at least 15 minutes of a positive
  charging trend; no estimate is fabricated without enough samples.
- Desktop notifications at 30 %, 15 % and 5 %, with persisted state to avoid repeats.
- PipeWire volume and mute controls for the active Bluetooth sink.
- Experimental BOOM 4 remote power control through CPC/RFCOMM, with the legacy BLE
  power characteristic as a fallback.
- A user-level session service reacts to systemd-logind unlock, resume, suspend, and
  shutdown events. It powers the speaker on when needed and off before suspend or
  shutdown, using delay inhibitors to bound how long the system waits.
- A single local daemon owns Bluetooth reads, charging, history, alerts, audio, power,
  and session events. The COSMIC applet and GTK window use a private Unix socket and
  receive cached state without launching new Python readers.
- Automatic discovery of the active BlueZ audio device, with an optional MAC address.
- BlueZ `org.bluez.Battery1` first, then the standard GATT characteristic `0x2A19`.
- Battery discovery is read-only. Volume and power changes require explicit user
  actions; pairing and firmware changes remain out of scope.
- No percentage exists when the speaker does not publish battery information; the UI
  must say so and offer recovery guidance instead of estimating.
- `gatttool` is required as the current fallback for BlueZ setups that do not expose
  the battery over D-Bus.

## Evidence on Hand

On 2026-11-03, `gatttool -i hci0 -b 10:94:97:42:CB:2E --char-read -u ...2a19...`
returned `0x4f` (79%) from the connected UE BOOM 4 while its audio stream remained active
on a second Bluetooth controller.

## Product Principles

1. Report measured state, never a guessed percentage.
2. Make the speaker identity and reading freshness unambiguous.
3. Preserve the audio connection while showing device information.
4. Use standard desktop controls and system theming.
5. Fail with a recovery action, not a technical stack trace.

## Accessibility & Inclusion

All status must be available as text, not color alone. Controls need keyboard access,
visible focus, meaningful accessible names, and readable contrast in the system theme.

