"""Oscar — tempo & key change render API.

Endpoints:
  GET  /            service info + engine availability
  GET  /health      liveness probe
  POST /render      multipart upload + params -> rendered audio (wav/mp3)

Named after Oscar Peterson.
"""

from __future__ import annotations

import os
import shutil
import tempfile

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

from . import engines

app = FastAPI(title="Oscar", version="0.1.0", description="High-quality tempo & key change API")

# Prototype CORS: allow all. Tighten to the Vercel domain for production via
# the OSCAR_ALLOWED_ORIGINS env var (comma-separated).
_origins_env = os.environ.get("OSCAR_ALLOWED_ORIGINS", "*").strip()
_allow_origins = ["*"] if _origins_env in ("", "*") else [o.strip() for o in _origins_env.split(",")]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allow_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Oscar-Engine", "X-Oscar-Tempo", "X-Oscar-Semitones"],
)

# Generous upload cap for a prototype (bytes).
MAX_UPLOAD_BYTES = int(os.environ.get("OSCAR_MAX_UPLOAD_MB", "60")) * 1024 * 1024

TEMPO_MIN, TEMPO_MAX = 0.25, 4.0
SEMITONE_MIN, SEMITONE_MAX = -12.0, 12.0


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/")
def info() -> dict:
    return {
        "service": "oscar",
        "version": app.version,
        "engines": {
            "signalsmith": engines.signalsmith_available(),
            "rubberband": engines.ffmpeg_available(),
        },
        "default_engine": "signalsmith",
        "limits": {
            "tempo": [TEMPO_MIN, TEMPO_MAX],
            "semitones": [SEMITONE_MIN, SEMITONE_MAX],
            "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
        },
        "transients": list(engines.TRANSIENTS),
    }


@app.post("/render")
async def render(
    file: UploadFile = File(...),
    tempo: float = Form(1.0),
    semitones: float = Form(0.0),
    engine: str = Form("signalsmith"),
    formant: bool = Form(True),
    transients: str = Form("crisp"),
    output_format: str = Form("wav"),
):
    # --- validate ---
    if not (TEMPO_MIN <= tempo <= TEMPO_MAX):
        raise HTTPException(422, f"tempo must be between {TEMPO_MIN} and {TEMPO_MAX}")
    if not (SEMITONE_MIN <= semitones <= SEMITONE_MAX):
        raise HTTPException(422, f"semitones must be between {SEMITONE_MIN} and {SEMITONE_MAX}")
    if engine not in engines.ENGINES:
        raise HTTPException(422, f"engine must be one of {engines.ENGINES}")
    if output_format not in ("wav", "mp3"):
        raise HTTPException(422, "output_format must be 'wav' or 'mp3'")
    if tempo == 1.0 and semitones == 0.0:
        raise HTTPException(422, "nothing to do: tempo=1.0 and semitones=0")

    if engine == "signalsmith" and not engines.signalsmith_available():
        engine = "rubberband"  # graceful fallback
    if engine == "rubberband" and not engines.ffmpeg_available():
        raise HTTPException(503, "no audio engine available on this server")

    # --- stash upload to disk ---
    indir = tempfile.mkdtemp(prefix="oscar_in_")
    src_name = os.path.basename(file.filename or "upload")
    src_path = os.path.join(indir, src_name or "upload")

    size = 0
    with open(src_path, "wb") as fh:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                fh.close()
                shutil.rmtree(indir, ignore_errors=True)
                raise HTTPException(413, f"file exceeds {MAX_UPLOAD_BYTES // (1024*1024)} MB limit")
            fh.write(chunk)
    if size == 0:
        shutil.rmtree(indir, ignore_errors=True)
        raise HTTPException(422, "empty upload")

    # --- render ---
    try:
        out_path, mime = engines.render(
            src_path,
            engine=engine,
            tempo=tempo,
            semitones=semitones,
            formant=formant,
            transients=transients,
            output_format=output_format,
        )
    except engines.EngineError as e:
        shutil.rmtree(indir, ignore_errors=True)
        raise HTTPException(500, f"render failed: {e}")

    # Clean up both temp dirs after the response is sent.
    out_dir = os.path.dirname(out_path)

    def _cleanup():
        shutil.rmtree(indir, ignore_errors=True)
        shutil.rmtree(out_dir, ignore_errors=True)

    ext = "mp3" if mime == "audio/mpeg" else "wav"
    stem = os.path.splitext(src_name)[0] or "track"
    download_name = f"{stem}_oscar_{engine}.{ext}"

    return FileResponse(
        out_path,
        media_type=mime,
        filename=download_name,
        headers={
            "X-Oscar-Engine": engine,
            "X-Oscar-Tempo": f"{tempo}",
            "X-Oscar-Semitones": f"{semitones}",
        },
        background=BackgroundTask(_cleanup),
    )


@app.exception_handler(413)
async def too_large(_, exc):  # pragma: no cover
    return JSONResponse(status_code=413, content={"detail": str(exc.detail)})
