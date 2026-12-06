# Contrato IPC de referencia

El applet de COSMIC y los clientes GTK/Python usan un socket Unix. Cada conexión
envía un objeto JSON UTF-8 terminado en `\n` y recibe un objeto JSON terminado
en `\n`. Un error tiene la forma `{"ok":false,"error":"…"}`. Los mensajes de
error son para personas; su texto no forma parte del contrato.

| Comando | Campos de solicitud | Respuesta con `ok: true` |
| --- | --- | --- |
| `ping` | — | `pid` del servidor |
| `status` | `force` (opcional, por defecto `false`), `address` opcional | Estado completo |
| `refresh` | `address` opcional | Estado completo |
| `volume` | `percent` (entero o cadena decimal), `address` opcional | `audio`; el volumen se limita a 0–100 |
| `mute` | `value`: `on`, `off`, `toggle`; `address` opcional | `audio` |
| `power` | `action`: `on`, `off`; `address` opcional | `action` |
| `ensure_on`, `ensure_off` | `reason` opcional | Acuse |
| `open-window` | — | Acuse |
| `shutdown` | — | Acuse antes de salir |

`address` y `reason` pueden omitirse o ser `null`. En el estado,
`charging`, `minutes_to_full`, `audio.sink`, `audio.volume` y
`history[].charging_code` admiten `null`. Las fechas siguen la representación
ISO local que utiliza el servicio Python. `status.json` muestra la forma
completa del estado; `actions.json` recoge solicitudes y respuestas
representativas. Los valores de ambos son sintéticos.

En esta etapa, el simulador acepta solicitudes de hasta 16 KiB, usa un socket
temporal de permisos `0600` y solo admite la dirección ficticia del ejemplo.
`status` y `refresh` devuelven los datos de prueba con el estado actual de audio
y energía, sin volver a muestrear. `open-window` devuelve el acuse sin abrir GTK.
Los eventos de sesión y el temporizador de silencio no se ejecutan en el
simulador. El modo piloto usa otro socket temporal. El nuevo applet abre GTK
desde el cliente con el mismo socket, por lo que el modo piloto no ejecuta el
comando heredado `open-window`. La unidad Rust instalada escucha en
`$XDG_RUNTIME_DIR/boom-control-rs/control.sock`; la instalación Python conserva
su propio socket para la reversión.
