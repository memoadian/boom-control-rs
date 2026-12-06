---
name: Batería de bocina
description: Una lectura directa y nativa del nivel de batería de la bocina Bluetooth.
colors:
  system-surface: "#1b1b1b"
  system-surface-raised: "#2e2e2e"
  system-ink: "#e7e7e7"
  system-ink-muted: "#c0c0c0"
  system-accent: "#92cf9c"
typography:
  display:
    fontFamily: "Adwaita Sans, system-ui, sans-serif"
    fontSize: "44pt"
    fontWeight: 700
    lineHeight: 1
    letterSpacing: "-0.04em"
  title:
    fontFamily: "Adwaita Sans, system-ui, sans-serif"
    fontSize: "1.25rem"
    fontWeight: 700
  body:
    fontFamily: "Adwaita Sans, system-ui, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
  label:
    fontFamily: "Adwaita Sans, system-ui, sans-serif"
    fontSize: "0.85rem"
    fontWeight: 400
rounded:
  card: "12px"
  pill: "999px"
spacing:
  xxs: "2px"
  xs: "4px"
  sm: "10px"
  md: "14px"
  lg: "22px"
  xl: "28px"
components:
  battery-value:
    typography: "{typography.display}"
  utility-card:
    backgroundColor: "{colors.system-surface-raised}"
    textColor: "{colors.system-ink}"
    rounded: "{rounded.card}"
    padding: "16px 18px"
  battery-bar:
    backgroundColor: "{colors.system-accent}"
    rounded: "{rounded.pill}"
    height: "8px"
---

# Design System: Batería de bocina

## Overview

**Creative North Star: "El instrumento de escritorio"**

The interface behaves like a small, dependable instrument beside the speaker. It
answers one question immediately, then gets out of the way. Libadwaita supplies the
window chrome, typography, accent, and theme behavior; the product supplies the speaker
identity, the measured value, and plain-language recovery.

Density is low because the task has one primary fact. Familiar desktop controls earn
their place: a header refresh action, a system toggle, cards, and a standard status
page. The dark palette below is the observed system theme, not a hard-coded app theme.

**Key Characteristics:**

- One dominant measured value.
- Native system surfaces and semantic states.
- Speaker identity before the number.
- Text labels accompany every visual state.
- A functional progress bar, not a decorative chart.

## Colors

The utility inherits Adwaita's restrained dark palette and green system accent. The
values below record the validated render; implementation should continue using GTK
semantic colors so light and accessibility themes work.

### Primary

- **Speaker Green** (`system-accent`): progress, suggested recovery action, and the
  active state of the automatic refresh switch.

### Neutral

- **Instrument Ground** (`system-surface`): the window content surface.
- **Raised Graphite** (`system-surface-raised`): speaker and settings cards.
- **Clear Ink** (`system-ink`): percentage, device name, and state headings.
- **Secondary Ink** (`system-ink-muted`): connection details, timestamps, descriptions,
  and source information.

**The System-Theme Rule.** Never hard-code a dark background or foreground when a
Libadwaita semantic style produces the same role.

## Typography

**Display Font:** Adwaita Sans (with system UI fallback)  
**Body Font:** Adwaita Sans (with system UI fallback)

**Character:** Native, compact, and calm. The measured percentage is the only loud
typographic gesture; all supporting copy remains familiar desktop UI text.

### Hierarchy

- **Display** (700, 44pt, 1): the battery percentage only.
- **Title** (700, 1.25rem): the speaker name and error title.
- **Body** (400, 1rem): instructions, state descriptions, and settings labels.
- **Label** (400, 0.85rem): freshness, connection address, and data source.

**The One Loud Number Rule.** No supporting statistic competes with the percentage.

## Layout

The window defaults to 400 × 520. Content is constrained by an `Adw.Clamp` with a
430px maximum and 320px tightening threshold. Outer margins are 26px on the sides,
with 28px vertical rhythm. Cards use 16–18px inner padding. The reading page centers
vertically while remaining inside a scroll view for shorter displays.

The hierarchy is fixed: header action, speaker card, battery reading, gauge, settings
card, source caption. The error state replaces the reading stack with one centered
status page and a full-width retry action.

## Elevation & Depth

There are no custom shadows. Depth comes from Libadwaita tonal layering: raised cards
use the system card surface over the quieter window ground. Borders appear only where
the system theme supplies them.

**The Tonal-Depth Rule.** Use system card surfaces for grouping; do not add decorative
shadows to communicate hierarchy.

## Shapes

Cards have gently rounded native corners. The battery gauge and switch use pill
geometry. Speaker, battery, status, and window-control icons come from the system
symbolic icon set in one visual family.

## Components

### Header Refresh

- **Shape:** circular symbolic icon button supplied by the header bar.
- **Action:** immediately requests a fresh hardware reading.
- **Loading:** disabled while reading; a compact spinner occupies the opposite header
  edge.
- **Accessible name:** “Volver a leer la batería.”

### Speaker Card

- **Style:** raised system card with a symbolic speaker icon.
- **Content:** device name on the title step and “Conectada · address” on a muted label.
- **Purpose:** makes the source of the reading unambiguous.

### Battery Readout

- **Style:** battery icon plus 44pt percentage, centered.
- **Supporting text:** “Lectura directa de la bocina” or a calm low-battery warning.
- **Gauge:** 8px pill bar with the system accent and no text inside.
- **States:** icon and wording change at low and critical thresholds; the percentage is
  always exposed as text.

### Panel Battery Badge

- **Shape:** 64-unit rounded battery capsule with a separate terminal nub.
- **Content:** two- or three-digit percentage drawn into the icon itself; COSMIC does not
  render the optional Ayatana text label.
- **Color:** green above 30%, amber from 16–30%, and red at 15% or below.
- **Fallback:** a system `battery-missing` icon plus an em dash when no reading exists.
- **Accessibility:** the StatusNotifier accessible description and menu always state the
  exact percentage and device name.

### History Card

- **Style:** a raised system card containing a seven-day line graph.
- **Chart:** thin accent line, subtle percentage guide rules, no decorative fill.
- **Summary:** minimum–maximum range and sample count sit beside the title.
- **Empty state:** explains that the graph appears after several readings.

### Audio Controls

- **Controls:** native horizontal scale and symbolic mute button.
- **Feedback:** changes the active PipeWire sink immediately.
- **Disabled state:** remains disabled when no Bluetooth sink exists.

### Power Controls

- **Apagar:** destructive action requiring confirmation.
- **Encender:** offered in the disconnected state.
- **Result:** a toast reports whether the command was sent and retries the connection.

### Native COSMIC Applet

- **Panel:** native symbolic battery icon with percentage text.
- **Popup:** device, battery, seven-day trend, volume, mute, refresh, full panel, power.
- **Power safety:** disabling the speaker requires a second explicit confirmation.

### Settings Card

- **Rows:** freshness time and automatic refresh.
- **Rhythm:** 12px between rows, 16–18px padding.
- **Control:** native switch with its state also written as “Cada 60 segundos” or
  “Desactivado.”

### Error State

- **Style:** Libadwaita status page with an offline wireless icon.
- **Copy:** names the missing device or service, then gives the next recovery action.
- **Action:** a green suggested “Reintentar” button across the content measure.

## Do's and Don'ts

### Do:

- **Do** identify the speaker before showing its value.
- **Do** preserve the current color contrast when changing themes.
- **Do** pair switches, color, and icons with text.
- **Do** keep loading and failure inside the same compact window.
- **Do** show the reading source and adapter as diagnostic captions.

### Don't:

- **Don't** estimate a percentage when the device returns no battery characteristic.
- **Don't** turn the progress bar into a decorative ring or chart.
- **Don't** add playback, volume, equalizer, or firmware controls to this utility.
- **Don't** expose a raw exception as the primary error message.
- **Don't** hard-code the observed dark colors when GTK semantic styles exist.

