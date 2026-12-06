"""GTK/Libadwaita window for Batería de bocina."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import sys

from client import AudioState, DaemonError, Status


def _battery_icon(percentage: int) -> str:
    if percentage <= 10:
        return "battery-empty-symbolic"
    if percentage <= 30:
        return "battery-low-symbolic"
    if percentage <= 60:
        return "battery-good-symbolic"
    return "battery-full-symbolic"


def _battery_message(percentage: int) -> str:
    if percentage <= 5:
        return "Batería crítica · conecta el cargador ahora"
    if percentage <= 15:
        return "Batería baja · conviene cargarla"
    if percentage <= 30:
        return "Queda poca batería"
    return "Lectura directa de la bocina"


def run_gui(client, args) -> int:
    try:
        import gi

        gi.require_version("Adw", "1")
        gi.require_version("Gtk", "4.0")
        gi.require_foreign("cairo")
        from gi.repository import Adw, Gdk, Gio, GLib, Gtk
    except (ImportError, ValueError) as exc:
        print(
            "No se pudo iniciar la interfaz GTK. Ejecuta con --cli para usar la terminal. "
            f"Detalle: {exc}",
            file=sys.stderr,
        )
        return 1

    css_provider = Gtk.CssProvider()
    css_provider.load_from_data(
        b"""
        .battery-value {
            font-size: 44pt;
            font-weight: 700;
            letter-spacing: -0.04em;
        }

        progressbar.battery-bar > trough {
            min-height: 8px;
            border-radius: 999px;
        }

        progressbar.battery-bar > trough > progress {
            min-height: 8px;
            border-radius: 999px;
        }
        """
    )
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    class BatteryWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application) -> None:
            super().__init__(application=app)
            self.preferred_address = args.address
            self.interval = max(0, args.interval)
            self._generation = 0
            self._auto_source: int | None = None
            self._last_reading: Status | None = None
            self._closed = False
            self._busy = False
            self._executor = ThreadPoolExecutor(max_workers=1)
            self._audio = None
            self._history = []
            self._updating_audio = False
            self._volume_debounce: int | None = None

            self.set_title("Batería de bocina")
            self.set_default_size(430, 720)

            header = Gtk.HeaderBar()
            self.refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
            self.refresh_button.set_tooltip_text("Volver a leer la batería")
            self.refresh_button.set_accessible_role(Gtk.AccessibleRole.BUTTON)
            self.refresh_button.update_property(
                [Gtk.AccessibleProperty.LABEL], ["Volver a leer la batería"]
            )
            self.refresh_button.connect("clicked", lambda _button: self.refresh(force=True))
            header.pack_start(self.refresh_button)

            self.spinner = Gtk.Spinner()
            header.pack_end(self.spinner)

            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(header)

            clamp = Adw.Clamp()
            clamp.set_maximum_size(430)
            clamp.set_tightening_threshold(320)

            self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28)
            self.content_box.set_margin_top(26)
            self.content_box.set_margin_bottom(30)
            self.content_box.set_margin_start(26)
            self.content_box.set_margin_end(26)
            clamp.set_child(self.content_box)

            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroller.set_child(clamp)
            toolbar.set_content(scroller)
            self.toast_overlay = Adw.ToastOverlay()
            self.toast_overlay.set_child(toolbar)
            self.set_content(self.toast_overlay)

            self.stack = Gtk.Stack()
            self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self.stack.set_transition_duration(180)
            self.stack.set_vexpand(True)
            self.content_box.append(self.stack)

            self.reading_page = self._build_reading_page()
            self.stack.add_named(self.reading_page, "reading")

            self.loading_page = Adw.StatusPage()
            self.loading_page.set_title("Consultando la bocina")
            self.loading_page.set_description("Solicitando la lectura al daemon…")
            loading_spinner = Gtk.Spinner()
            loading_spinner.set_size_request(32, 32)
            loading_spinner.start()
            self.loading_page.set_child(loading_spinner)
            self.stack.add_named(self.loading_page, "loading")

            self.error_page = Adw.StatusPage()
            self.error_page.set_icon_name("network-wireless-offline-symbolic")
            self.error_page.set_title("No pude leer la batería")
            error_actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            self.retry_button = Gtk.Button(label="Reintentar")
            self.retry_button.add_css_class("suggested-action")
            self.retry_button.connect("clicked", lambda _button: self.refresh(force=True))
            self.power_on_error = Gtk.Button(label="Encender bocina")
            self.power_on_error.connect("clicked", lambda _button: self._power_on())
            error_actions.append(self.retry_button)
            error_actions.append(self.power_on_error)
            self.error_page.set_child(error_actions)
            self.stack.add_named(self.error_page, "error")

            self.connect("close-request", self._on_close)
            self._schedule_auto()
            self.refresh()

        def _build_reading_page(self) -> Gtk.Widget:
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
            page.set_valign(Gtk.Align.CENTER)

            device_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            device_card.add_css_class("card")
            device_card.set_margin_start(4)
            device_card.set_margin_end(4)
            device_card.set_margin_top(4)
            device_card.set_margin_bottom(4)
            inner_device = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            inner_device.set_margin_top(16)
            inner_device.set_margin_bottom(16)
            inner_device.set_margin_start(18)
            inner_device.set_margin_end(18)
            speaker_icon = Gtk.Image.new_from_icon_name("audio-speakers-symbolic")
            speaker_icon.set_pixel_size(30)
            speaker_icon.set_valign(Gtk.Align.CENTER)
            inner_device.append(speaker_icon)

            device_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            device_text.set_hexpand(True)
            self.device_name = Gtk.Label(label="Bocina")
            self.device_name.set_xalign(0)
            self.device_name.add_css_class("title-3")
            self.device_name.set_ellipsize(3)
            self.device_state = Gtk.Label(label="Conectada")
            self.device_state.set_xalign(0)
            self.device_state.add_css_class("dim-label")
            self.device_state.add_css_class("caption")
            device_text.append(self.device_name)
            device_text.append(self.device_state)
            inner_device.append(device_text)
            device_card.append(inner_device)
            page.append(device_card)

            reading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            reading_box.set_halign(Gtk.Align.CENTER)
            percent_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            percent_row.set_halign(Gtk.Align.CENTER)
            self.battery_icon = Gtk.Image.new_from_icon_name("battery-good-symbolic")
            self.battery_icon.set_pixel_size(42)
            self.battery_icon.set_valign(Gtk.Align.END)
            self.battery_icon.set_margin_bottom(15)
            percent_row.append(self.battery_icon)
            self.percentage_label = Gtk.Label(label="—")
            self.percentage_label.add_css_class("battery-value")
            self.percentage_label.update_property(
                [Gtk.AccessibleProperty.LABEL], ["Batería"]
            )
            percent_row.append(self.percentage_label)
            reading_box.append(percent_row)
            self.battery_message = Gtk.Label(label="")
            self.battery_message.add_css_class("dim-label")
            reading_box.append(self.battery_message)
            page.append(reading_box)

            self.battery_bar = Gtk.ProgressBar()
            self.battery_bar.set_show_text(False)
            self.battery_bar.add_css_class("battery-bar")
            self.battery_bar.set_accessible_role(Gtk.AccessibleRole.PROGRESS_BAR)
            page.append(self.battery_bar)

            details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            details.add_css_class("card")
            details_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            details_inner.set_margin_top(16)
            details_inner.set_margin_bottom(16)
            details_inner.set_margin_start(18)
            details_inner.set_margin_end(18)
            details.append(details_inner)

            updated_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            updated_title = Gtk.Label(label="Última lectura")
            updated_title.set_xalign(0)
            updated_title.set_hexpand(True)
            self.updated_label = Gtk.Label(label="Ahora")
            self.updated_label.set_xalign(1)
            self.updated_label.add_css_class("dim-label")
            updated_row.append(updated_title)
            updated_row.append(self.updated_label)
            details_inner.append(updated_row)

            charge_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            charge_title = Gtk.Label(label="Carga")
            charge_title.set_xalign(0)
            charge_title.set_hexpand(True)
            self.charge_label = Gtk.Label(label="Consultando…")
            self.charge_label.set_xalign(1)
            self.charge_label.add_css_class("dim-label")
            charge_row.append(charge_title)
            charge_row.append(self.charge_label)
            details_inner.append(charge_row)

            volume_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            volume_title = Gtk.Label(label="Volumen")
            volume_title.set_xalign(0)
            volume_title.set_size_request(74, -1)
            self.volume_scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL, 0, 100, 1
            )
            self.volume_scale.set_draw_value(False)
            self.volume_scale.set_hexpand(True)
            self.volume_scale.set_sensitive(False)
            self.volume_scale.connect("value-changed", self._on_volume_changed)
            self.mute_button = Gtk.Button.new_from_icon_name(
                "audio-volume-high-symbolic"
            )
            self.mute_button.set_tooltip_text("Silenciar o activar el sonido")
            self.mute_button.set_sensitive(False)
            self.mute_button.connect("clicked", lambda _button: self._toggle_mute())
            volume_row.append(volume_title)
            volume_row.append(self.volume_scale)
            volume_row.append(self.mute_button)
            details_inner.append(volume_row)

            auto_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            auto_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            auto_text.set_hexpand(True)
            auto_title = Gtk.Label(label="Actualizar automáticamente")
            auto_title.set_xalign(0)
            self.auto_subtitle = Gtk.Label(
                label=f"Cada {self.interval} segundos"
                if self.interval
                else "Desactivado"
            )
            self.auto_subtitle.set_xalign(0)
            self.auto_subtitle.add_css_class("dim-label")
            self.auto_subtitle.add_css_class("caption")
            auto_text.append(auto_title)
            auto_text.append(self.auto_subtitle)
            self.auto_switch = Gtk.Switch()
            self.auto_switch.set_active(self.interval > 0)
            self.auto_switch.set_valign(Gtk.Align.CENTER)
            self.auto_switch.connect("notify::active", self._on_auto_changed)
            auto_row.append(auto_text)
            auto_row.append(self.auto_switch)
            details_inner.append(auto_row)
            page.append(details)

            history_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            history_card.add_css_class("card")
            history_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            history_inner.set_margin_top(16)
            history_inner.set_margin_bottom(16)
            history_inner.set_margin_start(18)
            history_inner.set_margin_end(18)
            history_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            history_title = Gtk.Label(label="Historial · 7 días")
            history_title.set_xalign(0)
            history_title.set_hexpand(True)
            self.history_summary = Gtk.Label(label="Recopilando datos")
            self.history_summary.add_css_class("dim-label")
            self.history_summary.add_css_class("caption")
            history_header.append(history_title)
            history_header.append(self.history_summary)
            history_inner.append(history_header)
            self.history_area = Gtk.DrawingArea()
            self.history_area.set_content_height(128)
            self.history_area.set_draw_func(self._draw_history)
            self.history_area.update_property(
                [Gtk.AccessibleProperty.LABEL], ["Historial de batería de siete días"]
            )
            history_inner.append(self.history_area)
            history_card.append(history_inner)
            page.append(history_card)

            power_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            self.power_off_button = Gtk.Button(label="Apagar bocina")
            self.power_off_button.add_css_class("destructive-action")
            self.power_off_button.connect("clicked", lambda _button: self._click_power())
            power_row.append(self.power_off_button)
            page.append(power_row)

            self.source_label = Gtk.Label(label="")
            self.source_label.add_css_class("dim-label")
            self.source_label.add_css_class("caption")
            page.append(self.source_label)
            return page

        def _on_volume_changed(self, scale: Gtk.Scale) -> None:
            if self._updating_audio or self._audio is None:
                return
            if self._volume_debounce is not None:
                GLib.source_remove(self._volume_debounce)
            value = int(scale.get_value())
            self._volume_debounce = GLib.timeout_add(
                180, self._apply_volume, value
            )

        def _apply_volume(self, value: int) -> bool:
            self._volume_debounce = None
            if not self._closed and not self._busy:
                self._send_audio("volume", percent=value)
            return False

        def _toggle_mute(self) -> None:
            if self._audio is not None and not self._busy:
                self._send_audio("mute", value="toggle")

        def _send_audio(self, command, **parameters) -> None:
            address = self._last_reading.address if self._last_reading else self.preferred_address

            def worker() -> None:
                try:
                    response = client.request(command, address=address, timeout=args.timeout, **parameters)
                    audio = AudioState.from_reply(response.get("audio"))
                except DaemonError as exc:
                    GLib.idle_add(self._show_toast, str(exc))
                    return
                GLib.idle_add(self._apply_audio_state, audio)

            self._executor.submit(worker)

        def _apply_audio_state(self, audio: AudioState) -> bool:
            if self._closed:
                return False
            self._audio = audio
            self._updating_audio = True
            if audio.volume is not None:
                self.volume_scale.set_value(audio.volume)
            self.volume_scale.set_sensitive(audio.sink is not None)
            self.mute_button.set_sensitive(audio.sink is not None)
            self.mute_button.set_icon_name(
                "audio-volume-muted-symbolic"
                if audio.muted
                else "audio-volume-high-symbolic"
            )
            self.mute_button.set_tooltip_text(
                "Activar sonido" if audio.muted else "Silenciar"
            )
            self._updating_audio = False
            return False

        def _draw_history(
            self, _area: Gtk.DrawingArea, cr, width: int, height: int
        ) -> None:
            margin_x = 8.0
            margin_y = 10.0
            cr.set_line_width(1.0)
            for level in (25, 50, 75, 100):
                y = margin_y + (100 - level) / 100 * (height - 2 * margin_y)
                cr.set_source_rgba(0.65, 0.65, 0.65, 0.18)
                cr.move_to(margin_x, y)
                cr.line_to(width - margin_x, y)
                cr.stroke()

            if not self._history:
                cr.set_source_rgba(0.75, 0.75, 0.75, 0.75)
                cr.select_font_face("Sans", 0, 0)
                cr.set_font_size(12)
                cr.move_to(margin_x, height / 2)
                cr.show_text("La gráfica aparecerá después de varias lecturas.")
                return

            start = self._history[0].timestamp
            end = self._history[-1].timestamp
            span = max(1.0, (end - start).total_seconds())
            points = []
            for point in self._history:
                x = margin_x + (
                    (point.timestamp - start).total_seconds() / span
                ) * (width - 2 * margin_x)
                y = margin_y + (
                    (100 - point.percentage) / 100
                ) * (height - 2 * margin_y)
                points.append((x, y))

            if len(points) == 1:
                points = [(margin_x, points[0][1]), (width - margin_x, points[0][1])]

            cr.set_source_rgba(0.57, 0.81, 0.61, 1.0)
            cr.set_line_width(2.5)
            cr.move_to(*points[0])
            for x, y in points[1:]:
                cr.line_to(x, y)
            cr.stroke()

            cr.set_source_rgba(0.57, 0.81, 0.61, 1.0)
            for x, y in points[-14:]:
                cr.arc(x, y, 3.0, 0, 2 * 3.141592653589793)
                cr.fill()

        def _update_history(self, reading: Status) -> None:
            self._history = reading.history
            if self._history:
                values = [point.percentage for point in self._history]
                self.history_summary.set_text(
                    f"{min(values)}–{max(values)}% · {len(values)} muestras"
                )
            else:
                self.history_summary.set_text("Recopilando datos")
            self.history_area.queue_draw()

        def _click_power(self) -> None:
            if self._last_reading and self._last_reading.powered_on:
                self._confirm_power_off()
            else:
                self._power_on()

        def _confirm_power_off(self) -> None:
            dialog = Gtk.AlertDialog(
                message=f"¿Apagar {self._last_reading.device}?",
                detail="La reproducción Bluetooth se detendrá.",
                buttons=["Cancelar", "Apagar"],
                cancel_button=0,
                default_button=0,
            )
            dialog.choose(self, None, self._power_off_choice, self._last_reading.address)

        def _power_off_choice(self, dialog: Gtk.AlertDialog, result, address) -> None:
            try:
                if dialog.choose_finish(result) == 1:
                    self._run_power("off", address)
            except GLib.Error:
                pass

        def _power_on(self) -> None:
            address = self._last_reading.address if self._last_reading else self.preferred_address
            self._run_power("on", address)

        def _run_power(self, action: str, address: str | None) -> None:
            if self._closed or self._busy:
                return
            self._busy = True
            self.power_off_button.set_sensitive(False)
            self.power_on_error.set_sensitive(False)

            def worker() -> None:
                try:
                    client.request("power", action=action, address=address, timeout=args.timeout)
                except DaemonError as exc:
                    GLib.idle_add(self._power_finished, False, str(exc))
                    return
                GLib.idle_add(
                    self._power_finished,
                    True,
                    "Orden enviada. La conexión puede tardar unos segundos.",
                )

            self._executor.submit(worker)

        def _power_finished(self, success: bool, message: str) -> bool:
            if self._closed:
                return False
            self._busy = False
            self.power_off_button.set_sensitive(True)
            self.power_on_error.set_sensitive(True)
            self._show_toast(message)
            if success:
                GLib.timeout_add_seconds(4, self.refresh)
            return False

        def _show_toast(self, message: str) -> bool:
            if self._closed:
                return False
            toast = Adw.Toast.new(message)
            toast.set_timeout(4)
            self.toast_overlay.add_toast(toast)
            return False

        def _schedule_auto(self) -> None:
            if self._auto_source is not None:
                GLib.source_remove(self._auto_source)
                self._auto_source = None
            if self.interval and self.auto_switch.get_active():
                self._auto_source = GLib.timeout_add_seconds(
                    self.interval, self._on_auto_timeout
                )

        def _on_auto_timeout(self) -> bool:
            if self.auto_switch.get_active():
                self.refresh(force=False)
                return True
            self._auto_source = None
            return False

        def _on_auto_changed(self, switch: Gtk.Switch, _parameter: object) -> None:
            if switch.get_active():
                if self.interval <= 0:
                    self.interval = 60
                self.auto_subtitle.set_text(f"Cada {self.interval} segundos")
            else:
                self.auto_subtitle.set_text("Desactivado")
            self._schedule_auto()

        def refresh(self, *, force: bool = False) -> None:
            if self._closed or self._busy or not self.refresh_button.get_sensitive():
                return
            self._generation += 1
            generation = self._generation
            self.refresh_button.set_sensitive(False)
            self.spinner.start()
            if self._last_reading is None:
                self.stack.set_visible_child_name("loading")
            self._executor.submit(self._read_worker, generation, force)

        def _read_worker(self, generation: int, force: bool) -> None:
            try:
                reading = client.status(force=force, address=self.preferred_address, timeout=args.timeout)
            except DaemonError as exc:
                GLib.idle_add(self._apply_error, generation, str(exc))
                return
            GLib.idle_add(self._apply_reading, generation, reading)

        def _apply_error(self, generation: int, message: str) -> bool:
            if generation != self._generation:
                return False
            self._last_reading = None
            self._audio = None
            self.error_page.set_description(message)
            self.stack.set_visible_child_name("error")
            self.refresh_button.set_sensitive(True)
            self.spinner.stop()
            return False

        def _apply_reading(
            self,
            generation: int,
            reading: Status,
        ) -> bool:
            if generation != self._generation:
                return False
            self._last_reading = reading
            charging = reading.charging
            estimate = reading.minutes_to_full
            self.device_name.set_text(reading.device)
            connection = "Conectada" if reading.powered_on else "Sin salida Bluetooth"
            self.device_state.set_text(f"{connection} · {reading.address}")
            self.power_off_button.set_label("Apagar bocina" if reading.powered_on else "Encender bocina")
            if reading.powered_on:
                self.power_off_button.add_css_class("destructive-action")
            else:
                self.power_off_button.remove_css_class("destructive-action")
            self.percentage_label.set_text(f"{reading.percentage}%")
            self.percentage_label.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [f"Batería al {reading.percentage} por ciento"],
            )
            self.battery_icon.set_from_icon_name(_battery_icon(reading.percentage))
            self.battery_bar.set_fraction(reading.percentage / 100)
            self.battery_bar.update_property(
                [Gtk.AccessibleProperty.VALUE_TEXT],
                [f"{reading.percentage} por ciento"],
            )
            self.battery_message.set_text(_battery_message(reading.percentage))
            if charging is None:
                self.charge_label.set_text("No disponible")
            elif charging.is_charging and estimate is not None:
                hours, minutes = divmod(estimate, 60)
                duration = (
                    f"{hours} h {minutes} min" if hours else f"{minutes} min"
                )
                self.charge_label.set_text(f"{charging.label} · aprox. {duration}")
            elif charging.is_charging:
                self.charge_label.set_text(
                    f"{charging.label} · midiendo tiempo restante"
                )
            else:
                self.charge_label.set_text(charging.label)
            self.updated_label.set_text(reading.read_at.strftime("%H:%M"))
            self.source_label.set_text(f"Última lectura por {reading.source}")
            self._apply_audio_state(reading.audio)
            self._update_history(reading)
            self.stack.set_visible_child_name("reading")
            self.refresh_button.set_sensitive(True)
            self.spinner.stop()
            return False

        def _on_close(self, _window: Gtk.Window) -> bool:
            self._closed = True
            self._generation += 1
            if self._auto_source is not None:
                GLib.source_remove(self._auto_source)
                self._auto_source = None
            if self._volume_debounce is not None:
                GLib.source_remove(self._volume_debounce)
                self._volume_debounce = None
            app.window = None
            self._executor.shutdown(wait=False, cancel_futures=True)
            return False

    class BatteryApplication(Adw.Application):
        def __init__(self) -> None:
            socket_id = hashlib.sha256(os.fsencode(client.path)).hexdigest()[:12]
            application_id = f"io.github.memoadian.boom_control.socket{socket_id}"
            super().__init__(application_id=application_id, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
            self.window: BatteryWindow | None = None

        def do_activate(self) -> None:
            if self.window is None:
                self.window = BatteryWindow(self)
            self.window.present()

    app = BatteryApplication()
    refresh_action = Gio.SimpleAction.new("refresh", None)
    refresh_action.connect(
        "activate",
        lambda *_args: app.window.refresh(force=True) if app.window else None,
    )
    app.add_action(refresh_action)
    app.set_accels_for_action("app.refresh", ["<Control>r"])
    return app.run([sys.argv[0]])
