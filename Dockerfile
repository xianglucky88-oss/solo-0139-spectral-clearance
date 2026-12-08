ARG PYTHON_BASE=python:3.11.2-slim-bullseye
FROM ${PYTHON_BASE}
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SPECTRAGATE_DB=/data/calibration.sqlite3
COPY spectragate /app/spectragate
COPY scripts /app/scripts
RUN python -c "import sys; assert sys.version_info[:3] == (3, 11, 2)" \
    && python -m compileall -q /app/spectragate \
    && mkdir /data && chown nobody:nogroup /data
USER nobody
EXPOSE 8080
CMD ["python", "-m", "spectragate", "--host", "0.0.0.0"]
