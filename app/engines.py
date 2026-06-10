"""Audio engine layer for Oscar.

Two interchangeable time-stretch / pitch-shift engines:

  - "signalsmith" (default): MIT-licensed Signalsmith Stretch, via the compiled
    `oscar-stretch` CLI (the library author's own bundled cmd tool). Free for any
    use, including shipping on-device later.
  - "rubberband": Rubber Band R3 via ffmpeg's `librubberband` filter. Excellent
    quality; GPL — fine for a hosted backend like this, but would need a
    commercial licence to bundle inside a distributed app.

Pipeline:
  signalsmith: upload --ffmpeg--> 16-bit WAV --oscar-stretch--> WAV --ffmpeg--> final
  rubberband:  upload --ffmpeg(rubberband filter)--> final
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


def _transcode_to_wav16(src_path: str, workdir: str) -> str:
    """Decode any supported input to 16-bit PCM WAV (what oscar-stretch reads)."""
    out = os.path.join(workdir, "input16.wav")
    _run([FFMPEG_BIN, "-y", "-i", src_path, "-c:a", "pcm_s16le", out])
    return out


def _finalize(wav_in: str, workdir: str, output_format: str) -> tuple[str, str]:
    """Normalize engine output to a clean, browser-safe file in the requested format."""
    if output_format == "mp3":
        out = os.path.join(workdir, "result.mp3")
        _run([FFMPEG_BIN, "-y", "-i", wav_in, "-c:a", "libmp3lame", "-q:a", "2", out])
        return out, "audio/mpeg"
    out = os.path.join(workdir, "result.wav")
    _run([FFMPEG_BIN, "-y", "-i", wav_in, "-c:a", "pcm_s16le", out])
    return out, "audio/wav"


def _render_signalsmith(wav16: str, workdir: str, *, tempo: float, semitones: float, formant: bool) -> str:
    """oscar-stretch uses --time = output/input length. tempo is playback speed, so time = 1/tempo."""
    raw = os.path.join(workdir, "ss_raw.wav")
    time_factor = 1.0 / tempo
    cmd = [
        SIGNALSMITH_BIN,
        wav16,
        raw,
        f"--time={time_factor:.6f}",
        f"--semitones={semitones:.6f}",
    ]
    if formant:
        cmd.append("--formant-comp")  # preserve formants while pitch-shifting
    _run(cmd)
    if not os.path.exists(raw) or os.path.getsize(raw) == 0:
        raise EngineError("signalsmith produced no output")
    return raw


def _render_rubberband(
    src_in: str, workdir: str, output_format: str, *, tempo: float, semitones: float, formant: bool, transients: str
) -> tuple[str, str]:
    """ffmpeg's rubberband filter decodes + stretches + encodes in one pass."""
    pitch = semitones_to_pitch_scale(semitones)
    if transients not in TRANSIENTS:
        transients = "crisp"
    af = (
        f"rubberband=tempo={tempo:.6f}:pitch={pitch:.6f}"
        f":transients={transients}"
        f":formant={'preserved' if formant else 'shifted'}"
        f":pitchq=quality"
    )
    if output_format == "mp3":
        out = os.path.join(workdir, "result.mp3")
        _run([FFMPEG_BIN, "-y", "-i", src_in, "-af", af, "-c:a", "libmp3lame", "-q:a", "2", out])
        return out, "audio/mpeg"
    out = os.path.join(workdir, "result.wav")
    _run([FFMPEG_BIN, "-y", "-i", src_in, "-af", af, "-c:a", "pcm_s16le", out])
    return out, "audio/wav"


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
    """Run the requested engine. Returns (output_path, mime_type).

    Outputs are written into a fresh temp workdir; the caller is responsible for
    removing that directory (os.path.dirname of the returned path) after use.
    """
    if engine not in ENGINES:
        raise EngineError(f"unknown engine '{engine}' (expected one of {ENGINES})")

    workdir = tempfile.mkdtemp(prefix="oscar_render_")

    if engine == "rubberband":
        return _render_rubberband(
            src_path, workdir, output_format,
            tempo=tempo, semitones=semitones, formant=formant, transients=transients,
        )

    wav16 = _transcode_to_wav16(src_path, workdir)
    raw = _render_signalsmith(wav16, workdir, tempo=tempo, semitones=semitones, formant=formant)
    return _finalize(raw, workdir, output_format)
