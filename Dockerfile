# --- build the React UI ---
FROM node:22-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci || npm install
COPY frontend/ ./
RUN npm run build

# --- Python app ---
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FOLDERMAN_ROOTS=/data FOLDERMAN_CONFIG=/config \
    FOLDERMAN_STATIC=/app/static
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/folderman ./folderman
COPY --from=ui /ui/dist ./static
RUN mkdir -p /data /config && chmod 777 /config
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/api/health')" || exit 1
CMD ["uvicorn", "folderman.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
