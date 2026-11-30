# -----------------------------------------------------------------------------
# ANNEX.cs — unit tests for the Origin gate and the per-socket token bucket.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""Unit tests for the two halves of roadmap item 6b.

The integration half lives in `tests/test_smoke.py`, which boots the real
server: a mismatched Origin gets 403 on both the WebSocket upgrade and the
admin API, and a join flood ends in the rate-limit notice.
"""
import unittest

import server


def request(headers):
    """The only attribute `cross_origin()` reads: a headers mapping."""
    handler = type("BareHandler", (), {})()
    handler.headers = headers
    return handler


class OriginTest(unittest.TestCase):
    """A browser may drive the game only from the origin it is talking to."""

    def test_no_origin_is_allowed(self):
        # curl, scripts and the test suite itself are not browsers.
        self.assertFalse(server.cross_origin(request({"Host": "10.0.0.5:8000"})))

    def test_same_origin_is_allowed(self):
        handler = request({"Host": "10.0.0.5:8000",
                           "Origin": "http://10.0.0.5:8000"})
        self.assertFalse(server.cross_origin(handler))

    def test_host_case_does_not_matter(self):
        handler = request({"Host": "CLASSROOM:8000",
                           "Origin": "http://classroom:8000"})
        self.assertFalse(server.cross_origin(handler))

    def test_default_port_is_normalised(self):
        handler = request({"Host": "10.0.0.5", "Origin": "http://10.0.0.5"})
        self.assertFalse(server.cross_origin(handler))

    def test_ipv6_literal(self):
        handler = request({"Host": "[::1]:8000", "Origin": "http://[::1]:8000"})
        self.assertFalse(server.cross_origin(handler))

    def test_another_site_is_refused(self):
        handler = request({"Host": "10.0.0.5:8000",
                           "Origin": "http://evil.example"})
        self.assertTrue(server.cross_origin(handler))

    def test_another_port_is_refused(self):
        handler = request({"Host": "10.0.0.5:8000",
                           "Origin": "http://10.0.0.5:9000"})
        self.assertTrue(server.cross_origin(handler))

    def test_opaque_origin_is_refused(self):
        handler = request({"Host": "10.0.0.5:8000", "Origin": "null"})
        self.assertTrue(server.cross_origin(handler))

    def test_garbage_origin_is_refused(self):
        handler = request({"Host": "10.0.0.5:8000", "Origin": "http://[::1"})
        self.assertTrue(server.cross_origin(handler))


class RateLimiterTest(unittest.TestCase):
    """Token bucket arithmetic; the clock is passed in, so no test sleeps."""

    def test_burst_then_empty(self):
        limiter = server.RateLimiter(3, 1.0)
        now = 500.0
        self.assertEqual([limiter.allow(now=now) for _ in range(4)],
                         [True, True, True, False])

    def test_refill_is_proportional(self):
        limiter = server.RateLimiter(2, 0.5)
        self.assertTrue(limiter.allow(now=0.0))
        self.assertTrue(limiter.allow(now=0.0))
        self.assertFalse(limiter.allow(now=1.0))  # half a token is not one
        self.assertTrue(limiter.allow(now=2.0))
        self.assertFalse(limiter.allow(now=2.0))

    def test_capacity_caps_the_store(self):
        limiter = server.RateLimiter(1, 10.0)
        self.assertTrue(limiter.allow(now=0.0))
        self.assertTrue(limiter.allow(now=1000.0))
        self.assertFalse(limiter.allow(now=1000.0))

    def test_clock_going_backwards_credits_nothing(self):
        limiter = server.RateLimiter(1, 1.0)
        self.assertTrue(limiter.allow(now=10.0))
        self.assertFalse(limiter.allow(now=5.0))


class SocketBucketTest(unittest.TestCase):
    """The buckets belong to the socket, one per limited action."""

    def test_unlisted_actions_are_never_counted(self):
        conn = server.Connection(None, None)
        for _ in range(200):
            self.assertTrue(conn.allow("answer"))

    def test_join_burst_is_spent_then_refused(self):
        conn = server.Connection(None, None)
        burst = int(server.RATE_LIMITS["join"][0])
        self.assertTrue(all(conn.allow("join") for _ in range(burst)))
        self.assertFalse(conn.allow("join"))

    def test_buckets_are_independent(self):
        conn = server.Connection(None, None)
        burst = int(server.RATE_LIMITS["join"][0])
        for _ in range(burst):
            conn.allow("join")
        self.assertFalse(conn.allow("join"))
        self.assertTrue(conn.allow("order"))


if __name__ == "__main__":
    unittest.main()
