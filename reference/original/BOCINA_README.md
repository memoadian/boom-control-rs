# Batería de bocina

Utilidad local para Linux que muestra el porcentaje real de batería de una bocina
Bluetooth. En este equipo se comprobó con una **Ultimate Ears BOOM 4**: devolvió 79 %
mediante el característico estándar GATT `0x2A19`, sin abrir la app del teléfono y sin
interrumpir el audio.

El código de esta utilidad vive ahora en la raíz del repositorio. La landing Astro
conserva sus archivos originales; la documentación de la bocina usa el prefijo
`BOCINA_` y sus capturas viven en `.impeccable-bocina/`.

La versión de escritorio incluye una ventana y un applet nativo para COSMIC. El applet
muestra la batería en el panel, abre un popup con historial, volumen y energía, y se
inicia automáticamente porque forma parte del propio panel.

Funciones actuales:

- Historial local de siete días, con muestras cada cinco minutos.
- Avisos al bajar del 30 %, 15 % y 5 %, sin repetirlos hasta que la batería se recupere.
- Estado de carga de la BOOM 4 mediante CPC: sin carga, carga lenta, carga rápida,
  completa o error.
- Estimación de tiempo restante cuando hay carga y una tendencia positiva consistente
  durante al menos 15 minutos. El tiempo no se inventa si aún no hay suficiente señal.
- Control de volumen y silencio de la salida Bluetooth mediante PipeWire.
- Encendido remoto y apagado con confirmación. La BOOM 4 usa primero su protocolo CPC
  y conserva el comando BLE heredado como alternativa.
- Ventana GTK con gráfica, controles y diagnóstico del adaptador.
- Automatización de sesión:
  - Al desbloquear COSMIC comprueba la salida de audio y enciende la BOOM si hace falta.
  - Al iniciar sesión o reanudar tras suspensión vuelve a comprobarla.
   - Antes de cerrar sesión, suspender o apagar el equipo envía la orden de apagado.
   - Tras 15 minutos sin sonido real en las salidas de la PC, apaga la bocina.
     Los flujos silenciosos no reinician el temporizador. El detector solo mide
     niveles de salida en memoria: no usa el micrófono ni guarda grabaciones.
  - Inhibidores temporales de `logind` reservan hasta cinco segundos para completar
    el apagado; si la bocina no responde, el sistema continúa normalmente.

## Requisitos

- Linux con BlueZ.
- Python 3.10 o posterior, GTK 4 y Libadwaita para la ventana.
- `gir1.2-ayatanaappindicator3-0.1` y GTK 3 solo si se usa el indicador heredado
  `--tray`; el applet nativo no los necesita.
- Rust y las bibliotecas de desarrollo de Wayland solo son necesarias para recompilar
  el applet nativo. El binario ya compilado no las requiere en ejecución.
- `pactl`, `parec` y `gatttool` para detectar audio, medir silencio y leer GATT. En Pop!_OS ya
  estaban disponibles con la pila de audio y `bluez`.

No necesita `sudo`, una cuenta, telemetría ni dependencias de Python adicionales.

## Uso

Abrir la ventana:

```sh
./bateria-bocina
```

Iniciar el antiguo indicador de bandeja (opcional):

```sh
./bateria-bocina --tray
```

Leer una vez en la terminal:

```sh
./bateria-bocina --cli
```

Obtener JSON para un script:

```sh
./bateria-bocina --json
```

Actualizar cada cinco segundos en la terminal:

```sh
./bateria-bocina --cli --watch 5
```

Si hay varias bocinas conectadas, indica la dirección:

```sh
./bateria-bocina --address 10:94:97:42:CB:2E
```

## Instalación opcional

Para añadir el comando a `~/.local/bin`, la aplicación al menú y el applet nativo:

```sh
./instalar.sh
```

El instalador crea un lanzador en `~/.local/bin`, la entrada del menú y registra el
applet nativo. El código sigue en esta carpeta.

El applet se añade desde **Configuración de COSMIC → Panel → Applets** como
«Batería BOOM». Si ya está añadido, COSMIC lo inicia automáticamente en cada sesión.

### Automatización de energía

El instalador activa `bocina-bateria.service` como daemon único de usuario. Mantiene
el estado compartido en un socket local, atiende al applet y a GTK, y escucha los
eventos de `logind`:

```sh
systemctl --user status bocina-bateria.service
journalctl --user -u bocina-bateria.service
```

La unidad se habilita en `graphical-session.target`, después de
`cosmic-session.target` y de PipeWire. No debe habilitarse también en
`cosmic-session.target`: eso crea un ciclo de arranque con el orden de COSMIC.
Al detenerse el servicio envía el apagado incluso si PipeWire ya no publica la
salida Bluetooth.

El temporizador de 15 minutos se reinicia al detectar sonido o al reconectar la
bocina. Si falla la lectura de audio, no se interpreta como silencio; si falla una
orden de apagado por inactividad, vuelve a intentarla un minuto después. No se
enciende automáticamente al volver a reproducir audio: conserva el encendido al
iniciar sesión, desbloquear o reanudar, además del control manual.

Las lecturas de batería se ejecutan en un proceso auxiliar controlado por el
daemon y cancelable. Las órdenes de energía tienen prioridad y cancelan una
lectura lenta, incluidos sus procesos GATT/SDP. El apagado CPC comparte un
presupuesto de tres segundos entre descubrimiento, conexión y órdenes, para no
consumir más que el retardo de `logind`.

Pruebas manuales:

```sh
./bocina_session.py --status
./bocina_session.py --once-on
./bocina_session.py --once-off
```

Para desactivar la automatización:

```sh
systemctl --user disable --now bocina-bateria.service
```

El socket privado se encuentra en
`$XDG_RUNTIME_DIR/bocina-bateria/control.sock`. El applet, la ventana GTK y la CLI leen
de ahí; solo el daemon abre CPC, GATT o PipeWire para una lectura nueva. La primera
lectura puede tardar varios segundos, mientras que las siguientes salen de la caché
compartida en aproximadamente 1 ms.

Para recompilar el applet después de cambiar su código:

```sh
cd cosmic-applet-bocina
cargo build --release
./instalar.sh
```

## Cómo funciona

1. El daemon central detecta la salida Bluetooth activa mediante PipeWire y BlueZ.
2. Lee porcentaje y estado de carga por CPC; GATT `0x2A19` y BlueZ Battery1 son respaldos.
3. Guarda una muestra cada cinco minutos para el historial de siete días.
4. Envía notificaciones al cruzar 30 %, 15 % y 5 %.
5. El applet, GTK y la CLI consultan el mismo estado por el socket local.
6. Los eventos de bloqueo, suspensión y apagado entran por el mismo daemon.

## Limitaciones

- Solo aparece un porcentaje si la bocina lo publica. Algunos modelos solo muestran una
  luz o exponen la batería mediante un protocolo privado de su app.
- `gatttool` viene de BlueZ y está marcado como herramienta heredada; si una distribución
  futura lo elimina, habrá que migrar esa lectura a BlueZ GATT por D-Bus o a una biblioteca
  BLE.
- El applet nativo usa `libcosmic` y está compilado contra la API de COSMIC instalada.
- El encendido/apagado remoto es experimental en la BOOM 4. El apagado usa el protocolo
  de control CPC cuando está conectada y recurre al GATT heredado como alternativa.
  Para encender de forma remota, la bocina debe estar en espera con activación remota.
- La lectura representa la bocina conectada; no inventa una estimación cuando no hay
  respuesta.
