# Oscar — backend

High-quality **tempo & key change** render API. Named after Oscar Peterson.

Independent time-stretch (tempo, pitch preserved) and pitch-shift (key, length
preserved) using two interchangeable engines:

| Engine | Library | License | Notes |
|---|---|---|---|
| `signalsmith` (default) | [Signalsmith Stretch](https://signalsmith-audio.co.uk/code/stretch/) | **MIT** | Free for any use incl. on-device. Maps time+freq together → strong on large shifts. |
| `rubberband` | Rubber Band R3 via ffmpeg `librubberband` | **GPL** | Reference-grade. Fine for this hosted backend; needs a commercial licence to bundle in a distributed app. |

See `../AUDIO_PITCH_TEMPO_RESEARCH_AND_PLAN.md` for the full research and rationale.

## API

- `GET /health` → `{"status":"ok"}`
- `GET /` → service info + which engines are available + `stems_available`
- `POST /render` (multipart form) → synchronous single-pass render (no stems), returns the file
- `POST /jobs` (multipart form) → async render; supports the **stems** tier; returns `{id, status}`
- `GET /jobs/{id}` → `{status, stage, error}` (status: queued/processing/done/error)
- `GET /jobs/{id}/result` → the rendered file once `done`

### Stems tier ("best quality")
Set `stems=true` on `POST /jobs`. The backend separates the track with Demucs
(via Replicate), time-stretches **all** stems and pitch-shifts only the melodic
ones (bass/vocals/other — drums stay un-pitched unless `pitch_drums=true`), then
remixes. Requires `REPLICATE_API_TOKEN` in the environment; otherwise the tier is
disabled and `stems_available` is `false`.

### `POST /render` / `POST /jobs` form fields

| field | type | default | range |
|---|---|---|---|
| `file` | file | — | any ffmpeg-readable audio (mp3/m4a/flac/ogg/wav…) |
| `tempo` | float | `1.0` | `0.25`–`4.0` (playback speed; `0.7` = 70% = slower/longer) |
| `semitones` | float | `0.0` | `-12`–`12` (pitch shift; length unchanged) |
| `engine` | str | `signalsmith` | `signalsmith` \| `rubberband` |
| `formant` | bool | `true` | preserve formants (avoid chipmunk/monster) |
| `transients` | str | `crisp` | `crisp` \| `mixed` \| `smooth` (rubberband only) |
| `output_format` | str | `wav` | `wav` \| `mp3` |

Returns the rendered audio file.

```bash
curl -s -X POST http://localhost:8000/render \
  -F file=@song.mp3 -F tempo=0.7 -F semitones=2 -F engine=signalsmith \
  -o slowed_up2.wav
```

## Run locally

```bash
docker build -t oscar-backend .
docker run --rm -p 8000:8000 oscar-backend
# open http://localhost:8000/
```

## Deploy (Render)

Docker web service. Either connect this repo as a **Blueprint** (`render.yaml`)
or create the service via the Render API. Set `OSCAR_ALLOWED_ORIGINS` to your
Vercel frontend URL once known. Health check path: `/health`.

## Licensing

`signalsmith/stretch_cli.cpp` is original glue around the MIT Signalsmith Stretch
header. The Docker image also installs ffmpeg with GPL `librubberband`; running it
server-side does not trigger GPL distribution obligations. See the project root
`licenses/` folder for the Rubber Band licence text.
