FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Install system dependencies required for Discord voice playback:
# - ffmpeg: audio transcoding (preferred over bundled imageio-ffmpeg)
# - libopus0: Opus audio codec library loaded by discord.py
# - ca-certificates: TLS verification for Discord and YouTube
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        libopus0 \
    && rm -rf /var/lib/apt/lists/*

# Run as a non-root user matching the common host UID/GID (1000:1000)
RUN groupadd --gid 1000 botuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash botuser

WORKDIR /app

# Install Python dependencies first for better layer caching
COPY requirements.txt .
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

# Copy application source
COPY --chown=botuser:botuser bot.py .
COPY --chown=botuser:botuser music ./music

USER botuser

CMD ["python", "bot.py"]
