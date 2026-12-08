FROM python:3.12-slim

# Provide official static Deno binary (default JS runtime for yt-dlp 2026+)
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

# System tools needed for yt-dlp JS challenges, muxing/MP3, and multi-socket transfers
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    nodejs \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Non-root user required by Hugging Face Spaces Docker runtime
RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -U -r /app/requirements.txt

COPY --chown=user:user . /app

# Normalize static UI assets into /app/static cleanly even if uploaded flat at repo root
RUN mkdir -p /app/static && \
    for f in app.js apple-touch-icon.png flux3d.js icon-192.png icon-512.png icon.svg index.html liquid.js manifest.webmanifest styles.css sw.js; do \
      if [ -f "/app/$f" ] && [ ! -f "/app/static/$f" ]; then mv "/app/$f" "/app/static/$f"; fi; \
    done && \
    chown -R user:user /app

USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PORT=7860

EXPOSE 7860

CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-7860}"]
