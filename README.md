# ViceClips Studio — Clipeador Automático Gratis (9:16 • 1080×1920)

Software gratuito y de código abierto (licencia **MIT**) creado por **srs71** para convertir directos, repeticiones (VODs) y clips de **Kick, Twitch, TikTok o archivos locales** en **Shorts, Reels y TikToks `1080×1920`** listos para publicar.

> **100% gratis para todo el mundo:** sin marcas de agua obligatorias ni muros de pago. Puedes usarlo en tu propio PC **con doble clic (sin saber programar)** o montarlo en tu servidor con Docker.

---

## Instalación Súper Fácil en tu PC (Sin saber programar)

### Opción 1: Windows (1 clic)
1. Pulsa el botón verde **Code → Download ZIP** en [github.com/SRSONIC71/clipper](https://github.com/SRSONIC71/clipper) y descomprímelo.
2. Haz doble clic en **`start_studio.bat`**.
3. Él solo prepara Python, crea `.venv`, instala todo lo necesario la primera vez y te abre **ViceClips Studio** en el navegador (`http://127.0.0.1:8765`). En tu PC **no hay límite de 1 GB**.

### Opción 2: Mac / Linux (1 comando)
```bash
git clone https://github.com/SRSONIC71/clipper.git
cd clipper
chmod +x start_studio.sh && ./start_studio.sh
```

### Opción 3: Servidor / Docker
```bash
cp .env.example .env   # Ajusta APP_DOMAIN si usas dominio propio
docker compose up -d --build
```

---

## Funciones Principales

- **Clipeado en Vivo de Directos en Kick:** pega `https://kick.com/<canal>` mientras sigue en emisión (o pulsa `🔴 En Directo Ahora (Kick)`) para analizar lo emitido hasta ese segundo y sacar los momentos con más hype sin esperar a que cierre el stream.
- **Encuadre Inteligente 9:16 (`1080×1920`):**
  - Detección real de webcam en esquina (`streamer_cam`: cámara abajo + gameplay arriba) sin falsos positivos en clips IRL.
  - **`blur_fit` (`Entero Sin Recorte`):** conserva el 100% del ancho cuando el clip ya trae subtítulos incrustados o bordes importantes, sin taparlos ni recortarlos.
  - **`crop_fill`** automático para primeros planos IRL centrados o vídeos que ya vienen en vertical.
- **Subtítulos IA Inteligentes + Detección de Música:**
  - Detecta subtítulos ya quemados en el vídeo para no duplicarlos.
  - Análisis espectral **música vs voz** (`analyze_audio_profile`): detecta canciones y música continua para no inventar letras falsas encima y aislar la voz en Whisper.
- **Editor Multipista NLE:** línea de tiempo interactiva con 5 pistas (**Título**, **Cámara**, **Video**, **Subtítulos**, **Música**), zonas seguras TikTok/Reels/Shorts y renderizado H.264 compatible con todos los dispositivos.

## Privacidad

- Al desplegar en modo público (`PUBLIC_SESSIONS=1`), cada persona navega en su sesión aislada y `.env` / `workspace_data/` están excluidos en `.gitignore`.

## Licencia

Distribuido bajo licencia **MIT** ([LICENSE](LICENSE)) — libre para usar, modificar y compartir gratis para todos.
