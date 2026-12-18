import pytest

from feeds.impl.feed_request_validation import validate_feed_request
from feeds_gen.models.create_feed_request import CreateFeedRequest
from tests.unittest.feed_requests.helpers import make_gtfs_request, make_gtfs_rt_request, make_update_request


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


# --- add requests: fields the schema no longer requires ---


@pytest.mark.parametrize("missing", ["provider", "location"])
def test_add_request_requires_provider_and_location(missing):
    data = make_gtfs_request().to_dict()
    del data[missing]
    errors = validate_feed_request(CreateFeedRequest.from_dict(data))
    assert f"'{missing}' is required for an add request" in errors


# --- update requests ---


def test_valid_update_request_has_no_errors():
    assert validate_feed_request(make_update_request()) == []


def test_update_request_does_not_require_add_fields():
    # No provider, location, license or URL: an update carries only what changes.
    request = make_update_request(producer_url=None, name="Metro")
    assert validate_feed_request(request) == []


def test_update_gtfs_rt_with_one_url_is_valid():
    request = make_update_request(
        current_stable_id="mdb-1561",
        data_type="gtfs_rt",
        producer_url=None,
        realtime={"service_alerts_url": "https://e.com/sa"},
    )
    assert validate_feed_request(request) == []


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"current_stable_id": None}, "'current_stable_id' is required for an update request"),
        ({"current_stable_id": "  "}, "'current_stable_id' is required for an update request"),
        ({"producer_url": None}, "an update request must change at least one field"),
        ({"producer_url": None, "realtime": {}}, "an update request must change at least one field"),
        ({"producer_url": None, "official_producer": True}, "an update request must change at least one field"),
        ({"producer_url": "not a url"}, "'producer_url' must be an http"),
        ({"realtime": {"trip_updates_url": "e.com/tu"}}, "'realtime.trip_updates_url'"),
        ({"location": {"country_code": "ZZ"}}, "country_code"),
        ({"provider": " "}, "'provider' must not be blank"),
        ({"license_url": "nope"}, "'license_url' must be an http"),
        ({"authentication_type": 1}, "'authentication_info_url' is required"),
        ({"data_producer_email": "not-an-email"}, "'data_producer_email'"),
    ],
)
def test_invalid_update_requests(overrides, expected):
    errors = validate_feed_request(make_update_request(**overrides))
    assert any(expected in error for error in errors), errors


def test_update_request_does_not_require_license():
    assert not any("license" in error for error in validate_feed_request(make_update_request()))


def test_update_with_current_feed_url_is_valid():
    assert validate_feed_request(make_update_request(current_feed_url="https://example.com/old-gtfs.zip")) == []


def test_current_feed_url_must_be_a_url():
    errors = validate_feed_request(make_update_request(current_feed_url="not a url"))
    assert "'current_feed_url' must be an http or https URL" in errors


def test_current_feed_url_alone_is_not_a_change():
    errors = validate_feed_request(make_update_request(producer_url=None, current_feed_url="https://example.com/old"))
    assert "an update request must change at least one field" in errors
