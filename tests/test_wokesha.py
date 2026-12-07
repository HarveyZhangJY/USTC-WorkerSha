import random
import unittest

from game import HEROES, Room
from rules import CARDS, DELAYED, EQUIPMENT, IDENTITIES, MAX_ROUNDS, ORDINARY, Card, GameError, deck_faces


def card(cid, kind, suit="♠", rank="A"):
    return Card(cid, kind, suit, rank)


class GameTests(unittest.TestCase):
    def room(self, heroes=("senior", "youth"), mode="free", seed=7):
        room = Room("9X7A", "测试", len(heroes), True, random.Random(seed), mode=mode)
        players = [room.add(f"玩家 {i}", 0) for i in range(len(heroes))]
        for p, hero in zip(players, heroes):
            p.hero = hero
        if mode == "identity":
            room.assign(players[0], 0)
        for p in players:
            p.ready = True
        room.start(players[0], 0)
        return room, players

    def identity(self, roles=("lord", "loyal", "rebel", "spy")):
        room, players = self.room(tuple(list(HEROES)[:len(roles)]), mode="identity")
        for p, role in zip(players, roles):
            p.role, p.bonus_hp = role, int(role == "lord")
            p.hp = p.max_hp
            p.hand = []
        return room, players

    def move(self, room, player, action, now=1, **fields):
        room.act(player, {"action": action, "rev": room.rev, **fields}, now)

    def test_deck_heroes_and_identity_tables(self):
        self.assertEqual(len(CARDS), 25)
        self.assertEqual(sum(c["count"] for c in CARDS.values()), 112)
        self.assertEqual(len(list(deck_faces())), 112)
        self.assertEqual(len(HEROES), 26)
        self.assertTrue(all(h.get("seal") and h["camp"] for h in HEROES.values()))
        self.assertEqual((len(ORDINARY), len(DELAYED), len(EQUIPMENT)), (10, 3, 8))
        self.assertEqual(IDENTITIES, {4: (1, 1, 1, 1), 5: (1, 1, 2, 1), 6: (1, 1, 3, 1),
                                      7: (1, 2, 3, 1), 8: (1, 2, 4, 1)})

    def test_slash_dodge_and_once_per_turn(self):
        room, (a, b) = self.room()
        a.hand = [card(101, "slash"), card(102, "slash")]
        b.hand = [card(103, "dodge"), card(104, "peach")]
        hp = b.hp
        self.move(room, a, "play", card=101, kind="slash", target=b.id)
        self.assertEqual(room.phase, "response")
        self.assertEqual(room.driver(), b.id)
        with self.assertRaises(GameError):
            self.move(room, a, "respond", card=103)
        self.move(room, b, "respond", now=10, card=103)
        self.assertEqual(b.hp, hp)
        self.assertEqual(room.phase, "play")
        with self.assertRaises(GameError):
            self.move(room, a, "play", now=11, card=102, kind="slash", target=b.id)

    def test_wine_adds_damage_and_youth_conversions(self):
        room, (a, b) = self.room(("senior", "youth"))
        a.hand = [card(101, "wine"), card(102, "slash")]
        b.hand = [card(103, "slash")]
        room.deck = [card(900, "slash")] + room.deck
        hp = b.hp
        self.move(room, a, "play", card=101, kind="wine")
        self.move(room, a, "play", card=102, kind="slash", target=b.id)
        self.assertEqual(room.options(b)["response"]["cards"], [103])
        self.move(room, b, "respond", card=103)
        self.assertTrue(any("全才" in r["text"] for r in room.logs))
        self.assertEqual(b.hp, hp)

    def test_dodge_can_be_used_as_slash_by_youth(self):
        room, (a, b) = self.room(("senior", "youth"))
        a.hand = [card(101, "slash")]
        room.begin(b, 2)
        b.hand = [card(102, "dodge")]
        options = room.options(b)
        self.assertIn("slash", options["plays"][102])
        self.assertEqual(options["plays"][102]["slash"], [a.id])
        hp = a.hp
        self.move(room, b, "play", now=3, card=102, kind="slash", target=a.id)
        self.assertEqual(a.hp, hp - 1)
        self.assertTrue(any("全才" in r["text"] for r in room.logs))

    def test_meeting_stops_after_first_damage(self):
        room, (a, b, c) = self.room(("senior", "youth", "roommate"), seed=3)
        a.hand = [card(101, "meeting")]
        b.hand, c.hand = [], []
        b_hp, c_hp = b.hp, c.hp
        with self.assertRaises(GameError):
            self.move(room, a, "play", card=101, kind="meeting", targets=[])
        with self.assertRaises(GameError):
            self.move(room, a, "play", card=101, kind="meeting", targets=[b.id, c.id, a.id])
        self.move(room, a, "play", card=101, kind="meeting", targets=[b.id, c.id])
        self.assertEqual(room.driver(), b.id)
        self.move(room, b, "respond")
        self.assertEqual(b.hp, b_hp - 1)
        self.assertEqual(c.hp, c_hp)
        self.assertEqual(room.phase, "play")

    def test_shield_judgement_black_falls_back_and_locks_gear(self):
        room, (a, b, c) = self.room(("senior", "youth", "roommate"), seed=4)
        a.hand = [card(101, "blackout")]
        b.hand, c.hand = [card(102, "dodge")], []
        c.gear["armor"] = card(103, "advisor-shield")
        room.deck.append(card(900, "slash", "♠"))
        b_hp, c_hp = b.hp, c.hp
        self.move(room, a, "play", card=101, kind="blackout")
        self.move(room, b, "respond", card=102)
        self.assertEqual(room.driver(), c.id)
        self.assertEqual(room.shield_lock, c.id)
        self.assertNotIn("gear:armor", [i["value"] for i in room.items(c, hand=False)])
        self.move(room, c, "choice", choices=["yes"])
        self.assertIsNone(room.shield_lock)
        self.assertEqual((b.hp, c.hp), (b_hp, c_hp - 1))
        self.assertEqual(c.gear["armor"].kind, "advisor-shield")

    def test_shield_judgement_red_counts_as_played_dodge(self):
        room, (a, b) = self.room(("senior", "athlete"), seed=4)
        a.hand = [card(201, "slash")]
        b.hand = []
        b.gear["armor"] = card(203, "advisor-shield")
        room.deck.append(card(901, "peach", "♥"))
        b_hp = b.hp
        self.move(room, a, "play", card=201, kind="slash", target=b.id)
        self.move(room, b, "choice", choices=["yes"])
        self.assertEqual(b.hp, b_hp)
        self.assertEqual(len(b.hand), 1)
        self.assertTrue(any("视为打出「摆」" in r["text"] for r in room.logs))

    def test_dying_multi_round_rescue_and_wine_self_help(self):
        room, (a, b, c) = self.room(("senior", "youth", "roommate"), seed=5)
        a.hand = [card(101, "wine"), card(102, "slash")]
        b.hp, b.hand = 1, [card(103, "peach")]
        c.hand = [card(104, "peach")]
        room.deck = [card(900, "slash"), card(901, "dodge")] + room.deck
        self.move(room, a, "play", card=101, kind="wine")
        self.move(room, a, "play", card=102, kind="slash", target=b.id)
        self.assertEqual(b.hp, -1)
        self.assertEqual(room.driver(), b.id)
        self.move(room, b, "respond", card=103)
        self.assertEqual(b.hp, 0)
        self.assertEqual(room.driver(), c.id)
        self.move(room, c, "respond", card=104)
        self.assertEqual(b.hp, 1)
        self.assertTrue(b.alive)
        self.assertEqual(room.phase, "play")

        room2, (d, e) = self.room(("senior", "youth"), seed=6)
        d.hand = [card(201, "slash")]
        e.hp, e.hand = 1, [card(202, "wine")]
        room2.deck = [card(902, "slash"), card(903, "dodge")] + room2.deck
        self.move(room2, d, "play", card=201, kind="slash", target=e.id)
        self.assertEqual(e.hp, 0)
        self.move(room2, e, "respond", card=202)
        self.assertEqual(e.hp, 1)
        self.assertTrue(e.alive)

    def test_delayed_tricks_judge_and_move(self):
        room, (a, b) = self.room(("senior", "youth"), seed=8)
        a.hand = [card(101, "delay")]
        b.hand = []
        room.deck = [card(900, "slash")] + room.deck
        room.deck[-1] = card(901, "slash", "♠")
        self.move(room, a, "play", card=101, kind="delay", target=b.id)
        self.assertIn("delay", b.judging)
        self.move(room, a, "end")
        self.assertTrue(any("跳过出牌阶段" in r["text"] for r in room.logs))
        self.assertFalse(b.judging)
        self.assertIn(101, [c.id for c in room.discard])

        room2, (c, d) = self.room(("senior", "youth"), seed=9)
        c.hand = [card(111, "offline")]
        d.hand = []
        room2.deck = [card(910, "slash"), card(911, "dodge")] + room2.deck
        room2.deck[-1] = card(912, "slash", "♠")
        self.move(room2, c, "play", card=111, kind="offline", target=d.id)
        self.move(room2, c, "end")
        self.assertFalse(d.hand)
        self.assertTrue(any("跳过摸牌阶段" in r["text"] for r in room2.logs))

        room3, (e, f) = self.room(("senior", "youth"), seed=10)
        e.hand = [card(121, "virus")]
        f.hand = []
        room3.deck = [card(920, "slash")] + room3.deck
        room3.deck[-1] = card(921, "slash", "♠")
        hp = f.hp
        self.move(room3, e, "play", card=121, kind="virus", target=f.id)
        self.move(room3, e, "end")
        self.assertEqual(f.hp, hp - 1)
        self.assertFalse(f.judging)

    def test_virus_moves_to_next_seat_when_not_spade(self):
        room, (a, b) = self.room(("senior", "youth"), seed=11)
        a.hand = [card(101, "virus")]
        b.hand = []
        room.deck = [card(900, "dodge")] + room.deck
        room.deck[-1] = card(901, "dodge", "♥")
        self.move(room, a, "play", card=101, kind="virus", target=b.id)
        self.move(room, a, "end")
        self.assertIn("virus", a.judging)
        self.assertFalse(b.judging)
        self.assertEqual(a.judging["virus"].moves, 1)

    def test_single_appeal_pass_cancels_a_trick(self):
        room, (a, b, c) = self.room(("senior", "youth", "roommate"), seed=12)
        a.hand = [card(101, "drop")]
        b.hand = [card(102, "peach"), card(103, "nullify")]
        c.hand = [card(104, "nullify")]
        self.move(room, a, "play", card=101, kind="drop", target=b.id)
        self.assertEqual(room.driver(), b.id)
        self.move(room, b, "respond", card=103)
        self.assertEqual([x.id for x in b.hand], [102])
        self.assertEqual([x.id for x in c.hand], [104])
        self.assertEqual(room.phase, "play")

    def test_cleanup_can_be_appealed(self):
        room, (a, b) = self.room()
        a.hand = [card(101, "cleanup")]
        b.hand = [card(102, "nullify")]
        b.gear["weapon"] = card(103, "grinder")
        self.move(room, a, "play", card=101, kind="cleanup", target=b.id)
        self.assertEqual(room.phase, "response")
        self.assertEqual(room.driver(), b.id)
        self.move(room, b, "respond", card=102)
        self.assertEqual(b.gear["weapon"].id, 103)
        self.assertEqual(room.phase, "play")
        self.assertTrue(any("抵消" in r["text"] for r in room.logs))

    def test_insight_unlimited_but_other_tricks_still_once(self):
        room, (a, b) = self.room()
        a.hand = [card(1001, "insight"), card(1002, "insight"), card(1003, "drop"), card(1004, "drop")]
        b.hand = []
        room.deck = [card(903, "wine"), card(902, "peach"), card(901, "dodge"), card(900, "slash")]
        self.move(room, a, "play", card=1001, kind="insight")
        self.assertIn(1002, room.options(a)["plays"])
        self.move(room, a, "play", card=1002, kind="insight")
        self.assertEqual(len(a.hand), 6)
        self.assertNotIn("insight", room.used_trick)
        self.move(room, a, "play", card=1003, kind="drop", target=b.id)
        with self.assertRaises(GameError):
            self.move(room, a, "play", card=1004, kind="drop", target=b.id)

    def test_rewards_and_lord_punishment(self):
        room, (lord, loyal, rebel, spy) = self.identity()
        rebel.alive = False
        room.death_log = [{"victim": rebel.id, "source": lord.id}]
        room.settle_deaths(0)
        self.assertEqual(len(lord.hand), 3)

        room, (lord, loyal, rebel, spy) = self.identity()
        loyal.alive = False
        lord.hand = [card(201, "slash"), card(202, "dodge")]
        gear = card(203, "bike")
        lord.gear = {"plus": gear}
        room.death_log = [{"victim": loyal.id, "source": lord.id}]
        room.settle_deaths(0)
        self.assertEqual(lord.hand, [])
        self.assertEqual(lord.gear["plus"], gear)

        room, (lord, loyal, rebel, spy) = self.identity()
        loyal.alive = rebel.alive = False
        lord.hand = []
        room.death_log = [{"victim": rebel.id, "source": lord.id},
                          {"victim": loyal.id, "source": lord.id}]
        room.settle_deaths(0)
        self.assertEqual(lord.hand, [])
        self.assertEqual(room.status, "playing")

    def test_identity_victory_and_empty_faction(self):
        room, (lord, loyal, rebel, spy) = self.identity()
        rebel.alive = spy.alive = False
        room.death_log = [{"victim": rebel.id, "source": None}, {"victim": spy.id, "source": None}]
        room.settle_deaths(0)
        self.assertEqual(room.status, "done")
        self.assertEqual(room.winners, [lord.id, loyal.id])
        self.assertIn("所有 DDL 与摸鱼王", room.result)

        room, (lord, loyal, rebel, spy) = self.identity()
        lord.alive = spy.alive = False
        room.death_log = [{"victim": lord.id, "source": rebel.id}]
        room.settle_deaths(0)
        self.assertEqual(room.status, "done")
        self.assertEqual(room.winner_side, "DDL 阵营")

        room, (lord, loyal, rebel, spy) = self.identity()
        lord.alive = loyal.alive = rebel.alive = False
        room.death_log = [{"victim": lord.id, "source": spy.id}]
        room.settle_deaths(0)
        self.assertEqual(room.status, "done")
        self.assertEqual(room.winners, [spy.id])
        self.assertIn("摸鱼王", room.result)

        room, (lord, loyal, rebel, spy) = self.identity()
        lord.alive = rebel.alive = spy.alive = False
        room.death_log = [{"victim": lord.id, "source": None}]
        room.settle_deaths(0)
        self.assertEqual(room.status, "done")
        self.assertEqual(room.winners, [])
        self.assertIn("无人获胜", room.result)
        self.assertEqual(room.winner, None)

    def test_free_last_survivor_and_round_cap(self):
        room, (a, b) = self.room(seed=13)
        b.alive = b.hp = 0
        room.death_log = []
        room.settle_deaths(0)
        self.assertEqual(room.status, "done")
        self.assertEqual(room.winner, a.id)

        room, players = self.room(seed=14)
        room.round = MAX_ROUNDS
        room.acted = {p.id for p in players}
        room.begin(players[0], 100)
        self.assertEqual(room.status, "done")
        self.assertIn(f"{MAX_ROUNDS} 轮", room.result)
        self.assertEqual(room.winner, None)

    def test_gamer_escort_and_competitor_double_dodge(self):
        room, (a, b) = self.room(("gamer", "senior"), seed=15)
        room.deck = [card(900, "slash")] + room.deck
        a.hand = [card(101, "slash")]
        b.hand = []
        options = room.options(a)
        self.assertEqual(options["skills"][0]["name"], "带飞")
        self.move(room, a, "skill", skill="带飞", target=b.id)
        self.move(room, a, "play", card=101, kind="slash", target=b.id)
        self.assertEqual(room.phase, "response")
        self.move(room, b, "choice", choices=["yes"])
        self.assertEqual(b.hp, b.max_hp)
        self.assertTrue(room.escorts[0]["used"])

        room, (a, b) = self.room(("competitor", "senior"), seed=16)
        room.deck = [card(900, "slash")] + room.deck
        a.hand = [card(201, "slash")]
        b.hand = [card(202, "dodge"), card(203, "dodge")]
        self.move(room, a, "skill", skill="决赛冲刺")
        self.move(room, a, "play", card=201, kind="slash", target=b.id)
        self.move(room, b, "respond", card=202)
        self.assertEqual(room.phase, "response")
        self.assertIn("2 张", room.effect["title"])
        self.move(room, b, "respond", card=203)
        self.assertEqual(b.hp, b.max_hp)
        self.assertEqual(b.hand, [])

    def test_finals_dying_cascades_to_neighbors(self):
        room, (a, b, c) = self.room(("senior", "finals", "roommate"), seed=17)
        room.deck = [card(900, "slash")] + room.deck
        a.hand = [card(101, "slash")]
        b.hp, b.hand = 1, []
        a_hp, c_hp = a.hp, c.hp
        self.move(room, a, "play", card=101, kind="slash", target=b.id)
        self.assertFalse(b.alive)
        self.assertEqual((a.hp, c.hp), (a_hp - 1, c_hp - 1))

    def test_finals_bomb_repeats_after_rescue_not_on_death(self):
        room, (a, b, c) = self.room(("grind-king", "finals", "youth"), seed=23)
        a.bonus_hp = c.bonus_hp = 1
        a.hp, c.hp = a.max_hp, c.max_hp
        a.hand = [card(101, "slash"), card(102, "slash")]
        c.hand = [card(103, "peach")]
        b.hp, b.hand = 1, []
        a_hp, c_hp = a.hp, c.hp
        self.move(room, a, "play", card=101, kind="slash", target=b.id)
        self.assertEqual((a.hp, c.hp), (a_hp - 1, c_hp - 1))
        self.assertTrue(b.alive)
        self.move(room, c, "respond", card=103)
        self.assertEqual(b.hp, 1)
        b.hand = [card(104, "wine")]
        self.move(room, a, "skill", skill="多线作战", card=102, target=b.id)
        self.assertEqual((a.hp, c.hp), (a_hp - 2, c_hp - 2))
        self.move(room, b, "respond", card=104)
        self.assertEqual(b.hp, 1)
        a.hand, c.hand = [], []
        room.harm(b, a, (), 1, lambda t: None, 1)
        self.assertFalse(b.alive)
        self.assertEqual((a.hp, c.hp), (a_hp - 3, c_hp - 3))
        self.assertEqual(sum("发动「崩了」" in r["text"] for r in room.logs), 3)

    def test_reforge_and_borrow_gear(self):
        room, (a, _) = self.room(("programmer", "senior"), seed=18)
        top = [card(301, "slash"), card(302, "peach"), card(303, "dodge"), card(304, "slash"), card(305, "peach")]
        room.deck = [card(300, "slash")] + top
        self.move(room, a, "skill", skill="重构")
        spec = room.options(a)["choice"]
        self.assertEqual(len(spec["items"]), 5)
        self.move(room, a, "choice", choices=[str(top[1].id)])
        self.assertIn(top[1], a.hand)
        if room.options(a).get("choice"):
            self.move(room, a, "choice", choices=[])
        self.assertEqual(room.deck[-1].id, 305)
        self.assertEqual({c.id for c in room.deck}, {300, 301, 303, 304, 305})

        room, (a, b) = self.room(("union-staff", "senior"), seed=19)
        a.hand = []
        b.hand = []
        room.deck = [card(900, "slash")] + room.deck
        bike = card(310, "bike")
        b.gear = {"plus": bike}
        self.move(room, a, "skill", skill="借用物资", target=b.id)
        self.move(room, a, "choice", choices=["gear:plus"])
        self.assertEqual(a.gear["plus"], bike)
        self.assertEqual(len(b.hand), 1)

    def test_international_swap_and_coauthor_secret_pick(self):
        room, (a, b) = self.room(("international", "senior"), seed=20)
        a.hand = [card(401, "slash"), card(402, "peach")]
        b.hand = [card(403, "dodge")]
        self.move(room, a, "skill", skill="交换项目", target=b.id)
        self.move(room, a, "choice", choices=["401"])
        self.assertEqual(room.driver(), b.id)
        self.move(room, b, "choice", choices=["403"])
        self.assertEqual([c.id for c in a.hand], [402, 403])
        self.assertEqual([c.id for c in b.hand], [401])

        room, (a, b) = self.room(("coauthor", "senior"), seed=21)
        room.deck = [card(900, "slash")] + room.deck
        a.hand = [card(411, "slash")]
        b.hand = [card(412, "dodge")]
        self.move(room, a, "skill", skill="联名", target=b.id)
        self.assertEqual(room.driver(), b.id)
        self.move(room, b, "choice", choices=["412"])
        self.assertEqual(room.driver(), a.id)
        self.move(room, a, "choice", choices=["411"])
        self.assertIn(412, [c.id for c in a.hand])
        self.assertIn(411, [c.id for c in b.hand])

    def test_thesis_skill_and_otaku_exclusion(self):
        room, (a, b) = self.room(("thesis", "otaku"), seed=22)
        a.hand = [card(501, "slash"), card(502, "peach")]
        b.hand = [card(503, "dodge")]
        self.assertEqual(room.options(a)["skills"], [])
        b.hero = "senior"
        options = room.options(a)
        self.assertTrue(options["skills"])
        self.move(room, a, "skill", skill="查重检测", card=501, target=b.id)
        self.move(room, a, "choice", choices=["503"])
        self.assertFalse(b.hand)
        self.assertIn(503, [c.id for c in room.discard])

    def test_bot_matches_finish_and_keep_the_deck_whole(self):
        total = sum(spec["count"] for spec in CARDS.values())

        def cards_in_play(room):
            return [*room.deck, *room.discard, *room.processing.values(), *room.pool,
                    *(c for p in room.players for c in p.hand),
                    *(c for p in room.players for c in p.gear.values()),
                    *(c for p in room.players for c in p.judging.values())]

        for seed in range(8):
            size = 2 + seed % 7
            mode = "identity" if size >= 4 else "free"
            room = Room("8ABC", "演练", size, True, random.Random(seed), mode=mode)
            host = room.add("练习", 0)
            for n in range(1, size):
                room.add(f"电脑 {n}", 0, bot=True)
            if mode == "identity":
                room.assign(host, 0)
            room.start(host, 0)
            host.bot = True
            now = 0
            for _ in range(4000):
                if room.status == "done":
                    break
                now = max(now, room.bot_at, room.deadline) + 0.1
                room.tick(now)
                cards = cards_in_play(room)
                self.assertEqual(len(cards), total)
                self.assertEqual(len({c.id for c in cards}), total)
            self.assertEqual(room.status, "done")
            self.assertTrue(room.result)

    def test_skill_slash_on_hit_heals_and_continues(self):
        # Regression: skill_slash's on_hit must continue the chain with a timestamp
        # once damage lands; the old callback signature crashed on a connecting hit.
        room, (a, b) = self.room(("senior", "youth"))
        a.hp, a.hand = 2, [card(101, "slash")]
        b.hand = []
        b_hp = b.hp
        self.move(room, a, "skill", skill="毕设答辩", card=101, target=b.id)
        self.assertEqual(b.hp, b_hp - 1)
        self.assertEqual(a.hp, 3)
        self.assertEqual(room.phase, "play")
        self.assertTrue(any("毕设答辩" in r["text"] for r in room.logs))

    def test_delayed_card_held_during_appeal_window(self):
        # Regression: a judged delayed trick stays in processing while the appeal
        # window is open, instead of vanishing from every zone.
        room, (a, b) = self.room(("senior", "youth"), seed=8)
        a.hand = [card(101, "delay"), card(102, "nullify")]
        b.hand = []
        self.move(room, a, "play", card=101, kind="delay", target=b.id)
        self.move(room, a, "end")
        self.assertEqual(room.phase, "response")
        self.assertEqual(room.effect["kind"], "null")
        self.assertEqual(room.effect["trick"], "delay")
        self.assertIn(101, room.processing)
        self.assertNotIn("delay", b.judging)

    def test_swap_project_card_held_during_window(self):
        # Regression: the card offered by 交换项目 stays in processing while the
        # opponent chooses, instead of vanishing from every zone.
        room, (a, b) = self.room(("international", "youth"))
        a.hand = [card(101, "slash"), card(102, "dodge")]
        b.hand = [card(103, "peach")]
        self.move(room, a, "skill", skill="交换项目", target=b.id)
        self.assertEqual(room.effect["kind"], "swap-self")
        self.move(room, a, "choice", choices=["101"])
        self.assertEqual(room.effect["kind"], "swap-other")
        self.assertIn(101, room.processing)
        self.move(room, b, "choice", choices=["103"])
        self.assertEqual([c.id for c in a.hand], [102, 103])
        self.assertEqual([c.id for c in b.hand], [101])
        self.assertEqual(room.phase, "play")

    def test_lord_skill_only_for_identity_lord(self):
        room, (lord, loyal, rebel, spy) = self.identity()
        loyal.hand = [card(601, "slash")]
        lord.hand = []
        room.active, room.phase = loyal.id, "play"
        self.move(room, loyal, "play", card=601, kind="slash", target=lord.id)
        self.assertEqual(room.effect["kind"], "lord-ward")
        self.assertEqual(room.driver(), lord.id)
        hp = lord.hp
        self.move(room, lord, "choice", choices=["yes"])
        self.assertEqual(lord.hp, hp)
        self.assertTrue(any("老板的话" in r["text"] for r in room.logs))

        room, (a, b) = self.room(("youth", "senior"))
        b.role, b.bonus_hp = "lord", 1
        b.hp = b.max_hp
        b.hand = []
        a.hand = [card(602, "slash")]
        self.move(room, a, "play", card=602, kind="slash", target=b.id)
        self.assertEqual(b.hp, b.max_hp - 1)
        self.assertFalse(any("老板的话" in r["text"] for r in room.logs))

    def test_grinder_reresolves_after_dodge(self):
        room, (a, b) = self.room(("senior", "youth"))
        a.gear = {"weapon": card(201, "grinder")}
        a.hand = [card(202, "slash"), card(203, "peach")]
        b.hand = [card(204, "dodge")]
        hp = b.hp
        self.move(room, a, "play", card=202, kind="slash", target=b.id)
        self.move(room, b, "respond", card=204)
        self.assertEqual(room.effect["kind"], "grinder")
        self.assertEqual(room.driver(), a.id)
        self.move(room, a, "choice", choices=["203"])
        self.assertEqual(b.hp, hp - 1)
        self.assertNotIn(203, [c.id for c in a.hand])
        self.assertTrue(any("自动刷题机" in r["text"] for r in room.logs))

    def test_host_fills_seats_with_bots_and_starts(self):
        room = Room("BOT1", "人机", 4, False, random.Random(5), mode="free")
        host = room.add("房主", 0)
        for _ in range(3):
            room.add_bot(host, 1)
        self.assertEqual(len(room.players), 4)
        self.assertEqual(sum(p.bot for p in room.players), 3)
        self.assertEqual(len({p.hero for p in room.players}), 4)
        self.assertTrue(room.can_start(2))
        room.start(host, 2)
        self.assertEqual(room.status, "playing")

    def test_add_and_remove_bot_guards(self):
        room = Room("BOT2", "人机", 3, False, random.Random(6), mode="free")
        host = room.add("房主", 0)
        guest = room.add("同窗", 0)
        with self.assertRaises(GameError):
            room.add_bot(guest, 1)
        room.add_bot(host, 1)
        bot = next(p for p in room.players if p.bot)
        with self.assertRaises(GameError):
            room.remove_bot(host, host.id, 1)
        with self.assertRaises(GameError):
            room.remove_bot(host, "不存在", 1)
        with self.assertRaises(GameError):
            room.remove_bot(guest, bot.id, 1)
        room.remove_bot(host, bot.id, 1)
        self.assertEqual(len(room.players), 2)
        room.add_bot(host, 1)
        self.assertEqual(len(room.players), 3)
        with self.assertRaises(GameError):
            room.add_bot(host, 1)

    def test_seat_change_clears_dealt_identities(self):
        room = Room("BOT3", "身份", 4, False, random.Random(7), mode="identity")
        host = room.add("房主", 0)
        for _ in range(3):
            room.add_bot(host, 1)
        room.assign(host, 1)
        self.assertTrue(room.roles_assigned)
        bot = next(p for p in room.players if p.bot)
        room.remove_bot(host, bot.id, 2)
        self.assertFalse(room.roles_assigned)
        self.assertTrue(all(p.role == "" for p in room.players))
        room.add_bot(host, 2)
        self.assertFalse(room.roles_assigned)


    def test_seat_choice_reorders_players_and_distance(self):
        room = Room("SEAT", "选座", 5, False, random.Random(5))
        a, b, c, d = (room.add(name, 0) for name in ("甲", "乙", "丙", "丁"))
        self.assertEqual([p.seat for p in room.players], [1, 2, 3, 4])
        for bad in (1, 0, 6, "3", 2.0):
            with self.assertRaises(GameError):
                room.choose_seat(a, bad)
        room.choose_seat(a, 5)
        self.assertEqual([p.seat for p in room.players], [2, 3, 4, 5])
        self.assertEqual(room.distance(b, d), 2)
        self.assertEqual(room.distance(b, a), 1)
        room.choose_seat(a, 1)
        self.assertEqual([p.seat for p in room.players], [1, 2, 3, 4])
        room.add("戊", 0)
        for p in room.players:
            p.ready = True
        room.start(a, 0)
        with self.assertRaises(GameError):
            room.choose_seat(a, 5)

    def test_leaving_waiting_room_frees_the_seat(self):
        room = Room("FREE", "让座", 3, False, random.Random(5))
        a = room.add("甲", 0)
        b = room.add("乙", 0)
        room.leave(b, 1)
        c = room.add("丙", 1)
        self.assertEqual(c.seat, 2)
        self.assertEqual([p.seat for p in room.players], [1, 2])

    def test_kick_removes_player_and_burns_token(self):
        room = Room("KICK", "踢人", 4, False, random.Random(5), mode="identity")
        a, b, c = (room.add(name, 0) for name in ("甲", "乙", "丙"))
        room.add("丁", 0)
        room.assign(a, 0)
        token, rev = b.token, room.rev
        room.kick(a, b.id, 1)
        self.assertEqual([p.name for p in room.players], ["甲", "丙", "丁"])
        self.assertIn(token, room.kicked)
        self.assertFalse(room.roles_assigned)
        self.assertEqual(room.rev, rev + 1)
        self.assertTrue(any("请出房间" in r["text"] for r in room.logs))
        self.assertTrue(room.view(a, 1)["kick"])

    def test_kick_requires_host_waiting_enabled_and_human_target(self):
        room = Room("KICK", "踢人", 3, False, random.Random(5))
        a, b = room.add("甲", 0), room.add("乙", 0)
        with self.assertRaises(GameError):
            room.kick(b, a.id, 1)
        with self.assertRaises(GameError):
            room.kick(a, a.id, 1)
        with self.assertRaises(GameError):
            room.kick(a, "nobody", 1)
        room.add_bot(a, 1)
        bot = next(p for p in room.players if p.bot)
        with self.assertRaises(GameError):
            room.kick(a, bot.id, 1)
        for p in room.players:
            p.ready = True
        room.start(a, 2)
        with self.assertRaises(GameError):
            room.kick(a, b.id, 3)
        closed = Room("SHUT", "禁踢", 2, False, random.Random(5), kick=False)
        host, guest = closed.add("甲", 0), closed.add("乙", 0)
        with self.assertRaises(GameError):
            closed.kick(host, guest.id, 1)
        self.assertFalse(closed.view(host, 1)["kick"])

    def test_pause_freezes_clock_and_bots_until_resume(self):
        room = Room("PAUS", "暂停", 2, True, random.Random(3))
        host = room.add("房主", 0)
        room.add_bot(host, 0)
        host.ready = True
        room.start(host, 0)
        bot = next(p for p in room.players if p.bot)
        deadline, bot_at, rev = room.deadline, room.bot_at, room.rev
        with self.assertRaises(GameError):
            room.pause(bot, 5)
        room.pause(host, 10)
        self.assertTrue(room.paused)
        self.assertEqual(room.view(host, 999)["seconds"], round(max(0.0, deadline - 10), 2))
        room.tick(10 ** 6)
        self.assertEqual(room.rev, rev + 1)
        with self.assertRaises(GameError):
            room.act(room.player(room.driver()), {"action": "end", "rev": room.rev}, 10 ** 6)
        room.say(host, "暂停中也能聊天", 11)
        self.assertEqual(room.chat[-1]["text"], "暂停中也能聊天")
        room.pause(host, 40)
        self.assertFalse(room.paused)
        self.assertEqual((room.deadline, room.bot_at), (deadline + 30, bot_at + 30))
        room.tick(room.deadline + 1)
        self.assertGreater(room.rev, rev + 2)

    def test_pause_requires_single_human_and_playing(self):
        room, (a, b) = self.room()
        with self.assertRaises(GameError):
            room.pause(a, 1)
        waiting = Room("WAIT", "等待", 2, False, random.Random(1))
        host = waiting.add("甲", 0)
        with self.assertRaises(GameError):
            waiting.pause(host, 0)

    def test_chat_validates_filters_and_keeps_rev(self):
        room, (a, b) = self.room()
        rev = room.rev
        room.say(a, "  你好，world!  ", 1)
        self.assertEqual(room.chat, [{"id": 1, "name": a.name, "text": "你好，world!"}])
        self.assertEqual(room.rev, rev)
        self.assertEqual(room.view(b, 1)["chat"], room.chat)
        for bad in ("", "   ", "\x00\x07", "字" * 121, None, 5):
            with self.assertRaises(GameError):
                room.say(a, bad, 1)
        self.assertEqual(len(room.chat), 1)
        room.say(a, "a\u200bb", 1)
        self.assertEqual(room.chat[-1]["text"], "ab")
        for i in range(250):
            room.say(b, f"m{i}", 1)
        self.assertEqual(len(room.chat), 200)
        self.assertEqual(room.chat[-1]["text"], "m249")
        self.assertEqual(len(room.view(a, 1)["chat"]), 60)

    def test_chat_available_while_waiting(self):
        room = Room("CHAT", "闲聊", 2, False, random.Random(1))
        a = room.add("甲", 0)
        room.say(a, "开局前也能聊天", 0)
        self.assertEqual(room.view(a, 0)["chat"][-1]["text"], "开局前也能聊天")


if __name__ == "__main__":
    unittest.main()
