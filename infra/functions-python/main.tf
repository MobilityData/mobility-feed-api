terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 5.34.0"
    }
    # For in-memory volumes on Cloud Run v2 services, which 5.34.0 does not have.
    google-beta = {
      source = "hashicorp/google-beta"
    }
  }
}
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

locals {
  # plantimestamp() keeps queue names known at plan time; with timestamp() the google provider drops
  # every key of an environment_variables map that references them and the apply fails.
  deployment_timestamp   = formatdate("YYYYMMDDhhmmss", plantimestamp())
  function_tokens_config = jsondecode(file("${path.module}../../../functions-python/tokens/function_config.json"))
  function_tokens_zip    = "${path.module}/../../functions-python/tokens/.dist/tokens.zip"

  #  DEV and QA use the vpc connector
  vpc_connector_name    = lower(var.environment) == "dev" ? "vpc-connector-qa" : "vpc-connector-${lower(var.environment)}"
  vpc_connector_project = lower(var.environment) == "dev" ? "mobility-feeds-qa" : var.project_id

  function_process_validation_report_config = jsondecode(file("${path.module}/../../functions-python/process_validation_report/function_config.json"))
  function_process_validation_report_zip    = "${path.module}/../../functions-python/process_validation_report/.dist/process_validation_report.zip"
  public_hosted_datasets_url                = lower(var.environment) == "prod" ? "https://${var.public_hosted_datasets_dns}" : "https://${var.environment}-${var.public_hosted_datasets_dns}"

  function_gbfs_validation_report_config = jsondecode(file("${path.module}/../../functions-python/gbfs_validator/function_config.json"))
  function_gbfs_validation_report_zip    = "${path.module}/../../functions-python/gbfs_validator/.dist/gbfs_validator.zip"

  function_reverse_geolocation_populate_config = jsondecode(file("${path.module}/../../functions-python/reverse_geolocation_populate/function_config.json"))
  function_reverse_geolocation_populate_zip    = "${path.module}/../../functions-python/reverse_geolocation_populate/.dist/reverse_geolocation_populate.zip"

  function_operations_api_config = jsondecode(file("${path.module}/../../functions-python/operations_api/function_config.json"))
  function_operations_api_zip    = "${path.module}/../../functions-python/operations_api/.dist/operations_api.zip"

  function_backfill_dataset_service_date_range_config = jsondecode(file("${path.module}/../../functions-python/backfill_dataset_service_date_range/function_config.json"))
  function_backfill_dataset_service_date_range_zip    = "${path.module}/../../functions-python/backfill_dataset_service_date_range/.dist/backfill_dataset_service_date_range.zip"

  function_reverse_geolocation_config = jsondecode(file("${path.module}/../../functions-python/reverse_geolocation/function_config.json"))
  function_reverse_geolocation_zip    = "${path.module}/../../functions-python/reverse_geolocation/.dist/reverse_geolocation.zip"

  function_update_feed_status_config = jsondecode(file("${path.module}/../../functions-python/update_feed_status/function_config.json"))
  function_update_feed_status_zip    = "${path.module}/../../functions-python/update_feed_status/.dist/update_feed_status.zip"

  function_export_csv_config = jsondecode(file("${path.module}/../../functions-python/export_csv/function_config.json"))
  function_export_csv_zip    = "${path.module}/../../functions-python/export_csv/.dist/export_csv.zip"

  function_tasks_executor_config = jsondecode(file("${path.module}/../../functions-python/tasks_executor/function_config.json"))
  function_tasks_executor_zip    = "${path.module}/../../functions-python/tasks_executor/.dist/tasks_executor.zip"

  function_pmtiles_builder_config = jsondecode(file("${path.module}/../../functions-python/pmtiles_builder/function_config.json"))
  function_pmtiles_builder_zip    = "${path.module}/../../functions-python/pmtiles_builder/.dist/pmtiles_builder.zip"

  function_gtfs_datasets_comparer_config = jsondecode(file("${path.module}/../../functions-python/gtfs_datasets_comparer/function_config.json"))
  function_gtfs_datasets_comparer_zip    = "${path.module}/../../functions-python/gtfs_datasets_comparer/.dist/gtfs_datasets_comparer.zip"

  function_gtfs_file_data_extractor_config = jsondecode(file("${path.module}/../../functions-python/gtfs_file_data_extractor/function_config.json"))
  function_gtfs_file_data_extractor_zip    = "${path.module}/../../functions-python/gtfs_file_data_extractor/.dist/gtfs_file_data_extractor.zip"

  function_parquet_builder_config = jsondecode(file("${path.module}/../../functions-python/parquet_builder/function_config.json"))
  # Parquet builds are routed to one of these by the Operations API, on the largest
  # single uncompressed file in the dataset. The bands are measured, not guessed: of
  # 4277 feeds the median archive is 0.2 MB and only 31 exceed 100 MB, while about ten
  # have a single member over 1 GB and the worst has one of 4.8 GB.
  #
  # Two rules set the numbers:
  #  - `volume` must hold the largest member plus its Parquet output. It is carved OUT
  #    of `memory`, not added to it: limit_gcp_memory subtracts it to set RLIMIT_AS.
  #  - the process budget left over (memory - volume - 200MiB) tracks `duckdb_memory`
  #    plus ~330 MB, because RSS stops growing once DuckDB hits its cap. It does not
  #    scale with the feed, which is why the volume is what changes between rungs.
  parquet_builder_sizes = {
    s = {
      # 3Gi, for a 1848 MiB budget. At 2Gi the budget was 824 MiB and DuckDB died with
      # OutOfMemoryException on a 41.7 MB feed: measured VMS is ~816 MB on a 0.7 MB
      # feed, so there was nothing left. Baseline VMS is ~550 MB before any work.
      memory         = "3Gi"
      cpu            = "1"
      volume         = "1Gi"
      duckdb_memory  = "512MB"
      max_instances  = 60
      max_dispatches = 40
    }
    m = {
      # 7Gi, for a 3896 MiB budget. At 6Gi it worked, but peak VMS reached 2297 MB of a
      # 2872 MiB budget (80%) on a 1332 MB member, and the band admits up to 1.5 GB.
      memory         = "7Gi"
      cpu            = "2"
      volume         = "3Gi"
      duckdb_memory  = "1GB"
      max_instances  = 40
      max_dispatches = 20
    }
    l = {
      # 16Gi, for a 7992 MiB budget. Measured peak VMS is 5571 MB (70%); peak RSS is
      # only 2496 MB, which is why sizing this from RSS put it at 3896 MiB and killed
      # mdb-2014 with MemoryError. VMS runs ~2.2-2.8x the DuckDB cap - size from that.
      memory         = "16Gi"
      cpu            = "4"
      volume         = "8Gi"
      duckdb_memory  = "2GB"
      max_instances  = local.function_parquet_builder_config.max_instance_count
      max_dispatches = 5
    }
  }
  function_parquet_builder_zip = "${path.module}/../../functions-python/parquet_builder/.dist/parquet_builder.zip"

  function_parquet_build_trigger_config = jsondecode(file("${path.module}/../../functions-python/parquet_build_trigger/function_config.json"))
  function_parquet_build_trigger_zip    = "${path.module}/../../functions-python/parquet_build_trigger/.dist/parquet_build_trigger.zip"
}

locals {
  all_secret_dicts = concat(
    local.function_tokens_config.secret_environment_variables,
    local.function_process_validation_report_config.secret_environment_variables,
    local.function_gbfs_validation_report_config.secret_environment_variables,
    local.function_backfill_dataset_service_date_range_config.secret_environment_variables,
    local.function_update_feed_status_config.secret_environment_variables,
    local.function_export_csv_config.secret_environment_variables,
    local.function_tasks_executor_config.secret_environment_variables,
    local.function_pmtiles_builder_config.secret_environment_variables,
    local.function_gtfs_datasets_comparer_config.secret_environment_variables,
    local.function_gtfs_file_data_extractor_config.secret_environment_variables,
    local.function_parquet_builder_config.secret_environment_variables,
    local.function_parquet_build_trigger_config.secret_environment_variables
  )

  # Remove duplicates by key, keeping the first occurrence
  unique_secret_dicts = [
    for i, s in local.all_secret_dicts :
    s if index([
      for j in local.all_secret_dicts : j.key
    ], s.key) == i
  ]

  # Convert to a map for for_each
  unique_secret_dict_map = {
    for s in local.unique_secret_dicts : s.key => s
  }
}


data "google_vpc_access_connector" "vpc_connector" {
  name    = local.vpc_connector_name
  region  = var.gcp_region
  project = local.vpc_connector_project
}

# Service account to execute the cloud functions
resource "google_service_account" "functions_service_account" {
  account_id   = "functions-service-account"
  display_name = "Functions Service Account"
}

resource "google_storage_bucket" "functions_bucket" {
  name     = "mobility-feeds-functions-python-${var.environment}"
  location = "us"
}

resource "google_storage_bucket" "gbfs_snapshots_bucket" {
  location = var.gcp_region
  name     = "${var.gbfs_bucket_name}-${var.environment}"
  cors {
    origin          = ["*"]
    method          = ["GET"]
    response_header = ["*"]
  }
}

resource "google_storage_bucket" "sitemap_bucket" {
  location                    = var.gcp_region
  name                        = "mobilitydatabase-sitemap-${var.environment}"
  uniform_bucket_level_access = true
  cors {
    origin          = ["*"]
    method          = ["GET"]
    response_header = ["*"]
  }
}

# Public, unauthenticated read access so sitemap.xml can be fetched directly
# (e.g. by the Next.js web app) without a GCP identity. Uniform bucket-level
# access is on for this bucket, so per-object ACLs (blob.make_public()) don't
# apply here — public read has to be granted at the bucket level instead.
resource "google_storage_bucket_iam_member" "sitemap_bucket_public_read" {
  bucket = google_storage_bucket.sitemap_bucket.name
  role   = "roles/storage.objectViewer"
  member = "allUsers"
}

resource "google_storage_bucket_iam_member" "datasets_bucket_functions_service_account" {
  bucket = var.datasets_bucket_name
  role   = "roles/storage.admin"
  member = "serviceAccount:${google_service_account.functions_service_account.email}"
}

resource "google_project_iam_member" "datasets_bucket_functions_service_account" {
  project = var.project_id
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
  role    = "roles/storage.admin"
}

# Cloud function source code zip files:
# 1. Tokens
resource "google_storage_bucket_object" "function_token_zip" {
  name   = "tokens-${substr(filebase64sha256(local.function_tokens_zip), 0, 10)}.zip"
  bucket = google_storage_bucket.functions_bucket.name
  source = local.function_tokens_zip
}

# 3. Process validation report
resource "google_storage_bucket_object" "process_validation_report_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "process-validation-report-${substr(filebase64sha256(local.function_process_validation_report_zip), 0, 10)}.zip"
  source = local.function_process_validation_report_zip
}

# 4. GBFS validation report (was previously #5)
resource "google_storage_bucket_object" "gbfs_validation_report_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "gbfs-validator-${substr(filebase64sha256(local.function_gbfs_validation_report_zip), 0, 10)}.zip"
  source = local.function_gbfs_validation_report_zip
}

# 6. Feed sync dispatcher transitland - Deleted
# # 7. Feed sync process transitland - Deleted

# 8. Operations API
resource "google_storage_bucket_object" "operations_api_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "operations-api-${substr(filebase64sha256(local.function_operations_api_zip), 0, 10)}.zip"
  source = local.function_operations_api_zip
}

# 9. Backfill Gtfs Datasets Service Date Range
resource "google_storage_bucket_object" "backfill_dataset_service_date_range_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "backfill-dataset-service-date-range-${substr(filebase64sha256(local.function_backfill_dataset_service_date_range_zip), 0, 10)}.zip"
  source = local.function_backfill_dataset_service_date_range_zip
}

# 10. Export CSV
resource "google_storage_bucket_object" "export_csv_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "export-csv-${substr(filebase64sha256(local.function_export_csv_zip), 0, 10)}.zip"
  source = local.function_export_csv_zip
}

# 11. Update Feed Status
resource "google_storage_bucket_object" "update_feed_status_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "backfill-dataset-service-date-range-${substr(filebase64sha256(local.function_update_feed_status_zip), 0, 10)}.zip"
  source = local.function_update_feed_status_zip
}

# 12. Reverse geolocation populate
resource "google_storage_bucket_object" "reverse_geolocation_populate_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "reverse-geolocation-populate-${substr(filebase64sha256(local.function_reverse_geolocation_populate_zip), 0, 10)}.zip"
  source = local.function_reverse_geolocation_populate_zip
}

# 13. Reverse geolocation
resource "google_storage_bucket_object" "reverse_geolocation_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "reverse-geolocation-${substr(filebase64sha256(local.function_reverse_geolocation_zip), 0, 10)}.zip"
  source = local.function_reverse_geolocation_zip
}

# 14. Task Executor
resource "google_storage_bucket_object" "tasks_executor_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "task-executor-${substr(filebase64sha256(local.function_tasks_executor_zip), 0, 10)}.zip"
  source = local.function_tasks_executor_zip
}

# 15. PMTiles Builder
resource "google_storage_bucket_object" "pmtiles_builder_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "pmtiles-${substr(filebase64sha256(local.function_pmtiles_builder_zip), 0, 10)}.zip"
  source = local.function_pmtiles_builder_zip
}

# 18. Parquet Builder
resource "google_storage_bucket_object" "parquet_builder_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "parquet-builder-${substr(filebase64sha256(local.function_parquet_builder_zip), 0, 10)}.zip"
  source = local.function_parquet_builder_zip
}

# 18.1 Parquet Build Trigger
resource "google_storage_bucket_object" "parquet_build_trigger_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "parquet-build-trigger-${substr(filebase64sha256(local.function_parquet_build_trigger_zip), 0, 10)}.zip"
  source = local.function_parquet_build_trigger_zip
}

# 16. GTFS Change Tracker
resource "google_storage_bucket_object" "gtfs_datasets_comparer_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "gtfs-datasets-comparer-${substr(filebase64sha256(local.function_gtfs_datasets_comparer_zip), 0, 10)}.zip"
  source = local.function_gtfs_datasets_comparer_zip
}

# 17. GTFS File Data Extractor
resource "google_storage_bucket_object" "gtfs_file_data_extractor_zip" {
  bucket = google_storage_bucket.functions_bucket.name
  name   = "gtfs-file-data-extractor-${substr(filebase64sha256(local.function_gtfs_file_data_extractor_zip), 0, 10)}.zip"
  source = local.function_gtfs_file_data_extractor_zip
}

# Web app revalidation secret
resource "google_secret_manager_secret" "web_app_revalidate_secret" {
  project   = var.project_id
  secret_id = "${upper(var.environment)}_WEB_APP_REVALIDATE_SECRET"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "web_app_revalidate_secret_version" {
  secret          = google_secret_manager_secret.web_app_revalidate_secret.id
  secret_data     = var.web_app_revalidate_secret
  deletion_policy = "DELETE" # Destroy old version when replaced to reduce cost
}

# Secrets access
resource "google_secret_manager_secret_iam_member" "secret_iam_member" {
  for_each = local.unique_secret_dict_map

  project = var.project_id
  # The secret_id is the current item in the set. Since these are unique keys, we use each.value to access it.
  secret_id = lookup(each.value, "secret", "${upper(var.environment)}_${each.value["key"]}")
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.functions_service_account.email}"

  depends_on = [google_secret_manager_secret.web_app_revalidate_secret]
}

# Cloud function definitions
# 1. functions-python/tokens cloud function
resource "google_cloudfunctions2_function" "tokens" {
  name        = local.function_tokens_config.name
  description = local.function_tokens_config.description
  location    = var.gcp_region
  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_tokens_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.function_token_zip.name
      }
    }
  }
  service_config {
    available_memory                 = local.function_tokens_config.memory
    timeout_seconds                  = local.function_tokens_config.timeout
    available_cpu                    = local.function_tokens_config.available_cpu
    max_instance_request_concurrency = local.function_tokens_config.max_instance_request_concurrency
    max_instance_count               = local.function_tokens_config.max_instance_count
    min_instance_count               = local.function_tokens_config.min_instance_count
    dynamic "secret_environment_variables" {
      for_each = local.function_tokens_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
    service_account_email = google_service_account.functions_service_account.email
    ingress_settings      = local.function_tokens_config.ingress_settings
  }
}

# 3. functions/validation_report_processor
# 3.1 functions/validation_report_processor cloud function
# Create a queue for the cloud tasks
# Concurrent dispatches match the function's total capacity (instances x per-instance concurrency),
# so the queue doesn't send requests that Cloud Run rejects with 429 and burn task retries.
# The name of the queue need to be dynamic due to GCP limitations
# references:
#   - https://cloud.google.com/tasks/docs/deleting-appengine-queues-and-tasks#deleting_queues
#   - https://issuetracker.google.com/issues/263947953
resource "google_cloud_tasks_queue" "cloud_tasks_2x_rate_queue" {
  name     = "cloud-tasks-2x-rate-queue-${var.environment}-${local.deployment_timestamp}"
  location = var.gcp_region

  rate_limits {
    max_concurrent_dispatches = local.function_process_validation_report_config.max_instance_count * local.function_process_validation_report_config.max_instance_request_concurrency
    max_dispatches_per_second = 1
  }

  retry_config {
    # This will make the cloud task retry for ~two hours
    max_attempts  = 120
    min_backoff   = "20s"
    max_backoff   = "60s"
    max_doublings = 2
  }
}

output "processing_report_cloud_task_name" {
  value = google_cloud_tasks_queue.cloud_tasks_2x_rate_queue.name
}

resource "google_cloudfunctions2_function" "process_validation_report" {
  name        = local.function_process_validation_report_config.name
  description = local.function_process_validation_report_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]
  project     = var.project_id
  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_process_validation_report_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.process_validation_report_zip.name
      }
    }
  }
  service_config {
    available_memory              = local.function_process_validation_report_config.memory
    available_cpu                 = local.function_process_validation_report_config.available_cpu
    timeout_seconds               = local.function_process_validation_report_config.timeout
    vpc_connector                 = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings = "PRIVATE_RANGES_ONLY"

    environment_variables = {
      ENVIRONMENT             = var.environment
      PROJECT_ID              = var.project_id
      GCP_REGION              = var.gcp_region
      SERVICE_ACCOUNT_EMAIL   = google_service_account.functions_service_account.email
      FILES_ENDPOINT          = local.public_hosted_datasets_url
      MATERIALIZED_VIEW_QUEUE = google_cloud_tasks_queue.refresh_materialized_view_task_queue.name
      WEB_REVALIDATION_QUEUE  = google_cloud_tasks_queue.web_revalidation_task_queue.name
      # prevents multiline logs from being truncated on GCP console
      PYTHONNODEBUGRANGES = 0
    }
    dynamic "secret_environment_variables" {
      for_each = local.function_process_validation_report_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }
    service_account_email            = google_service_account.functions_service_account.email
    max_instance_request_concurrency = local.function_process_validation_report_config.max_instance_request_concurrency
    max_instance_count               = local.function_process_validation_report_config.max_instance_count
    min_instance_count               = local.function_process_validation_report_config.min_instance_count
  }
}

# 3.2 functions/compute_validation_report_counters cloud function
resource "google_cloudfunctions2_function" "compute_validation_report_counters" {
  name        = "compute-validation-report-counters"
  description = "Cloud function to compute counters for validation reports"
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]
  project     = var.project_id

  build_config {
    runtime     = var.python_runtime
    entry_point = "compute_validation_report_counters"
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.process_validation_report_zip.name
      }
    }
  }

  service_config {
    available_memory              = "512Mi"
    available_cpu                 = "1"
    timeout_seconds               = 300
    vpc_connector                 = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings = "PRIVATE_RANGES_ONLY"

    environment_variables = {
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      PYTHONNODEBUGRANGES   = 0
    }

    dynamic "secret_environment_variables" {
      for_each = local.function_process_validation_report_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }

    service_account_email            = google_service_account.functions_service_account.email
    max_instance_request_concurrency = 1
    max_instance_count               = 1
    min_instance_count               = 0
  }
}

# 4. functions/gbfs_validator cloud function
# 5.1 Create Pub/Sub topic
resource "google_pubsub_topic" "validate_gbfs_feed" {
  name = "validate-gbfs-feed"
}

# 5.2 Create batch function that publishes to the Pub/Sub topic
resource "google_cloudfunctions2_function" "gbfs_validator_batch" {
  name        = "${local.function_gbfs_validation_report_config.name}-batch"
  description = local.function_gbfs_validation_report_config.description
  location    = var.gcp_region
  depends_on  = [google_project_iam_member.event-receiving, google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = "${local.function_gbfs_validation_report_config.entry_point}_batch"
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.gbfs_validation_report_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      PUBSUB_TOPIC_NAME     = google_pubsub_topic.validate_gbfs_feed.name
      PYTHONNODEBUGRANGES   = 0
      FEEDS_LIMIT           = lower(var.environment) == "dev" ? "10" : null
    }
    available_memory                 = "1Gi"
    timeout_seconds                  = local.function_gbfs_validation_report_config.timeout
    available_cpu                    = local.function_gbfs_validation_report_config.available_cpu
    max_instance_request_concurrency = local.function_gbfs_validation_report_config.max_instance_request_concurrency
    max_instance_count               = local.function_gbfs_validation_report_config.max_instance_count
    min_instance_count               = local.function_gbfs_validation_report_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = "ALLOW_ALL"
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"
    dynamic "secret_environment_variables" {
      for_each = local.function_gbfs_validation_report_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# Schedule the batch function to run daily (version extraction and validation only)
resource "google_cloud_scheduler_job" "gbfs_validator_batch_scheduler" {
  name        = "gbfs-validator-batch-scheduler-${var.environment}"
  description = "Schedule the gbfs-validator-batch function for daily version extraction and validation"
  time_zone   = "Etc/UTC"
  schedule    = var.gbfs_scheduler_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.gbfs_validator_batch, google_cloudfunctions2_function_iam_member.gbfs_validator_batch_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.gbfs_validator_batch.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"extract_geolocation\": false}")
  }
  attempt_deadline = "320s"
}

# Schedule the batch function to run weekly for geolocation extraction
resource "google_cloud_scheduler_job" "gbfs_geolocation_batch_scheduler" {
  name        = "gbfs-geolocation-batch-scheduler-${var.environment}"
  description = "Schedule the gbfs-validator-batch function for weekly geolocation extraction"
  time_zone   = "Etc/UTC"
  schedule    = var.gbfs_geolocation_scheduler_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.gbfs_validator_batch, google_cloudfunctions2_function_iam_member.gbfs_validator_batch_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.gbfs_validator_batch.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"extract_geolocation\": true}")
  }
  attempt_deadline = "320s"
}

# Schedule the JBDA import function to run monthly
resource "google_cloud_scheduler_job" "jbda_import_schedule" {
  name        = "jbda-import-scheduler-${var.environment}"
  description = "Schedule the jbda import function"
  time_zone   = "Etc/UTC"
  schedule    = var.jbda_scheduler_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"jbda_import\", \"payload\": {\"dry_run\": false}}")
  }
  attempt_deadline = "320s"
}

# Schedule the ODPT import function to run monthly
resource "google_cloud_scheduler_job" "odpt_import_schedule" {
  name        = "odpt-import-scheduler-${var.environment}"
  description = "Schedule the odpt import function"
  time_zone   = "Etc/UTC"
  schedule    = var.odpt_scheduler_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"odpt_import\", \"payload\": {\"dry_run\": false}}")
  }
  attempt_deadline = "320s"
}

# Schedule the TDG import function to run monthly
resource "google_cloud_scheduler_job" "tdg_import_schedule" {
  name        = "tdg-import-scheduler-${var.environment}"
  description = "Schedule the tdg import function"
  time_zone   = "Europe/Paris"
  schedule    = "0 0 3 * *"
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"tdg_import\", \"payload\": {\"dry_run\": false}}")
  }
  attempt_deadline = "320s"
}

# Schedule the GTFS feed availability check to run daily
resource "google_cloud_scheduler_job" "gtfs_feed_availability_check_schedule" {
  name        = "gtfs-feed-availability-check-scheduler-${var.environment}"
  description = "Daily check of active/published GTFS feed availability via HTTP HEAD"
  time_zone   = "Etc/UTC"
  schedule    = var.gtfs_feed_availability_check_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"check_gtfs_feed_availability\", \"payload\": {\"dry_run\": false}}")
  }
  # 30min*60 = 1800
  attempt_deadline = "1800s"
}

# Schedule the notification dispatcher to run daily.
# A single daily job covers both cadences: it always processes daily-cadence
# subscriptions and processes weekly-cadence subscriptions on weekly_weekday
# (Monday=0). Disabled (paused) outside prod, like the other tasks_executor schedulers.
resource "google_cloud_scheduler_job" "dispatch_notifications_daily_scheduler" {
  name        = "dispatch-notifications-daily-${var.environment}"
  description = "Daily run of the notification dispatcher (daily cadence every day, weekly cadence on weekly_weekday)"
  time_zone   = "Etc/UTC"
  schedule    = var.notification_dispatch_daily_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"notifications_dispatch_batch\", \"payload\": {\"cadence\": \"scheduled\", \"weekly_weekday\": ${var.notification_dispatch_weekly_weekday}, \"dry_run\": false}}")
  }
  attempt_deadline = "320s"
}


# Schedule the seal orchestrator to run nightly across the whole catalog.
# Disabled (paused) outside prod, like the other tasks_executor schedulers.
resource "google_cloud_scheduler_job" "seal_orchestrator_scheduler" {
  name        = "seal-orchestrator-${var.environment}"
  description = "Nightly Seal of Reliability run across every eligible GTFS feed"
  time_zone   = "Etc/UTC"
  schedule    = var.seal_orchestrator_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"seal_orchestrator\", \"payload\": {\"dry_run\": false}}")
  }
  attempt_deadline = "320s"
}


# Schedule the Brevo announcements reconciliation to run daily.
# Turn-OFF only: propagates Brevo-originated unsubscribes/blocks back into the
# users DB for api.announcements. Runs with dry_run=false so it actually
# reconciles. Disabled (paused) outside prod, like the other tasks_executor schedulers.
resource "google_cloud_scheduler_job" "reconcile_announcements_from_brevo_scheduler" {
  name        = "reconcile-announcements-from-brevo-${var.environment}"
  description = "Daily reconciliation of Brevo unsubscribes into the users DB (api.announcements)"
  time_zone   = "Etc/UTC"
  schedule    = var.reconcile_announcements_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"reconcile_announcements_from_brevo\", \"payload\": {\"dry_run\": false}}")
  }
  attempt_deadline = "320s"
}


# Schedule the early access invited-email purge to run nightly.
# Legal/privacy: deletes early_access_invited_email rows past their program's
# invite_retention_days so we never hold the email of someone who never registered.
# Runs with dry_run=false so it actually deletes. Disabled (paused) outside prod, like
# the other tasks_executor schedulers.
resource "google_cloud_scheduler_job" "purge_early_access_invites_scheduler" {
  name        = "purge-early-access-invites-${var.environment}"
  description = "Nightly purge of expired early access invited emails"
  time_zone   = "Etc/UTC"
  schedule    = var.purge_early_access_invites_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"purge_early_access_invites\", \"payload\": {\"dry_run\": false}}")
  }
  attempt_deadline = "320s"
}

# Schedule the mobilitydatabase.org sitemap generation to run daily at 08:00 UTC.
# Overwrites sitemap.xml in the sitemap bucket on every run. Disabled (paused)
# outside prod, like the other tasks_executor schedulers.
resource "google_cloud_scheduler_job" "generate_sitemap_scheduler" {
  name        = "generate-mobilitydatabase-sitemap-${var.environment}"
  description = "Daily regeneration of the mobilitydatabase.org sitemap"
  time_zone   = "Etc/UTC"
  schedule    = var.generate_sitemap_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.tasks_executor, google_cloudfunctions2_function_iam_member.tasks_executor_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.tasks_executor.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode("{\"task\": \"generate_mobilitydatabase_sitemap\", \"payload\": {\"dry_run\": false}}")
  }
  attempt_deadline = "600s"
}

# 5.3 Create function that subscribes to the Pub/Sub topic
resource "google_cloudfunctions2_function" "gbfs_validator_pubsub" {
  name        = "${local.function_gbfs_validation_report_config.name}-pubsub"
  description = local.function_gbfs_validation_report_config.description
  location    = var.gcp_region
  depends_on  = [google_project_iam_member.event-receiving, google_secret_manager_secret_iam_member.secret_iam_member]
  event_trigger {
    trigger_region        = var.gcp_region
    service_account_email = google_service_account.functions_service_account.email
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.validate_gbfs_feed.id
    retry_policy          = "RETRY_POLICY_RETRY"
  }
  build_config {
    runtime     = var.python_runtime
    entry_point = "${local.function_gbfs_validation_report_config.entry_point}_pubsub"
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.gbfs_validation_report_zip.name
      }
    }
  }
  service_config {
    available_memory                 = local.function_gbfs_validation_report_config.memory
    timeout_seconds                  = local.function_gbfs_validation_report_config.timeout
    available_cpu                    = local.function_gbfs_validation_report_config.available_cpu
    max_instance_request_concurrency = local.function_gbfs_validation_report_config.max_instance_request_concurrency
    max_instance_count               = local.function_gbfs_validation_report_config.max_instance_count
    min_instance_count               = local.function_gbfs_validation_report_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = "ALLOW_ALL"
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"
    environment_variables = {
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      BUCKET_NAME           = google_storage_bucket.gbfs_snapshots_bucket.name
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      QUEUE_NAME            = google_cloud_tasks_queue.reverse_geolocation_task_queue_processor.name
    }
    dynamic "secret_environment_variables" {
      for_each = local.function_gbfs_validation_report_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# 7. functions/operations_api cloud function
resource "google_cloudfunctions2_function" "operations_api" {
  name        = local.function_operations_api_config.name
  description = local.function_operations_api_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_operations_api_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.operations_api_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT                     = var.environment
      PROJECT_ID                      = var.project_id
      GCP_REGION                      = var.gcp_region
      SERVICE_ACCOUNT_EMAIL           = google_service_account.functions_service_account.email
      PYTHONNODEBUGRANGES             = 0
      GOOGLE_CLIENT_ID                = var.operations_oauth2_client_id
      DATASET_PROCESSING_TOPIC_NAME   = var.datasets_batch_topic_name
      WEB_REVALIDATION_QUEUE          = google_cloud_tasks_queue.web_revalidation_task_queue.name
      PARQUET_BUILDER_QUEUE_S         = google_cloud_tasks_queue.parquet_builder_task_queue["s"].name
      PARQUET_BUILDER_QUEUE_M         = google_cloud_tasks_queue.parquet_builder_task_queue["m"].name
      PARQUET_BUILDER_QUEUE_L         = google_cloud_tasks_queue.parquet_builder_task_queue["l"].name
      DATASETS_BUCKET_NAME            = var.datasets_bucket_name
      PUBLIC_HOSTED_DATASETS_URL      = local.public_hosted_datasets_url
      BREVO_API_ANNOUNCEMENTS_LIST_ID = var.brevo_api_announcements_list_id
      # Notification dispatch runs are started by calling tasks_executor directly,
      # like the Cloud Scheduler job does (project-level run.invoker covers the call).
      TASKS_EXECUTOR_URL = google_cloudfunctions2_function.tasks_executor.url
    }
    available_memory                 = local.function_operations_api_config.memory
    timeout_seconds                  = local.function_operations_api_config.timeout
    available_cpu                    = local.function_operations_api_config.available_cpu
    max_instance_request_concurrency = local.function_operations_api_config.max_instance_request_concurrency
    max_instance_count               = local.function_operations_api_config.max_instance_count
    min_instance_count               = local.function_operations_api_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = local.function_operations_api_config.ingress_settings
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"
    dynamic "secret_environment_variables" {
      for_each = local.function_operations_api_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# 9. functions/backfill_dataset_service_date_range cloud function
# Fills all the NULL values for service date range in the gtfs datasets table
resource "google_cloudfunctions2_function" "backfill_dataset_service_date_range" {
  name        = local.function_backfill_dataset_service_date_range_config.name
  description = local.function_backfill_dataset_service_date_range_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]
  project     = var.project_id
  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_backfill_dataset_service_date_range_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.backfill_dataset_service_date_range_zip.name
      }
    }
  }
  service_config {
    available_memory              = local.function_backfill_dataset_service_date_range_config.memory
    available_cpu                 = local.function_backfill_dataset_service_date_range_config.available_cpu
    timeout_seconds               = local.function_backfill_dataset_service_date_range_config.timeout
    vpc_connector                 = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings = "PRIVATE_RANGES_ONLY"

    environment_variables = {
      # prevents multiline logs from being truncated on GCP console
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      PYTHONNODEBUGRANGES   = 0
    }
    dynamic "secret_environment_variables" {
      for_each = local.function_backfill_dataset_service_date_range_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }
    service_account_email            = google_service_account.functions_service_account.email
    max_instance_request_concurrency = local.function_backfill_dataset_service_date_range_config.max_instance_request_concurrency
    max_instance_count               = local.function_backfill_dataset_service_date_range_config.max_instance_count
    min_instance_count               = local.function_backfill_dataset_service_date_range_config.min_instance_count
  }
}

# 10. functions/export_csv cloud function
resource "google_cloudfunctions2_function" "export_csv" {
  name        = local.function_export_csv_config.name
  project     = var.project_id
  description = local.function_export_csv_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_export_csv_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.export_csv_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      DATASETS_BUCKET_NAME  = var.datasets_bucket_name
    }
    available_memory                 = local.function_export_csv_config.memory
    timeout_seconds                  = local.function_export_csv_config.timeout
    available_cpu                    = local.function_export_csv_config.available_cpu
    max_instance_request_concurrency = local.function_export_csv_config.max_instance_request_concurrency
    max_instance_count               = local.function_export_csv_config.max_instance_count
    min_instance_count               = local.function_export_csv_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = "ALLOW_ALL"
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"

    dynamic "secret_environment_variables" {
      for_each = local.function_export_csv_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# 11. functions/update_feed_status cloud function
# Updates the Feed statuses based on latest dataset service date range

resource "google_cloudfunctions2_function" "update_feed_status" {
  name        = local.function_update_feed_status_config.name
  description = local.function_update_feed_status_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]
  project     = var.project_id
  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_update_feed_status_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.update_feed_status_zip.name
      }
    }
  }
  service_config {
    available_memory              = local.function_update_feed_status_config.memory
    available_cpu                 = local.function_update_feed_status_config.available_cpu
    timeout_seconds               = local.function_update_feed_status_config.timeout
    vpc_connector                 = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings = "PRIVATE_RANGES_ONLY"

    environment_variables = {
      ENVIRONMENT             = var.environment
      PROJECT_ID              = var.project_id
      GCP_REGION              = var.gcp_region
      SERVICE_ACCOUNT_EMAIL   = google_service_account.functions_service_account.email
      MATERIALIZED_VIEW_QUEUE = google_cloud_tasks_queue.refresh_materialized_view_task_queue.name
      # prevents multiline logs from being truncated on GCP console
      PYTHONNODEBUGRANGES = 0
    }
    dynamic "secret_environment_variables" {
      for_each = local.function_update_feed_status_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }
    service_account_email            = google_service_account.functions_service_account.email
    max_instance_request_concurrency = local.function_update_feed_status_config.max_instance_request_concurrency
    max_instance_count               = local.function_update_feed_status_config.max_instance_count
    min_instance_count               = local.function_update_feed_status_config.min_instance_count
  }
}


resource "google_cloud_scheduler_job" "export_csv_scheduler" {
  name        = "export-csv-scheduler-${var.environment}"
  description = "Schedule the export_csv function"
  time_zone   = "Etc/UTC"
  schedule    = var.export_csv_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.export_csv, google_cloudfunctions2_function_iam_member.export_csv_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.export_csv.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
  }
  # Export CSV can take several minutes to run (5?) so we need to give it a longer deadline
  attempt_deadline = "600s"
}

resource "google_cloud_scheduler_job" "update_feed_status_scheduler" {
  name        = "update-feed-status-${var.environment}"
  description = "Schedule the update_feed_status function daily"
  time_zone   = "Etc/UTC"
  schedule    = var.update_feed_status_schedule
  region      = var.gcp_region
  paused      = var.environment == "prod" ? false : true
  depends_on  = [google_cloudfunctions2_function.update_feed_status, google_cloudfunctions2_function_iam_member.update_feed_status_invoker]
  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.update_feed_status.url
    oidc_token {
      service_account_email = google_service_account.functions_service_account.email
    }
    headers = {
      "Content-Type" = "application/json"
    }
  }
  attempt_deadline = "600s"
}


# IAM entry for all users to invoke the function
# 12. functions/reverse_geolocation_populate cloud function
resource "google_cloudfunctions2_function" "reverse_geolocation_populate" {
  name        = local.function_reverse_geolocation_populate_config.name
  description = local.function_reverse_geolocation_populate_config.description
  location    = var.gcp_region
  depends_on  = [google_project_iam_member.event-receiving, google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_reverse_geolocation_populate_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.reverse_geolocation_populate_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      PYTHONNODEBUGRANGES   = 0
      DB_REUSE_SESSION      = "True"
    }
    available_memory                 = local.function_reverse_geolocation_populate_config.available_memory
    timeout_seconds                  = local.function_reverse_geolocation_populate_config.timeout
    available_cpu                    = local.function_reverse_geolocation_populate_config.available_cpu
    max_instance_request_concurrency = local.function_reverse_geolocation_populate_config.max_instance_request_concurrency
    max_instance_count               = local.function_reverse_geolocation_populate_config.max_instance_count
    min_instance_count               = local.function_reverse_geolocation_populate_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = local.function_reverse_geolocation_populate_config.ingress_settings
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"
    dynamic "secret_environment_variables" {
      for_each = local.function_reverse_geolocation_populate_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# 13.1 functions/reverse_geolocation - processor cloud function
resource "google_cloudfunctions2_function" "reverse_geolocation_processor" {
  name        = "${local.function_reverse_geolocation_config.name}-processor"
  description = local.function_reverse_geolocation_config.description
  location    = var.gcp_region
  depends_on = [
    google_project_iam_member.event-receiving,
    google_secret_manager_secret_iam_member.secret_iam_member,
  ]

  build_config {
    runtime     = var.python_runtime
    entry_point = "${local.function_reverse_geolocation_config.entry_point}_processor"
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.reverse_geolocation_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      PYTHONNODEBUGRANGES       = 0
      ENVIRONMENT               = var.environment
      PROJECT_ID                = var.project_id
      GCP_REGION                = var.gcp_region
      SERVICE_ACCOUNT_EMAIL     = google_service_account.functions_service_account.email
      MATERIALIZED_VIEW_QUEUE   = google_cloud_tasks_queue.refresh_materialized_view_task_queue.name
      DATASETS_BUCKET_NAME_GTFS = var.datasets_bucket_name
      DATASETS_BUCKET_NAME_GBFS = "${var.gbfs_bucket_name}-${var.environment}"
      WEB_REVALIDATION_QUEUE    = google_cloud_tasks_queue.web_revalidation_task_queue.name
    }
    available_memory                 = local.function_reverse_geolocation_config.available_memory
    timeout_seconds                  = 1700
    available_cpu                    = local.function_reverse_geolocation_config.available_cpu
    max_instance_request_concurrency = local.function_reverse_geolocation_config.max_instance_request_concurrency
    max_instance_count               = 10
    min_instance_count               = local.function_reverse_geolocation_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = local.function_reverse_geolocation_config.ingress_settings
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"
    dynamic "secret_environment_variables" {
      for_each = local.function_reverse_geolocation_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# 13.2 reverse_geolocation task queue
resource "google_cloud_tasks_queue" "reverse_geolocation_task_queue_processor" {
  location = var.gcp_region
  name     = "reverse-geolocation-processor-task-queue"
  rate_limits {
    max_concurrent_dispatches = 10
    max_dispatches_per_second = 1
  }
  retry_config {
    max_attempts = 10
    min_backoff  = "20s"
    max_backoff  = "60s"
  }
}

# Grant execution permission to batchfunctions service account to the reverse_geolocation_processor function
resource "google_cloudfunctions2_function_iam_member" "reverse_geolocation_processor_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.reverse_geolocation_processor.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${var.batch_functions_service_account_email}"
}

# Cloud Tasks authenticates with an OIDC token, which a Gen2 function only accepts with run.invoker.
resource "google_cloud_run_service_iam_member" "reverse_geolocation_processor_cloud_run_invoker" {
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.reverse_geolocation_processor.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.batch_functions_service_account_email}"
}

# Grant execution permission to batchfunctions service account to the pmtiles_builder function
resource "google_cloudfunctions2_function_iam_member" "pmtiles_builder_invoker_batch_sa" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.pmtiles_builder.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${var.batch_functions_service_account_email}"
}

resource "google_cloud_run_service_iam_member" "pmtiles_builder_cloud_run_invoker" {
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.pmtiles_builder.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.batch_functions_service_account_email}"
}

# Grant execution permission to the service account to the pmtiles_builder function
resource "google_cloudfunctions2_function_iam_member" "pmtiles_builder_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.pmtiles_builder.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# Grant execution permission to the service account to the parquet_builder function.
# The operations-api function enqueues the Cloud Task, and the task is dispatched with
# an OIDC token for this same service account.
resource "google_cloudfunctions2_function_iam_member" "parquet_builder_invoker" {
  for_each       = local.parquet_builder_sizes
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.parquet_builder[each.key].name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${google_service_account.functions_service_account.email}"
}

resource "google_cloud_run_service_iam_member" "parquet_builder_cloud_run_invoker" {
  for_each = local.parquet_builder_sizes
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.parquet_builder[each.key].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# Grant execution permission to batchfunctions service account to the gtfs_datasets_comparer function
resource "google_cloudfunctions2_function_iam_member" "gtfs_datasets_comparer_invoker_batch_sa" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.gtfs_datasets_comparer.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${var.batch_functions_service_account_email}"
}

resource "google_cloud_run_service_iam_member" "gtfs_datasets_comparer_cloud_run_invoker" {
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.gtfs_datasets_comparer.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.batch_functions_service_account_email}"
}

# Grant execution permission to the functions service account to the gtfs_datasets_comparer function
resource "google_cloudfunctions2_function_iam_member" "gtfs_datasets_comparer_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.gtfs_datasets_comparer.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# 17.1 functions/gtfs_file_data_extractor cloud function
resource "google_cloudfunctions2_function" "gtfs_file_data_extractor" {
  name        = local.function_gtfs_file_data_extractor_config.name
  description = local.function_gtfs_file_data_extractor_config.description
  location    = var.gcp_region
  depends_on = [
    google_project_iam_member.event-receiving,
    google_secret_manager_secret_iam_member.secret_iam_member,
  ]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_gtfs_file_data_extractor_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.gtfs_file_data_extractor_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      PYTHONNODEBUGRANGES = 0
      ENVIRONMENT         = var.environment
      PROJECT_ID          = var.project_id
      GCP_REGION          = var.gcp_region
    }
    available_memory                 = local.function_gtfs_file_data_extractor_config.available_memory
    timeout_seconds                  = local.function_gtfs_file_data_extractor_config.timeout
    available_cpu                    = local.function_gtfs_file_data_extractor_config.available_cpu
    max_instance_request_concurrency = local.function_gtfs_file_data_extractor_config.max_instance_request_concurrency
    max_instance_count               = local.function_gtfs_file_data_extractor_config.max_instance_count
    min_instance_count               = local.function_gtfs_file_data_extractor_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = local.function_gtfs_file_data_extractor_config.ingress_settings
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"
    dynamic "secret_environment_variables" {
      for_each = local.function_gtfs_file_data_extractor_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# Grant execution permission to batchfunctions service account to the gtfs_file_data_extractor function
resource "google_cloudfunctions2_function_iam_member" "gtfs_file_data_extractor_invoker_batch_sa" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.gtfs_file_data_extractor.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${var.batch_functions_service_account_email}"
}

resource "google_cloud_run_service_iam_member" "gtfs_file_data_extractor_cloud_run_invoker" {
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.gtfs_file_data_extractor.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.batch_functions_service_account_email}"
}

# Task queue to invoke gtfs_file_data_extractor function from batch_process_dataset
resource "google_cloud_tasks_queue" "gtfs_file_data_extractor_task_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "gtfs-file-data-extractor-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 10
    max_dispatches_per_second = 1
  }

  retry_config {
    max_attempts = 10
    min_backoff  = "20s"
    max_backoff  = "60s"
  }
}

# 13.3 functions/reverse_geolocation - batch cloud function
resource "google_cloudfunctions2_function" "reverse_geolocation_batch" {
  name        = "${local.function_reverse_geolocation_config.name}-batch"
  description = local.function_reverse_geolocation_config.description
  location    = var.gcp_region
  depends_on = [
    google_project_iam_member.event-receiving,
    google_secret_manager_secret_iam_member.secret_iam_member
  ]

  build_config {
    runtime     = var.python_runtime
    entry_point = "${local.function_reverse_geolocation_config.entry_point}_batch"
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.reverse_geolocation_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      PYTHONNODEBUGRANGES   = 0
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      SERVICE_ACCOUNT_EMAIL = google_service_account.functions_service_account.email
      DATASETS_BUCKET_NAME  = var.datasets_bucket_name
      QUEUE_NAME            = google_cloud_tasks_queue.reverse_geolocation_task_queue_processor.name
    }
    available_memory                 = local.function_reverse_geolocation_config.available_memory
    timeout_seconds                  = local.function_reverse_geolocation_config.timeout
    available_cpu                    = local.function_reverse_geolocation_config.available_cpu
    max_instance_request_concurrency = local.function_reverse_geolocation_config.max_instance_request_concurrency
    max_instance_count               = local.function_reverse_geolocation_config.max_instance_count
    min_instance_count               = local.function_reverse_geolocation_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = local.function_reverse_geolocation_config.ingress_settings
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"
    dynamic "secret_environment_variables" {
      for_each = local.function_reverse_geolocation_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# Task queue to invoke pmtiles_builder function
resource "google_cloud_tasks_queue" "pmtiles_builder_task_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "pmtiles-builder-queue-${var.environment}-${local.deployment_timestamp}"

  # Shared by batch_process_dataset and tasks_executor, so it keeps the combined peak of
  # the two queues it replaced (20 each); pmtiles_builder allows 50 instances x 1.
  rate_limits {
    max_concurrent_dispatches = 40
    max_dispatches_per_second = 1
  }

  retry_config {
    # Retries span ~4 minutes: initial try + 2 retries, each 120s apart; total wait ≈ 240s plus processing time
    max_attempts  = 3
    min_backoff   = "120s"
    max_backoff   = "120s"
    max_doublings = 2 # Moot here since min_backoff == max_backoff
  }
}

# One task queue per worker size. Separate queues are the point rather than a side
# effect: with a single queue a run of large builds fills every dispatch slot and the
# short ones wait behind them, and the concurrency cap has to be set for the heaviest
# job. max_concurrent_dispatches caps memory across concurrent instances, not throughput,
# so the cheap worker can run far more of them.
resource "google_cloud_tasks_queue" "parquet_builder_task_queue" {
  for_each = local.parquet_builder_sizes
  project  = var.project_id
  location = var.gcp_region
  name     = "parquet-builder-queue-${each.key}-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = each.value.max_dispatches
    max_dispatches_per_second = 1
  }

  retry_config {
    # One attempt. A conversion that fails does so deterministically - a corrupt
    # archive is still corrupt - and the builder records the reason and returns 200
    # rather than letting Cloud Tasks retry it. Retrying would also fight the
    # database claim the builder takes for the duration.
    max_attempts = 1
  }
}

# Task queue to invoke gtfs_datasets_comparer function for new datasets from batch_process_dataset
resource "google_cloud_tasks_queue" "gtfs_datasets_comparer_task_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "gtfs-datasets-comparer-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 10
    max_dispatches_per_second = 1
  }

  retry_config {
    # Retries span ~10 minutes: initial try + 2 retries at 120s then 240s
    max_attempts  = 3
    min_backoff   = "120s"
    max_backoff   = "240s"
    max_doublings = 1
  }
}

# Task queue to invoke gtfs_datasets_comparer function for backfill changelog tasks
resource "google_cloud_tasks_queue" "gtfs_datasets_comparer_backfill_task_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "gtfs-datasets-comparer-backfill-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 10
    max_dispatches_per_second = 1
  }

  retry_config {
    # Retries span ~10 minutes: initial try + 2 retries at 120s then 240s
    max_attempts  = 3
    min_backoff   = "120s"
    max_backoff   = "240s"
    max_doublings = 1
  }
}


# 14. functions/tasks_executor cloud function
resource "google_cloudfunctions2_function" "tasks_executor" {
  name        = "${local.function_tasks_executor_config.name}-${var.environment}"
  project     = var.project_id
  description = local.function_tasks_executor_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_tasks_executor_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.tasks_executor_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT                         = var.environment
      PROJECT_ID                          = var.project_id
      GCP_REGION                          = var.gcp_region
      SERVICE_ACCOUNT_EMAIL               = google_service_account.functions_service_account.email
      BOUNDING_BOXES_PUBSUB_TOPIC_NAME    = google_pubsub_topic.rebuild_missing_bounding_boxes.name
      DATASET_PROCESSING_TOPIC_NAME       = var.datasets_batch_topic_name
      MATERIALIZED_VIEW_QUEUE             = google_cloud_tasks_queue.refresh_materialized_view_task_queue.name
      DATASETS_BUCKET_NAME                = var.datasets_bucket_name
      GBFS_SNAPSHOTS_BUCKET_NAME          = google_storage_bucket.gbfs_snapshots_bucket.name
      GTFS_CHANGE_TRACKER_QUEUE           = google_cloud_tasks_queue.gtfs_datasets_comparer_backfill_task_queue.name
      PMTILES_BUILDER_QUEUE               = google_cloud_tasks_queue.pmtiles_builder_task_queue.name
      TASK_RUN_SYNC_QUEUE                 = google_cloud_tasks_queue.task_run_sync_queue.name
      TDG_API_TOKEN                       = var.tdg_api_token
      WEB_REVALIDATION_QUEUE              = google_cloud_tasks_queue.web_revalidation_task_queue.name
      WEB_APP_REVALIDATE_URL              = var.web_app_revalidate_url
      BREVO_API_ANNOUNCEMENTS_LIST_ID     = var.brevo_api_announcements_list_id
      NOTIFICATION_DISPATCH_QUEUE         = google_cloud_tasks_queue.notifications_dispatch_queue.name
      NOTIFICATION_DISPATCH_MONITOR_QUEUE = google_cloud_tasks_queue.notifications_dispatch_monitor_queue.name
      SEAL_ORCHESTRATOR_QUEUE             = google_cloud_tasks_queue.seal_orchestrator_queue.name
      SEAL_ORCHESTRATOR_MONITOR_QUEUE     = google_cloud_tasks_queue.seal_orchestrator_monitor_queue.name
    }
    available_memory                 = local.function_tasks_executor_config.memory
    timeout_seconds                  = local.function_tasks_executor_config.timeout
    available_cpu                    = local.function_tasks_executor_config.available_cpu
    max_instance_request_concurrency = local.function_tasks_executor_config.max_instance_request_concurrency
    max_instance_count               = local.function_tasks_executor_config.max_instance_count
    min_instance_count               = local.function_tasks_executor_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = "ALLOW_ALL"
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"

    dynamic "secret_environment_variables" {
      for_each = local.function_tasks_executor_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }
  }
}

# Grant execution permission to batchfunctions service account to the tasks_executor function
resource "google_cloudfunctions2_function_iam_member" "tasks_executor_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.tasks_executor.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${var.batch_functions_service_account_email}"
}

# batch_process_dataset enqueues materialized view refresh and web revalidation tasks here.
resource "google_cloud_run_service_iam_member" "tasks_executor_cloud_run_invoker_batch_sa" {
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.tasks_executor.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.batch_functions_service_account_email}"
}

# 15. functions/pmtiles_builder cloud function
resource "google_cloudfunctions2_function" "pmtiles_builder" {
  name        = "${local.function_pmtiles_builder_config.name}-${var.environment}"
  project     = var.project_id
  description = local.function_pmtiles_builder_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_pmtiles_builder_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.pmtiles_builder_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT             = var.environment
      PROJECT_ID              = var.project_id
      GCP_REGION              = var.gcp_region
      SERVICE_ACCOUNT_EMAIL   = google_service_account.functions_service_account.email
      PUBSUB_TOPIC_NAME       = "rebuild-bounding-boxes-topic"
      MATERIALIZED_VIEW_QUEUE = google_cloud_tasks_queue.refresh_materialized_view_task_queue.name
      DATASETS_BUCKET_NAME    = var.datasets_bucket_name
      WEB_REVALIDATION_QUEUE  = google_cloud_tasks_queue.web_revalidation_task_queue.name
    }
    available_memory                 = local.function_pmtiles_builder_config.memory
    timeout_seconds                  = local.function_pmtiles_builder_config.timeout
    available_cpu                    = local.function_pmtiles_builder_config.available_cpu
    max_instance_request_concurrency = local.function_pmtiles_builder_config.max_instance_request_concurrency
    max_instance_count               = local.function_pmtiles_builder_config.max_instance_count
    min_instance_count               = local.function_pmtiles_builder_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = "ALLOW_ALL"
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"

    dynamic "secret_environment_variables" {
      for_each = local.function_pmtiles_builder_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }
  }
}


# 18. functions/parquet_builder cloud function
resource "google_cloudfunctions2_function" "parquet_builder" {
  for_each    = local.parquet_builder_sizes
  name        = "${local.function_parquet_builder_config.name}-${each.key}-${var.environment}"
  project     = var.project_id
  description = local.function_parquet_builder_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_parquet_builder_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.parquet_builder_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT                = var.environment
      PROJECT_ID                 = var.project_id
      GCP_REGION                 = var.gcp_region
      SERVICE_ACCOUNT_EMAIL      = google_service_account.functions_service_account.email
      DATASETS_BUCKET_NAME       = var.datasets_bucket_name
      PUBLIC_HOSTED_DATASETS_URL = local.public_hosted_datasets_url
      # Everything large is written here, on the in-memory volume mounted below.
      # limit_gcp_memory subtracts the volume's size from the process budget, so a
      # conversion that overshoots raises MemoryError instead of being SIGKILLed.
      PARQUET_TMPDIR = "/tmp/in-memory"
      # Well under what the limiter leaves us. DuckDB's own default reads the host's
      # RAM rather than the cgroup, so unset it spills far too late to help.
      PARQUET_DUCKDB_MEMORY_LIMIT = each.value.duckdb_memory
      # The builder re-queues its own work one rung up when it runs out of resources, so
      # it needs the queues the Operations API uses. Without these the enqueue is a
      # logged no-op and the escalation would silently do nothing.
      PARQUET_BUILDER_QUEUE_S = google_cloud_tasks_queue.parquet_builder_task_queue["s"].name
      PARQUET_BUILDER_QUEUE_M = google_cloud_tasks_queue.parquet_builder_task_queue["m"].name
      PARQUET_BUILDER_QUEUE_L = google_cloud_tasks_queue.parquet_builder_task_queue["l"].name
      # Garage conversions read the user's upload and write to the task outputs bucket, as
      # the user data service account.
      USER_DATASETS_BUCKET_NAME     = var.user_datasets_bucket_name
      USER_TASK_OUTPUTS_BUCKET_NAME = var.user_task_outputs_bucket_name
      USER_DATA_SERVICE_ACCOUNT     = var.user_data_service_account_email
    }
    available_memory                 = each.value.memory
    timeout_seconds                  = local.function_parquet_builder_config.timeout
    available_cpu                    = each.value.cpu
    max_instance_request_concurrency = local.function_parquet_builder_config.max_instance_request_concurrency
    max_instance_count               = each.value.max_instances
    min_instance_count               = local.function_parquet_builder_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = "ALLOW_ALL"
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"

    dynamic "secret_environment_variables" {
      for_each = local.function_parquet_builder_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }
  }
}


# 18.1 functions/parquet_build_trigger cloud function: starts a Garage conversion once per dataset,
# on the datasets bucket's upload notifications and on the API's requests.
resource "google_cloudfunctions2_function" "parquet_build_trigger" {
  name        = "${local.function_parquet_build_trigger_config.name}-${var.environment}"
  project     = var.project_id
  description = local.function_parquet_build_trigger_config.description
  location    = var.gcp_region
  # The builders first: a build queued before they accept user tasks would be refused.
  depends_on = [
    google_project_iam_member.event-receiving,
    google_secret_manager_secret_iam_member.secret_iam_member,
    google_service_account_iam_member.functions_act_as_user_data,
    google_cloudfunctions2_function.parquet_builder,
    terraform_data.parquet_builder_volume_mount,
  ]
  event_trigger {
    trigger_region        = var.gcp_region
    service_account_email = google_service_account.functions_service_account.email
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = var.parquet_build_requests_topic_id
    retry_policy          = "RETRY_POLICY_RETRY"
  }
  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_parquet_build_trigger_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.parquet_build_trigger_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT               = var.environment
      PROJECT_ID                = var.project_id
      GCP_REGION                = var.gcp_region
      SERVICE_ACCOUNT_EMAIL     = google_service_account.functions_service_account.email
      USER_DATASETS_BUCKET_NAME = var.user_datasets_bucket_name
      DATASETS_BUCKET_NAME      = var.datasets_bucket_name
      USER_DATA_SERVICE_ACCOUNT = var.user_data_service_account_email
      USER_DATA_RETENTION_DAYS  = tostring(var.user_data_retention_days)
      PARQUET_BUILDER_QUEUE_S   = google_cloud_tasks_queue.parquet_builder_task_queue["s"].name
      PARQUET_BUILDER_QUEUE_M   = google_cloud_tasks_queue.parquet_builder_task_queue["m"].name
      PARQUET_BUILDER_QUEUE_L   = google_cloud_tasks_queue.parquet_builder_task_queue["l"].name
    }
    available_memory                 = local.function_parquet_build_trigger_config.memory
    timeout_seconds                  = local.function_parquet_build_trigger_config.timeout
    available_cpu                    = local.function_parquet_build_trigger_config.available_cpu
    max_instance_request_concurrency = local.function_parquet_build_trigger_config.max_instance_request_concurrency
    max_instance_count               = local.function_parquet_build_trigger_config.max_instance_count
    min_instance_count               = local.function_parquet_build_trigger_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = local.function_parquet_build_trigger_config.ingress_settings
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"

    dynamic "secret_environment_variables" {
      for_each = local.function_parquet_build_trigger_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = "${upper(var.environment)}_${secret_environment_variables.value["key"]}"
        version    = "latest"
      }
    }
  }
}

# Lets the functions read and write users' files as the user data service account, which holds the
# object permissions on the user data buckets.
resource "google_service_account_iam_member" "functions_act_as_user_data" {
  service_account_id = var.user_data_service_account_name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# google_cloudfunctions2_function does not expose volume mounts in its schema, so the
# in-memory volume is attached to the underlying Cloud Run service after deploy.
# triggers_replace includes `source_zip` because a new deployment replaces the Cloud
# Run revision without this volume, and `size` because the idempotency check below
# matches volume names only.
resource "terraform_data" "parquet_builder_volume_mount" {
  for_each = local.parquet_builder_sizes
  triggers_replace = {
    function_name = google_cloudfunctions2_function.parquet_builder[each.key].name
    region        = var.gcp_region
    project       = var.project_id
    size          = each.value.volume
    source_zip    = google_storage_bucket_object.parquet_builder_zip.name
  }

  provisioner "local-exec" {
    command = <<-EOT
      MOUNTS=$(gcloud run services describe ${google_cloudfunctions2_function.parquet_builder[each.key].name} \
        --project ${var.project_id} \
        --region ${var.gcp_region} \
        --format='value(spec.template.spec.volumes[].name)' 2>/dev/null)

      if echo "$MOUNTS" | grep -q "in-memory"; then
        echo "In-memory volume already mounted; removing it so the size limit is re-applied."
        gcloud run services update ${google_cloudfunctions2_function.parquet_builder[each.key].name} \
          --project ${var.project_id} \
          --region ${var.gcp_region} \
          --remove-volume-mount volume=in-memory \
          --remove-volume in-memory \
          --quiet
      fi

      gcloud run services update ${google_cloudfunctions2_function.parquet_builder[each.key].name} \
        --project ${var.project_id} \
        --region ${var.gcp_region} \
        --add-volume name=in-memory,type=in-memory,size-limit=${each.value.volume} \
        --add-volume-mount volume=in-memory,mount-path=/tmp/in-memory \
        --quiet
    EOT
  }

  depends_on = [google_cloudfunctions2_function.parquet_builder]
}

# 16. functions/gtfs_datasets_comparer cloud function
resource "google_cloudfunctions2_function" "gtfs_datasets_comparer" {
  name        = "${local.function_gtfs_datasets_comparer_config.name}-${var.environment}"
  project     = var.project_id
  description = local.function_gtfs_datasets_comparer_config.description
  location    = var.gcp_region
  depends_on  = [google_secret_manager_secret_iam_member.secret_iam_member]

  build_config {
    runtime     = var.python_runtime
    entry_point = local.function_gtfs_datasets_comparer_config.entry_point
    source {
      storage_source {
        bucket = google_storage_bucket.functions_bucket.name
        object = google_storage_bucket_object.gtfs_datasets_comparer_zip.name
      }
    }
  }
  service_config {
    environment_variables = {
      ENVIRONMENT           = var.environment
      PROJECT_ID            = var.project_id
      GCP_REGION            = var.gcp_region
      DATASETS_BUCKET_NAME  = var.datasets_bucket_name
      DATASETS_BUCKET_MOUNT = "/mobilitydata-datasets"
      # GTFS_DIFF_DUCKDB_TMPDIR: directs DuckDB spill files to the in-memory volume.
      GTFS_DIFF_DUCKDB_TMPDIR = "/tmp/in-memory"
    }
    available_memory                 = local.function_gtfs_datasets_comparer_config.memory
    timeout_seconds                  = local.function_gtfs_datasets_comparer_config.timeout
    available_cpu                    = local.function_gtfs_datasets_comparer_config.available_cpu
    max_instance_request_concurrency = local.function_gtfs_datasets_comparer_config.max_instance_request_concurrency
    max_instance_count               = local.function_gtfs_datasets_comparer_config.max_instance_count
    min_instance_count               = local.function_gtfs_datasets_comparer_config.min_instance_count
    service_account_email            = google_service_account.functions_service_account.email
    ingress_settings                 = local.function_gtfs_datasets_comparer_config.ingress_settings
    vpc_connector                    = data.google_vpc_access_connector.vpc_connector.id
    vpc_connector_egress_settings    = "PRIVATE_RANGES_ONLY"

    dynamic "secret_environment_variables" {
      for_each = local.function_gtfs_datasets_comparer_config.secret_environment_variables
      content {
        key        = secret_environment_variables.value["key"]
        project_id = var.project_id
        secret     = lookup(secret_environment_variables.value, "secret", "${upper(var.environment)}_${secret_environment_variables.value["key"]}")
        version    = "latest"
      }
    }
  }
}

# google_cloudfunctions2_function does not expose volume mounts in its schema.
# This terraform_data resource mounts both the datasets GCS bucket and an in-memory tmpfs
# on the underlying Cloud Run service after the function is deployed.
resource "terraform_data" "gtfs_datasets_comparer_gcs_mount" {
  triggers_replace = {
    function_name = google_cloudfunctions2_function.gtfs_datasets_comparer.name
    bucket        = var.datasets_bucket_name
    region        = var.gcp_region
    project       = var.project_id
  }

  provisioner "local-exec" {
    command = <<-EOT
      MOUNTS=$(gcloud run services describe ${google_cloudfunctions2_function.gtfs_datasets_comparer.name} \
        --project ${var.project_id} \
        --region ${var.gcp_region} \
        --format='value(spec.template.spec.volumes[].name)' 2>/dev/null)

      ARGS=""
      if echo "$MOUNTS" | grep -q "datasets-bucket"; then
        echo "GCS volume already mounted, skipping."
      else
        ARGS="$ARGS --add-volume name=datasets-bucket,type=cloud-storage,bucket=${var.datasets_bucket_name},readonly=true"
        ARGS="$ARGS --add-volume-mount volume=datasets-bucket,mount-path=/mobilitydata-datasets"
      fi

      if echo "$MOUNTS" | grep -q "in-memory"; then
        echo "In-memory volume already mounted, skipping."
      else
        ARGS="$ARGS --add-volume name=in-memory,type=in-memory,size-limit=${var.gtfs_datasets_comparer_in_memory_size}"
        ARGS="$ARGS --add-volume-mount volume=in-memory,mount-path=/tmp/in-memory"
      fi

      if [ -n "$ARGS" ]; then
        gcloud run services update ${google_cloudfunctions2_function.gtfs_datasets_comparer.name} \
          --project ${var.project_id} \
          --region ${var.gcp_region} \
          $ARGS \
          --quiet
      fi
    EOT
  }

  depends_on = [google_cloudfunctions2_function.gtfs_datasets_comparer]
}

# Create the Pub/Sub topic used for publishing messages about rebuilding missing bounding boxes
resource "google_pubsub_topic" "rebuild_missing_bounding_boxes" {
  name = "rebuild-bounding-boxes-topic"
}

# Grant the Cloud Functions service account permission to publish messages to the rebuild-bounding-boxes-topic Pub/Sub topic
resource "google_pubsub_topic_iam_member" "rebuild_missing_bounding_boxes_publisher" {
  topic  = google_pubsub_topic.rebuild_missing_bounding_boxes.name
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# IAM entry for all users to invoke the function
resource "google_cloudfunctions2_function_iam_member" "tokens_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.tokens.name
  role           = "roles/cloudfunctions.invoker"
  member         = "allUsers"
}

resource "google_cloud_run_service_iam_member" "tokens_cloud_run_invoker" {
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.tokens.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# Allow Operations API function to be called by all users
resource "google_cloudfunctions2_function_iam_member" "operations_api_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.operations_api.name
  role           = "roles/cloudfunctions.invoker"
  member         = "allUsers"
}

resource "google_cloud_run_service_iam_member" "operastions_cloud_run_invoker" {
  project  = var.project_id
  location = var.gcp_region
  service  = google_cloudfunctions2_function.operations_api.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# Permissions on the service account used by the function and Eventarc trigger
resource "google_project_iam_member" "invoking" {
  project = var.project_id
  role    = "roles/run.invoker"
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

resource "google_project_iam_member" "firebase" {
  project = var.project_id
  role    = "roles/firebase.admin"
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

resource "google_project_iam_member" "datastore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

resource "google_project_iam_member" "event-receiving" {
  project    = var.project_id
  role       = "roles/eventarc.eventReceiver"
  member     = "serviceAccount:${google_service_account.functions_service_account.email}"
  depends_on = [google_project_iam_member.invoking]
}

# Grant read access to the datasets bucket for the service account
resource "google_storage_bucket_iam_binding" "bucket_object_viewer" {
  for_each = {
    datasets_bucket = var.datasets_bucket_name
  }
  bucket     = each.value
  depends_on = []
  role       = "roles/storage.objectViewer"
  members = [
    "serviceAccount:${google_service_account.functions_service_account.email}"
  ]
}

# Grant write access to the bucket for the service account - objects
resource "google_storage_bucket_iam_binding" "bucket_object_creator" {
  for_each = {
    gbfs_snapshots_bucket = google_storage_bucket.gbfs_snapshots_bucket.name
    sitemap_bucket        = google_storage_bucket.sitemap_bucket.name
  }
  depends_on = [google_storage_bucket.gbfs_snapshots_bucket, google_storage_bucket.sitemap_bucket]
  bucket     = each.value
  role       = "roles/storage.objectCreator"
  members = [
    "serviceAccount:${google_service_account.functions_service_account.email}"
  ]
}

# Grant access to the bucket for the service account - bucket
resource "google_storage_bucket_iam_binding" "storage_admin" {
  for_each = {
    datasets_bucket = var.datasets_bucket_name
  }
  depends_on = [google_storage_bucket.gbfs_snapshots_bucket]
  bucket     = each.value
  role       = "roles/storage.admin"
  members = [
    "serviceAccount:${google_service_account.functions_service_account.email}"
  ]
}

# Grant the service account the ability to invoke the workflows
resource "google_project_iam_member" "workflows_invoker" {
  project = var.project_id
  role    = "roles/workflows.invoker"
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

resource "google_project_iam_audit_config" "all-services" {
  project = var.project_id
  service = "allServices"
  audit_log_config {
    log_type = "ADMIN_READ"
  }
  audit_log_config {
    log_type = "DATA_READ"
  }
  audit_log_config {
    log_type = "DATA_WRITE"
  }
}

# Grant the service account the ability to enqueue tasks
resource "google_project_iam_member" "queue_enqueuer" {
  project = var.project_id
  role    = "roles/cloudtasks.enqueuer"
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}


output "function_tokens_name" {
  value = google_cloudfunctions2_function.tokens.name
}

output "tasks_executor_url" {
  value = google_cloudfunctions2_function.tasks_executor.url
}


# Task queue to invoke refresh_materialized_view function
resource "google_cloud_tasks_queue" "refresh_materialized_view_task_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "refresh-materialized-view-task-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 1
    max_dispatches_per_second = 0.5
  }

  retry_config {
    # ~22 minutes total: 120 + 240 + 480 + 480 = 1320s (initial attempt + 4 retries)
    max_attempts  = 5
    min_backoff   = "120s"
    max_backoff   = "480s"
    max_doublings = 2
  }
}

# Queue for Cloud-Tasks-driven task run status sync
# Retries every 10 minutes (constant interval) until the handler returns 200.
resource "google_cloud_tasks_queue" "task_run_sync_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "task-run-sync-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 5
    max_dispatches_per_second = 1
  }

  retry_config {
    max_attempts  = 100
    min_backoff   = "600s"
    max_backoff   = "600s"
    max_doublings = 0
  }
}

# Task queue for website cache revalidation
resource "google_cloud_tasks_queue" "web_revalidation_task_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "web-revalidation-task-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 5
    max_dispatches_per_second = 1
  }

  retry_config {
    max_attempts  = 3
    min_backoff   = "30s"
    max_backoff   = "120s"
    max_doublings = 2
  }
}

# Task queue for the per-subscription notification dispatch workers (fan-out). One task per subscription is enqueued by the
# 'notifications_dispatch_batch' producer; each runs 'process_subscription'
# (lock-free claim-then-send). max_dispatches_per_second is a guardrail below
# Brevo's transactional limit (sends are additionally governed by the in-process
# token-bucket rate limiter). Cloud Tasks task names are DYNAMIC (run_id +
# subscription_id), so the queue name only needs the standard env/timestamp
# suffix to allow recreation without name-tombstone collisions.
resource "google_cloud_tasks_queue" "notifications_dispatch_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "notifications-dispatch-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 20
    max_dispatches_per_second = 10
  }

  retry_config {
    max_attempts  = 5
    min_backoff   = "30s"
    max_backoff   = "300s"
    max_doublings = 3
  }
}

# Dedicated queue for the single notification-dispatch barrier/monitor task per
# run. The monitor returns 503 (TaskInProgressError) while workers are still in
# flight, relying on NATIVE Cloud Tasks retry to poll at a fixed interval until
# the run drains, then emits exactly one admin.event_summary. Retries are
# effectively unlimited (max_attempts = -1) with a fixed 60s backoff
# (min == max, no doublings); the run never polls forever because the handler
# enforces an in-process deadline guard (deadline_seconds). Isolated from the
# worker queue so its "not drained yet" non-2xx responses don't pollute dispatch
# metrics/alerts.
resource "google_cloud_tasks_queue" "notifications_dispatch_monitor_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "notifications-dispatch-monitor-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 5
    max_dispatches_per_second = 1
  }

  retry_config {
    max_attempts  = -1
    min_backoff   = "60s"
    max_backoff   = "60s"
    max_doublings = 0
  }
}

# Task queue for the per-batch seal orchestrator workers (fan-out). One task per batch
# of ~250 feeds is enqueued by the 'seal_orchestrator' producer; each runs
# 'update_seals' for its slice. Seal evaluation is pure DB work (no outbound HTTP), so
# concurrency here is generous relative to the notification queue. Cloud Tasks task
# names are DYNAMIC (run_id + batch_id), so the queue name only needs the standard
# env/timestamp suffix to allow recreation without name-tombstone collisions.
resource "google_cloud_tasks_queue" "seal_orchestrator_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "seal-orchestrator-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 20
    max_dispatches_per_second = 10
  }

  retry_config {
    max_attempts  = 5
    min_backoff   = "30s"
    max_backoff   = "300s"
    max_doublings = 3
  }
}

# Dedicated queue for the single seal-orchestrator barrier/monitor task per run. The
# monitor returns 503 (TaskInProgressError) while batches are still in flight, relying
# on NATIVE Cloud Tasks retry to poll at a fixed interval until the run drains or its
# in-process deadline_seconds guard is reached — the run never polls forever because of
# that in-handler deadline, not because of this queue's retry budget (hence the
# effectively-unlimited max_attempts). Isolated from the worker queue so its "not
# drained yet" non-2xx responses don't pollute worker metrics/alerts.
resource "google_cloud_tasks_queue" "seal_orchestrator_monitor_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "seal-orchestrator-monitor-queue-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = 5
    max_dispatches_per_second = 1
  }

  retry_config {
    max_attempts  = -1
    min_backoff   = "60s"
    max_backoff   = "60s"
    max_doublings = 0
  }
}
# Static name (new, never previously used) avoids GCP queue-name-reuse restrictions.
resource "google_cloud_tasks_queue" "validator_update_trigger_queue" {
  project  = var.project_id
  location = var.gcp_region
  name     = "validator-update-trigger-queue"

  rate_limits {
    max_concurrent_dispatches = 50
    max_dispatches_per_second = 1
  }

  retry_config {
    # Retry for ~4 hour: 31 attempts × 120s fixed backoff
    max_attempts  = 124
    min_backoff   = "120s"
    max_backoff   = "120s"
    max_doublings = 0
  }
}

# Task queue to invoke gbfs_validator_batch function for the scheduler
resource "google_cloudfunctions2_function_iam_member" "gbfs_validator_batch_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.gbfs_validator_batch.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# Grant permissions to the service account to publish to the pubsub topic
resource "google_pubsub_topic_iam_member" "functions_publisher" {
  for_each = {
    validate_gbfs_feed = google_pubsub_topic.validate_gbfs_feed.name
    dataset_batch      = var.datasets_batch_topic_name
  }

  project = var.project_id
  role    = "roles/pubsub.publisher"
  topic   = each.value
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# Grant permissions to the service account to subscribe to the pubsub topic
resource "google_pubsub_topic_iam_member" "functions_subscriber" {
  for_each = {
    validate_gbfs_feed = google_pubsub_topic.validate_gbfs_feed.name
  }

  project = var.project_id
  role    = "roles/pubsub.subscriber"
  topic   = each.value
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# Grant permissions to the service account to write/read in datastore
resource "google_project_iam_member" "datastore_owner" {
  project = var.project_id
  role    = "roles/datastore.owner"
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

#TODO: Check this
resource "google_cloudfunctions2_function_iam_member" "export_csv_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.export_csv.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${google_service_account.functions_service_account.email}"
}

resource "google_cloudfunctions2_function_iam_member" "update_feed_status_invoker" {
  project        = var.project_id
  location       = var.gcp_region
  cloud_function = google_cloudfunctions2_function.update_feed_status.name
  role           = "roles/cloudfunctions.invoker"
  member         = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# Grant permissions to the service account to create bigquery jobs
resource "google_project_iam_member" "bigquery_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# This permission is added to allow the function to act as the service account and generate tokens.
resource "google_project_iam_member" "service_account_workflow_act_as_binding" {
  project = var.project_id
  role    = "roles/iam.serviceAccountUser" #iam.serviceAccounts.actAs
  member  = "serviceAccount:${google_service_account.functions_service_account.email}"
}

# GTFS validation worker: the validator CLI in a container (functions-python/gtfs_validator_worker),
# one Cloud Run service and one queue per size. Starting numbers; dev measurements replace them.
# The JVM heap is memory - volume - JVM_NON_HEAP_MB, and must match SIZE_TIERS in
# functions-python/helpers/validator_policy.py.
locals {
  gtfs_validator_image = "${var.gcp_region}-docker.pkg.dev/${var.project_id}/${var.docker_repository_name}/gtfs-validator-worker:${var.image_version}"
  gtfs_validator_sizes = {
    s = {
      memory         = "2Gi"
      cpu            = "1"
      volume         = "512Mi"
      non_heap_mb    = 768
      max_instances  = 40
      max_dispatches = 30
    }
    m = {
      memory         = "8Gi"
      cpu            = "2"
      volume         = "1Gi"
      non_heap_mb    = 1024
      max_instances  = 20
      max_dispatches = 10
    }
    l = {
      # Today's web validator runs every feed on 16Gi.
      memory         = "16Gi"
      cpu            = "4"
      volume         = "2Gi"
      non_heap_mb    = 1536
      max_instances  = 5
      max_dispatches = 5
    }
  }
}

data "google_project" "project" {
  project_id = var.project_id
}

resource "google_cloud_tasks_queue" "gtfs_validator_task_queue" {
  for_each = local.gtfs_validator_sizes
  project  = var.project_id
  location = var.gcp_region
  name     = "gtfs-validator-queue-${each.key}-${var.environment}-${local.deployment_timestamp}"

  rate_limits {
    max_concurrent_dispatches = each.value.max_dispatches
    max_dispatches_per_second = 1
  }

  retry_config {
    # The worker records failures and re-queues resource failures one size up itself.
    max_attempts = 1
  }
}

resource "google_cloud_run_v2_service" "gtfs_validator" {
  # google-beta: the google provider pinned here has no `empty_dir` volume.
  provider = google-beta
  for_each = local.gtfs_validator_sizes
  name     = "gtfs-validator-${each.key}-${var.environment}"
  project  = var.project_id
  location = var.gcp_region
  # Cloud Tasks counts as internal traffic.
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY"
  deletion_protection = false
  depends_on          = [google_secret_manager_secret_iam_member.secret_iam_member]

  # Invoked by Cloud Tasks as this same service account, which has run.invoker
  # project-wide (google_project_iam_member.invoking).
  template {
    service_account                  = google_service_account.functions_service_account.email
    max_instance_request_concurrency = 1
    # The Cloud Tasks dispatch deadline is 30 minutes at most. The worker stops the
    # JVM before this (VALIDATOR_DEADLINE_SECONDS), so no run outlives its request.
    timeout = "1800s"
    # Full Linux: the heap budget reads the cgroup limit and the tmpfs size.
    execution_environment = "EXECUTION_ENVIRONMENT_GEN2"
    scaling {
      min_instance_count = 0
      max_instance_count = each.value.max_instances
    }
    vpc_access {
      connector = data.google_vpc_access_connector.vpc_connector.id
      egress    = "PRIVATE_RANGES_ONLY"
    }
    volumes {
      name = "in-memory"
      empty_dir {
        medium     = "MEMORY"
        size_limit = each.value.volume
      }
    }
    containers {
      image = local.gtfs_validator_image
      resources {
        limits = {
          cpu    = each.value.cpu
          memory = each.value.memory
        }
      }
      volume_mounts {
        name       = "in-memory"
        mount_path = "/tmp/in-memory"
      }
      env {
        name  = "ENVIRONMENT"
        value = var.environment
      }
      env {
        name  = "PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "PROJECT_NUMBER"
        value = data.google_project.project.number
      }
      env {
        name  = "GCP_REGION"
        value = var.gcp_region
      }
      env {
        name  = "SERVICE_ACCOUNT_EMAIL"
        value = google_service_account.functions_service_account.email
      }
      env {
        name  = "DATASETS_BUCKET_NAME"
        value = var.datasets_bucket_name
      }
      env {
        name  = "VALIDATOR_WORKDIR"
        value = "/tmp/in-memory"
      }
      env {
        name  = "JVM_NON_HEAP_MB"
        value = each.value.non_heap_mb
      }
      env {
        name  = "PROCESS_VALIDATION_REPORT_QUEUE"
        value = google_cloud_tasks_queue.cloud_tasks_2x_rate_queue.name
      }
      # The worker re-queues a run one size up after running out of memory or disk.
      dynamic "env" {
        for_each = local.gtfs_validator_sizes
        content {
          name  = "GTFS_VALIDATOR_QUEUE_${upper(env.key)}"
          value = google_cloud_tasks_queue.gtfs_validator_task_queue[env.key].name
        }
      }
      env {
        name = "FEEDS_DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = "${upper(var.environment)}_FEEDS_DATABASE_URL"
            version = "latest"
          }
        }
      }
    }
  }
}

output "pmtiles_builder_queue_name" {
  value = google_cloud_tasks_queue.pmtiles_builder_task_queue.name
}

output "gtfs_datasets_comparer_queue_name" {
  value = google_cloud_tasks_queue.gtfs_datasets_comparer_task_queue.name
}

output "gtfs_file_data_extractor_queue_name" {
  value = google_cloud_tasks_queue.gtfs_file_data_extractor_task_queue.name
}

output "reverse_geolocation_queue_name" {
  value = google_cloud_tasks_queue.reverse_geolocation_task_queue_processor.name
}

output "refresh_materialized_view_queue_name" {
  value = google_cloud_tasks_queue.refresh_materialized_view_task_queue.name
}

output "web_revalidation_queue_name" {
  value = google_cloud_tasks_queue.web_revalidation_task_queue.name
}
