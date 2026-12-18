from feeds_gen.models.create_feed_request import CreateFeedRequest

# Every request needs a license URL or a usage note; the valid defaults carry a license URL.
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"


def make_gtfs_request(**overrides) -> CreateFeedRequest:
    data = {
        "request_type": "add",
        "data_type": "gtfs",
        "provider": "Test Transit",
        "location": {"country_code": "CA", "subdivision_name": "Quebec", "municipality": "Montreal"},
        "producer_url": "https://example.com/gtfs.zip",
        "license_url": LICENSE_URL,
    }
    data.update(overrides)
    return CreateFeedRequest.from_dict(data)


def make_gtfs_rt_request(**overrides) -> CreateFeedRequest:
    data = {
        "request_type": "add",
        "data_type": "gtfs_rt",
        "provider": "Test Transit",
        "location": {"country_code": "US"},
        "realtime": {
            "trip_updates_url": "https://example.com/tu",
            "vehicle_positions_url": "https://example.com/vp",
            "service_alerts_url": "https://example.com/sa",
        },
        "license_url": LICENSE_URL,
    }
    data.update(overrides)
    return CreateFeedRequest.from_dict(data)


def make_update_request(**overrides) -> CreateFeedRequest:
    """A valid update request: only the feed and the fields to change are set."""
    data = {
        "request_type": "update",
        "current_stable_id": "mdb-1",
        "data_type": "gtfs",
        "producer_url": "https://example.com/new-gtfs.zip",
    }
    data.update(overrides)
    return CreateFeedRequest.from_dict({key: value for key, value in data.items() if value is not None})
