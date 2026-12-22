import unittest
from datetime import datetime, timezone

from validator_policy import ROUND_STARTED_KEY, round_metadata, round_started_at


class TestRound(unittest.TestCase):
    def test_a_first_round_has_no_start(self):
        self.assertIsNone(round_started_at(None))
        self.assertIsNone(round_started_at({"size": "s"}))
        self.assertEqual(round_metadata({"size": "s"}), {})

    def test_reads_the_start_of_a_later_round(self):
        started = datetime(2026, 12, 22, 10, tzinfo=timezone.utc)
        metadata = {"size": "m", ROUND_STARTED_KEY: started.isoformat()}
        self.assertEqual(round_started_at(metadata), started)
        self.assertEqual(
            round_metadata(metadata), {ROUND_STARTED_KEY: started.isoformat()}
        )

    def test_an_unreadable_start_counts_as_none(self):
        self.assertIsNone(round_started_at({ROUND_STARTED_KEY: "yesterday"}))
        self.assertIsNone(round_started_at({ROUND_STARTED_KEY: 12}))
