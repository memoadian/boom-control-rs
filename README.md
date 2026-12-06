# Batería de bocina — migración a Rust

Repositorio independiente para migrar a Rust el backend de la bocina BOOM 4 sin
modificar la instalación Python que está funcionando.

**Estado:** daemon Rust con adaptadores Linux y clientes COSMIC, GTK y terminal
conectados por IPC. Incluye instalación por usuario y reversión a Python.

## Separación del proyecto original

- Original en producción: `/home/memoadian/apps/bocina-bateria`.
- Nuevo proyecto: `/home/memoadian/apps/rust/bocina-bateria-rust`.
- El servicio `bocina-bateria.service` sigue ejecutando el código original.
- Este repositorio no pertenece al proyecto de la landing Astro.

La copia de referencia **no está aislada para su ejecución**: sus lanzadores,
daemon, applet y scripts de instalación conservan el comportamiento original y
podrían conectarse al socket de producción o modificar la instalación del usuario.
No deben ejecutarse desde esta copia. Por ahora, solo se ejecutan sus pruebas
unitarias sin hardware.

## Estructura

```text
.
├── AGENTS.md
├── Cargo.toml
├── README.md
├── crates/
│   ├── bocina-client/     # Cliente Rust del socket, usado por COSMIC
│   ├── bocina-core/       # Protocolo, batería, estado y reglas de energía
│   └── bocina-daemon/     # Servidor Unix, simulador y adaptadores Linux
├── clients/
│   ├── cosmic/           # Applet COSMIC, se compila aparte del daemon
│   └── desktop/          # Ventana GTK y CLI, sin acceso directo al hardware
├── fixtures/
│   ├── ipc/              # Ejemplos sintéticos del protocolo
│   └── logic/            # Casos de comparación con Python
└── reference/
    ├── README.md
    ├── SHA256SUMS
    └── original/          # Snapshot íntegro del código, no de los datos personales
        ├── bocina_*.py
        ├── tests/
        └── cosmic-applet-bocina/
```

La referencia incluye el backend Python, sus 67 pruebas, la documentación, las
plantillas de instalación y el applet COSMIC existente, que ya está en Rust.
Se excluyeron cachés, dependencias descargadas, binarios y datos de ejecución.

## Ejecutar el simulador

Desde la raíz del repositorio, en Linux:

```sh
cargo run --locked -p bocina-daemon -- --simulate
```

El proceso imprime la ruta de un socket privado nuevo. Los datos son ficticios
y viven en memoria. El directorio temporal se elimina al salir con `Ctrl+C`,
`SIGTERM` o el comando `shutdown`.

Para consultar el estado, pasa la ruta impresa al cliente desde otra terminal:

```sh
clients/desktop/boom-control --socket /ruta/impresa/control.sock --cli
clients/desktop/boom-control --socket /ruta/impresa/control.sock --api volume 40
clients/desktop/boom-control --socket /ruta/impresa/control.sock
```

El último comando abre la ventana GTK. Requiere GTK 4, Libadwaita, PyGObject
y su integración con Cairo (`python3-gi-cairo` en Pop!_OS). La CLI usa solo la
biblioteca estándar de Python. `--json`, `--watch N` y los comandos `status`,
`refresh`, `history`, `volume`, `mute`, `power` y `ping` usan el mismo socket.

## Applet COSMIC

```sh
cargo build --manifest-path clients/cosmic/Cargo.toml --locked
```

El applet toma el socket de `BOOM_CONTROL_SOCKET`. Su botón **Panel completo**
ejecuta el lanzador GTK `boom-control`, o el indicado en `BOOM_CONTROL_GTK`, con
la misma ruta de socket. El applet está preparado para cargarlo desde un panel
COSMIC; compilarlo no lo instala ni cambia la configuración del panel.

Sin ruta explícita, los clientes buscan
`$XDG_RUNTIME_DIR/boom-control-rs/control.sock`, donde escucha la unidad
instalada. Tanto el simulador como el piloto imprimen una ruta temporal que debe
indicarse con `--socket` o `BOOM_CONTROL_SOCKET`. Si no hay daemon disponible,
los clientes muestran el error sin consultar Bluetooth, PipeWire ni el estado en
disco por su cuenta.

El [contrato IPC](fixtures/ipc/README.md) explica qué se puede probar. Para
verificar el workspace:

```sh
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
cargo clippy --manifest-path clients/cosmic/Cargo.toml --locked -- -D warnings
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s clients/desktop/tests
```

## Comprobación de la lógica migrada

Las pruebas Rust comparan tramas CPC, resultados de carga, alertas, historial
JSONL y el temporizador con resultados generados por el código Python de
referencia. Se usan dispositivos y relojes ficticios; no se abre el Bluetooth,
el audio ni el estado de producción. Para verificar que los ejemplos corresponden
a la referencia, desde la raíz:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 fixtures/logic/generate.py | diff -u fixtures/logic/python-parity.json -
```

La lógica conserva el formato del historial y las alertas. El lector omite
líneas de historial dañadas y admite muestras antiguas sin `charging_code`.
Rust descarta porcentajes CPC superiores a 100 y no usa muestras futuras para
estimar la carga.

## Adaptadores Linux (etapa 4)

- **Bluetooth:** BlueZ por D-Bus para detectar el adaptador y consultar batería
  estándar; RFCOMM desde Rust para batería, carga y apagado CPC. Se conserva
  `sdptool` para descubrir el canal y `gatttool` para el encendido BLE de la BOOM 4
  y el respaldo GATT.
- **Audio:** `pactl` para seleccionar la salida, controlar volumen y silencio;
  `parec` para medir PCM de los monitores explícitos de salida. El daemon ignora
  monitores inválidos y deshabilita la reconexión o selección de otro destino.
  Un fallo de lectura no equivale a silencio. No se guardan muestras.
- **Sesión:** `logind` por D-Bus para inicio, desbloqueo, suspensión, reanudación,
  cierre de sesión y apagado. El apagado cancela lecturas y encendidos pendientes,
  usa un límite total de tres segundos y libera los inhibidores al terminar.
- **Datos:** historial y alertas compatibles con Python en
  `${XDG_STATE_HOME:-$HOME/.local/state}/boom-control-rs`. Esta etapa no importa ni
  modifica el historial instalado.

El modo `--hardware DIRECCIÓN_BLUETOOTH` está reservado para una prueba piloto
coordinada. Usa un socket temporal privado y se niega a abrir el hardware si el
servicio Python conserva el bloqueo `daemon.lock`. Para la prueba física se
usarán los clientes de `clients/`, evitando que los clientes instalados de
Python intervengan mientras su servicio esté pausado. La ruta habitual para
desarrollo sigue siendo `--simulate`.

Además de las pruebas aisladas, el piloto físico confirmó encendido por el
adaptador emparejado, lectura por CPC, volumen, mute y apagado. También confirmó
el apagado por silencio con una compilación temporal configurada a 12 segundos;
el código normal conserva los 900 segundos. Se comprobó que `logind` concedió
ambos inhibidores. El cierre de sesión, la suspensión y el apagado real de la PC
se verificarán durante la puesta en servicio.

## Instalación y reversión

Desde una sesión gráfica de COSMIC, como usuario y sin `sudo`:

```sh
cargo build --release --locked -p bocina-daemon
cargo build --release --locked --manifest-path clients/cosmic/Cargo.toml
/usr/bin/python3 deploy/install.py install
```

`install` toma la dirección guardada en `speaker.json`, o la indicada mediante
`--address`. Desactiva `bocina-bateria.service` y activa `boom-control.service`.
El menú y los applets conservan sus entradas de COSMIC. El daemon Rust usa
el mismo historial y estado de alertas que Python. El instalador guarda una
copia del estado y los lanzadores en
`${XDG_STATE_HOME:-$HOME/.local/state}/boom-control-rs/migration-*/`.

Para consultar el servicio y la bocina:

```sh
systemctl --user status boom-control.service
boom-control --cli
```

Para volver a la instalación anterior:

```sh
/usr/bin/python3 deploy/install.py rollback
```

La reversión detiene Rust antes de restaurar los lanzadores y el estado de
activación del servicio Python. El historial compartido conserva las lecturas
realizadas durante la migración.

## Verificación de la referencia

Desde la raíz del repositorio:

```sh
(cd reference && sha256sum --check SHA256SUMS)
(cd reference/original && PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m unittest discover -s tests -v)
```

Las pruebas requieren las dependencias Python de la aplicación original,
incluidos los módulos de D-Bus y PyGObject. No instalan ni inician el servicio.

## Ruta de migración

1. Congelar el contrato JSON/socket y agregar fixtures de compatibilidad.
2. Crear `bocina-core` y `bocina-daemon`, con simulación y datos/socket aislados.
3. Portar protocolo CPC, batería, carga, historial, alertas y temporizadores.
4. Incorporar adaptadores de Bluetooth, audio y sesión, con un único propietario
   del hardware y tiempos límite explícitos.
5. Validar el applet y GTK contra el backend Rust sin accesos de respaldo que
   creen controladores concurrentes.
6. Preparar instalación y reversión; cambiar producción únicamente con
   autorización explícita y después de las pruebas.

Se conservan el encendido al iniciar sesión, desbloquear o reanudar, el apagado al
cerrar sesión/suspender/apagar, y el apagado tras 900 segundos sin sonido real.
Los fallos de lectura no cuentan como silencio; no se usa el micrófono ni se
guardan grabaciones.

El applet COSMIC permanece separado del daemon. La ventana GTK y la CLI siguen
en Python.

## Publicación

La base de referencia está publicada en
[`memoadian/boom-control-rs`](https://github.com/memoadian/boom-control-rs).
No se han copiado historiales personales, configuración Bluetooth de ejecución
ni credenciales.

Antes de publicar, revisar la licencia del conjunto. El applet original declara
MPL-2.0 en su `Cargo.toml`; esta copia no modifica ni redefine su licencia.
