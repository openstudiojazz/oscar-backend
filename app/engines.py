"""Audio engine layer for Oscar.

Two interchangeable time-stretch / pitch-shift engines:

  - "signalsmith" (default): MIT-licensed Signalsmith Stretch, via the compiled
    `oscar-stretch` CLI (the library author's own bundled cmd tool). Free for any
    use, including shipping on-device later.
  - "rubberband": Rubber Band R3 via ffmpeg's `librubberband` filter. Excellent
    quality; GPL — fine for a hosted backend like this, but would need a
    commercial licence to bundle inside a distributed app.

Single-pass pipeline:
  signalsmith: upload --ffmpeg--> 16-bit WAV --oscar-stretch--> WAV --ffmpeg--> final
  rubberband:  upload --ffmpeg(rubberband filter)--> final

Stems pipeline (see jobs.py / separation.py) reuses stretch_stem() + remix().
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile

SIGNALSMITH_BIN = os.environ.get("OSCAR_STRETCH_BIN", "oscar-stretch")
FFMPEG_BIN = os.environ.get("FFMPEG_BIN", "ffmpeg")

ENGINES = ("signalsmith", "rubberband")
TRANSIENTS = ("crisp", "mixed", "smooth")


class EngineError(RuntimeError):
    pass


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise EngineError(
            f"command failed ({proc.returncode}): {' '.join(cmd[:2])} ...\n{proc.stderr[-2000:]}"
        )


def ffmpeg_available() -> bool:
    return shutil.which(FFMPEG_BIN) is not None


def signalsmith_available() -> bool:
    return shutil.which(SIGNALSMITH_BIN) is not None or os.path.exists(SIGNALSMITH_BIN)


def semitones_to_pitch_scale(semitones: float) -> float:
    """+12 semitones => x2 (one octave up)."""
    return math.pow(2.0, semitones / 12.0)


def transcode_to_wav16(src_path: str, workdir: str, name: str = "input16.wav") -> str:
    """Decode any supported input to 16-bit PCM WAV (what oscar-stretch reads)."""
    out = os.path.join(workdir, name)
    _run([FFMPEG_BIN, "-y", "-i", src_path, "-c:a", "pcm_s16le", out])
    return out


def finalize(wav_in: str, workdir: str, output_format: str) -> tuple[str, str]:
    """Normalize engine output to a clean, browser-safe file in the requested format."""
    if output_format == "mp3":
        out = os.path.join(workdir, "result.mp3")
        _run([FFMPEG_BIN, "-y", "-i", wav_in, "-c:a", "libmp3lame", "-q:a", "2", out])
        return out, "audio/mpeg"
    out = os.path.join(workdir, "result.wav")
    _run([FFMPEG_BIN, "-y", "-i", wav_in, "-c:a", "pcm_s16le", out])
    return out, "audio/wav"


def _signalsmith_to(wav16: str, out_wav: str, *, tempo: float, semitones: float, formant: bool) -> None:
    """oscar-stretch uses --time = output/input length. tempo is playback speed, so time = 1/tempo."""
    time_factor = 1.0 / tempo
    cmd = [SIGNALSMITH_BIN, wav16, out_wav, f"--time={time_factor:.6f}", f"--semitones={semitones:.6f}"]
    if formant:
        cmd.append("--formant-comp")  # preserve formants while pitch-shifting
    _run(cmd)
    if not os.path.exists(out_wav) or os.path.getsize(out_wav) == 0:
        raise EngineError("signalsmith produced no output")


def _rubberband_filter(tempo: float, semitones: float, formant: bool, transients: str) -> str:
    pitch = semitones_to_pitch_scale(semitones)
    if transients not in TRANSIENTS:
        transients = "crisp"
    return (
        f"rubberband=tempo={tempo:.6f}:pitch={pitch:.6f}"
        f":transients={transients}"
        f":formant={'preserved' if formant else 'shifted'}"
        f":pitchq=quality"
    )


def stretch_stem(
    src_path: str,
    out_wav: str,
    *,
    engine: str,
    tempo: float,
    semitones: float,
    formant: bool,
    transients: str,
) -> str:
    """Stretch/shift a single file to out_wav (WAV). Used by the stems pipeline."""
    if engine == "rubberband":
        af = _rubberband_filter(tempo, semitones, formant, transients)
        _run([FFMPEG_BIN, "-y", "-i", src_path, "-af", af, "-c:a", "pcm_s16le", out_wav])
        return out_wav
    # signalsmith: needs 16-bit PCM WAV input
    d = os.path.dirname(out_wav)
    wav16 = transcode_to_wav16(src_path, d, name="in16_" + os.path.basename(out_wav))
    _signalsmith_to(wav16, out_wav, tempo=tempo, semitones=semitones, formant=formant)
    return out_wav


def remix(stem_wavs: list[str], workdir: str, output_format: str) -> tuple[str, str]:
    """Sum stems back together (they came from one mix, so normalize=0 reconstructs level)
    with a gentle limiter to catch processing overshoots, then finalize."""
    out_wav = os.path.join(workdir, "remix.wav")
    cmd = [FFMPEG_BIN, "-y"]
    for p in stem_wavs:
        cmd += ["-i", p]
    n = len(stem_wavs)
    cmd += [
        "-filter_complex",
        f"amix=inputs={n}:normalize=0:dropout_transition=0,alimiter=limit=0.97",
        "-c:a", "pcm_s16le", out_wav,
    ]
    _run(cmd)
    return finalize(out_wav, workdir, output_format)


def render(
    src_path: str,
    *,
    engine: str,
    tempo: float,
    semitones: float,
    formant: bool,
    transients: str,
    output_format: str,
) -> tuple[str, str]:
    """Single-pass render (no stems). Returns (output_path, mime_type).

    Outputs are written into a fresh temp workdir; the caller is responsible for
    removing that directory (os.path.dirname of the returned path) after use.
    """
    if engine not in ENGINES:
        raise EngineError(f"unknown engine '{engine}' (expected one of {ENGINES})")

    workdir = tempfile.mkdtemp(prefix="oscar_render_")

    if engine == "rubberband":
        out = os.path.join(workdir, "result.wav")
        af = _rubberband_filter(tempo, semitones, formant, transients)
        if output_format == "mp3":
            out = os.path.join(workdir, "result.mp3")
            _run([FFMPEG_BIN, "-y", "-i", src_path, "-af", af, "-c:a", "libmp3lame", "-q:a", "2", out])
            return out, "audio/mpeg"
        _run([FFMPEG_BIN, "-y", "-i", src_path, "-af", af, "-c:a", "pcm_s16le", out])
        return out, "audio/wav"

    wav16 = transcode_to_wav16(src_path, workdir)
    raw = os.path.join(workdir, "ss_raw.wav")
    _signalsmith_to(wav16, raw, tempo=tempo, semitones=semitones, formant=formant)
    return finalize(raw, workdir, output_format)
