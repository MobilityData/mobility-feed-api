"""Validation of feed requests beyond what the OpenAPI schema enforces."""

import re
from typing import Final, Optional
from urllib.parse import urlparse

import pycountry

from feeds_gen.models.create_feed_request import CreateFeedRequest

_EMAIL_PATTERN: Final[re.Pattern] = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
REALTIME_URL_FIELDS: Final[tuple[str, ...]] = ("trip_updates_url", "vehicle_positions_url", "service_alerts_url")


def _is_http_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _check_url(errors: list[str], field: str, value: Optional[str]) -> None:
    if value is not None and not _is_http_url(value):
        errors.append(f"'{field}' must be an http or https URL")


def _check_email(errors: list[str], field: str, value: Optional[str]) -> None:
    if value is not None and not _EMAIL_PATTERN.match(value.strip()):
        errors.append(f"'{field}' must be an email address")


def validate_feed_request(request: CreateFeedRequest) -> list[str]:
    """Return the validation errors of an add feed request, or an empty list if it is valid.

    The schema already checks types, enums and required fields; this checks the rules that
    depend on other fields (e.g. URLs required by data type).
    """
    errors: list[str] = []

    if not request.provider.strip():
        errors.append("'provider' must not be blank")

    country_code = request.location.country_code.strip()
    if len(country_code) != 2 or pycountry.countries.get(alpha_2=country_code.upper()) is None:
        errors.append("'location.country_code' must be an ISO 3166-1 alpha-2 country code")

    _check_url(errors, "producer_url", request.producer_url)
    realtime = request.realtime
    if realtime is not None:
        for field in (*REALTIME_URL_FIELDS, "reference_schedule_url"):
            _check_url(errors, f"realtime.{field}", getattr(realtime, field))

    if request.data_type == "gtfs":
        if not request.producer_url:
            errors.append("'producer_url' is required for a gtfs feed")
    elif request.data_type == "gtfs_rt":
        if realtime is None or not any(getattr(realtime, field) for field in REALTIME_URL_FIELDS):
            errors.append(
                "at least one of 'realtime.trip_updates_url', 'realtime.vehicle_positions_url' "
                "or 'realtime.service_alerts_url' is required for a gtfs_rt feed"
            )

    _check_url(errors, "license_url", request.license_url)
    if not request.license_url and not request.empty_license_usage:
        errors.append("'empty_license_usage' is required when no 'license_url' is set")

    _check_url(errors, "authentication_info_url", request.authentication_info_url)
    if request.authentication_type in (1, 2) and not request.authentication_info_url:
        errors.append("'authentication_info_url' is required when 'authentication_type' is 1 or 2")

    _check_email(errors, "data_producer_email", request.data_producer_email)

    return errors
