#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
APPLICATIONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
BINARY="$SOURCE_DIR/target/release/cosmic-applet-bocina-bateria"
PLUGIN_ID="com.github.bocina_bateria.CosmicAppletBocina"
PANEL_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/cosmic/com.system76.CosmicPanel.Panel/v1/plugins_wings"

if [[ ! -x "$BINARY" ]]; then
    echo "Primero compila el applet con: cargo build --release" >&2
    exit 1
fi

install -d "$BIN_DIR" "$APPLICATIONS_DIR"
install -m755 "$BINARY" "$BIN_DIR/cosmic-applet-bocina-bateria"
sed "s|@BINARY@|$BIN_DIR/cosmic-applet-bocina-bateria|g" \
    "$SOURCE_DIR/resources/com.github.bocina_bateria.CosmicAppletBocina.desktop.in" \
    > "$APPLICATIONS_DIR/com.github.bocina_bateria.CosmicAppletBocina.desktop"

if [[ -f "$PANEL_CONFIG" ]] && ! grep -q "$PLUGIN_ID" "$PANEL_CONFIG"; then
    cp "$PANEL_CONFIG" "$PANEL_CONFIG.bak-before-bocina"
    perl -0pi -e 's/"com\.system76\.CosmicAppletBattery"/"com.github.bocina_bateria.CosmicAppletBocina",\n    "com.system76.CosmicAppletBattery"/' \
        "$PANEL_CONFIG"
    echo "Applet añadido al panel junto a la batería del sistema."
elif grep -q "$PLUGIN_ID" "$PANEL_CONFIG" 2>/dev/null; then
    echo "El applet ya estaba añadido al panel."
else
    echo "Añade «Batería BOOM» desde Configuración de COSMIC > Panel > Applets."
fi

