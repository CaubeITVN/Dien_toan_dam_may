FROM mcr.microsoft.com/devcontainers/python:1-3.10-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-vie \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp/build
COPY requirements-render.txt .
RUN pip install --no-cache-dir -r requirements-render.txt
