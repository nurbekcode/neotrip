"""Run with python -m unittest core.test_form_limits."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .form_limits import (
    FORM_SCOPES, WINDOW_SECONDS, client_ip, identities_for, reserve_submission,
)


class FormLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "limits.sqlite3"

    def reserve(self, scope="contact", identities=("ip-one",), now=100):
        return reserve_submission(self.database, scope, identities, now=now)

    def test_three_allowed_fourth_blocked(self):
        for _ in range(3):
            self.assertEqual(self.reserve(), 0)
        self.assertEqual(self.reserve(), WINDOW_SECONDS)
        self.assertEqual(self.reserve(now=101), WINDOW_SECONDS - 1)

    def test_slots_expire_individually(self):
        for now in (100, 200, 300):
            self.assertEqual(self.reserve(now=now), 0)
        self.assertEqual(self.reserve(now=100 + WINDOW_SECONDS - 1), 1)
        self.assertEqual(self.reserve(now=100 + WINDOW_SECONDS), 0)
        self.assertEqual(self.reserve(now=100 + WINDOW_SECONDS), 100)

    def test_independent_form_and_identity(self):
        for _ in range(3):
            self.reserve()
        self.assertGreater(self.reserve(), 0)
        self.assertEqual(self.reserve("about-comment"), 0)
        self.assertEqual(self.reserve(identities=("ip-two",)), 0)

    def test_account_and_ip_both_enforced(self):
        for _ in range(3):
            self.assertEqual(self.reserve(identities=("ip-one", "account")), 0)
        self.assertGreater(self.reserve(identities=("ip-two", "account")), 0)
        self.assertGreater(self.reserve(identities=("ip-one", "other")), 0)
        # Blocked attempts didn't spend the second IP's allowance.
        for _ in range(3):
            self.assertEqual(self.reserve(identities=("ip-two", "other")), 0)

    def test_simultaneous_requests(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            outcomes = list(pool.map(lambda _: self.reserve(), range(24)))
        self.assertEqual(outcomes.count(0), 3)
        self.assertEqual(outcomes.count(WINDOW_SECONDS), 21)

    def test_persistent_across_connections(self):
        self.reserve()
        self.reserve()
        self.reserve()
        self.assertGreater(reserve_submission(self.database, "contact", ("ip-one",), now=101), 0)

    def test_direct_client_cannot_spoof_proxy_headers(self):
        meta = {"REMOTE_ADDR": "203.0.113.10", "HTTP_X_FORWARDED_FOR": "203.0.113.99"}
        self.assertEqual(client_ip(meta), "203.0.113.10")

    def test_trusted_proxy_uses_rightmost_forwarded_ip(self):
        meta = {
            "REMOTE_ADDR": "172.18.0.1",
            "HTTP_X_FORWARDED_FOR": "203.0.113.99, 203.0.113.10",
        }
        self.assertEqual(client_ip(meta), "203.0.113.10")
        self.assertEqual(client_ip(meta, "127.0.0.1/32"), "172.18.0.1")

    def test_ipv4_mapped_ipv6_identity_is_same(self):
        self.assertEqual(
            identities_for({"REMOTE_ADDR": "::ffff:203.0.113.10"}),
            identities_for({"REMOTE_ADDR": "203.0.113.10"}),
        )

    def test_scope_excludes_login_and_payments(self):
        self.assertEqual(set(FORM_SCOPES), {
            "main_about", "main_contact", "detail_post", "register", "reset_password",
        })


if __name__ == "__main__":
    unittest.main()
