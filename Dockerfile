FROM python:3.11-slim

# ffmpeg needed for watermarking + upscaling
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Base deps first (better layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# TikTok changes their site often; the stable yt-dlp breaks regularly.
# The nightly (master) build has the fixes — install it on top.
RUN pip install --no-cache-dir --force-reinstall \
    "https://github.com/yt-dlp/yt-dlp/archive/refs/heads/master.tar.gz"

COPY bot.py prepare_logo.py config.json logo.png ./
RUN mkdir -p /app/out

# BOT_TOKEN env var is used if set (Northflank secret); otherwise config.json.
CMD ["python", "bot.py"]
