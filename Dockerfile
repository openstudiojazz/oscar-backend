# ---- Stage 1: compile the Signalsmith Stretch CLI (MIT) ----
FROM debian:bookworm-slim AS build-signalsmith

RUN apt-get update && apt-get install -y --no-install-recommends \
        git g++ cmake make pkg-config libsndfile1-dev ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
# --recursive pulls the cmd/util submodule; CMake FetchContent pulls
# signalsmith-linear (the STFT dependency) during configure.
RUN git clone --recursive --depth 1 \
        https://github.com/Signalsmith-Audio/signalsmith-stretch.git

COPY signalsmith/CMakeLists.txt /build/CMakeLists.txt
COPY signalsmith/stretch_stream.cpp /build/stretch_stream.cpp
RUN cmake -B out -DCMAKE_BUILD_TYPE=Release && cmake --build out --config Release -j \
    && cp out/oscar-stretch /usr/local/bin/oscar-stretch \
    && /usr/local/bin/oscar-stretch -v

# ---- Stage 2: runtime ----
FROM python:3.12-slim

# ffmpeg (with librubberband on Debian) for decoding/transcoding + the rubberband
# engine; libsndfile1 is the runtime dependency of the streaming oscar-stretch CLI.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build-signalsmith /usr/local/bin/oscar-stretch /usr/local/bin/oscar-stretch

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

ENV PORT=8000 OSCAR_STRETCH_BIN=oscar-stretch
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
