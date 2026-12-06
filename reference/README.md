# Referencia del proyecto original

Snapshot obtenido el **2026-12-06** desde
`/home/memoadian/apps/bocina-bateria`, después de reparar y validar la
automatización de sesión y el temporizador de silencio.

Se copiaron **34 archivos**, verificados byte a byte mediante SHA-256:

- Código Python, scripts y plantillas.
- Las 67 pruebas unitarias existentes.
- Documentación `BOCINA_*`.
- Código, recursos, manifiesto y lockfile del applet COSMIC.

No se copiaron `target/`, `.cargo-home/`, `__pycache__/`, dependencias descargadas,
archivos de estado del usuario, historial de batería ni configuración instalada.
Las direcciones Bluetooth presentes en el código y las pruebas se conservan como
parte del snapshot; no son credenciales.

`SHA256SUMS` usa rutas relativas a esta carpeta. Para verificar:

```sh
sha256sum --check SHA256SUMS
```

La referencia conserva el formato original, incluidos espacios y líneas finales.
`.gitattributes` evita normalizar sus finales de línea o exigirle una limpieza de
formato que cambiaría sus hashes. Los archivos nuevos de la migración no tienen
esa excepción.

Esta carpeta es una referencia de compatibilidad, no una segunda instalación.
No ejecutar `original/instalar.sh`, el instalador del applet, sus lanzadores ni
sus procesos de hardware. La futura implementación Rust vivirá fuera de
`reference/`.
