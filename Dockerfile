FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/home/app/data PORT=8000
WORKDIR /app

# pdftotext (poppler) helps with PDF uploads; the app works without it
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# non-root user; /data holds users, chats and uploads (mount a volume there to keep them)
RUN useradd -m -u 1000 app && mkdir -p /home/app/data && chown -R app /home/app /app
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/login'%os.environ.get('PORT','8000'))" || exit 1
CMD ["sh", "./run.sh"]
