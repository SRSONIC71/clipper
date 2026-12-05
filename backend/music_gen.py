import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from backend.media_engine import get_ffmpeg_exe


def ensure_nocopy_viral_beat(music_dir: Path) -> Path:
    """Synthesize a clean, royalty-free Vice City synthwave/chill-trap loop MP3 if not present."""
    music_dir.mkdir(parents=True, exist_ok=True)
    out_mp3 = music_dir / "vice_city_viral_nocopy.mp3"
    if out_mp3.exists() and out_mp3.stat().st_size > 50_000:
        return out_mp3

    sr = 44100
    bpm = 108.0
    beat_dur = 60.0 / bpm
    bars = 4
    total_beats = bars * 4
    dur = total_beats * beat_dur
    n_samples = int(sr * dur)
    t = np.linspace(0.0, dur, n_samples, endpoint=False)

    # Dm -> Bb -> F -> C progression (warm Vice City synthwave)
    chords = [
        ([146.83, 220.00, 261.63, 349.23], 73.42),   # Dm7
        ([116.54, 174.61, 220.00, 293.66], 58.27),   # Bbmaj7
        ([174.61, 220.00, 261.63, 329.63], 87.31),   # Fmaj7
        ([130.81, 196.00, 246.94, 329.63], 65.41),   # Cmaj7
    ]

    pad = np.zeros(n_samples, dtype=np.float64)
    bass = np.zeros(n_samples, dtype=np.float64)
    bar_samples = n_samples // bars

    for b_idx, (notes, root_bass) in enumerate(chords):
        s0 = b_idx * bar_samples
        s1 = n_samples if b_idx == bars - 1 else (b_idx + 1) * bar_samples
        tb = t[s0:s1] - t[s0]
        bar_len = tb[-1] if len(tb) > 0 else 1.0
        env = np.sin(np.pi * np.clip(tb / max(0.01, bar_len), 0.0, 1.0)) ** 0.45

        chord_wave = np.zeros_like(tb)
        for freq in notes:
            # Soft detuned warm pad
            chord_wave += 0.55 * np.sin(2.0 * np.pi * freq * tb)
            chord_wave += 0.25 * np.sin(2.0 * np.pi * (freq * 1.004) * tb)
            chord_wave += 0.12 * np.sin(2.0 * np.pi * (freq * 2.0) * tb)
        pad[s0:s1] += (chord_wave / len(notes)) * env * 0.28

        # Pulsing 8th-note synthwave bass
        eighth_phase = (tb / (beat_dur / 2.0)) % 1.0
        bass_env = np.exp(-4.0 * eighth_phase)
        bass[s0:s1] += (
            0.75 * np.sin(2.0 * np.pi * root_bass * tb)
            + 0.25 * np.sin(2.0 * np.pi * root_bass * 2.0 * tb)
        ) * bass_env * 0.26

    # Soft kick on beats 1, 3 + soft clap on 2, 4 + gentle 8th hi-hats
    drums = np.zeros(n_samples, dtype=np.float64)
    rng = np.random.default_rng(42)
    noise = rng.normal(0.0, 1.0, n_samples)

    for beat_i in range(total_beats):
        pos = int(beat_i * beat_dur * sr)
        if pos >= n_samples:
            break
        if beat_i % 2 == 0:
            # Soft punchy kick
            klen = min(int(0.18 * sr), n_samples - pos)
            kt = np.arange(klen) / sr
            kfreq = 115.0 * np.exp(-18.0 * kt) + 46.0
            kick = np.sin(2.0 * np.pi * np.cumsum(kfreq) / sr) * np.exp(-14.0 * kt)
            drums[pos : pos + klen] += kick * 0.34
        else:
            # Soft filtered snare/clap
            slen = min(int(0.12 * sr), n_samples - pos)
            st = np.arange(slen) / sr
            drums[pos : pos + slen] += noise[pos : pos + slen] * np.exp(-26.0 * st) * 0.14

    # Gentle 8th hi-hats
    for step_i in range(total_beats * 2):
        pos = int(step_i * (beat_dur / 2.0) * sr)
        if pos >= n_samples:
            break
        hlen = min(int(0.045 * sr), n_samples - pos)
        ht = np.arange(hlen) / sr
        hp = noise[pos : pos + hlen] - np.roll(noise[pos : pos + hlen], 1)
        drums[pos : pos + hlen] += hp * np.exp(-75.0 * ht) * 0.055

    mix = np.tanh((pad + bass + drums) * 0.95) * 0.65
    pcm = np.clip(mix * 32767.0, -32768, 32767).astype(np.int16)

    ffmpeg = get_ffmpeg_exe()
    with tempfile.TemporaryDirectory() as td:
        wav_path = Path(td) / "beat.wav"
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())

        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(wav_path),
                "-af",
                "aecho=0.8:0.7:40:0.18,loudnorm=I=-18:TP=-2:LRA=7",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                str(out_mp3),
            ],
            check=True,
            capture_output=True,
        )
    return out_mp3
