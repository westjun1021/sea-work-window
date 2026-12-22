FROM python:3.14-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    SEAWINDOW_HOST=0.0.0.0 SEAWINDOW_DATA_DIR=/app/data

# 패키지는 코드보다 드물게 바뀐다. 먼저 설치해 두면 다시 만들 때 건너뛴다
COPY requirements.txt requirements-server.txt ./
RUN pip install --no-cache-dir -r requirements-server.txt

COPY seawindow ./seawindow
RUN useradd --create-home app && mkdir data && chown app data
USER app

EXPOSE 8420
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8420/livez', timeout=4)"
CMD ["python", "-m", "seawindow", "web"]
