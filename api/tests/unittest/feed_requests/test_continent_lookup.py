"""The continent of a feed request's country, read from the continent tables seeded by Liquibase."""

import pytest

from feeds.impl.location_feeds import get_continent_name
from shared.database.database import Database
from tests.unittest.feed_requests.helpers import seed_continents


@pytest.fixture
def continents(test_database):
    seed_continents()


@pytest.mark.parametrize(
    "country_code, expected",
    [
        ("CA", "North America"),
        ("ca", "North America"),
        (" fr ", "Europe"),
        ("BR", "South America"),
        ("NA", "Africa"),  # Namibia, not the North America continent code
        ("JP", "Asia"),
        ("AU", "Oceania"),
        ("AQ", "Antarctica"),
        ("RU", "Europe"),  # Our World in Data's classification, as in the location directory
        ("ZZ", None),
        ("", None),
        ("  ", None),
        (None, None),
    ],
)
def test_get_continent_name(continents, country_code, expected):
    with Database().start_db_session() as session:
        assert get_continent_name(session, country_code) == expected
