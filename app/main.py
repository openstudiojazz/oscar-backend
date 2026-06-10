"""Oscar — tempo & key change render API.

Endpoints:
  GET  /                    service info + engine/stems availability
  GET  /health              liveness probe
  POST /render              multipart upload + params -> rendered audio (sync, no stems)
  POST /jobs                multipart upload + params -> {id} (async; supports stems)
  GET  /jobs/{id}           job status
  GET  /jobs/{id}/result    rendered audio for a finished job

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

from . import engines, jobs, separation

app = FastAPI(title="Oscar", version="0.2.0", description="High-quality tempo & key change API")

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
        "stems_available": separation.available(),
        "limits": {
            "tempo": [TEMPO_MIN, TEMPO_MAX],
            "semitones": [SEMITONE_MIN, SEMITONE_MAX],
            "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
        },
        "transients": list(engines.TRANSIENTS),
    }


def _validate(tempo, semitones, engine, output_format):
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


def _resolve_engine(engine: str) -> str:
    if engine == "signalsmith" and not engines.signalsmith_available():
        engine = "rubberband"
    if engine == "rubberband" and not engines.ffmpeg_available():
        raise HTTPException(503, "no audio engine available on this server")
    return engine


async def _save_upload(file: UploadFile) -> tuple[str, str, str]:
    """Returns (indir, src_path, src_name)."""
    indir = tempfile.mkdtemp(prefix="oscar_in_")
    src_name = os.path.basename(file.filename or "upload") or "upload"
    src_path = os.path.join(indir, src_name)
    size = 0
    with open(src_path, "wb") as fh:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                shutil.rmtree(indir, ignore_errors=True)
                raise HTTPException(413, f"file exceeds {MAX_UPLOAD_BYTES // (1024*1024)} MB limit")
            fh.write(chunk)
    if size == 0:
        shutil.rmtree(indir, ignore_errors=True)
        raise HTTPException(422, "empty upload")
    return indir, src_path, src_name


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
    """Synchronous single-pass render (no stems). Returns the audio file directly."""
    _validate(tempo, semitones, engine, output_format)
    engine = _resolve_engine(engine)
    indir, src_path, src_name = await _save_upload(file)

    try:
        out_path, mime = engines.render(
            src_path, engine=engine, tempo=tempo, semitones=semitones,
            formant=formant, transients=transients, output_format=output_format,
        )
    except engines.EngineError as e:
        shutil.rmtree(indir, ignore_errors=True)
        raise HTTPException(500, f"render failed: {e}")

    out_dir = os.path.dirname(out_path)

    def _cleanup():
        shutil.rmtree(indir, ignore_errors=True)
        shutil.rmtree(out_dir, ignore_errors=True)

    ext = "mp3" if mime == "audio/mpeg" else "wav"
    stem = os.path.splitext(src_name)[0] or "track"
    return FileResponse(
        out_path, media_type=mime, filename=f"{stem}_oscar_{engine}.{ext}",
        headers={"X-Oscar-Engine": engine, "X-Oscar-Tempo": f"{tempo}", "X-Oscar-Semitones": f"{semitones}"},
        background=BackgroundTask(_cleanup),
    )


@app.post("/jobs")
async def create_job(
    file: UploadFile = File(...),
    tempo: float = Form(1.0),
    semitones: float = Form(0.0),
    engine: str = Form("signalsmith"),
    formant: bool = Form(True),
    transients: str = Form("crisp"),
    output_format: str = Form("wav"),
    stems: bool = Form(False),
    pitch_drums: bool = Form(False),
):
    """Async render. Supports the stems ('best quality') tier. Returns {id, status}."""
    _validate(tempo, semitones, engine, output_format)
    engine = _resolve_engine(engine)
    if stems and not separation.available():
        raise HTTPException(503, "stem separation is not configured (no REPLICATE_API_TOKEN)")

    indir, src_path, src_name = await _save_upload(file)
    stem = os.path.splitext(src_name)[0] or "track"
    job_id = jobs.create(src_path, indir, {
        "engine": engine, "tempo": tempo, "semitones": semitones,
        "formant": formant, "transients": transients, "output_format": output_format,
        "stems": stems, "pitch_drums": pitch_drums, "download_name": stem,
    })
    return {"id": job_id, "status": "queued", "stems": stems}


@app.get("/jobs/{job_id}")
def job_status(job_id: str):
    st = jobs.public_status(job_id)
    if not st:
        raise HTTPException(404, "job not found")
    return st


@app.get("/jobs/{job_id}/result")
def job_result(job_id: str):
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    if j["status"] == "error":
        raise HTTPException(500, f"render failed: {j.get('error')}")
    if j["status"] != "done" or not j.get("result_path"):
        raise HTTPException(409, f"job not ready (status: {j['status']})")

    mime = j["mime"]
    ext = "mp3" if mime == "audio/mpeg" else "wav"
    name = f"{j.get('download_name', 'oscar')}_oscar_{j['engine']}{'_stems' if j['stems'] else ''}.{ext}"
    return FileResponse(
        j["result_path"], media_type=mime, filename=name,
        headers={"X-Oscar-Engine": j["engine"]},
        background=BackgroundTask(jobs.cleanup, job_id),
    )


@app.exception_handler(413)
async def too_large(_, exc):  # pragma: no cover
    return JSONResponse(status_code=413, content={"detail": str(exc.detail)})
