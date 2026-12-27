FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY deploy/requirements.txt /tmp/requirements.txt
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements.txt
COPY viot/ viot/
COPY demo/ demo/
COPY web/ web/
USER 10001:10001
CMD ["python", "-m", "demo.run"]
