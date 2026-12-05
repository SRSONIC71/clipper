# ViceClips Studio — Clipeador Automático Gratis (9:16 • 1080×1920)

Software gratuito y de código abierto (licencia **MIT**) para convertir directos, repeticiones (VODs) y clips de **Kick, Twitch, TikTok o archivos locales** en **Shorts, Reels y TikToks `1080×1920`** listos para publicar.

> **100% gratis para todo el mundo:** creado por **srs71**, sin marcas de agua obligatorias ni muros de pago. Puedes usarlo en modo web multiusuario o correrlo gratis en tu propio PC.

## Funciones Principales

- **Clipeado en Vivo de Directos en Kick:** pega `https://kick.com/<canal>` mientras sigue en emisión (o búscalo en `🔴 En Directo Ahora (Kick)`) para detectar los picos más virales sin esperar a que cierre el stream.
- **Encuadre Inteligente 9:16 (`1080×1920`):**
  - Detección real de webcam en esquina (`streamer_cam`: cámara abajo + gameplay arriba) sin falsos positivos en clips IRL.
  - **`blur_fit` (Entero Sin Recorte):** conserva el 100% del ancho cuando el clip ya trae subtítulos propios incrustados, sin taparlos ni cortarlos.
  - **`crop_fill`** automático para primeros planos IRL centrados o vídeos ya verticales.
- **Subtítulos IA Precisos y Anti-Ruido:**
  - Detección automática de subtítulos ya quemados en el vídeo para no duplicarlos.
  - Análisis espectral **música vs habla** (`analyze_audio_profile`) para evitar letras falsas encima de canciones y aislar la voz en Whisper.
- **Editor Multipista NLE:** línea de tiempo interactiva con 5 pistas (**Título**, **Cámara**, **Video**, **Subtítulos**, **Música**), zonas seguras TikTok/Reels/Shorts y renderizado H.264 compatible con todos los dispositivos.

## Cómo Ejecutarlo en tu PC (Gratis, Windows / Linux / Mac)

```bash
pip install -r requirements.txt
uvicorn backend.app:app --host 127.0.0.1 --port 8765
```

En Windows también puedes abrir `start_studio.bat`. Requiere `FFmpeg` en el sistema (`imageio-ffmpeg` lo incluye como respaldo).

## Despliegue en Servidor / Docker

```bash
docker compose up -d --build
```

- Activa `PUBLIC_SESSIONS=1` en entorno para aislar sesiones por usuario con cuota y limpieza automática de archivos temporales.
- No subas nunca credenciales privadas (`.env` y `workspace_data/` están excluidos en `.gitignore`).

## Licencia

Distribuido bajo licencia **MIT** ([LICENSE](LICENSE)) — libre para usar, estudiar y compartir gratis para todos.
