from typing import Final

invalid_date_message: Final[str] = (
    "Invalid date format for '{}'. Expected ISO 8601 format, example: '2021-01-01T00:00:00Z'"
)
feeds_created_after_before: Final[str] = "created_after must be earlier than or equal to created_before"

availability_from_after_to: Final[str] = "'from' timestamp must be before 'to' timestamp"
continuous_coverage_downloaded_after_before: Final[str] = (
    "'downloaded_after' timestamp must be before 'downloaded_before' timestamp"
)
validation_reports_validated_after_before: Final[str] = (
    "'validated_after' timestamp must be before 'validated_before' timestamp"
)
invalid_bounding_coordinates: Final[str] = "Invalid bounding coordinates {} {}"
invalid_bounding_method: Final[str] = "Invalid bounding_filter_method {}"
feed_not_found: Final[str] = "Feed '{}' not found"
gtfs_feed_not_found: Final[str] = "GTFS feed '{}' not found"
gtfs_rt_feed_not_found: Final[str] = "GTFS realtime Feed '{}' not found"
gbfs_feed_not_found: Final[str] = "GBFS feed '{}' not found"
dataset_not_found: Final[str] = "Dataset '{}' not found"
has_seal_filter_not_permitted: Final[str] = (
    "Filtering feeds by Seal of Reliability status is available to selected users only. "
    "To request access or learn more, contact us at api@mobilitydata.org"
)
unknown_seal_criterion: Final[str] = (
    "Unknown Seal of Reliability criterion '{}'. The seal_criterion_name DB enum has grown past "
    "this build: SealCriterionName and the API criterion enum need to be updated to match it."
)
garage_not_permitted: Final[str] = (
    "This feature is available to selected users only. "
    "To request access or learn more, contact us at api@mobilitydata.org"
)
user_dataset_not_found: Final[str] = "Dataset not found."
request_body_required: Final[str] = "The request body is required."
user_dataset_conversion_failed: Final[str] = "The dataset could not be converted."
user_dataset_too_large: Final[str] = "The file is larger than the allowed upload size."
gtfs_dataset_not_found: Final[str] = "GTFS dataset not found."
parquet_conversion_not_started: Final[str] = "The conversion could not be started. Try again later."
endpoint_not_implemented: Final[str] = "This endpoint is not implemented yet."
feed_request_body_missing: Final[str] = "A request body is required."
feed_request_update_not_supported: Final[str] = "Feed update requests are not supported yet."
feed_request_invalid: Final[str] = "Invalid feed request: {}"
feed_request_github_issue_failed: Final[str] = (
    "The GitHub issue for the feed request could not be created. The request was not stored."
)
feed_request_store_failed: Final[str] = "The feed request could not be stored."


class InternalHTTPException(Exception):
    """
    This class is used instead of the HTTPException because we don't want to depend on fastapi and have to deploy it.
    At one point this exception needs to be caught and converted to a fastapi HTTPException,
    """

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"Status Code: {status_code}, Detail: {detail}")


def raise_internal_http_error(status_code: int, error: str):
    """Raise a InternalHTTPException.
    :param status_code: The status code of the error.
    :param error: The error message to be raised.
    example of output:
    {
        "detail": "Invalid date format for 'field_name'. Expected ISO 8601 format, example: '2021-01-01T00:00:00Z'"
    }
    """
    raise InternalHTTPException(
        status_code=status_code,
        detail=error,
    )


def raise_internal_http_validation_error(error: str):
    """Raise a InternalHTTPException with status code 422 and the error message.
    :param error: The error message to be raised.
    example of output:
    {
        "detail": "Invalid date format for 'field_name'. Expected ISO 8601 format, example: '2021-01-01T00:00:00Z'"
    }
    """
    raise_internal_http_error(422, error)
