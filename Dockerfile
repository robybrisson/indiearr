# Indiearr: API + /setup page (8904) with scheduled sync and harvest.
# yt-dlp needs ffmpeg to merge video and audio, and a JavaScript
# runtime (deno) to read YouTube's player.
ARG DENO_IMAGE=denoland/deno:bin
FROM ${DENO_IMAGE} AS deno

FROM python:3.12-slim

LABEL org.opencontainers.image.title="Indiearr" \
      org.opencontainers.image.description="Follow YouTube-only series into Jellyfin with proper metadata" \
      org.opencontainers.image.source="https://github.com/robybrisson/indiearr" \
      org.opencontainers.image.licenses="MIT"

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=deno /deno /usr/local/bin/deno
# yt-dlp changes often to keep up with YouTube; the image is rebuilt
# weekly (see .github/workflows/docker.yml) to pick up new releases.
RUN pip install --no-cache-dir "yt-dlp[default]"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    INDIEARR_IN_CONTAINER=1 \
    INDIEARR_CONFIG=/config/config.json \
    PUID=1000 \
    PGID=1000 \
    UMASK=002

WORKDIR /app
COPY indiearr/ /app/indiearr/
COPY config.example.json LICENSE README.md /app/

VOLUME ["/config"]
EXPOSE 8904

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8904/api/health', timeout=4)" || exit 1

CMD ["python", "-m", "indiearr", "daemon"]
