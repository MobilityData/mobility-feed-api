import unittest
from datetime import datetime, timedelta, timezone

from shared.helpers.parquet_requests import enqueue_sizing, is_expired
from shared.helpers.sizing import Basis, Routing, Size


class TestIsExpired(unittest.TestCase):
    def test_a_past_expiry_has_expired(self):
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        self.assertTrue(is_expired({"expires_at": past}))

    def test_a_future_expiry_has_not(self):
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        self.assertFalse(is_expired({"expires_at": future}))

    def test_a_naive_expiry_is_read_as_utc(self):
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(tzinfo=None)
        self.assertTrue(is_expired({"expires_at": past.isoformat()}))

    def test_no_expiry_or_an_unreadable_one_never_expires(self):
        self.assertFalse(is_expired({}))
        self.assertFalse(is_expired({"expires_at": "not a date"}))


class TestEnqueueSizing(unittest.TestCase):
    def test_only_an_override_is_passed_as_one(self):
        for basis, override in (
            (Basis.OPERATOR, "m"),
            (Basis.AUTO, "m"),
            (Basis.MEASURED, None),
        ):
            with self.subTest(basis=basis):
                sizing = enqueue_sizing(Routing(size=Size.M, basis=basis))
                self.assertEqual(sizing["size"], Size.M)
                self.assertEqual(sizing["variant_basis"], basis.value)
                self.assertEqual(sizing["override"], override)
