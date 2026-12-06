# Battery utility surface

## Scope

Mode: Operate. A native COSMIC panel applet with interactive popup, a compact GTK
dashboard, local history, notifications, audio controls, and terminal commands.

## Audience and Job

The user is at their desk, listening through the speaker, and wants to know whether it
needs charging without disrupting playback. The panel applet keeps the answer beside
the keyboard, pointer, and system status indicators; clicking it exposes actions without
opening a separate application first.

## Constraints

Use the native COSMIC/Libadwaita appearance. Show a real reading, the device name, and
freshness. Loading, unavailable, low-battery, and read-error states must remain legible.
Audio and power controls require explicit confirmation where they can interrupt playback.
No accounts or telemetry.

## Direction contract

THESIS: A direct instrument reading for the connected speaker, refusing the generic
settings dashboard and decorative charts.

OWN-WORLD: Native Libadwaita surfaces, system typography and color, one horizontal
battery gauge, and a quiet speaker-identity row.

STORY: The user sees which speaker answered, how much charge remains, and when the
reading was taken; they can refresh immediately or let the app refresh periodically.

FIRST VIEWPORT: A compact dashboard with the speaker name near the top, one dominant
percentage, a functional horizontal gauge, history, freshness, and refresh controls.
Outside the window, a native COSMIC applet pairs a symbolic battery icon with the
percentage and opens a popup for history, volume, mute, refresh, power, and full-panel
actions.

FORM: Native utility, nearest to the operating system's standard status panel. This is
a deliberately narrow code-led surface for a Linux-native audience.

seed: none (native Linux surface outside the web concept-seed catalog)

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish
review, the verdict, DESIGN.md, and every shipping raster carrying its provenance.

## Open Decisions

The legacy StatusNotifier indicator remains available with `--tray`, but the default
panel integration is the native COSMIC applet.

