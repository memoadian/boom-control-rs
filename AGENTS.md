# Alcance

Este es el repositorio de Batería de bocina en Rust. La instalación usa
`boom-control.service`. El proyecto Python original en
`/home/memoadian/apps/bocina-bateria` se conserva para la reversión.

## Separación obligatoria

- No editar, mover ni instalar sobre el proyecto original como parte de esta
  migración sin autorización explícita.
- No cambiar ni reiniciar los servicios instalados, los lanzadores de
  `~/.local/bin`, el applet o la configuración de COSMIC fuera de una
  intervención autorizada. Para el cambio de backend y la reversión se usa
  `deploy/install.py`.
- `reference/original/` es un snapshot de referencia. No modificarlo para
  desarrollar el backend nuevo. Una actualización del snapshot debe ser
  explícita y regenerar `reference/SHA256SUMS`.
- No ejecutar los instaladores, lanzadores, daemon o applet de la referencia:
  todavía apuntan a los recursos habituales de producción.
- No ejecutar dos propietarios del hardware. Las pruebas iniciales deben usar
  simulación, socket privado separado y datos temporales. El servicio instalado
  comparte historial y alertas con el backend de reversión.
- Coordinar cualquier prueba física de Bluetooth, cierre de sesión, suspensión
  o apagado con el usuario antes de ejecutarla.
- No configurar un remoto ni publicar sin conocer el destino autorizado.

## Arquitectura prevista

- `bocina-core`: tipos de dominio/IPC y lógica comprobable sin hardware.
- `bocina-daemon`: runtime, adaptadores y propiedad exclusiva del hardware.
- El applet COSMIC permanece separado y no debe ser una dependencia del daemon.
- Mantener compatible el JSON por línea y los formatos de estado existentes.
- Usar las 67 pruebas Python como base de comportamiento y agregar pruebas
  equivalentes Rust, fixtures y simulación antes de sustituir producción.
- No introducir cambios de UI ni migrar GTK durante el primer hito.

## Comportamiento que debe conservarse

- Encendido al iniciar sesión, desbloquear y reanudar.
- Apagado al cerrar sesión, suspender y apagar.
- Apagado tras 900 segundos sin sonido real de las salidas de la PC:
  un flujo `RUNNING` puede estar enviando silencio.
- No usar el micrófono ni guardar audio. Un error de lectura no es silencio.
- Prioridad del apagado sobre lecturas lentas de batería y liberación de los
  inhibidores incluso ante errores.
- Presupuesto total CPC de apagado de tres segundos y ausencia del ciclo
  `cosmic-session.target` / `graphical-session.target` corregido en la referencia.
- No perder historial ni duplicar notificaciones al migrar.

## Comprobaciones iniciales

```sh
(cd reference && sha256sum --check SHA256SUMS)
(cd reference/original && PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m unittest discover -s tests -v)
```

Cuando exista el workspace Rust, agregar `cargo fmt --check`, `cargo clippy` y
`cargo test`. No iniciar una compilación del applet de referencia ni instalar
dependencias del sistema solo para preparar el repositorio.
