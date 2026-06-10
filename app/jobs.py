"""In-memory async job runner for Oscar renders.

Jobs run in a background thread so long operations (Demucs separation can take a
minute or two, incl. cold start) don't block an HTTP request. Suitable for a
single-instance prototype; for multi-instance you'd swap this for a real queue
(e.g. Redis/RQ, SQS) and shared storage.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import uuid

from . import engines, separation

# Stems whose pitch is shifted on a key change. Drums are unpitched percussion —
# transposing them just smears their timbre — so by default they are only
# time-stretched, not pitch-shifted.
MELODIC = ("bass", "vocals", "other")
STEM_ORDER = ("drums", "bass", "vocals", "other")

_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


def _set(job_id: str, **kw) -> None:
    with _LOCK:
        if job_id in _JOBS:
            _JOBS[job_id].update(kw)


def get(job_id: str) -> dict | None:
    with _LOCK:
        j = _JOBS.get(job_id)
        return dict(j) if j else None


def public_status(job_id: str) -> dict | None:
    j = get(job_id)
    if not j:
        return None
    return {k: j[k] for k in ("id", "status", "stage", "error", "engine", "stems") if k in j}


def create(src_path: str, indir: str, params: dict) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _LOCK:
        _JOBS[job_id] = {
            "id": job_id,
            "status": "queued",
            "stage": "queued",
            "error": None,
            "engine": params["engine"],
            "stems": params["stems"],
            "result_path": None,
            "mime": None,
            "workdir": None,
            "download_name": params.get("download_name", "oscar"),
        }
    t = threading.Thread(target=_run, args=(job_id, src_path, indir, params), daemon=True)
    t.start()
    return job_id


def _run(job_id: str, src_path: str, indir: str, params: dict) -> None:
    engine = params["engine"]
    tempo = params["tempo"]
    semitones = params["semitones"]
    formant = params["formant"]
    transients = params["transients"]
    output_format = params["output_format"]
    pitch_drums = params.get("pitch_drums", False)
    workdir = None
    try:
        _set(job_id, status="processing", stage="starting")
        if params["stems"]:
            workdir = tempfile.mkdtemp(prefix="oscar_job_")
            _set(job_id, stage="separating stems", workdir=workdir)
            stems = separation.separate(src_path, workdir)

            _set(job_id, stage="stretching stems")
            stretched: list[str] = []
            for name in STEM_ORDER:
                stem_path = stems[name]
                stem_semis = semitones if (name in MELODIC or pitch_drums) else 0.0
                # Identity (e.g. drums when only the key changed): reuse as-is.
                if tempo == 1.0 and stem_semis == 0.0:
                    stretched.append(stem_path)
                    continue
                out_p = os.path.join(workdir, f"st_{name}.wav")
                tr = "crisp" if name == "drums" else transients
                engines.stretch_stem(
                    stem_path, out_p,
                    engine=engine, tempo=tempo, semitones=stem_semis, formant=formant, transients=tr,
                )
                stretched.append(out_p)

            _set(job_id, stage="remixing")
            result, mime = engines.remix(stretched, workdir, output_format)
        else:
            result, mime = engines.render(
                src_path,
                engine=engine, tempo=tempo, semitones=semitones,
                formant=formant, transients=transients, output_format=output_format,
            )
            workdir = os.path.dirname(result)

        _set(job_id, status="done", stage="done", result_path=result, mime=mime, workdir=workdir)
    except Exception as e:  # noqa: BLE001 — surface any failure to the client
        _set(job_id, status="error", stage="error", error=str(e))
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)
    finally:
        shutil.rmtree(indir, ignore_errors=True)


def cleanup(job_id: str) -> None:
    """Remove a finished job's working dir and registry entry (call after result is served)."""
    with _LOCK:
        j = _JOBS.pop(job_id, None)
    if j and j.get("workdir"):
        shutil.rmtree(j["workdir"], ignore_errors=True)
