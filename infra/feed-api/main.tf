#
# MobilityData 2023
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

# This script deploys the Feed API cloud run service.
# The cloud run service is created with name: mobility-feed-api-${var.environment}
# Module output:
#   feed_api_uri: Main URI of the Feed API

# This make the google project information accessible only keeping the project_id as a parameter in the previous provider resource
data "google_project" "project" {
}

locals {
  env = {
    "FEEDS_DATABASE_URL" = {
      secret_id = "${var.environment}_FEEDS_DATABASE_URL"
    }
    "USERS_DATABASE_URL" = {
      secret_id = "${var.environment}_USERS_DATABASE_URL"
    }
    "BREVO_API_KEY" = {
      secret_id = "${var.environment}_BREVO_API_KEY"
    }
  }
  # Secrets used to open a GitHub issue and post a Slack message for each feed request. They are created
  # below from the values the deployer loads from 1Password, only when notifications are enabled.
  feed_request_secrets = var.feed_request_notifications_enabled ? toset([
    "FEED_REQUEST_GITHUB_TOKEN",
    "FEED_REQUEST_SLACK_WEBHOOK_URL",
  ]) : toset([])
  feed_request_secret_values = {
    "FEED_REQUEST_GITHUB_TOKEN"      = var.feed_request_github_token
    "FEED_REQUEST_SLACK_WEBHOOK_URL" = var.feed_request_slack_webhook_url
  }
  #  DEV and QA use the vpc connector
  vpc_connector_name = lower(var.environment) == "dev" ? "vpc-connector-qa" : "vpc-connector-${lower(var.environment)}"
  vpc_connector_project = lower(var.environment) == "dev" ? "mobility-feeds-qa" : var.project_id
  # Days the user data buckets' lifecycle rule waits past the retention period before deleting.
  user_data_lifecycle_margin_days = 7
  service_account_roles = [
    # Cloud Logging: allows writing logs to GCP
    "roles/logging.logWriter",
    # Cloud Trace: allows writing trace and span data
    "roles/cloudtrace.agent",
    # Cloud Monitoring: allows publishing custom metrics
    "roles/monitoring.metricWriter",
    # Serverless VPC Access: required to use a VPC connector
    "roles/vpcaccess.user"
  ]
    service_account_role_bindings = {
    for role in local.service_account_roles :
    "${role}" => {
      role    = role
      project = var.project_id
    }
  }
}

data "google_vpc_access_connector" "vpc_connector" {
  name = local.vpc_connector_name
  region = var.gcp_region
  project = local.vpc_connector_project
}

# Service account to execute the cloud run service
resource "google_service_account" "containers_service_account" {
  account_id   = "containers-service-account"
  display_name = "Containers Service Account"
}

# Mobility Feed API cloud run service instance.
resource "google_cloud_run_v2_service" "mobility-feed-api" {
  name     = "mobility-feed-api-${var.environment}"
  location = var.gcp_region
  ingress = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"

  template {
    service_account = google_service_account.containers_service_account.email

    # Use annotations for max instances on older provider(<6.0.0)
    annotations = {
      "run.googleapis.com/max-instances" = "50"
    }
    vpc_access {
      connector = data.google_vpc_access_connector.vpc_connector.id
      # PRIVATE_RANGES_ONLY so public egress (e.g. Brevo) bypasses the VPC, which has no Cloud NAT.
      egress = "PRIVATE_RANGES_ONLY"
    }
    containers {
      image = "${var.gcp_region}-docker.pkg.dev/${var.project_id}/${var.docker_repository_name}/${var.feed_api_service}:${var.feed_api_image_version}"
      env {
        name = "FEEDS_DATABASE_URL"
        value_source {
          secret_key_ref {
            secret = "${upper(var.environment)}_FEEDS_DATABASE_URL"
            version = "latest"
          }
        }
      }
      env {
        name = "USERS_DATABASE_URL"
        value_source {
          secret_key_ref {
            secret = "${upper(var.environment)}_USERS_DATABASE_URL"
            version = "latest"
          }
        }
      }
      env {
        name = "PROJECT_ID"
        value = data.google_project.project.project_id
      }
      env {
        name = "S2S_JWT_SECRET"
        value_source {
          secret_key_ref {
            secret = "${upper(var.environment)}_S2S_JWT_SECRET"
            version = "latest"
          }
        }
      }
      env {
        name = "BREVO_API_KEY"
        value_source {
          secret_key_ref {
            secret = "${upper(var.environment)}_BREVO_API_KEY"
            version = "latest"
          }
        }
      }
      env {
        name = "BREVO_API_ANNOUNCEMENTS_LIST_ID"
        value = var.brevo_api_announcements_list_id
      }
      env {
        name  = "USER_DATASETS_BUCKET_NAME"
        value = google_storage_bucket.user_datasets_bucket.name
      }
      env {
        name  = "USER_TASK_OUTPUTS_BUCKET_NAME"
        value = google_storage_bucket.user_task_outputs_bucket.name
      }
      env {
        name  = "USER_DATA_SERVICE_ACCOUNT"
        value = google_service_account.user_data_service_account.email
      }
      env {
        name  = "USER_DATA_RETENTION_DAYS"
        value = tostring(var.user_data_retention_days)
      }
      env {
        name  = "PARQUET_BUILD_REQUESTS_TOPIC"
        value = google_pubsub_topic.parquet_build_requests.id
      }
      env {
        name  = "FEED_REQUEST_NOTIFICATIONS_ENABLED"
        value = tostring(var.feed_request_notifications_enabled)
      }
      env {
        name  = "FEED_REQUEST_ISSUE_TITLE_PREFIX"
        value = var.feed_request_issue_title_prefix
      }
      dynamic "env" {
        for_each = local.feed_request_secrets
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret = google_secret_manager_secret.feed_request[env.key].secret_id
              # Not "latest": a new value must change the service, so that a deploy picks it up.
              version = google_secret_manager_secret_version.feed_request[env.key].version
            }
          }
        }
      }
      resources {
        limits = {
          cpu    = "1"
          memory = "4Gi"
        }
      }
    }
  }

  # A new revision only starts if the service account can already read its secrets.
  depends_on = [google_secret_manager_secret_iam_member.policy]
}

# Remove authentication from API endpoints
data "google_iam_policy" "noauth" {
  binding {
    role    = "roles/run.invoker"
    members = ["allUsers"]
  }
}

resource "google_cloud_run_service_iam_policy" "noauth" {
  location = google_cloud_run_v2_service.mobility-feed-api.location
  project  = google_cloud_run_v2_service.mobility-feed-api.project
  service  = google_cloud_run_v2_service.mobility-feed-api.name

  policy_data = data.google_iam_policy.noauth.policy_data
}

resource "google_secret_manager_secret" "feed_request" {
  for_each = local.feed_request_secrets

  project   = var.project_id
  secret_id = "${upper(var.environment)}_${each.key}"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "feed_request" {
  for_each = local.feed_request_secrets

  secret          = google_secret_manager_secret.feed_request[each.key].id
  secret_data     = local.feed_request_secret_values[each.key]
  deletion_policy = "DELETE" # Destroy old version when replaced to reduce cost

  lifecycle {
    # The running revision reads the old version until the service moves to the new one.
    create_before_destroy = true
    precondition {
      condition     = local.feed_request_secret_values[each.key] != ""
      error_message = "${each.key} is empty: check its 1Password reference in api-deployer.yml, or disable feed request notifications."
    }
  }
}

resource "google_secret_manager_secret_iam_member" "policy" {
  for_each = setunion(keys(local.env), local.feed_request_secrets)

  project = var.project_id
  secret_id = "${upper(var.environment)}_${each.key}"
  role = "roles/secretmanager.secretAccessor"
  member =  "serviceAccount:${google_service_account.containers_service_account.email}"

  depends_on = [google_secret_manager_secret.feed_request]
}


resource "google_project_iam_member" "containers_service_account_roles" {
  for_each = local.service_account_role_bindings

  project = each.value.project
  role    = each.value.role
  member  = "serviceAccount:${google_service_account.containers_service_account.email}"
}

# Users' data: the private bucket holding the datasets users upload. Users only write to it,
# through URLs the API signs, and never read from it. CORS allows any origin: the signature is the
# authorization.
resource "google_storage_bucket" "user_datasets_bucket" {
  name                        = "mobility-feeds-user-datasets-${var.environment}"
  location                    = var.gcp_region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  cors {
    origin = ["*"]
    method = ["PUT"]
    # The upload must send these headers exactly as signed, so the browser's preflight needs them allowed.
    response_header = ["Content-Type", "x-goog-content-length-range", "x-goog-if-generation-match"]
    max_age_seconds = 3600
  }
  # Safety net only. A dataset expires var.user_data_retention_days after it is created, and the API
  # deletes its files then. This rule removes what the API misses (objects without a row, such as
  # abandoned uploads or a failed delete), and runs later than the retention so it never deletes the
  # files of a dataset that is still live.
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = var.user_data_retention_days + local.user_data_lifecycle_margin_days
    }
  }
}

# Users' data: the public bucket holding the output of users' tasks, such as converted datasets.
# Anyone can read an object by its exact name, but nobody can list the bucket, so a file is only
# reachable through the URL the API returns, whose path holds the task's random id. Deleting the
# files is the only way to revoke a URL.
resource "google_storage_bucket" "user_task_outputs_bucket" {
  name                        = "mobility-feeds-user-task-outputs-${var.environment}"
  location                    = var.gcp_region
  uniform_bucket_level_access = true
  public_access_prevention    = "inherited"

  cors {
    origin = ["*"]
    method = ["GET", "HEAD"]
    # Parquet readers in the browser fetch parts of a file with Range requests.
    response_header = ["Content-Type", "Content-Length", "Content-Range", "Range", "ETag"]
    max_age_seconds = 3600
  }
  # Safety net only, as for the datasets bucket.
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = var.user_data_retention_days + local.user_data_lifecycle_margin_days
    }
  }
}

# Read by exact object name only. roles/storage.objectViewer would also allow listing the bucket,
# which would expose every dataset.
resource "google_storage_bucket_iam_member" "user_task_outputs_public_read" {
  bucket = google_storage_bucket.user_task_outputs_bucket.name
  role   = "roles/storage.legacyObjectReader"
  member = "allUsers"
}

# The only principal that can write to the user data buckets. The API impersonates it to sign upload
# URLs, so the API's own service account never holds bucket permissions.
resource "google_service_account" "user_data_service_account" {
  account_id   = "user-data-storage"
  display_name = "User data storage"
}

resource "google_storage_bucket_iam_member" "user_data_service_account_objects" {
  for_each = {
    datasets     = google_storage_bucket.user_datasets_bucket.name
    task_outputs = google_storage_bucket.user_task_outputs_bucket.name
  }
  bucket = each.value
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.user_data_service_account.email}"
}

# Lets the API sign URLs as the user data service account (IAM Credentials signBlob).
resource "google_service_account_iam_member" "containers_sign_as_user_data" {
  service_account_id = google_service_account.user_data_service_account.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.containers_service_account.email}"
}

# Requests to convert a dataset to Parquet, handled by the parquet-build-trigger function. The datasets
# bucket notifies it of every finished upload, and the API publishes here when it finds an upload whose
# conversion has not started, in case that notification was lost.
resource "google_pubsub_topic" "parquet_build_requests" {
  name = "parquet-build-requests-${var.environment}"
}

data "google_storage_project_service_account" "gcs_service_agent" {
}

resource "google_pubsub_topic_iam_member" "parquet_build_requests_publishers" {
  for_each = {
    gcs_notifications = "serviceAccount:${data.google_storage_project_service_account.gcs_service_agent.email_address}"
    api               = "serviceAccount:${google_service_account.containers_service_account.email}"
  }
  topic  = google_pubsub_topic.parquet_build_requests.id
  role   = "roles/pubsub.publisher"
  member = each.value
}

# Every object finished in the datasets bucket. The trigger only acts on uploads, which it tells apart
# by their object names; GCS notifications cannot filter on a pattern.
resource "google_storage_notification" "user_datasets_uploaded" {
  bucket         = google_storage_bucket.user_datasets_bucket.name
  topic          = google_pubsub_topic.parquet_build_requests.id
  payload_format = "JSON_API_V1"
  event_types    = ["OBJECT_FINALIZE"]
  depends_on     = [google_pubsub_topic_iam_member.parquet_build_requests_publishers]
}

output "feed_api_uri" {
  value       = google_cloud_run_v2_service.mobility-feed-api.uri
  description = "Main URI of the Feed API"
}

output "feed_api_name" {
  value       = google_cloud_run_v2_service.mobility-feed-api.name
  description = "Main URI of the Feed API"
}

output "user_datasets_bucket_name" {
  value       = google_storage_bucket.user_datasets_bucket.name
  description = "Private bucket holding the datasets users upload"
}

output "user_task_outputs_bucket_name" {
  value       = google_storage_bucket.user_task_outputs_bucket.name
  description = "Public bucket holding the output of users' tasks"
}

output "user_data_service_account_email" {
  value       = google_service_account.user_data_service_account.email
  description = "Service account that can write to the user data buckets"
}

output "user_data_service_account_name" {
  value       = google_service_account.user_data_service_account.name
  description = "Resource name of the user data service account, for IAM bindings"
}

output "parquet_build_requests_topic_id" {
  value       = google_pubsub_topic.parquet_build_requests.id
  description = "Topic the parquet-build-trigger function handles"
}
