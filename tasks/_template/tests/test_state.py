import concurrent.futures
import os
import sys
import unittest

sys.path.insert(0, "/app")
import service  # noqa: E402


class WebhookIdempotencyTests(unittest.TestCase):
    def setUp(self) -> None:
        if os.path.exists(service.DB_PATH):
            os.remove(service.DB_PATH)
        service.init_db()

    def test_distinct_events_credit_sum(self) -> None:
        r1 = service.process_webhook("evt-1", "u1", 100)
        r2 = service.process_webhook("evt-2", "u1", 250)
        self.assertTrue(r1["applied"])
        self.assertTrue(r2["applied"])
        self.assertEqual(service.get_balance("u1"), 350)

    def test_concurrent_duplicate_event_credits_exactly_once(self) -> None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(lambda _: service.process_webhook("evt-race-99", "u2", 500), range(8))
            )
        applied_count = sum(1 for r in results if r.get("applied") is True)
        duplicate_count = sum(1 for r in results if r.get("applied") is False)
        self.assertEqual(applied_count, 1, f"Expected exactly 1 apply, got {applied_count}")
        self.assertEqual(duplicate_count, 7)
        self.assertEqual(service.get_balance("u2"), 500)


if __name__ == "__main__":
    unittest.main()
