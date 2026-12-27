FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY deploy/requirements.txt /tmp/requirements.txt
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.txt
COPY viot/*.py viot/
COPY demo/*.py demo/
COPY web/en.html web/index.html web/style.css web/
COPY web/js/*.js web/js/
COPY web/fonts/ web/fonts/
COPY web/vendor/ web/vendor/
COPY deploy/runtime.py deploy/runtime.py
COPY RELEASE RELEASE
ARG FLEET_RELEASE
RUN test -n "$FLEET_RELEASE" && test "$(cat RELEASE)" = "$FLEET_RELEASE"
LABEL org.opencontainers.image.version=$FLEET_RELEASE
USER 10001:10001
HEALTHCHECK --interval=25s --timeout=7s --start-period=90s --retries=3 CMD ["python", "-m", "deploy.runtime", "--health"]
CMD ["python", "-m", "deploy.runtime"]
