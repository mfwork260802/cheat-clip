# ==============================================================================
# Multi-stage Dockerfile for CheatClip Pro (React + Vite + FastAPI + FFmpeg)
# ==============================================================================

# ── Stage 1: Build React Frontend ─────────────────────────────────────────────
FROM node:20-alpine AS frontend-builder
WORKDIR /app

# Install dependencies
COPY package.json package-lock.json ./
RUN npm ci

# Copy source and build production bundle
COPY . .
RUN npm run build

# ── Stage 2: Runtime Environment (FastAPI + FFmpeg + Python) ──────────────────
FROM python:3.11-slim AS runner
WORKDIR /app

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000 \
    HOST=0.0.0.0

# Install system dependencies (FFmpeg, essential libs for OpenCV/video processing)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libgl1 \
    libglib2.0-0 \
    curl \
    fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*

# Deno lets yt-dlp solve YouTube's JavaScript challenges (without it, downloads,
# face detection and rendering of YouTube sources fail on cloud servers)
COPY --from=denoland/deno:bin-2.1.4 /deno /usr/local/bin/deno

# Install Python dependencies (use PyTorch CPU to keep image size small & fast on 4GB RAM)
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir -r requirements.txt

# Chromium for the TikTok hashtag scraper
RUN python -m playwright install --with-deps chromium

# Copy backend code
COPY backend ./backend

# Copy built frontend dist from Stage 1
COPY --from=frontend-builder /app/dist ./dist

# Create runtime directories for temp, uploads, exports, fonts
RUN mkdir -p temp exports uploads fonts

# Expose port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
  CMD curl -f http://localhost:${PORT:-8000}/api/system-stats || exit 1

# Start Uvicorn ASGI Server
# Honour $PORT so hosts like Railway/Render/Fly can route traffic (defaults to 8000)
CMD ["sh", "-c", "python -m uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
