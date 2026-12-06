# Batería de bocina — migración a Rust

Repositorio independiente para migrar a Rust el backend de la bocina BOOM 4 sin
modificar la instalación Python que está funcionando.

**Estado:** lógica principal portada a Rust y comprobada contra Python. El daemon
Rust sigue en modo simulación; el servicio instalado sigue en Python.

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
│   └── bocina-daemon/     # Servidor Unix y simulación en memoria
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

El límite de tres segundos para apagar, la prioridad sobre lecturas de batería
y el temporizador de 900 segundos se prueban con un reloj suministrado por el
test. La cancelación efectiva de I/O, los inhibidores de `logind` y las muestras
de audio reales se conectarán en la etapa 4.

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
