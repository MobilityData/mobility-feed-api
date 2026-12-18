"""Validation of feed requests beyond what the OpenAPI schema enforces."""

import re
from typing import Final, Optional
from urllib.parse import urlparse

import pycountry

from feeds_gen.models.create_feed_request import CreateFeedRequest

_EMAIL_PATTERN: Final[re.Pattern] = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
REALTIME_URL_FIELDS: Final[tuple[str, ...]] = ("trip_updates_url", "vehicle_positions_url", "service_alerts_url")

# Fields an update request can change. `request_type`, `current_stable_id` and `data_type` identify the
# request, and the remaining fields describe the submitter, not the feed.
UPDATABLE_FIELDS: Final[tuple[str, ...]] = (
    "provider",
    "name",
    "official_feed",
    "location",
    "producer_url",
    "realtime",
    "license_url",
    "authentication_type",
    "authentication_info_url",
    "api_key_parameter_name",
    "data_producer_email",
)


def _is_http_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _check_url(errors: list[str], field: str, value: Optional[str]) -> None:
    if value is not None and not _is_http_url(value):
        errors.append(f"'{field}' must be an http or https URL")


def _check_email(errors: list[str], field: str, value: Optional[str]) -> None:
    if value is not None and not _EMAIL_PATTERN.match(value.strip()):
        errors.append(f"'{field}' must be an email address")


def _has_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if hasattr(value, "to_dict"):
        return any(_has_value(item) for item in value.to_dict().values())
    return True


def _check_present_fields(errors: list[str], request: CreateFeedRequest) -> None:
    """Check the format of every field that is set, whatever the request type."""
    if request.provider is not None and not request.provider.strip():
        errors.append("'provider' must not be blank")

    if request.location is not None:
        country_code = (request.location.country_code or "").strip()
        if len(country_code) != 2 or pycountry.countries.get(alpha_2=country_code.upper()) is None:
            errors.append("'location.country_code' must be an ISO 3166-1 alpha-2 country code")

    _check_url(errors, "producer_url", request.producer_url)
    _check_url(errors, "current_feed_url", request.current_feed_url)
    if request.realtime is not None:
        for field in (*REALTIME_URL_FIELDS, "reference_schedule_url"):
            _check_url(errors, f"realtime.{field}", getattr(request.realtime, field))

    _check_url(errors, "license_url", request.license_url)
    _check_url(errors, "authentication_info_url", request.authentication_info_url)
    if request.authentication_type in (1, 2) and not request.authentication_info_url:
        errors.append("'authentication_info_url' is required when 'authentication_type' is 1 or 2")

    _check_email(errors, "data_producer_email", request.data_producer_email)


def validate_add_request(request: CreateFeedRequest) -> list[str]:
    errors: list[str] = []
    if request.provider is None:
        errors.append("'provider' is required for an add request")
    if request.location is None:
        errors.append("'location' is required for an add request")

    _check_present_fields(errors, request)

    realtime = request.realtime
    if request.data_type == "gtfs":
        if not request.producer_url:
            errors.append("'producer_url' is required for a gtfs feed")
    elif request.data_type == "gtfs_rt":
        if realtime is None or not any(getattr(realtime, field) for field in REALTIME_URL_FIELDS):
            errors.append(
                "at least one of 'realtime.trip_updates_url', 'realtime.vehicle_positions_url' "
                "or 'realtime.service_alerts_url' is required for a gtfs_rt feed"
            )

    if not request.license_url and not request.empty_license_usage:
        errors.append("'empty_license_usage' is required when no 'license_url' is set")

    return errors


def validate_update_request(request: CreateFeedRequest) -> list[str]:
    """
    An update is partial: a field left out is unchanged, so only the fields that are set are
    checked, and at least one of them must be a field the update can change.
    """
    errors: list[str] = []
    if not request.current_stable_id or not request.current_stable_id.strip():
        errors.append("'current_stable_id' is required for an update request")
    if not any(_has_value(getattr(request, field)) for field in UPDATABLE_FIELDS):
        errors.append("an update request must change at least one field")

    _check_present_fields(errors, request)
    return errors


def validate_feed_request(request: CreateFeedRequest) -> list[str]:
    """Return the validation errors of a feed request, according to its type."""
    if request.request_type == "update":
        return validate_update_request(request)
    return validate_add_request(request)
