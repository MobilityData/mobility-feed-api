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

variable "feed_api_image_version" {
  type        = string
  description = "Docker image version"
}

variable "deployer_service_account" {
  type        = string
  description = "Service account used to deploy resources using impersonation"
}

variable "oauth2_client_id" {
  type        = string
  description = "OAuth2 Client id"
}

variable "oauth2_client_secret" {
  type        = string
  description = "OAuth2 Client secret"
}

variable "global_rate_limit_req_per_minute" {
  type        = string
  description = "Global load balancer rate limit"
}

variable "artifact_repo_name" {
  type = string
  description = "Name of the artifact repository"
}

variable "validator_endpoint" {
  type = string
  description = "URL of the validator endpoint"
}

variable "transitland_api_key" {
  type = string
}

variable "operations_oauth2_client_id" {
  type = string
  description = "value of the OAuth2 client id for the Operations API"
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

variable "brevo_api_announcements_list_id" {
    type        = string
    description = "Brevo list ID for API announcements"
    default     = ""
}

variable "feed_request_notifications_enabled" {
    type        = bool
    description = "Whether feed requests open a GitHub issue and post a Slack message. true only in prod."
    default     = false
}

variable "feed_request_issue_title_prefix" {
    type        = string
    description = "Text put before the title of feed request GitHub issues and Slack messages, e.g. [TEST-IGNORE]. Empty in prod."
    default     = ""
}

variable "feed_request_github_token" {
    type        = string
    description = "GitHub token that opens the feed request issues. Required when feed_request_notifications_enabled is true."
    sensitive   = true
    default     = ""
}

variable "feed_request_slack_webhook_url" {
    type        = string
    description = "Slack webhook URL that announces the feed requests. Required when feed_request_notifications_enabled is true."
    sensitive   = true
    default     = ""
}

variable "user_data_retention_days" {
    type        = number
    description = "Days a user's datasets, tasks and their files are kept after they are created"
    default     = 30
}
