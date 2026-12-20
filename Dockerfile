# syntax=docker/dockerfile:1
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS python

FROM python AS builder
WORKDIR /build
RUN python -m pip install --no-cache-dir uv==0.13.10
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY tools/release.py tools/
COPY lbx ./lbx
ARG LBX_REVISION=local
RUN python tools/release.py /bundle --revision "$LBX_REVISION" --s3

FROM python AS server
WORKDIR /app
RUN --mount=type=bind,from=builder,source=/bundle,target=/bundle \
    python -m pip install --no-cache-dir --no-index --require-hashes \
      --find-links=/bundle/wheels -r /bundle/requirements.txt \
    && python -m pip check \
    && useradd --uid 10001 --create-home lbx \
    && mkdir /data && chown lbx:lbx /data
COPY --from=builder /bundle/release.json ./
USER lbx
ENV LBX_DATA_DIR=/data PYTHONUNBUFFERED=1 LBX_SQLITE_JOURNAL=WAL
VOLUME /data
EXPOSE 8001
CMD ["gunicorn", "--bind", "0.0.0.0:8001", "--workers", "1", "--threads", "4", "--timeout", "180", "lbx.web:create_app()"]
