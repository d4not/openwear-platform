# OpenWear

Plataforma abierta para wearables con ESP32. El reloj captura voz, toques y sensores; el servidor decide qué hacer y muestra la respuesta en el reloj y en una tablet.

![Demo de OpenWear](docs/demo.jpg)

## Probarlo

Solo necesitas [Python 3.10 o superior](https://www.python.org/downloads/). No hacen falta reloj, tablet ni claves de IA.

1. [Descarga el proyecto](https://github.com/d4not/openwear-platform/archive/refs/heads/main.zip) y descomprímelo.
2. Arráncalo:
   - **Windows:** doble clic en `start.bat`.
   - **Mac o Linux:** abre una terminal en la carpeta y ejecuta `sh start.sh`.
3. Se abre <http://localhost:9090/demo> en tu navegador.

La primera vez instala lo necesario y puede tardar unos minutos. Para cerrarlo, presiona `Ctrl+C` en la ventana.

### Qué probar

1. En la pantalla de la tablet, haz clic para activar el sonido.
2. Pulsa **Saludar**, **Hora** o **Pasos**, o escribe un mensaje: responden el reloj y la tablet.
3. Pulsa **Caminar 500 pasos** y vuelve a preguntar por tus pasos.
4. Envía un aviso de restaurante y acéptalo en el reloj.
5. Abre el panel para ver los dispositivos y el registro en vivo.

¿Algo falló? [Abre un reporte](https://github.com/d4not/openwear-platform/issues/new) con lo que hiciste, lo que esperabas y el texto de la ventana.

## Respuestas con IA

Sin claves, EVA da respuestas de demostración. Para usar IA, abre el [panel](http://localhost:9090), entra a **Settings** y guarda una clave de Anthropic, OpenAI o DeepSeek. Se guarda en `openwear-server/.env`, que no se sube a Git. El proveedor te cobra el uso.

Para reconocer voz y generar audio hace falta la clave de OpenAI.

## Usar un reloj o una tablet

Por defecto, el servidor solo acepta conexiones de tu computadora. Las opciones están en `openwear-server/.env.example`; cópialo como `.env` para cambiarlas.

- **Tablet:** pon `OPENWEAR_HOST=0.0.0.0` y abre `http://IP-DE-TU-COMPUTADORA:9090/display`, o usa la app de `openwear-tablet/`.
- **Reloj:** copia `src/secrets.example.h` como `src/secrets.h`, complétalo y graba el firmware con [PlatformIO](https://platformio.org/). El reloj se conecta por HTTPS (puerto 443), así que necesitas un proxy como Tailscale Serve hacia el puerto 9090.

## Seguridad

- El panel no tiene contraseña. Solo abre en la computadora donde corre el servidor, salvo que pongas `OPENWEAR_REMOTE_ADMIN=1`.
- Las conexiones del reloj y la tablet tampoco piden contraseña: quien alcance el servidor puede usarlas y gastar tus claves de IA. No lo publiques en internet.
- `OPENWEAR_SHARE_WIFI=1` envía tus redes WiFi, con contraseña, a cualquier reloj que se conecte.

## Carpetas

| Carpeta | Contenido |
| --- | --- |
| `openwear-server/` | Servidor en Python: IA, plugins, panel y demo |
| `src/` | Firmware del reloj |
| `openwear-tablet/` | App de Android |
| `server/` | Servidor anterior en Node.js; ya no se usa |
