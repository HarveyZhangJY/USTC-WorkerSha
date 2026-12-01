"""Concurrency and exception robustness for the LAN server.

Stresses the per-room lock, the rev optimistic-concurrency gate, transaction
rollback, and seat persistence under simultaneous requests.
"""

import json
import threading
import unittest
from http.client import HTTPConnection

from rules import CARDS
from server import Handler, Lobby, PROTOCOL, PROTOCOL_HEADER, Server

TOTAL = sum(c["count"] for c in CARDS.values())


class ConcurrencyTests(unittest.TestCase):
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
        c = HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            if params is None:
                c.request("GET", "/api/" + path)
            else:
                c.request("POST", "/api/" + path, json.dumps(params),
                          {"Content-Type": "application/json", PROTOCOL_HEADER: str(PROTOCOL)})
            r = c.getresponse()
            result = json.loads(r.read())
            if expect is not None:
                self.assertEqual(r.status, expect, result)
            return r.status, result
        finally:
            c.close()

    def cards_whole(self, room):
        cards = [*room.deck, *room.discard, *room.processing.values(), *room.pool,
                 *(c for p in room.players for c in p.hand),
                 *(c for p in room.players for c in p.gear.values()),
                 *(c for p in room.players for c in p.judging.values())]
        self.assertEqual(len(cards), TOTAL)
        self.assertEqual(len({c.id for c in cards}), TOTAL)

    def started(self, size=4, mode="identity"):
        auth = self.api("create", {"size": size, "practice": True, "mode": mode})[1]["auth"]
        if mode == "identity":
            self.api("assign", auth)
        self.api("start", auth)
        return auth, self.server.lobby.rooms[auth["code"]]

    def test_concurrent_polling_and_ticks_keep_room_consistent(self):
        auth, room = self.started()
        errors = []

        def poll():
            try:
                for _ in range(50):
                    status, _ = self.api("state", auth, expect=None)
                    if status != 200:
                        errors.append(status)
            except Exception as e:
                errors.append(repr(e))

        def advance():
            try:
                for _ in range(50):
                    # Small realistic steps: jumping past ROOM_TTL would (correctly)
                    # reap the room out from under the pollers and fake a failure.
                    self.now = max(self.now, room.bot_at) + 0.1
                    self.server.lobby.tick()
            except Exception as e:
                errors.append(repr(e))

        threads = [threading.Thread(target=poll) for _ in range(4)] + [threading.Thread(target=advance)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse(errors, errors)
        self.cards_whole(room)

    def test_concurrent_same_rev_acts_resolve_exactly_once(self):
        auth, room = self.started(size=2, mode="free")
        rev = room.rev
        results = []

        def act():
            status, _ = self.api("act", {**auth, "action": "end", "rev": rev}, expect=None)
            results.append(status)

        threads = [threading.Thread(target=act) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [200, 409])
        self.cards_whole(room)

    def test_seat_survives_timeout_and_reconnects(self):
        auth, room = self.started(size=2, mode="free")
        token = auth["token"]
        self.now = room.deadline + 1
        self.server.lobby.tick()  # human turn times out -> auto-played, not departed
        self.assertFalse(room.players[0].bot)
        self.assertEqual(room.players[0].token, token)
        status, result = self.api("state", auth)
        self.assertEqual(status, 200)
        self.assertEqual(result["state"]["me"], room.players[0].id)
        self.cards_whole(room)

    def test_concurrent_illegal_acts_never_corrupt(self):
        auth, room = self.started(size=2, mode="free")
        errors = []

        def bad():
            try:
                for _ in range(30):
                    status, _ = self.api("act", {**auth, "action": "play", "card": "x",
                                                 "kind": "slash", "rev": room.rev}, expect=None)
                    if status not in (400, 409):
                        errors.append(status)
            except Exception as e:
                errors.append(repr(e))

        threads = [threading.Thread(target=bad) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse(errors, errors)
        self.cards_whole(room)


if __name__ == "__main__":
    unittest.main()