# Batería de bocina — migración a Rust

Repositorio independiente para migrar a Rust el backend de la bocina BOOM 4 sin
modificar la instalación Python que está funcionando.

**Estado:** base de referencia preparada. Todavía no hay un daemon Rust nuevo,
ningún cambio de instalación ni un remoto Git configurado.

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

## Estructura inicial

```text
.
├── AGENTS.md
├── README.md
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

El repositorio se prepara localmente en la rama `main`. Añadir un remoto y hacer
push queda pendiente de elegir el destino y su visibilidad. No se han copiado
historiales personales, configuración Bluetooth de ejecución ni credenciales.

Antes de publicar, revisar la licencia del conjunto. El applet original declara
MPL-2.0 en su `Cargo.toml`; esta copia no modifica ni redefine su licencia.
