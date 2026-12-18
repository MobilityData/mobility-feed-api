import pytest

from feeds.impl.feed_request_validation import validate_feed_request
from tests.unittest.feed_requests.helpers import make_gtfs_request, make_gtfs_rt_request


def test_valid_gtfs_request_has_no_errors():
    assert validate_feed_request(make_gtfs_request()) == []


def test_valid_gtfs_rt_request_with_one_url_has_no_errors():
    request = make_gtfs_rt_request(realtime={"trip_updates_url": "https://example.com/tu"})
    assert validate_feed_request(request) == []


def test_lowercase_country_code_is_valid():
    assert validate_feed_request(make_gtfs_request(location={"country_code": "ca"})) == []


@pytest.mark.parametrize(
    "request_factory, overrides, expected",
    [
        (make_gtfs_request, {"provider": "   "}, "'provider' must not be blank"),
        (make_gtfs_request, {"location": {"country_code": "ZZ"}}, "country_code"),
        (make_gtfs_request, {"location": {"country_code": "CAN"}}, "country_code"),
        (make_gtfs_request, {"producer_url": None}, "'producer_url' is required"),
        (make_gtfs_request, {"producer_url": "ftp://example.com/gtfs.zip"}, "'producer_url' must be an http"),
        (make_gtfs_request, {"producer_url": "not a url"}, "'producer_url' must be an http"),
        (make_gtfs_rt_request, {"realtime": None}, "at least one of"),
        (make_gtfs_rt_request, {"realtime": {"reference_schedule_url": "https://example.com/gtfs"}}, "at least one of"),
        (make_gtfs_rt_request, {"realtime": {"trip_updates_url": "example.com/tu"}}, "'realtime.trip_updates_url'"),
        (make_gtfs_request, {"license_url": "nope"}, "'license_url' must be an http"),
        (make_gtfs_request, {"license_url": None}, "'empty_license_usage' is required"),
        (make_gtfs_rt_request, {"license_url": None}, "'empty_license_usage' is required"),
        (make_gtfs_request, {"authentication_type": 1}, "'authentication_info_url' is required"),
        (make_gtfs_request, {"authentication_type": 2}, "'authentication_info_url' is required"),
        (make_gtfs_request, {"authentication_info_url": "nope"}, "'authentication_info_url' must be an http"),
        (make_gtfs_request, {"data_producer_email": "not-an-email"}, "'data_producer_email'"),
    ],
)
def test_invalid_requests(request_factory, overrides, expected):
    errors = validate_feed_request(request_factory(**overrides))
    assert any(expected in error for error in errors), errors


@pytest.mark.parametrize("official_producer", [True, False, None])
def test_license_url_or_usage_is_valid(official_producer):
    with_license = make_gtfs_request(official_producer=official_producer)
    with_usage = make_gtfs_request(official_producer=official_producer, license_url=None, empty_license_usage="Free")
    assert validate_feed_request(with_license) == []
    assert validate_feed_request(with_usage) == []


def test_user_interview_email_is_not_validated():
    assert validate_feed_request(make_gtfs_request(user_interview_email="not-an-email")) == []


def test_authentication_with_info_url_is_valid():
    request = make_gtfs_request(authentication_type=1, authentication_info_url="https://example.com/keys")
    assert validate_feed_request(request) == []


def test_all_errors_are_reported():
    errors = validate_feed_request(make_gtfs_request(provider=" ", producer_url=None, authentication_type=2))
    assert len(errors) == 3
