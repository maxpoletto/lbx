FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY lbx ./lbx
RUN pip install --no-cache-dir '.[server,s3]' \
    && useradd --uid 10001 --create-home lbx \
    && mkdir /data && chown lbx:lbx /data
USER lbx
ENV LBX_DATA_DIR=/data PYTHONUNBUFFERED=1 LBX_SQLITE_JOURNAL=WAL
VOLUME /data
EXPOSE 8001
CMD ["gunicorn", "--bind", "0.0.0.0:8001", "--workers", "1", "--threads", "4", "--timeout", "180", "lbx.web:create_app()"]
