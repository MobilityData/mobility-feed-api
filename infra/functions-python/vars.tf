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

variable "project_id" {
  type        = string
  description = "GCP project ID"
}

variable "gcp_region" {
  type        = string
  description = "GCP region"
}

variable "environment" {
  type        = string
  description = "API environment. Possible values: prod, staging and dev"
}

variable "python_runtime" {
  type        = string
  description = "Python runtime version"
  default     = "python311"
}

variable "datasets_bucket_name" {
  type        = string
  description = "Name of the bucket where the datasets are stored (batch module)"
}

variable "public_hosted_datasets_dns" {
  type        = string
  description = "Public hosted DNS for datasets"
  default     = "files.mobilitydatabase.org"
}

variable "validator_endpoint" {
  type        = string
  description = "URL of the web validator"
  default     = "https://stg-gtfs-validator-web-mbzoxaljzq-ue.a.run.app"
}

variable "gbfs_bucket_name" {
  type        = string
  description = "Name of the bucket where the GBFS feeds are stored"
  default     = "mobilitydata-gbfs-snapshots"
}

variable "gbfs_scheduler_schedule" {
  type        = string
  description = "Schedule for the GBFS validator daily job (version extraction and validation, Mon–Sat only)"
  default     = "0 0 * * 1-6" # At 00:00 Mon–Sat (Sunday is handled by the weekly geolocation job)
}

variable "gbfs_geolocation_scheduler_schedule" {
  type        = string
  description = "Schedule for the GBFS geolocation extraction weekly job"
  default     = "0 0 * * 0" # At 00:00 every Sunday
}


variable "jbda_scheduler_schedule" {
  type        = string
  description = "Schedule for the JBDA scheduler job"
  default     = "0 0 3 * *" # At 00:00 on the 3rd day of every month
}

variable "odpt_scheduler_schedule" {
  type        = string
  description = "Schedule for the ODPT scheduler job"
  default     = "0 0 5 * *" # At 00:00 on the 5th day of every month
}

variable "gtfs_feed_availability_check_schedule" {
  type        = string
  description = "Cron schedule for the GTFS feed availability check job"
  default     = "0 2 * * *" # Daily at 02:00 UTC
}

variable "notification_dispatch_daily_schedule" {
  type        = string
  description = "Cron schedule for the daily notification dispatcher job"
  default     = "0 8 * * *" # Daily at 08:00 UTC
}

variable "reconcile_announcements_schedule" {
  type        = string
  description = "Cron schedule for the Brevo announcements reconciliation job"
  default     = "0 3 * * *" # Daily at 03:00 UTC
}

variable "seal_orchestrator_schedule" {
  type        = string
  description = "Cron schedule for the nightly Seal of Reliability orchestrator job"
  # Daily at 09:00 UTC. Deliberately after process-validation-report has finished writing the
  # night's reports to the database - it works through them at about 80/hour and does not finish
  # until roughly 08:30.
  default = "0 9 * * *"
}

variable "purge_early_access_invites_schedule" {
  type        = string
  description = "Cron schedule for the nightly early access invited-email purge job"
  default     = "0 5 * * *" # Daily at 05:00 UTC
}

variable "notification_dispatch_weekly_weekday" {
  type        = number
  description = "Weekday the weekly digest is sent by the daily dispatcher (Monday=0 .. Sunday=6)"
  default     = 0 # Monday
}

variable "tdg_api_token" {
  type        = string
  description = "TDG API key"
}

variable "web_app_revalidate_url" {
  type        = string
  description = "URL of the website revalidation endpoint for cache invalidation"
  default     = ""
}

variable "web_app_revalidate_secret" {
  type        = string
  description = "Secret token used to authenticate requests to the website revalidation endpoint"
  sensitive   = true
  default     = ""
}

variable "transitland_scraping_schedule" {
  type        = string
  description = "Schedule Transitland scraping job"
  default     = "0 15 3 * *" # Runs at 00:00 JST on the 3rd day of every month
}

variable "transitland_api_key" {
  type        = string
  description = "Transitland API key"
}

variable "operations_oauth2_client_id" {
  type        = string
  description = "value of the OAuth2 client id for the Operations API"
}

variable "export_csv_schedule" {
  type        = string
  description = "Schedule the export_csv function"
  default     = "0 4 * * 2,5" # At 4am every Tuesday and Friday.
}

variable "update_feed_status_schedule" {
  type        = string
  description = "Schedule the update_feed_status function"
  default     = "0 4 * * *" # At 4am every day.
}

variable "generate_sitemap_schedule" {
  type        = string
  description = "Schedule the mobilitydatabase.org sitemap generation task"
  default     = "0 8 * * *" # At 08:00 UTC every day.
}

variable "brevo_api_announcements_list_id" {
  type        = string
  description = "Brevo list ID for API announcements"
  default     = ""
}
variable "gtfs_datasets_comparer_in_memory_size" {
  type        = string
  description = "Size limit for the gtfs_datasets_comparer in-memory tmpfs volume"
  default     = "3Gi"
}

variable "user_datasets_bucket_name" {
  type        = string
  description = "Private bucket holding the datasets users upload"
}

variable "user_task_outputs_bucket_name" {
  type        = string
  description = "Public bucket holding the output of users' tasks"
}

variable "user_data_service_account_email" {
  type        = string
  description = "Service account that can write to the user data buckets"
}

variable "user_data_service_account_name" {
  type        = string
  description = "Resource name of the user data service account, for IAM bindings"
}

variable "user_data_retention_days" {
  type        = number
  description = "Days a user's datasets, tasks and their files are kept after they are created"
}

variable "parquet_build_requests_topic_id" {
  type        = string
  description = "Topic of requests to convert a dataset to Parquet"
}

variable "docker_repository_name" {
  type        = string
  description = "Artifact Registry repository holding the GTFS validation worker image"
}

variable "image_version" {
  type        = string
  description = "Version the deploy tagged its images with, used as the worker image tag"
}

variable "batch_functions_service_account_email" {
  type        = string
  description = "Service account of the batch functions (batch module)"
}

variable "datasets_batch_topic_name" {
  type        = string
  description = "Pub/Sub topic that triggers batch_process_dataset (batch module)"
}
