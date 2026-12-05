import json
import re
import urllib.request
from typing import Any, Dict, List, Optional


def _clean_text(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "")).strip()


def _extract_short_headline(title: str) -> str:
    """Create a punchy 3-5 word uppercase thumbnail headline."""
    no_emoji = re.sub(r"[^\w\sÁÉÍÓÚáéíóúÑñ!¿?]+", " ", title)
    no_emoji = re.sub(r"\s+", " ", no_emoji).strip()
    words = [w for w in no_emoji.split() if w.lower() not in {"el", "la", "los", "las", "en", "de", "y", "al"}]
    if not words:
        return "MOMENTAZO GTA 6"
    return " ".join(words[:5]).upper()


def _generate_with_gemini(
    api_key: str,
    streamer_name: str,
    dialogue: str,
    video_title: str,
) -> Dict[str, Any]:
    prompt = (
        f"Eres experto en títulos virales de YouTube Shorts, TikTok y Reels de GTA 6.\n"
        f"Streamer: {streamer_name or 'Streamer'}\n"
        f"Video original: {video_title}\n"
        f"Lo que dice en el clip: \"{dialogue[:500]}\"\n\n"
        f"Devuelve SOLO JSON válido con:\n"
        f'- "title": título atractivo y natural en español (máx 72 caracteres, ej: "¡Vegetta777 forcejea con la policía en GTA 6! 🚨")\n'
        f'- "thumb_headline": texto corto para miniatura (3 a 5 palabras en MAYÚSCULAS)\n'
        f'- "description": descripción atractiva de 2 líneas + hashtags relevantes (#GTA6 #GTAVI #Shorts ...)\n'
        f'- "hashtags": cadena de hashtags\n'
    )
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6},
    }).encode("utf-8")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    raw = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(raw)
    if isinstance(parsed, dict) and parsed.get("title"):
        return parsed
    raise ValueError("Respuesta vacía de Gemini")


def generate_smart_clip_metadata(
    streamer_name: str = "",
    subtitles: Optional[List[Dict[str, Any]]] = None,
    video_title: str = "GTA 6",
    source_url: str = "",
    gemini_api_key: str = "",
    clip_index: int = 1,
    title_style: str = "viral",
    is_gta6: bool = False,
) -> Dict[str, Any]:
    """Generate natural viral Spanish title, thumbnail headline, description, and hashtags from clip dialogue."""
    style = (title_style or "viral").strip().lower()
    subs = subtitles or []
    dialogue = _clean_text(" ".join(str(s.get("text", "")) for s in subs))
    low = dialogue.lower()
    title_low = (video_title or "").lower()
    who = _clean_text(streamer_name) or "Este streamer"
    short_who = "Vegetta" if "vegetta" in who.lower() else who.split()[0].replace("_RL", "")
    tag_who = re.sub(r"[^A-Za-z0-9]", "", who)

    if gemini_api_key and dialogue:
        try:
            ai = _generate_with_gemini(gemini_api_key, who, dialogue, video_title)
            title = _clean_text(ai.get("title", ""))[:90]
            headline = _clean_text(ai.get("thumb_headline", "")) or _extract_short_headline(title)
            tags = _clean_text(ai.get("hashtags", "")) or f"#GTA6 #GTAVI #{tag_who} #Shorts #ViceCity"
            desc = str(ai.get("description", "")).strip() or f"{title}\n\n{tags}"
            return {
                "title": title,
                "thumb_headline": headline.upper(),
                "description": desc,
                "hashtags": tags,
                "quote": dialogue[:160],
            }
        except Exception:
            pass

    # Score against actual clip dialogue FIRST so clip 1 & clip 2 get distinct, accurate titles
    topics = [
        (
            sum(2 for k in ("big foot", "bigfoot", "pies grandes", "caimán", "caiman", "monstruo") if k in low)
            + (1 if ("big foot" in title_low or "bigfoot" in title_low) and clip_index == 1 else 0),
            f"¡{short_who} ENCUENTRA a BIG FOOT en el nuevo GTA 6! 👣😱",
            "¡ENCUENTRA A BIG FOOT!",
            f"{who} se topa cara a cara con el misterio de Big Foot recorriendo el mapa del nuevo GTA 6.",
        ),
        (
            sum(2 for k in ("puños", "a puño", "derriba", "pelea", "piña", "tumba", "golpe") if k in low),
            f"¡{short_who} se pelea a PUÑOS en GTA 6 y lo DERRIBAN! 💥😂",
            "PELEA A PUÑOS GTA 6",
            f"{who} intenta resolverlo a golpes en GTA 6 y termina en una escena épica.",
        ),
        (
            sum(2 for k in ("online", "multijugador") if k in low),
            f"¡{short_who} revela lo que piensa de GTA 6 ONLINE! 🎮🔥",
            "¿JUGARÁ GTA 6 ONLINE?",
            f"{who} cuenta sus planes reales sobre GTA 6 Online y qué espera del multijugador.",
        ),
        (
            sum(2 for k in ("comunicado", "no voy a jugar", "porqué no", "no jugaré", "retraso") if k in f"{low} {title_low if clip_index == 1 else ''}"),
            f"¿Por qué {short_who} da ESTE comunicado sobre GTA 6? 🤔💬",
            "COMUNICADO DE GTA 6",
            f"{who} explica sin filtros sus motivos y lo que opina sobre jugar GTA 6.",
        ),
        (
            sum(2 for k in ("casa", "reformar", "comprar", "mansión", "mansion", "piso", "hous") if k in low),
            f"¡{short_who} descubre cómo REFORMAR CASAS en GTA 6! 🏠🔥",
            "CASAS EN GTA 6",
            f"{who} explora las propiedades y personalización de casas dentro del nuevo GTA 6.",
        ),
        (
            sum(2 for k in ("forceje", "policía", "policia", "esposa", "arrest", "patrulla", "sirena") if k in low),
            f"¡{short_who} forcejea con la POLICÍA en el nuevo GTA 6! 🚨",
            "FORCEJEA CON LA POLICÍA",
            f"{who} se mete en problemas con la policía en Vice City y descubre las físicas reales de GTA 6.",
        ),
        (
            sum(2 for k in ("conduciendo", "coche", "carro", "cámara", "camara", "choc", "volante", "puente", "atropell") if k in low),
            f"¡{short_who} casi CHOCA por mirar la cámara en GTA 6! 🚗😂",
            "CASI CHOCA EN GTA 6",
            f"Al volante en GTA 6 y {who} se distrae mirando la cámara en pleno tráfico de Vice City.",
        ),
        (
            sum(2 for k in ("dispar", "arma", "tirote", "pistola", "escopeta", "bala", "rifle") if k in low),
            f"¡Tiroteo BRUTAL de {short_who} con las armas de GTA 6! 💥🔥",
            "TIROTEO EN GTA 6",
            f"{who} pone a prueba el combate y las armas del nuevo Grand Theft Auto VI.",
        ),
        (
            sum(2 for k in ("dinero", "banco", "robo", "atrac", "plata", "botín") if k in low),
            f"¡El primer ATRACO de {short_who} en el nuevo GTA 6! 💰🔥",
            "PRIMER ATRACO GTA 6",
            f"Así planea y ejecuta {who} su primer golpe en Vice City dentro de GTA 6.",
        ),
        (
            sum(2 for k in ("mapa", "vice city", "playa", "leonida", "gráfico", "grafic", "increíble", "alucina", "locura") if k in low),
            f"¡{short_who} ALUCINA con los detalles del nuevo GTA 6! 🤯🌴",
            "ALUCINA CON GTA 6",
            f"{who} recorre Vice City sorprendido por el nivel de detalle y realismo de GTA 6.",
        ),
    ]
    best_topic = max(topics, key=lambda item: item[0]) if is_gta6 else (0, "", "", "")

    if is_gta6 and best_topic[0] >= 2:
        _, title, headline, hook_desc = best_topic
    else:
        templates_by_style = {
            "gracioso": [
                (f"POV: lo más RANDOM de {short_who} hoy 😂💀", "MOMENTO RANDOM"),
                (f"{short_who} no se esperaba ESTO ni en broma 😭😂", "NO SE LO ESPERABA"),
                (f"Momentos que superan la ficción con {short_who} 💀🔥", "QUÉ RISA EN DIRECTO"),
                (f"Cuando {short_who} pierde el control en vivo 😂🎮", "SE DESCONTROLÓ"),
            ],
            "epico": [
                (f"⚡ CLUTCH HISTÓRICO de {short_who} en directo 🔥🎮", "JUGADA HISTÓRICA"),
                (f"NIVEL DIOS: lo que hizo {short_who} hoy 🤯⚡", "MODO LEYENDA"),
                (f"La jugada MÁS ÉPICA de {short_who} en stream 💥🏆", "CLIPAZO ÉPICO"),
                (f"NADIE puede superar este momento de {short_who} 🔥", "IMPOSIBLE DE SUPERAR"),
            ],
            "pregunta": [
                (f"¿Tú qué habrías hecho en lugar de {short_who}? 🤔💬", "¿TÚ QUÉ HARÍAS?"),
                (f"¿Tiene razón {short_who} o se pasó? Opina abajo 👇🔥", "¿OPINIONES?"),
                (f"¿Fue suerte o pura habilidad de {short_who}? 🎯🤔", "¿SUERTE O SKILL?"),
                (f"¿Viste el detalle oculto con {short_who}? 👀💬", "¿LO VISTE?"),
            ],
            "informativo": [
                (f"{short_who}: resumen del mejor momento del directo 📌", f"{short_who.upper()} EN VIVO"),
                (f"Lo más destacado de {short_who} en {video_title[:28]} 🎬", "RESUMEN DEL CLIP"),
                (f"Momento clave de {short_who} explicado en 30 segundos 📍", "MOMENTO CLAVE"),
                (f"Clip completo: la reacción de {short_who} en vivo 🎥", "CLIP DESTACADO"),
            ],
            "historia": [
                (f"📖 La anécdota de {short_who} que te dejará helado 😱", "HISTORIA REAL"),
                (f"Cuando a {short_who} le pasó ESTO en persona... 👀🔥", "ANÉCDOTA BRUTAL"),
                (f"Escucha lo que contó {short_who} hoy 🎙️🤯", "NO LO VAS A CREER"),
                (f"La historia más loca que ha contado {short_who} 😂💬", "ANÉCDOTA EN VIVO"),
            ],
        }
        templates = templates_by_style.get(
            style,
            [
                (f"¡{short_who} REACCIONA así en pleno directo! 🤯🔥", f"REACCIÓN DE {short_who.upper()}"[:26]),
                (f"Lo MÁS LOCO que le pasó a {short_who} hoy 😱🔥", f"{short_who.upper()} VIRAL"[:26]),
                (f"¡NO VAS A CREER lo que hizo {short_who} aquí! 👀💥", "NO LO VAS A CREER"),
                (f"El MEJOR momento de {short_who} que verás hoy 🎮💥", "BRUTAL MOMENTAZO"),
            ],
        )
        title, headline = templates[(clip_index - 1) % len(templates)]
        hook_desc = f"{who} protagoniza uno de los momentos más comentados del video."

    if is_gta6 and best_topic[0] >= 2:
        if style == "gracioso":
            title = f"😂 {title.lstrip('¡!')}"
        elif style == "epico":
            title = f"⚡ {title.lstrip('¡!')}"
        elif style == "pregunta":
            title = f"🤔 ¿Lo viste? {title.lstrip('¡!')}"
        elif style == "informativo":
            title = f"📌 {who}: {headline.capitalize()}"

    if is_gta6:
        tags_list = ["#GTA6", "#GTAVI", "#GrandTheftAuto6", "#ViceCity", "#RockstarGames", "#Gaming", "#Shorts"]
        ctx_prompt = "¿Qué opinas de este momento en GTA 6? Déjalo en comentarios 👇"
    else:
        tags_list = ["#Shorts", "#Clips", "#Viral", "#Streaming", "#Gaming", "#TikTok"]
        ctx_prompt = "¿Qué opinas de este clip? Déjalo en comentarios 👇"

    if tag_who and tag_who.lower() not in {"estestreamer", "streamer", "sample", "stream", "video"}:
        tags_list.insert(2, f"#{tag_who}")
    hashtags = " ".join(tags_list)

    quote_block = f"\n\n💬 \"{dialogue[:140]}{'...' if len(dialogue) > 140 else ''}\"" if dialogue else ""
    source_block = f"\n🎬 Video: {source_url}" if source_url else ""
    description = (
        f"{hook_desc}{quote_block}\n\n"
        f"{ctx_prompt}{source_block}\n\n"
        f"{hashtags}"
    )

    return {
        "title": title[:95],
        "thumb_headline": headline[:32],
        "description": description,
        "hashtags": hashtags,
        "quote": dialogue[:160],
    }
