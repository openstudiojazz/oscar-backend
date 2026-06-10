"""Stem separation via Replicate (Demucs / htdemucs).

Uploads the source audio to Replicate, runs the demucs model, and downloads the
four stems (drums / bass / vocals / other) as local WAV files. Pure stdlib
(urllib) so no extra dependency is needed.

Requires REPLICATE_API_TOKEN in the environment. If unset, available() is False
and the stems tier is disabled.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
import uuid

REPLICATE_TOKEN = os.environ.get("REPLICATE_API_TOKEN", "").strip()
# ryan5453/demucs — pinned version that returns {drums,bass,vocals,other} WAV URLs.
DEMUCS_VERSION = os.environ.get(
    "DEMUCS_VERSION", "5a7041cc9b82e5a558fea6b3d7b12dea89625e89da33f0447bd727c2d0ab9e77"
)
STEM_NAMES = ("drums", "bass", "vocals", "other")
_API = "https://api.replicate.com/v1"


class SeparationError(RuntimeError):
    pass


def available() -> bool:
    return bool(REPLICATE_TOKEN)


def _api(url: str, data: bytes | None = None, content_type: str | None = None, timeout: int = 120) -> dict:
    req = urllib.request.Request(url, data=data)
    req.add_header("Authorization", f"Bearer {REPLICATE_TOKEN}")
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode(), strict=False)
    except urllib.error.HTTPError as e:  # surface Replicate error bodies
        body = e.read().decode(errors="ignore")[:500]
        raise SeparationError(f"Replicate API {e.code}: {body}") from e


def _upload(path: str) -> str:
    boundary = "----oscar" + uuid.uuid4().hex
    body = bytearray()
    body += f"--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="content"; filename="input.wav"\r\n'
    body += b"Content-Type: audio/wav\r\n\r\n"
    with open(path, "rb") as fh:
        body += fh.read()
    body += f"\r\n--{boundary}--\r\n".encode()
    up = _api(f"{_API}/files", data=bytes(body), content_type=f"multipart/form-data; boundary={boundary}")
    return up["urls"]["get"]


def separate(src_path: str, workdir: str, *, poll_seconds: int = 3, max_polls: int = 160) -> dict[str, str]:
    """Separate src_path into stems; returns {name: local_wav_path}."""
    if not REPLICATE_TOKEN:
        raise SeparationError("REPLICATE_API_TOKEN not set")

    file_url = _upload(src_path)
    payload = json.dumps({
        "version": DEMUCS_VERSION,
        "input": {"audio": file_url, "output_format": "wav", "model": "htdemucs"},
    }).encode()
    pred = _api(f"{_API}/predictions", data=payload, content_type="application/json")
    pid = pred["id"]

    output = None
    for _ in range(max_polls):
        p = _api(f"{_API}/predictions/{pid}")
        st = p.get("status")
        if st == "succeeded":
            output = p.get("output") or {}
            break
        if st in ("failed", "canceled"):
            raise SeparationError(f"separation {st}: {p.get('error')}")
        time.sleep(poll_seconds)
    else:
        raise SeparationError("separation timed out")

    stems: dict[str, str] = {}
    for name in STEM_NAMES:
        url = output.get(name) if isinstance(output, dict) else None
        if not url:
            raise SeparationError(f"missing stem '{name}' in model output")
        dst = os.path.join(workdir, f"stem_{name}.wav")
        urllib.request.urlretrieve(url, dst)  # public delivery URL, no auth
        stems[name] = dst
    return stems
