# Batería de bocina — migración a Rust

Repositorio independiente para migrar a Rust el backend de la bocina BOOM 4 sin
modificar la instalación Python que está funcionando.

**Estado:** daemon Rust con simulación y adaptadores Linux para la prueba piloto.
El servicio instalado sigue en Python. Los adaptadores Rust aún no se han
probado físicamente con la bocina.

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
│   ├── bocina-core/       # Protocolo, batería, estado y reglas de energía
│   └── bocina-daemon/     # Servidor Unix, simulador y adaptadores Linux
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

Para consultar el estado, pasa esa ruta al siguiente ejemplo desde otra terminal:

```sh
python3 - /ruta/impresa/control.sock <<'PY'
import socket
import sys

with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(5)
    client.connect(sys.argv[1])
    client.sendall(b'{"command":"status"}\n')
    with client.makefile("r", encoding="utf-8") as response:
        print(response.readline(), end="")
PY
```

El [contrato IPC](fixtures/ipc/README.md) explica qué se puede probar. Para
verificar el workspace:

```sh
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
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
servicio Python conserva el bloqueo `daemon.lock`. Antes de una prueba física
también hay que evitar los accesos directos de los clientes antiguos: su
integración con el daemon Rust corresponde a la etapa 5. No hay unidad de
systemd nueva. La ruta habitual para desarrollo sigue siendo `--simulate`.

Las pruebas comprueban CPC sobre un transporte en memoria, la selección del
dispositivo y de los monitores, la cancelación de operaciones, el bloqueo
exclusivo y el estado temporal. Las pruebas con la bocina y la sesión reales
quedan pendientes de coordinación.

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

El applet COSMIC permanece separado del daemon. La ventana GTK puede seguir en
Python durante la primera etapa.

## Publicación

La base de referencia está publicada en
[`memoadian/boom-control-rs`](https://github.com/memoadian/boom-control-rs).
No se han copiado historiales personales, configuración Bluetooth de ejecución
ni credenciales.

Antes de publicar, revisar la licencia del conjunto. El applet original declara
MPL-2.0 en su `Cargo.toml`; esta copia no modifica ni redefine su licencia.
