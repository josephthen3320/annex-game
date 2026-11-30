# -----------------------------------------------------------------------------
# ANNEX.cs — unit tests for the connection watchdog: silence, kill and reaping.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""A dropped laptop must not sit in the lobby as "online" forever.

`Connection.silence()` measures the time since the last pong (or the upgrade,
before the first pong); `reap_dead_connections()` shuts down every socket that
is over that limit or already failed to write, so the handler thread unblocks
and the player follows the ordinary disconnect path.
"""
import socket
import threading
import time
import unittest

import server


class SilenceTest(unittest.TestCase):
    def test_silence_counts_from_the_last_pong_or_the_upgrade(self):
        conn = server.Connection(None, None)
        conn.connected_at = 100.0
        conn.last_pong = None
        self.assertEqual(conn.silence(100.0), 0.0)
        self.assertEqual(conn.silence(112.5), 12.5)
        conn.last_pong = 108.0
        self.assertEqual(conn.silence(112.5), 4.5)


class KillTest(unittest.TestCase):
    def test_kill_closes_the_socket_and_is_idempotent(self):
        local, remote = socket.socketpair()
        try:
            conn = server.Connection(None, None, local)
            conn.kill()
            self.assertTrue(conn.closed)
            self.assertEqual(local.fileno(), -1)
            conn.kill()  # a second sweep must not raise
        finally:
            remote.close()

    def test_kill_without_a_socket_still_marks_the_connection_closed(self):
        conn = server.Connection(None, None)
        conn.kill()
        self.assertTrue(conn.closed)

    def test_kill_wakes_a_reader_blocked_on_the_socket(self):
        # The handler unwinds only if its blocked read fails; on Windows a
        # plain socket.close() leaves the pending recv parked forever.
        local, remote = socket.socketpair()
        failures = []
        try:
            conn = server.Connection(local.makefile("rb"), None, local)

            def reader():
                try:
                    server.read_exact(conn.rfile, 2)
                except OSError as exc:
                    failures.append(exc)

            thread = threading.Thread(target=reader, daemon=True)
            thread.start()
            time.sleep(0.2)  # let the reader reach the blocked recv
            conn.kill()
            thread.join(3)
            self.assertFalse(thread.is_alive(), "kill() must wake a blocked reader")
            self.assertTrue(failures, "the blocked read must fail, not return data")
        finally:
            remote.close()


class ReapTest(unittest.TestCase):
    def setUp(self):
        self.saved = server.ws_connections
        server.ws_connections = set()
        self.remotes = []

    def tearDown(self):
        for conn in list(server.ws_connections):
            conn.kill()
        server.ws_connections = self.saved
        for remote in self.remotes:
            remote.close()

    def connection(self, connected_at, last_pong=None):
        local, remote = socket.socketpair()
        self.remotes.append(remote)
        conn = server.Connection(None, None, local)
        conn.connected_at = connected_at
        conn.last_pong = last_pong
        server.ws_connections.add(conn)
        return conn

    def test_only_silent_or_already_closed_connections_are_shut_down(self):
        now = time.time()
        fresh = self.connection(now)
        talking = self.connection(now - 3600, last_pong=now - 1)
        silent = self.connection(now - server.PONG_TIMEOUT_SEC - 1)
        failed = self.connection(now)
        failed.closed = True

        self.assertEqual(server.reap_dead_connections(now), 2)

        self.assertFalse(fresh.closed, "a new socket has not had a chance to pong yet")
        self.assertFalse(talking.closed, "a pong one second ago is a live socket")
        self.assertTrue(silent.closed)
        self.assertTrue(failed.closed)


if __name__ == "__main__":
    unittest.main()
