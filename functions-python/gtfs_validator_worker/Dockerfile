# Build context: this folder, after `scripts/function-python-build.sh --function_name
# gtfs_validator_worker` has resolved the shared code into .dist/build.
# Built by scripts/gtfs-validator-worker-build-push.sh, which reads the jar pin from
# validator.json.
FROM python:3.11-slim-bookworm

ARG VALIDATOR_JAR_URL
ARG VALIDATOR_JAR_SHA256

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
