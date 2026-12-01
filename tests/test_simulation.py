"""Large-scale bot simulation for 蜗壳杀 v0.9 robustness.

Drives full bot matches through normal actions (not timeouts) and asserts, on
every tick, that the 111-card deck stays whole and unique, that state invariants
hold, and that every game terminates. The default unittest batch is small and
fast; run thousands of games with statistics via:

    python -m tests.test_simulation [games]
"""

import collections
import random
import sys
import unittest

from game import HEROES, Room
from rules import CARDS, DELAYED, MAX_ROUNDS

TOTAL = sum(c["count"] for c in CARDS.values())
SLOTS = {"weapon", "armor", "minus", "plus"}


def cards_in_play(room):
    return [*room.deck, *room.discard, *room.processing.values(), *room.pool,
            *(c for p in room.players for c in p.hand),
            *(c for p in room.players for c in p.gear.values()),
            *(c for p in room.players for c in p.judging.values())]


def check(room, seed):
    cards = cards_in_play(room)
    assert len(cards) == TOTAL, f"seed {seed}: card count {len(cards)} != {TOTAL}"
    assert len({c.id for c in cards}) == TOTAL, f"seed {seed}: duplicate card ids"
    assert 1 <= room.round <= MAX_ROUNDS, f"seed {seed}: round {room.round} out of range"
    for p in room.players:
        if not p.alive:
            assert p.hp == 0 and not p.hand and not p.gear and not p.judging, \
                f"seed {seed}: dead {p.name} not cleared"
        else:
            assert p.hp <= p.max_hp, f"seed {seed}: {p.name} hp {p.hp} over max {p.max_hp}"
        assert set(p.gear) <= SLOTS, f"seed {seed}: invalid gear slot on {p.name}"
        assert set(p.judging) <= DELAYED, f"seed {seed}: invalid judging key on {p.name}"


def play_one(seed, size, mode, max_ticks=8000):
    room = Room("SIM", "演练", size, True, random.Random(seed), mode=mode)
    host = room.add("练习", 0)
    for n in range(1, size):
        room.add(f"电脑 {n}", 0, bot=True)
    if mode == "identity":
        room.assign(host, 0)
    room.start(host, 0)
    host.bot = True
    now = 0
    for _ in range(max_ticks):
        if room.status == "done":
            break
        # Advance to the next bot action, never forcing a timeout, so bots
        # actually play cards and exercise the full resolution engine.
        now = max(now, room.bot_at) + 0.1
        room.tick(now)
        check(room, seed)
    assert room.status == "done", f"seed {seed}: not finished within {max_ticks} ticks"
    assert room.result, f"seed {seed}: missing result text"
    return room


class SimulationTests(unittest.TestCase):
    def test_batch_conservation_and_termination(self):
        for seed in range(280):
            size = 2 + seed % 7
            play_one(seed, size, "identity" if size >= 4 else "free")

    def test_every_hero_is_exercised(self):
        seen = set()
        for seed in range(400):
            size = 2 + seed % 7
            room = play_one(seed, size, "identity" if size >= 4 else "free")
            seen.update(p.hero for p in room.players)
        self.assertEqual(seen, set(HEROES), f"heroes never exercised: {set(HEROES) - seen}")


def run_bulk(games):
    import time
    rounds = collections.Counter()
    sides = collections.Counter()
    heroes = collections.Counter()
    sizes = collections.Counter()
    cap = ticks = 0
    start = time.perf_counter()
    for seed in range(games):
        size = 2 + seed % 7
        mode = "identity" if size >= 4 else "free"
        room = play_one(seed, size, mode)
        rounds[room.round] += 1
        sizes[size] += 1
        cap += room.round >= MAX_ROUNDS
        sides[room.winner_side or ("和局" if not room.winners else "自由胜")] += 1
        heroes.update(p.hero for p in room.players)
        ticks += room.turn
    dt = time.perf_counter() - start
    print(f"{games} games in {dt:.1f}s ({dt / games * 1000:.1f} ms/game), {ticks} turns")
    print(f"round-cap draws: {cap} ({cap / games:.1%})")
    print("outcomes:", dict(sides.most_common()))
    print("rounds:", dict(sorted(rounds.items())))
    print("seats:", dict(sorted(sizes.items())))
    print(f"heroes exercised: {len(heroes)}/{len(HEROES)}")
    missing = set(HEROES) - set(heroes)
    if missing:
        print("WARNING heroes never seen:", missing)
    assert len(heroes) == len(HEROES), "not all heroes exercised"
    assert cap < games, "every game hit the round cap — combat never resolves"


if __name__ == "__main__":
    run_bulk(int(sys.argv[1]) if len(sys.argv) > 1 else 3000)