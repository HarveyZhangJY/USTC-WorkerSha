from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from collections import Counter

from game import Room
from rules import CARDS, CATALOG, IDENTITIES, ROLES, Card
from server import Handler, Lobby, PROTOCOL, PROTOCOL_HEADER, Server, open_server


class HttpTests(unittest.TestCase):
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
        self.server.lobby = Lobby(["http://192.168.0.12:8000"], lambda: self.now)

    def api(self, path, params=None, expect=200, protocol=PROTOCOL):
        c = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            if params is None:
                c.request("GET", "/api/" + path)
            else:
                headers = {"Content-Type": "application/json"}
                if protocol is not None:
                    headers[PROTOCOL_HEADER] = str(protocol)
                c.request("POST", "/api/" + path, json.dumps(params), headers)
            response = c.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, expect, result)
            return result
        finally:
            c.close()

    def test_three_independent_http_players_sync_and_reconnect(self):
        a = self.api("create", {"size": 3, "name": "同窗 2", "title": "展示赛"})
        code = a["auth"]["code"]
        self.assertEqual(self.api("lobby")["rooms"][0]["name"], "展示赛")
        b = self.api("join", {"code": code})
        c = self.api("join", {"code": code, "name": "小科"})
        self.api("join", {"code": code, "name": "旁听"}, 409)
        self.api("start", a["auth"], 409)
        self.api("start", b["auth"], 403)
        self.api("hero", {**b["auth"], "hero": a["state"]["players"][0]["hero"]}, 409)
        hero = next(h for h in CATALOG["heroes"] if h not in {p["hero"] for p in c["state"]["players"]})
        self.api("hero", {**b["auth"], "hero": hero})
        self.api("ready", {**b["auth"], "ready": True})
        self.api("ready", {**c["auth"], "ready": True})
        started = self.api("start", a["auth"])["state"]
        self.assertEqual(started["status"], "playing")
        self.assertEqual(self.api("lobby")["rooms"], [])
        self.api("state", {"code": code, "token": "not-a-seat"}, 401)
        snapshots = [self.api("state", t["auth"])["state"] for t in (a, b, c)]
        all_ids = [card["id"] for s in snapshots for card in s["hand"]]
        self.assertEqual(len(all_ids), 14)
        self.assertEqual(len(all_ids), len(set(all_ids)))
        for s in snapshots:
            self.assertTrue(all("hand" not in p and "token" not in p for p in s["players"]))
            self.assertEqual(s["active"], started["active"])

        # Arrange known cards for a deterministic response over the real HTTP API.
        room = self.server.lobby.rooms[code]
        actor = next(i for i, s in enumerate(snapshots) if s["me"] == s["active"])
        target = (actor + 1) % 3
        sessions = (a, b, c)
        actor_pid, target_pid = snapshots[actor]["me"], snapshots[target]["me"]
        with self.server.lobby.lock:
            room.player(actor_pid).hand.append(Card(999, "slash", "♠", "A"))
            room.player(target_pid).hand.append(Card(998, "dodge", "♣", "2"))
        post = {**sessions[actor]["auth"], "rev": started["rev"], "action": "play",
                "kind": "slash", "card": 999, "target": target_pid}
        self.api("act", post)
        response = self.api("state", sessions[target]["auth"])["state"]
        self.assertEqual(response["options"]["response"]["kind"], "dodge")
        self.assertIn(998, response["options"]["response"]["cards"])
        self.api("act", {**sessions[target]["auth"], "action": "respond", "card": 998, "rev": response["rev"]})
        self.api("act", post, 409)  # Same actor, stale revision; cannot send the old action twice.
        refreshed = self.api("state", sessions[target]["auth"])["state"]
        self.assertEqual(refreshed["me"], target_pid)
        self.assertEqual(refreshed["phase"], "play")
        self.assertNotIn(998, [card["id"] for card in refreshed["hand"]])

        self.now += 24  # Other clients are now offline, but both seats still exist.
        view = self.api("state", a["auth"])["state"]
        self.assertFalse(next(p for p in view["players"] if p["id"] == c["state"]["me"])["online"])
        c_back = self.api("state", c["auth"])["state"]
        self.assertEqual(c_back["me"], c["state"]["me"])
        self.assertTrue(next(p for p in c_back["players"] if p["id"] == c_back["me"])["online"])

        self.api("leave", a["auth"])
        self.api("state", a["auth"], 401)
        updated = self.api("state", b["auth"])["state"]
        self.assertEqual(updated["host"], updated["me"])
        self.assertTrue(next(p for p in updated["players"] if p["id"] == a["state"]["me"])["bot"])

    def test_practice_is_not_listed_or_joinable(self):
        pr = self.api("create", {"size": 2, "practice": True})
        self.assertTrue(pr["state"]["startable"])
        self.assertEqual(self.api("lobby")["rooms"], [])
        self.api("join", {"code": pr["auth"]["code"]}, 409)
        hero = next(h for h in CATALOG["heroes"] if h != pr["state"]["players"][1]["hero"])
        self.api("hero", {**pr["auth"], "hero": hero})
        started = self.api("start", pr["auth"])["state"]
        self.assertEqual(started["me"], started["active"])

    def test_chat_broadcasts_to_every_seat_and_rejects_bad_text(self):
        a = self.api("create", {"size": 2, "name": "甲"})
        b = self.api("join", {"code": a["auth"]["code"], "name": "乙"})
        sent = self.api("chat", {**a["auth"], "text": "  大家好 hi!  "})["state"]
        self.assertEqual(sent["chat"], [{"id": 1, "name": "甲", "text": "大家好 hi!"}])
        self.assertEqual(self.api("state", b["auth"])["state"]["chat"], sent["chat"])
        self.api("chat", {**b["auth"], "text": "   "}, 400)
        self.api("chat", {**b["auth"], "text": "x" * 121}, 400)
        self.api("chat", {"code": a["auth"]["code"], "token": "bad", "text": "hi"}, 401)
        self.assertEqual(len(self.api("state", a["auth"])["state"]["chat"]), 1)

    def test_pause_endpoint_only_for_single_human_rooms(self):
        solo = self.api("create", {"size": 2, "practice": True})
        self.api("pause", solo["auth"], 409)
        self.api("start", solo["auth"])
        self.assertTrue(self.api("pause", solo["auth"])["state"]["paused"])
        self.api("chat", {**solo["auth"], "text": "暂停聊天"})
        self.assertFalse(self.api("pause", solo["auth"])["state"]["paused"])
        duo = self.api("create", {"size": 2, "name": "甲"})
        other = self.api("join", {"code": duo["auth"]["code"], "name": "乙"})
        self.api("ready", {**other["auth"], "ready": True})
        self.api("start", duo["auth"])
        self.api("pause", duo["auth"], 409)

    def test_seat_endpoint_moves_player_to_empty_seat(self):
        a = self.api("create", {"size": 4, "name": "甲"})
        b = self.api("join", {"code": a["auth"]["code"], "name": "乙"})
        moved = self.api("seat", {**b["auth"], "seat": 4})["state"]
        self.assertEqual([(p["name"], p["seat"]) for p in moved["players"]], [("甲", 1), ("乙", 4)])
        self.api("seat", {**b["auth"], "seat": 1}, 409)
        self.api("seat", {**b["auth"], "seat": 9}, 400)
        self.api("seat", {**b["auth"], "seat": 2})
        self.assertEqual(self.api("state", a["auth"])["state"]["players"][1]["seat"], 2)

    def test_kick_endpoint_notifies_the_removed_seat(self):
        a = self.api("create", {"size": 3, "name": "甲"})
        code = a["auth"]["code"]
        b = self.api("join", {"code": code, "name": "乙"})
        self.assertTrue(a["state"]["kick"])
        self.api("kick", {**b["auth"], "player": a["state"]["me"]}, 403)
        kicked = self.api("kick", {**a["auth"], "player": b["state"]["me"]})["state"]
        self.assertEqual([p["name"] for p in kicked["players"]], ["甲"])
        rejected = self.api("state", b["auth"], 403)
        self.assertEqual(rejected["code"], "kicked")
        self.assertIn("请出", rejected["error"])
        again = self.api("join", {"code": code, "name": "乙"})
        self.assertEqual(len(self.api("state", a["auth"])["state"]["players"]), 2)
        self.api("kick", {**a["auth"], "player": again["state"]["me"]})

    def test_create_can_disable_kicking(self):
        a = self.api("create", {"size": 2, "name": "甲", "kick": False})
        b = self.api("join", {"code": a["auth"]["code"], "name": "乙"})
        self.assertFalse(a["state"]["kick"])
        self.api("kick", {**a["auth"], "player": b["state"]["me"]}, 409)
        self.api("create", {"size": 2, "kick": "yes"}, 400)
        practice = self.api("create", {"size": 2, "practice": True})
        self.assertFalse(practice["state"]["kick"])

    def test_catalog_lists_exactly_the_heroes_the_server_accepts(self):
        boot = self.api("catalog")
        self.assertEqual(boot["protocol"], PROTOCOL)
        self.assertEqual(boot["catalog"], CATALOG)
        self.assertEqual(len(boot["catalog"]["heroes"]), 26)
        self.assertTrue(all(h.get("seal") and h.get("camp") for h in boot["catalog"]["heroes"].values()))
        self.assertEqual(boot["seats"], {"min": 2, "max": 8})
        self.assertEqual(boot["roles"], ROLES)
        self.assertEqual(boot["identities"], {str(k): list(v) for k, v in IDENTITIES.items()})
        total = sum(spec["count"] for spec in boot["catalog"]["cards"].values())
        self.assertEqual(total, 112)
        auth = self.api("create", {"size": 3, "practice": True})["auth"]
        for hero in boot["catalog"]["heroes"]:
            state = self.api("hero", {**auth, "hero": hero})["state"]
            self.assertEqual(next(p["hero"] for p in state["players"] if p["id"] == state["me"]), hero)

    def test_mixed_webpage_versions_cannot_create_or_mutate_a_room(self):
        for old in (None, PROTOCOL - 1):
            result = self.api("create", {"practice": True}, expect=409, protocol=old)
            self.assertEqual(result["code"], "version_mismatch")
        self.assertEqual(self.server.lobby.rooms, {})
        pr = self.api("create", {"practice": True})
        self.api("hero", {**pr["auth"], "hero": list(CATALOG["heroes"])[0]}, expect=409, protocol=PROTOCOL - 1)
        self.assertEqual(self.api("state", pr["auth"])["state"]["rev"], pr["state"]["rev"])

    def test_six_human_seats_share_counter_and_public_rivers(self):
        self.api("create", {"size": 9}, 400)
        a = self.api("create", {"size": 6, "mode": "free"})
        code = a["auth"]["code"]
        guests = [self.api("join", {"code": code}) for _ in range(5)]
        self.api("join", {"code": code}, 409)
        for b in guests:
            self.api("ready", {**b["auth"], "ready": True})
        started = self.api("start", a["auth"])["state"]
        self.assertEqual(len({p["hero"] for p in started["players"]}), 6)
        sessions = {p["state"]["me"]: p["auth"] for p in [a, *guests]}
        actor = started["actor"]
        order = [p["id"] for p in started["players"]]
        target = order[(order.index(actor) + 1) % len(order)]
        room = self.server.lobby.rooms[code]
        with self.server.lobby.lock:
            room.player(actor).hand.append(Card(801, "slash", "♠", "A"))
            room.player(target).hand.append(Card(802, "dodge", "♣", "2"))
        result = self.api("act", {**sessions[actor], "rev": started["rev"], "action": "play", "card": 801,
                                  "kind": "slash", "target": target})["state"]
        self.api("act", {**sessions[target], "rev": result["rev"], "action": "respond", "card": 802})
        for pid, auth in sessions.items():
            state = self.api("state", auth)["state"]
            self.assertEqual(state["me"], pid)
            self.assertEqual(state["deck"], 112 - 26)
            self.assertEqual(state["moveSeq"], 2)
            self.assertEqual({p["id"]: [m["as"] for m in p["river"]] for p in state["players"] if p["played"]},
                             {actor: ["slash"], target: ["dodge"]})
            self.assertTrue(all("hand" not in p for p in state["players"]))

    def test_eight_seat_identity_assignment_is_private_and_lord_moves_first(self):
        self.api("create", {"size": 3, "mode": "identity"}, 400)
        host = self.api("create", {"size": 8, "mode": "identity"})
        code = host["auth"]["code"]
        guests = [self.api("join", {"code": code}) for _ in range(7)]
        self.api("assign", guests[0]["auth"], 403)
        self.api("ready", {**guests[0]["auth"], "ready": True}, 409)
        self.api("start", host["auth"], 409)
        self.api("assign", host["auth"])
        self.api("assign", host["auth"], 409)
        distribution = Counter()
        for client in [host, *guests]:
            v = self.api("state", client["auth"])["state"]
            me = next(p for p in v["players"] if p["id"] == v["me"])
            distribution[me["role"]] += 1
            self.assertTrue(all(p["role"] in ("", "lord") for p in v["players"] if p["id"] != me["id"]))
            self.assertEqual([p["role"] for p in v["players"]].count("lord"), 1)
        self.assertEqual(distribution, dict(zip(ROLES, IDENTITIES[8])))
        for guest in guests:
            self.api("ready", {**guest["auth"], "ready": True})
        opened = self.api("start", host["auth"])["state"]
        lord = next(p for p in opened["players"] if p["role"] == "lord")
        self.assertEqual(opened["actor"], lord["id"])
        self.assertEqual(lord["hp"], lord["maxHp"])
        self.assertEqual(lord["maxHp"], CATALOG["heroes"][lord["hero"]]["hp"] + 1)

    def test_running_server_keeps_its_original_web_bundle(self):
        with tempfile.TemporaryDirectory() as root:
            asset = Path(root) / "index.html"
            asset.write_text("known version", encoding="utf-8")
            with Server(("127.0.0.1", 0), Handler, Path(root)) as app:
                asset.write_text("different version", encoding="utf-8")
                worker = threading.Thread(target=app.handle_request, daemon=True)
                worker.start()
                conn = HTTPConnection("127.0.0.1", app.server_port, timeout=5)
                try:
                    conn.request("GET", "/")
                    result = conn.getresponse()
                    self.assertEqual(result.status, 200)
                    self.assertEqual(result.read(), b"known version")
                finally:
                    conn.close()
                    worker.join(timeout=5)

    def test_launcher_uses_another_port_without_taking_the_existing_port(self):
        occupied = self.server.server_port
        with self.assertRaises(OSError):
            open_server("127.0.0.1", occupied, allow_fallback=True)
        with self.assertRaises(OSError):
            open_server("127.0.0.1", default_port=occupied)
        launcher, switched = open_server("127.0.0.1", allow_fallback=True, default_port=occupied)
        with launcher:
            self.assertTrue(switched)
            self.assertNotEqual(launcher.server_port, occupied)
        self.assertEqual(self.api("catalog")["protocol"], PROTOCOL)

    def test_loopback_launcher_does_not_mask_a_legacy_wildcard_listener(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as legacy:
            legacy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            legacy.bind(("0.0.0.0", 0))
            legacy.listen(5)
            occupied = legacy.getsockname()[1]
            app, switched = open_server("127.0.0.1", allow_fallback=True, default_port=occupied)
            with app:
                self.assertTrue(switched)
                self.assertNotEqual(app.server_port, occupied)


if __name__ == "__main__":
    unittest.main()
