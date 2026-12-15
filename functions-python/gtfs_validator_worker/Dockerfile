# Build context: this folder, after `scripts/function-python-build.sh --function_name
# gtfs_validator_worker` has resolved the shared code into .dist/build.
# Built by scripts/gtfs-validator-worker-build-push.sh.

# The validator release, pinned by tag and digest; Dependabot bumps both.
FROM ghcr.io/mobilitydata/gtfs-validator:9.0.1@sha256:8449ff2663fb041b23caacaf3b3335e900e748da705410a9ffbc51d37fe0669b AS validator

FROM python:3.11-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-17-jre-headless \
    && rm -rf /var/lib/apt/lists/*

COPY --from=validator /gtfs-validator-cli.jar /opt/gtfs-validator/gtfs-validator-cli.jar

WORKDIR /app
COPY .dist/build/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY .dist/build/ .

ENV VALIDATOR_JAR=/opt/gtfs-validator/gtfs-validator-cli.jar \
    PYTHONUNBUFFERED=1 \
    PORT=8080

CMD exec uvicorn main:app --host 0.0.0.0 --port ${PORT} --workers 1
