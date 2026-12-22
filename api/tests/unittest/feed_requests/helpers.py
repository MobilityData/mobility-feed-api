from sqlalchemy.dialects.postgresql import insert as pg_insert

from feeds_gen.models.create_feed_request import CreateFeedRequest
from shared.database.database import Database
from shared.database_gen.sqlacodegen_models import Continent, CountryContinent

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


# Liquibase seeds the continent tables, but the cascade_delete tests truncate every table, so the tests that read
# them insert the rows they use again when missing (as the location directory tests do).
CONTINENTS = [
    ("AF", "africa", "Africa"),
    ("AN", "antarctica", "Antarctica"),
    ("AS", "asia", "Asia"),
    ("EU", "europe", "Europe"),
    ("NA", "north-america", "North America"),
    ("OC", "oceania", "Oceania"),
    ("SA", "south-america", "South America"),
]
COUNTRY_CONTINENTS = {
    "CA": "NA",
    "US": "NA",
    "FR": "EU",
    "RU": "EU",
    "BR": "SA",
    "NA": "AF",
    "JP": "AS",
    "AU": "OC",
    "AQ": "AN",
}


def seed_continents() -> None:
    """Insert the continent rows the feed request tests use, keeping any that already exist."""
    with Database().start_db_session() as session:
        session.execute(
            pg_insert(Continent)
            .values([{"code": code, "slug": slug, "name": name} for code, slug, name in CONTINENTS])
            .on_conflict_do_nothing()
        )
        session.execute(
            pg_insert(CountryContinent)
            .values(
                [{"country_code": code, "continent_code": continent} for code, continent in COUNTRY_CONTINENTS.items()]
            )
            .on_conflict_do_nothing()
        )
        session.commit()
