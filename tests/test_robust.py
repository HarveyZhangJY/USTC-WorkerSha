import copy
import json
import threading
import time
import unittest
from http.client import HTTPConnection

from game import GameError
from server import CREATE_LIMIT, Handler, Lobby, PROTOCOL, PROTOCOL_HEADER, RateLimiter, Server


class RobustHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.now = 50
        self.server.lobby = Lobby([], lambda: self.now)

    def api(self, path, params=None, expect=200):
        c = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            if params is None:
                c.request("GET", "/api/" + path)
            else:
                c.request("POST", "/api/" + path, json.dumps(params),
                          {"Content-Type": "application/json", PROTOCOL_HEADER: str(PROTOCOL)})
            response = c.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, expect, result)
            return result
        finally:
            c.close()

    def practice(self, size=4):
        created = self.api("create", {"size": size, "practice": True, "mode": "identity"})
        auth = created["auth"]
        self.api("assign", auth)
        self.api("start", auth)
        return auth

    def test_unexpected_act_fault_returns_500_and_rolls_back(self):
        auth = self.practice()
        lobby = self.server.lobby
        room = lobby.rooms[auth["code"]]
        before = copy.deepcopy(room)

        def boom(*args, **kwargs):
            room.rev += 999  # simulate a partial mutation before the crash
            raise KeyError("simulated bug")

        room.act = boom
        try:
            result = self.api("act", {**auth, "action": "end", "rev": room.rev}, expect=500)
            self.assertNotIn("KeyError", result["error"])
            self.assertNotIn("Traceback", result["error"])
        finally:
            del room.act
        self.assertEqual(room.rev, before.rev)
        self.assertEqual([p.hand for p in room.players], [p.hand for p in before.players])
        self.assertEqual(room.turn, before.turn)
        state = self.api("state", auth)["state"]
        self.assertEqual(state["rev"], before.rev)

    def test_rejected_command_leaves_no_trace(self):
        # Free-mode practice: the host (human) always acts first, so an invalid
        # play deterministically reaches card validation rather than the random
        # lord-first turn gate that made the identity-mode version flaky.
        auth = self.api("create", {"size": 2, "practice": True, "mode": "free"})["auth"]
        self.api("start", auth)
        room = self.server.lobby.rooms[auth["code"]]
        rev = room.rev
        seen = room.players[0].seen
        # Malformed card id -> 400 inside play(); the transaction must roll back.
        self.api("act", {**auth, "action": "play", "card": "nope", "kind": "slash", "rev": rev}, expect=400)
        self.assertEqual(room.rev, rev)
        self.assertEqual(room.players[0].seen, seen)
        # Stale rev -> 409 at the act() gate; likewise leaves no trace.
        self.api("act", {**auth, "action": "play", "card": "nope", "kind": "slash", "rev": rev - 1}, expect=409)
        self.assertEqual(room.rev, rev)
        self.assertEqual(room.players[0].seen, seen)

    def test_bot_tick_fault_is_contained_and_rolled_back(self):
        auth = self.practice()
        lobby = self.server.lobby
        room = lobby.rooms[auth["code"]]
        for p in room.players[1:]:
            p.bot = True
        before = copy.deepcopy(room)
        original = room.automate

        def boom(*args, **kwargs):
            room.rev += 5
            raise RuntimeError("bot bug")

        room.automate = boom
        try:
            lobby.clock = lambda: room.deadline + 1000
            lobby.tick()
        finally:
            del room.automate
        self.assertEqual(room.rev, before.rev)
        self.assertEqual(room.status, "playing")
        lobby.clock = lambda: room.deadline + 1000
        lobby.tick()  # recovers on the next pass
        self.assertGreater(room.rev, before.rev)

    def test_slow_room_does_not_block_other_rooms(self):
        first = self.api("create", {"size": 4})["auth"]
        second = self.api("create", {"size": 4})["auth"]
        room = self.server.lobby.rooms[first["code"]]
        original = room.view

        def slow(*args, **kwargs):
            time.sleep(0.8)
            return original(*args, **kwargs)

        room.view = slow
        try:
            done = []

            def call_slow():
                self.api("state", first)
                done.append(True)

            t = threading.Thread(target=call_slow)
            t.start()
            time.sleep(0.15)
            start = time.perf_counter()
            self.api("state", second)
            elapsed = time.perf_counter() - start
            t.join()
            self.assertTrue(done)
            self.assertLess(elapsed, 0.4, f"second room blocked for {elapsed:.2f}s")
        finally:
            del room.view

    def test_loopback_create_is_not_throttled(self):
        for _ in range(CREATE_LIMIT + 5):
            self.api("create", {"size": 2})

    def test_non_loopback_create_is_throttled(self):
        limiter = RateLimiter(3, 60, lambda: 1000.0)
        self.assertTrue(all(limiter.allow("192.168.1.5") for _ in range(3)))
        self.assertFalse(limiter.allow("192.168.1.5"))
        self.assertTrue(limiter.allow("192.168.1.6"))
        limiter.clock = lambda: 1061.0
        self.assertTrue(limiter.allow("192.168.1.5"))

    def test_expired_room_is_reaped_with_its_lock(self):
        auth = self.api("create", {"size": 2})["auth"]
        self.server.lobby.clock = lambda: self.now + 100000
        self.server.lobby.tick()
        self.assertNotIn(auth["code"], self.server.lobby.rooms)
        self.assertNotIn(auth["code"], self.server.lobby.locks)
        self.api("state", auth, expect=404)

    def test_empty_room_created_by_leave_is_dropped(self):
        auth = self.api("create", {"size": 2})["auth"]
        self.assertEqual(self.api("leave", auth), {"left": True})
        self.assertNotIn(auth["code"], self.server.lobby.rooms)
        self.assertNotIn(auth["code"], self.server.lobby.locks)

    def test_unexpected_lobby_fault_still_answers_500(self):
        lobby = self.server.lobby
        original = lobby.command

        def boom(path, params):
            if params.get("name") == "crash":
                raise KeyError("simulated bug outside room handling")
            return original(path, params)

        lobby.command = boom
        try:
            result = self.api("create", {"size": 4, "name": "crash"}, expect=500)
            self.assertIn("error", result)
            self.assertNotIn("KeyError", result["error"])
            self.api("create", {"size": 4, "name": "normal"})
        finally:
            lobby.command = original

    def test_unexpected_listing_fault_still_answers_500(self):
        lobby = self.server.lobby
        original = lobby.listing
        lobby.listing = lambda: (_ for _ in ()).throw(RuntimeError("listing bug"))
        try:
            self.api("lobby", expect=500)
        finally:
            lobby.listing = original
        self.assertEqual(self.api("lobby")["protocol"], PROTOCOL)

    def test_full_game_still_playable_over_http(self):
        auth = self.practice(size=4)
        state = self.api("state", auth)["state"]
        for _ in range(1200):
            state = self.api("state", auth)["state"]
            if state["status"] == "done":
                break
            room = self.server.lobby.rooms[auth["code"]]
            self.now = max(self.now, room.bot_at, room.deadline) + 1
        self.assertEqual(state["status"], "done")
        self.assertTrue(state["result"])
        self.api("reset", auth)
        self.assertEqual(self.api("state", auth)["state"]["status"], "waiting")


if __name__ == "__main__":
    unittest.main()
