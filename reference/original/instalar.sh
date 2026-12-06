#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
APPLICATIONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
DISABLED_AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart-disabled"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
LEGACY_SERVICE="bocina-bateria-session.service"
CENTRAL_SERVICE="bocina-bateria.service"

install -d "$BIN_DIR" "$APPLICATIONS_DIR" "$SYSTEMD_USER_DIR"
launcher_tmp="$(mktemp "$BIN_DIR/.bateria-bocina.XXXXXX")"
sed "s|@SOURCE@|$SOURCE_DIR|g" \
    "$SOURCE_DIR/bateria-bocina-launcher.in" \
    > "$launcher_tmp"
chmod 0755 "$launcher_tmp"
mv -f "$launcher_tmp" "$BIN_DIR/bateria-bocina"
sed "s|@SOURCE@|$SOURCE_DIR|g" \
    "$SOURCE_DIR/bocina-bateria.desktop.in" \
    > "$APPLICATIONS_DIR/bocina-bateria.desktop"
sed "s|@SOURCE@|$SOURCE_DIR|g" \
    "$SOURCE_DIR/bocina-bateria.service.in" \
    > "$SYSTEMD_USER_DIR/$CENTRAL_SERVICE"

if [[ -f "$AUTOSTART_DIR/bocina-bateria.desktop" ]]; then
    install -d "$DISABLED_AUTOSTART_DIR"
    mv "$AUTOSTART_DIR/bocina-bateria.desktop" \
        "$DISABLED_AUTOSTART_DIR/bocina-bateria.desktop"
fi

if [[ -x "$SOURCE_DIR/cosmic-applet-bocina/target/release/cosmic-applet-bocina-bateria" ]]; then
    "$SOURCE_DIR/cosmic-applet-bocina/instalar.sh"
fi

if systemctl --user cat "$LEGACY_SERVICE" >/dev/null 2>&1; then
    systemctl --user disable --now "$LEGACY_SERVICE" || true
    rm -f "$SYSTEMD_USER_DIR/$LEGACY_SERVICE"
fi

systemctl --user daemon-reload
# Also remove the old cosmic-session.target.wants link: COSMIC is ordered
# before graphical-session.target, so enabling in both targets creates a cycle.
systemctl --user reenable bocina-bateria.service
systemctl --user restart bocina-bateria.service

echo "Instalado."
echo "Abre «Batería de bocina» desde el menú de aplicaciones."
echo "También puedes ejecutar: bateria-bocina"
echo "El applet nativo se inicia automáticamente al estar añadido al panel de COSMIC."
echo "El daemon central de batería, audio y sesión quedó activo."
