import pytest

from query_helper import normalize_url_str


@pytest.mark.parametrize(
    "raw, expected",
    [
        (
            "https://www.fnsb.gov/DocumentCenter/View/690/General-Transit-Feed-Specification-ZIP",
            "fnsb.gov/documentcenter/view/690/general-transit-feed-specification-zip",
        ),
        ("http://www.EXAMPLE.com/", "example.com"),
        (
            "  'https://www.Example.com/Path/Page?query=1#section'  ",
            "example.com/path/page",
        ),
        ("https://example.com/path///", "example.com/path"),
        (None, ""),
    ],
)
def test_normalize_url_str_lowercases_whole_url(raw, expected):
    # get_feed_by_normalized_url compares against lower(producer_url) in SQL,
    # so the Python side has to lowercase the path too or mixed-case URLs never match
    assert normalize_url_str(raw) == expected
