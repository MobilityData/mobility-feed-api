#!/bin/bash
#
#  MobilityData 2026
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Builds the GTFS validation worker image and pushes it to Artifact Registry as
# <region>-docker.pkg.dev/<project_id>/<repo_name>/gtfs-validator-worker:<version>-v<validator version>
# The validator jar comes from functions-python/gtfs_validator_worker/validator.json.
#
# Usage: gtfs-validator-worker-build-push.sh -project_id <id> -region <region> -repo_name <repo> -version <version>

set -euo pipefail

while [[ $# -gt 0 ]]; do
  case "$1" in
    -project_id) PROJECT_ID="$2"; shift 2 ;;
    -region) REGION="$2"; shift 2 ;;
    -repo_name) REPO_NAME="$2"; shift 2 ;;
    -version) VERSION="$2"; shift 2 ;;
    *) echo "Unknown option $1"; exit 1 ;;
  esac
done

: "${PROJECT_ID:?-project_id is required}"
: "${REGION:?-region is required}"
: "${REPO_NAME:?-repo_name is required}"
: "${VERSION:?-version is required}"

SCRIPT_PATH="$(dirname -- "${BASH_SOURCE[0]}")"
WORKER_PATH="$SCRIPT_PATH/../functions-python/gtfs_validator_worker"
PIN="$WORKER_PATH/validator.json"

VALIDATOR_VERSION=$(jq -r .version "$PIN")
DOCKER_TAG=${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO_NAME}/gtfs-validator-worker:${VERSION}-v${VALIDATOR_VERSION}

"$SCRIPT_PATH/function-python-build.sh" --function_name gtfs_validator_worker

docker buildx build --push --platform linux/amd64 \
  --build-arg VALIDATOR_JAR_URL="$(jq -r .jar_url "$PIN")" \
  --build-arg VALIDATOR_JAR_SHA256="$(jq -r .sha256 "$PIN")" \
  -t "$DOCKER_TAG" "$WORKER_PATH"
