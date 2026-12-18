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
