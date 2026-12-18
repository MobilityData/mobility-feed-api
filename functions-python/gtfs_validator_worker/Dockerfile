# Build context: this folder, after `scripts/function-python-build.sh --function_name
# gtfs_validator_worker` has resolved the shared code into .dist/build.
# Built by scripts/gtfs-validator-worker-build-push.sh.

FROM python:3.11-slim-bookworm

# The GitHub release asset, not the GHCR image: the image's jar is a -SNAPSHOT build.
ARG VALIDATOR_JAR_URL=https://github.com/MobilityData/gtfs-validator/releases/download/v9.0.1/gtfs-validator-9.0.1-cli.jar
ARG VALIDATOR_JAR_SHA256=59616efa88ea0abe83feb00bc961f925e7ac6ea5629bf5e0ca8a1cc6cc4e2ccb

RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-17-jre-headless curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/gtfs-validator \
    && curl -fsSL -o /opt/gtfs-validator/gtfs-validator-cli.jar "${VALIDATOR_JAR_URL}" \
    && echo "${VALIDATOR_JAR_SHA256}  /opt/gtfs-validator/gtfs-validator-cli.jar" | sha256sum -c -

WORKDIR /app
COPY .dist/build/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY .dist/build/ .

ENV VALIDATOR_JAR=/opt/gtfs-validator/gtfs-validator-cli.jar \
    PYTHONUNBUFFERED=1 \
    PORT=8080

CMD exec uvicorn main:app --host 0.0.0.0 --port ${PORT} --workers 1
