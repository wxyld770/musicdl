FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/data \
    MUSICDL_DB=/data/player.sqlite3 \
    PYTHONPATH=/app/examples/claudeai-modern-web-music-player

WORKDIR /tmp/musicdl-build
COPY setup.py MANIFEST.in README.md LICENSE requirements.txt ./
COPY musicdl/ ./musicdl/
COPY examples/claudeai-modern-web-music-player/requirements.txt ./player-requirements.txt
RUN python -m pip install --no-cache-dir setuptools wheel \
    && PYTHONPATH="$PWD" python -m pip wheel --no-cache-dir --no-build-isolation --no-deps . -w dist \
    && python -m pip install --no-cache-dir dist/*.whl -r player-requirements.txt gunicorn \
    && python -m pip check \
    && rm -rf /tmp/musicdl-build

WORKDIR /app/examples/claudeai-modern-web-music-player
COPY examples/claudeai-modern-web-music-player/*.py ./
COPY examples/claudeai-modern-web-music-player/static/ ./static/
RUN mkdir -p downloads /data && chown 10001:10001 downloads /data
USER 10001:10001
EXPOSE 5082
# Source clients create a relative musicdl_outputs directory under the working directory.
CMD ["gunicorn", "--chdir", "/data", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:5082", "--access-logfile", "-", "app:app"]
