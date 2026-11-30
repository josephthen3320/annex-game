# -----------------------------------------------------------------------------
# ANNEX.cs — HTTP + WebSocket smoke test: boot the real server and play a round.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""Two students join, the game master starts, one order is answered and won.

This is the only test that runs `server.py` the way a classroom runs it: a real
process on an ephemeral port, a temp database and question bank, and a hand-
rolled RFC 6455 client. It would have caught every join/claim regression so far.

The bank is deliberately tiny and deterministic: three choice questions, one per
tier, whose correct option is always the text "Correct" — so the client can
answer without knowing which tier the border territory asked for.
"""
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

import server  # frame reader and handshake constant, shared with the server itself

HOST = "127.0.0.1"
ADMIN_TOKEN = "smoke-token"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BANK = [
    {"q": f"Smoke test question (tier {tier})", "type": "choice", "tier": tier,
     "options": ["The wrong answer", "Correct", "Another wrong answer"], "answer": 1,
     "topic": "Smoke tests", "explanation": "The smoke test always answers Correct."}
    for tier in (1, 2, 3)
]


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


class WsClient:
    """The smallest RFC 6455 client this test needs: JSON text frames.

    Reading reuses `server.recv_frame()`, so the parser under test is the one
    that serves the classroom; only the masked client-side writer is local.
    """

    def __init__(self, port, timeout=10.0):
        self.sock = socket.create_connection((HOST, port), timeout=timeout)
        self.file = self.sock.makefile("rb")
        self.seen = []
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (f"GET / HTTP/1.1\r\nHost: {HOST}:{port}\r\n"
                   "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\n"
                   "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(request.encode("ascii"))
        status = self.file.readline().decode("latin-1").strip()
        parts = status.split(" ", 2)
        if len(parts) < 2 or parts[1] != "101":
            raise AssertionError(f"WebSocket upgrade refused: {status!r}")
        headers = {}
        while True:
            line = self.file.readline().decode("latin-1").strip()
            if not line:
                break
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        accept = base64.b64encode(
            hashlib.sha1((key + server.WS_GUID).encode("ascii")).digest()).decode("ascii")
        if headers.get("sec-websocket-accept") != accept:
            raise AssertionError("the server's Sec-WebSocket-Accept does not match the key")
        self.sock.settimeout(timeout)

    def send(self, obj):
        self._send_frame(json.dumps(obj).encode("utf-8"), server.OP_TEXT)

    def _send_frame(self, payload, opcode):
        # Client frames must be masked; the length encoding mirrors the server's.
        mask = os.urandom(4)
        size = len(payload)
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65536:
            head += bytes([0x80 | 126]) + struct.pack("!H", size)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", size)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def close(self):
        try:
            self._send_frame(b"", server.OP_CLOSE)
        except OSError:
            pass
        for handle in (self.file, self.sock):
            try:
                handle.close()
            except OSError:
                pass

    def want(self, predicate, what, timeout=10.0):
        """The first matching message, whether it arrived earlier or from now on."""
        for message in self.seen:
            if predicate(message):
                return message
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f"timed out waiting for {what}; received {self.types()}")
            self.sock.settimeout(remaining)
            try:
                opcode, payload, _fin = server.recv_frame(self.file)
            except (TimeoutError, socket.timeout):
                raise AssertionError(f"timed out waiting for {what}; received {self.types()}")
            except (ConnectionError, OSError) as exc:
                raise AssertionError(f"connection lost waiting for {what}: {exc}")
            if opcode == server.OP_PING:
                self._send_frame(payload, server.OP_PONG)
            elif opcode == server.OP_CLOSE:
                raise AssertionError(f"the server closed the socket while waiting for {what}")
            elif opcode == server.OP_TEXT:
                self.seen.append(json.loads(payload.decode("utf-8")))
                if predicate(self.seen[-1]):
                    return self.seen[-1]

    def types(self):
        return [message.get("type") for message in self.seen][-12:]


class SmokeTest(unittest.TestCase):
    """One round, start to capture, over the real HTTP and WebSocket endpoints."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="annex-smoke-")
        self.clients = []
        self.proc = None
        self.log_file = None
        bank_path = os.path.join(self.tmp, "questions.json")
        with open(bank_path, "w", encoding="utf-8") as bank:
            json.dump(BANK, bank)
        self.port = free_port()
        self.log_path = os.path.join(self.tmp, "server.log")
        env = dict(os.environ)
        env.update({
            "HOST": HOST, "PORT": str(self.port), "ADMIN_TOKEN": ADMIN_TOKEN,
            "ANNEX_DB": os.path.join(self.tmp, "annex.sqlite3"),
            "QUESTIONS_FILE": bank_path,
            "SHAPE": "rectangle", "SHAPE_SEED": "annex-smoke",
            "GRID_W": "8", "GRID_H": "8", "ISLAND_COUNT": "0", "OBJECTIVE_COUNT": "0",
            "QUESTION_TIME_MS": "8000", "QUIET": "1", "PYTHONIOENCODING": "utf-8",
            # Fast watchdog so one test can watch a silent socket get reaped.
            "PING_INTERVAL_SEC": "0.5", "PONG_TIMEOUT_SEC": "2",
        })
        try:
            self.log_file = open(self.log_path, "w", encoding="utf-8")
            self.proc = subprocess.Popen(
                [sys.executable, "-u", os.path.join(ROOT, "server.py")],
                cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=self.log_file, stderr=subprocess.STDOUT)
            self.wait_for_http()
        except Exception:
            self.stop_server()
            raise

    def tearDown(self):
        for client in self.clients:
            client.close()
        self.stop_server()

    # ---------- plumbing ----------
    def stop_server(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(10)
        if self.log_file is not None:
            self.log_file.close()
            self.log_file = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def server_log(self):
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as log:
                return log.read()[-3000:]
        except OSError:
            return "(no server log)"

    def wait_for_http(self):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(
                        f"http://{HOST}:{self.port}/api/admin/me", timeout=1) as response:
                    if response.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                time.sleep(0.05)
        self.fail(f"server did not answer on port {self.port}\n{self.server_log()}")

    def http_get(self, path):
        with urllib.request.urlopen(f"http://{HOST}:{self.port}{path}", timeout=10) as response:
            return response.status, response.read()

    def admin_start(self, token=None):
        request = urllib.request.Request(
            f"http://{HOST}:{self.port}/api/admin/game/start",
            data=b"", method="POST", headers={"Content-Type": "application/json"})
        if token:
            request.add_header("X-Admin-Token", token)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def admin_get(self, path):
        request = urllib.request.Request(
            f"http://{HOST}:{self.port}{path}", headers={"X-Admin-Token": ADMIN_TOKEN})
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())

    def admin_me(self, origin=None):
        headers = {"X-Admin-Token": ADMIN_TOKEN}
        if origin is not None:
            headers["Origin"] = origin
        request = urllib.request.Request(
            f"http://{HOST}:{self.port}/api/admin/me", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def upgrade_status(self, origin=None):
        """The status line of a raw WebSocket handshake, with an optional Origin."""
        sock = socket.create_connection((HOST, self.port), timeout=10)
        reader = sock.makefile("rb")
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            extra = f"Origin: {origin}\r\n" if origin else ""
            sock.sendall((f"GET / HTTP/1.1\r\nHost: {HOST}:{self.port}\r\n"
                          "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Key: {key}\r\n"
                          "Sec-WebSocket-Version: 13\r\n"
                          + extra + "\r\n").encode("ascii"))
            status = reader.readline().decode("latin-1").strip()
        finally:
            reader.close()
            sock.close()
        return int(status.split(" ")[1])

    def connect(self, name):
        """Handshake, say hello, join, and wait for the capital notice."""
        client = WsClient(self.port)
        self.clients.append(client)
        hello = client.want(lambda m: m["type"] == "hello", "hello")
        self.assertEqual(hello["mode"], "individual")
        self.assertEqual(hello["questionCount"], len(BANK))
        client.send({"type": "join", "name": name})
        client.welcome = client.want(
            lambda m: m["type"] == "welcome" and m["you"]["name"] == name,
            f"{name}'s welcome")
        self.assertRegex(client.welcome["you"]["claimToken"], r"^[0-9a-f]{32}$")
        notice = client.want(lambda m: m["type"] == "notice", f"{name}'s capital notice")
        self.assertIn("capital is founded", notice["message"])
        return client

    # ---------- the round ----------
    def test_a_full_round_over_http_and_websocket(self):
        status, page = self.http_get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"<title>ANNEX.cs</title>", page)

        ada = self.connect("Ada")
        grace = self.connect("Grace")
        both = lambda m: m["type"] == "state" and len(m["players"]) == 2
        state = ada.want(both, "the state with both players")
        self.assertEqual({p["name"] for p in state["players"]}, {"Ada", "Grace"})
        # Grace joined last, so her own snapshot is the welcome, not a state.
        self.assertEqual({p["name"] for p in grace.welcome["players"]}, {"Ada", "Grace"})

        code, body = self.admin_start()
        self.assertEqual(code, 401)
        self.assertIn("authentication", body["error"].lower())
        code, body = self.admin_start(ADMIN_TOKEN)
        self.assertEqual((code, body.get("ok")), (200, True))

        running = lambda m: m["type"] == "state" and m["phase"] == "running"
        state = ada.want(running, "the running state for Ada")
        grace.want(running, "the running state for Grace")

        ada_id = ada.welcome["you"]["id"]
        mine = next(p for p in state["players"] if p["id"] == ada_id)
        neutral = [tile for tile in mine["targets"] if state["tiles"][tile] is None]
        self.assertTrue(neutral, f"Ada has no neutral border target: {mine['targets']}")
        target = neutral[0]

        ada.send({"type": "order", "tile": target})
        question = ada.want(lambda m: m["type"] == "question", "Ada's question")
        self.assertEqual(question["tile"], target)
        self.assertEqual(question["action"], "Capture")
        self.assertEqual(question["format"], "choice")
        correct = [i for i, option in enumerate(question["options"]) if option == "Correct"]
        self.assertEqual(len(correct), 1, question["options"])

        ada.send({"type": "answer", "order": question["order"], "answer": correct[0]})
        result = ada.want(
            lambda m: m["type"] == "answerResult" and m["order"] == question["order"],
            "the answer result")
        self.assertTrue(result["correct"])
        self.assertIn("captured", result["outcome"].lower())
        self.assertEqual(result["solution"], "Correct")

        captured = lambda m: m["type"] == "state" and m["tiles"][target] == ada_id
        after = ada.want(captured, "the capture in the state")
        gains = next(p for p in after["players"] if p["id"] == ada_id)
        # The state's "tiles" counts cells, and a capture paints a whole region.
        self.assertGreater(gains["tiles"], mine["tiles"])
        self.assertGreater(gains["score"], mine["score"])

        # The same capture must reach the other student, not only the attacker.
        seen = grace.want(captured, "the capture on Grace's screen")
        self.assertEqual(next(p for p in seen["players"] if p["id"] == ada_id)["tiles"],
                         gains["tiles"])

    # ---------- the watchdog ----------
    def test_a_silent_socket_is_reaped_and_freed(self):
        def sees(name, online):
            return lambda m: (m["type"] == "state" and any(
                p["name"] == name and p["online"] == online for p in m["players"]))

        watcher = self.connect("Watcher")
        self.connect("Mute")
        watcher.want(sees("Mute", True), "Mute online")

        # Mute stops reading here and never answers another ping. The watcher
        # keeps reading, so it keeps ponging and must survive the same sweeps.
        # With the 0.5 s ping / 2 s timeout above this takes about 2.5 s.
        state = watcher.want(sees("Mute", False), "the sweep that reaps Mute")
        self.assertTrue(next(p for p in state["players"] if p["name"] == "Watcher")["online"])

        # The reaped socket is gone from the admin network panel, not just offline.
        status, network = self.admin_get("/api/admin/network")
        self.assertEqual(status, 200)
        names = [row["name"] for row in network["connections"]]
        self.assertNotIn("Mute", names)
        self.assertIn("Watcher", names)

    # ---------- the gate ----------
    def test_cross_origin_upgrades_and_admin_calls_are_refused(self):
        same = f"http://{HOST}:{self.port}"
        self.assertEqual(self.upgrade_status(origin=same), 101)
        self.assertEqual(self.upgrade_status(origin="http://evil.example"), 403)

        # The admin API refuses another site even when it presents the token,
        # which is what stops a malicious page from driving the dashboard.
        status, body = self.admin_me(origin=same)
        self.assertEqual((status, body["authed"]), (200, True))
        status, body = self.admin_me(origin="http://evil.example")
        self.assertEqual(status, 403)
        self.assertIn("cross-origin", body["error"].lower())

    def test_a_join_flood_is_rate_limited(self):
        client = WsClient(self.port)
        self.clients.append(client)
        client.want(lambda m: m["type"] == "hello", "hello")
        burst = int(server.RATE_LIMITS["join"][0])
        for _ in range(burst + 1):
            client.send({"type": "join", "name": "Flood"})
        client.want(lambda m: m["type"] == "welcome", "the one welcome")
        refusal = client.want(
            lambda m: m["type"] == "error" and "slow down" in m["message"].lower(),
            "the rate-limit refusal")
        self.assertIn("too many actions", refusal["message"])


if __name__ == "__main__":
    unittest.main()
