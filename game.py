"""Authoritative room, turn and identity rules for 蜗壳杀 v0.9."""

from dataclasses import dataclass, field
import random
import secrets

from effects import Effects
from rules import (CARDS, DELAYED, EQUIPMENT, HEROES, IDENTITIES, MAX_PLAYERS, MAX_ROUNDS, MIN_PLAYERS,
                   ONLINE_SECONDS, ORDINARY, PLAY_SECONDS, RIVER_LIMIT, ROLES, Card, GameError, deck_faces, require)

KEEP_PRIORITY = {
    "peach": 10, "dodge": 9, "nullify": 8, "wine": 7, "slash": 6, "insight": 6,
    "meeting": 5, "final": 5, "blackout": 5, "delay": 5, "offline": 5, "virus": 5,
    "drop": 4, "plagiarism": 4, "cleanup": 4, "notes": 4, "answer": 4,
}
NEGATIVE_TRICKS = {"drop", "blackout", "plagiarism", "final", "cleanup", "meeting", "delay", "offline", "virus"}
POSITIVE_TRICKS = {"insight", "notes", "answer"}
BOT_NAMES = ("陪练·青衫", "陪练·子衿", "陪练·松风", "陪练·星图", "陪练·澄水", "陪练·遥山", "陪练·晚照", "陪练·拾光")
# Seconds between bot moves; kept above the client poll interval so each action lands on its own repaint.
BOT_STEP = 1.6


@dataclass
class Player:
    id: str
    name: str
    hero: str
    seen: float
    bot: bool = False
    seat: int = 0
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    departed: bool = False
    ready: bool = False
    hp: int = 0
    alive: bool = True
    hand: list = field(default_factory=list)
    role: str = ""
    bonus_hp: int = 0
    gear: dict = field(default_factory=dict)
    judging: dict = field(default_factory=dict)
    river: list = field(default_factory=list)
    played: int = 0
    uses: dict = field(default_factory=dict)
    round_uses: dict = field(default_factory=dict)
    limit_bonus: int = 0
    wine: bool = False
    wine_used: int = 0
    double_dodge: bool = False

    @property
    def max_hp(self):
        return HEROES[self.hero]["hp"] + self.bonus_hp

    def online(self, now):
        return self.bot or now - self.seen <= ONLINE_SECONDS


class Room(Effects):
    def __init__(self, code, name, size, practice=False, rng=None, mode="free", kick=True):
        self.code = code
        self.name = name
        self.size = size
        self.practice = practice
        self.mode = mode
        self.kick_allowed = kick
        self.kicked = set()
        self.roles_assigned = False
        self.rng = rng or random.Random()
        self.players = []
        self.host = None
        self.rev = 0
        self.status = "waiting"
        self.logs = []
        self.log_id = 0
        self.phase = ""
        self.turn = 0
        self.round = 1
        self.acted = set()
        self.active = None
        self.winner = None
        self.winner_name = ""
        self.winners = []
        self.winner_side = ""
        self.result = ""
        self.deck, self.discard = [], []
        self.processing, self.pool = {}, []
        self.last = None
        self.effect = None
        self.deadline = self.bot_at = 0.0
        self.play_left = PLAY_SECONDS
        self.slashes = 0
        self.used_trick = set()
        self.match = self.move_seq = 0
        self.phase_limit = PLAY_SECONDS
        self.visited = []
        self.skip_play = self.skip_draw = self.drawn = self.played_slash = False
        self.death_depth = 0
        self.death_log = []
        self.damage_seq = 0
        self.escorts = []
        self.shield_lock = None
        self.chat = []
        self.chat_id = 0
        self.paused = False
        self.paused_at = 0.0

    # ---------- lobby ----------

    def add(self, name, now, bot=False):
        require(self.status == "waiting", "这间房已经开局。", 409)
        require(len(self.players) < self.size, "这间房已经满员。", 409)
        require(not any(p.name == name for p in self.players), "房间里已有同名玩家，请换个昵称。")
        free = [h for h in HEROES if h not in {p.hero for p in self.players}]
        hero = self.rng.choice(free) if bot else free[0]
        seat = next(n for n in range(1, self.size + 1) if n not in {p.seat for p in self.players})
        player = Player(secrets.token_hex(5), name, hero, now, bot=bot, ready=bot, seat=seat)
        self.players.append(player)
        self.players.sort(key=lambda p: p.seat)
        if self.host is None and not bot:
            self.host = player.id
        self.rev += 1
        return player

    def player(self, pid):
        return next((p for p in self.players if p.id == pid), None)

    def humans(self):
        return [p for p in self.players if not p.bot]

    def write(self, text, tone="normal"):
        self.log_id += 1
        self.logs = (self.logs + [{"id": self.log_id, "text": text, "tone": tone}])[-45:]

    def say(self, player, text, now):
        require(isinstance(text, str), "请输入文字消息。")
        text = "".join(ch for ch in text if ch.isprintable()).strip()
        require(text and len(text) <= 120, "消息需为 1–120 个可见字符。")
        player.seen = now
        self.chat_id += 1
        self.chat = (self.chat + [{"id": self.chat_id, "name": player.name, "text": text}])[-200:]

    def can_start(self, now):
        return (self.mode == "free" or self.roles_assigned) and len(self.players) == self.size and all(
            p.online(now) and (p.id == self.host or p.ready) for p in self.players
        )

    def can_assign(self, now):
        return (self.mode == "identity" and self.status == "waiting" and not self.roles_assigned
                and len(self.players) == self.size and all(p.online(now) for p in self.players))

    def assign(self, actor, now):
        require(actor.id == self.host, "只有房主可以发身份牌。", 403)
        require(self.can_assign(now), "需在身份局满员且全员在线后发牌；已发身份不能重抽。", 409)
        roles = [role for role, count in zip(ROLES, IDENTITIES[self.size]) for _ in range(count)]
        self.rng.shuffle(roles)
        for p, role in zip(self.players, roles):
            p.role = role
            p.bonus_hp = int(role == "lord")
            p.ready = p.bot
        self.roles_assigned = True
        self.rev += 1

    def clear_roles(self):
        self.roles_assigned = False
        for p in self.players:
            p.role, p.bonus_hp, p.ready = "", 0, p.bot

    def lord(self):
        return next((p for p in self.players if p.role == "lord"), None)

    def choose_hero(self, player, hero):
        require(self.status == "waiting", "请在开局前选择武将。", 409)
        require(self.mode == "free" or self.roles_assigned, "请先等待房主发身份牌。", 409)
        require(isinstance(hero, str) and hero in HEROES, "这名武将不在本服名录中，请刷新页面。")
        other = next((p for p in self.players if p != player and p.hero == hero), None)
        require(other is None or other.bot, "这名武将已经被选走。", 409)
        if other:
            other.hero = player.hero
        player.hero = hero
        if player.id != self.host:
            player.ready = False
        self.rev += 1

    def set_ready(self, player, ready):
        require(self.status == "waiting" and player.id != self.host, "现在不能更改准备状态。", 409)
        require(self.mode == "free" or self.roles_assigned, "请先等待房主发身份牌。", 409)
        require(isinstance(ready, bool), "无效的准备状态。")
        player.ready = ready
        self.rev += 1

    def choose_seat(self, player, seat):
        require(self.status == "waiting", "开局后不能更换座位。", 409)
        require(type(seat) is int and 1 <= seat <= self.size, "请选择有效的座位号。")
        require(not any(p.seat == seat for p in self.players), "这个座位已经有人了。", 409)
        player.seat = seat
        self.players.sort(key=lambda p: p.seat)
        self.rev += 1

    def add_bot(self, actor, now):
        require(actor.id == self.host, "只有房主可以添加人机。", 403)
        require(self.status == "waiting", "开局后不能再调整席位。", 409)
        require(len(self.players) < self.size, "房间已经满员。", 409)
        occupied = {p.name for p in self.players}
        name = next((n for n in BOT_NAMES if n not in occupied), f"陪练·{len(self.players) + 1}")
        self.add(name, now, bot=True)
        if self.roles_assigned:
            self.clear_roles()

    def remove_bot(self, actor, pid, now):
        require(actor.id == self.host, "只有房主可以移除人机。", 403)
        require(self.status == "waiting", "开局后不能再调整席位。", 409)
        target = self.player(pid)
        require(target is not None and target.bot, "只能移除人机席位。", 409)
        self.players.remove(target)
        if self.roles_assigned:
            self.clear_roles()
        self.rev += 1

    def kick(self, actor, pid, now):
        require(actor.id == self.host, "只有房主可以请出玩家。", 403)
        require(self.kick_allowed, "本房间创建时未开启房主踢人权限。", 409)
        require(self.status == "waiting", "开局后不能请出玩家。", 409)
        target = self.player(pid)
        require(target is not None and not target.bot and target.id != actor.id, "只能请出其他真人玩家。", 409)
        self.players.remove(target)
        self.kicked.add(target.token)
        if self.roles_assigned:
            self.clear_roles()
        self.write(f"{target.name} 被房主请出房间。")
        self.rev += 1

    # ---------- match lifecycle ----------

    def start(self, player, now):
        require(player.id == self.host, "只有房主可以开始对局。", 403)
        require(self.status == "waiting" and self.can_start(now), "需要满员且所有队友在线并已准备。", 409)
        faces = list(deck_faces())
        self.rng.shuffle(faces)
        self.deck = [Card(i, *face) for i, face in enumerate(faces, 1)]
        self.discard = []
        self.processing, self.pool = {}, []
        self.logs, self.log_id = [], 0
        self.last = self.effect = self.active = self.winner = None
        self.winner_name = ""
        self.winners, self.winner_side = [], ""
        self.result = ""
        self.turn = 0
        self.round = 1
        self.acted = set()
        self.match += 1
        self.move_seq = 0
        self.visited = []
        self.death_depth = 0
        self.death_log = []
        self.damage_seq = 0
        self.escorts = []
        self.shield_lock = None
        self.paused = False
        for p in self.players:
            p.hp, p.alive, p.hand = p.max_hp, True, []
            p.river, p.played = [], 0
            p.gear, p.judging = {}, {}
            p.uses, p.round_uses = {}, {}
            p.limit_bonus, p.wine, p.wine_used, p.double_dodge = 0, False, 0, False
            self.draw(p, 4, trigger=False)
        self.status = "playing"
        first = (self.lord() if self.mode == "identity"
                 else self.player(self.host) if self.practice else self.rng.choice(self.players))
        self.write(f"同窗入席：每人获得四张起始手牌，{first.name} 先行。", "turn")
        self.begin(first, now)
        self.rev += 1

    def reset(self, player):
        require(player.id == self.host and self.status == "done", "本局结束后，房主可以返回备战。", 409)
        self.status, self.phase = "waiting", ""
        self.players = [p for p in self.players if not p.departed]
        self.deck, self.discard, self.logs = [], [], []
        self.processing, self.pool = {}, []
        self.last = self.effect = self.active = self.winner = None
        self.winner_name = ""
        self.winners, self.winner_side = [], ""
        self.visited = []
        self.death_depth = 0
        self.death_log = []
        self.escorts = []
        self.shield_lock = None
        self.paused = False
        self.clear_roles()
        for p in self.players:
            p.hand, p.hp, p.alive, p.ready = [], p.max_hp, True, p.bot
            p.river, p.played = [], 0
            p.gear, p.judging = {}, {}
            p.uses, p.round_uses = {}, {}
            p.limit_bonus, p.wine, p.wine_used, p.double_dodge = 0, False, 0, False
        self.rev += 1

    def leave(self, player, now):
        if self.status == "playing":
            player.departed, player.bot, player.token = True, True, ""
            self.write(f"{player.name} 离席，由电脑接管。")
            if self.driver() == player.id:
                self.bot_at = now + BOT_STEP
        else:
            self.players.remove(player)
            if self.status == "waiting" and self.mode == "identity":
                self.clear_roles()
        if self.host == player.id:
            self.host = next((p.id for p in self.players if not p.bot), None)
        self.rev += 1

    def pause(self, player, now):
        require(self.status == "playing", "只有进行中的牌局可以暂停。", 409)
        humans = self.humans()
        require(len(humans) == 1, "仅有一位真人玩家时才能暂停。", 409)
        require(player.id == humans[0].id, "只有真人玩家可以暂停。", 403)
        if self.paused:
            gap = now - self.paused_at
            self.deadline += gap
            self.bot_at += gap
            self.paused = False
            self.write("牌局继续。", "turn")
        else:
            self.paused, self.paused_at = True, now
            self.write(f"{player.name} 暂停了牌局。", "turn")
        self.rev += 1

    # ---------- deck ----------

    def refill(self):
        if not self.deck and self.discard:
            self.deck, self.discard = self.discard, []
            self.rng.shuffle(self.deck)
            self.write("牌堆用尽，弃牌已经重新洗入。")

    def pop_deck(self):
        self.refill()
        return self.deck.pop() if self.deck else None

    def draw(self, p, count, *, trigger=True):
        n = 0
        for _ in range(count):
            card = self.pop_deck()
            if card is None:
                self.end_game(None, "牌堆与弃牌堆已尽，不足以完成摸牌。")
                break
            p.hand.append(card)
            n += 1
        if trigger and n >= 3 and p.id == self.active:
            self.sour(p, n)
        return n

    def sour(self, drawer, count):
        for q in self.players:
            if (q is not drawer and q.alive and q.hero == "single"
                    and q.round_uses.get("酸了") != self.round):
                q.round_uses["酸了"] = self.round
                self.draw(q, 1, trigger=False)
                self.write(f"{q.name} 见 {drawer.name} 一次摸 {count} 张，发动「酸了」摸一张牌。", "campus")

    # ---------- turn ----------

    def set_phase(self, phase, now, seconds):
        self.phase = phase
        self.deadline = now + seconds
        self.bot_at = now + BOT_STEP
        self.phase_limit = PLAY_SECONDS if phase == "play" else seconds

    def begin(self, p, now):
        if self.status != "playing":
            return
        if p.id in self.acted:
            if self.round >= MAX_ROUNDS:
                self.end_game(None, f"已满 {MAX_ROUNDS} 轮，仍未分出胜负。")
                return
            self.round += 1
            self.acted = set()
        self.acted.add(p.id)
        self.turn += 1
        self.effect = None
        self.active = p.id
        self.slashes = 0
        self.used_trick = set()
        self.play_left = PLAY_SECONDS
        self.skip_play = self.skip_draw = self.drawn = self.played_slash = False
        p.wine, p.wine_used, p.double_dodge = False, 0, False
        self.escorts = [e for e in self.escorts if e["giver"] != p.id]
        self.write(f"第 {self.round} 轮 · 第 {self.turn} 回合 · {p.name} 行动。", "turn")

        def deal(when):
            if self.status != "playing":
                return
            if p.alive:
                if self.skip_draw:
                    self.write(f"{p.name} 因「断网」跳过摸牌阶段。", "turn")
                else:
                    n = self.draw(p, 2)
                    if self.status != "playing":
                        return
                    self.write(f"{p.name} 摸 {n} 张牌。", "turn")
                    self.drawn = True
            self.continue_turn(when)

        self.series(reversed(list(p.judging)), lambda kind, done, when: self.delayed(p, kind, done, when), deal, now)

    def continue_turn(self, now):
        if self.status != "playing":
            return
        self.effect = None
        active = self.player(self.active)
        if active is None or not active.alive:
            self.finish(now)
        elif self.skip_play:
            self.write(f"{self.player(self.active).name} 因「延毕」跳过出牌阶段。", "turn")
            self.end_turn(active, now)
        else:
            self.resume(now)

    def driver(self):
        return (self.effect["actor"] if self.phase == "response" else self.active) if self.status == "playing" else None

    def resume(self, now):
        self.effect = None
        active = self.player(self.active)
        if active is None or not active.alive:
            self.finish(now)
            return
        self.set_phase("play", now, max(0, self.play_left))

    def pause_play(self, now):
        self.play_left = max(0, self.deadline - now)

    def neighbors(self, p):
        start = self.players.index(p)
        return self.players[start + 1:] + self.players[:start]

    def limit(self, p):
        return max(0, p.hp + (1 if p.hero == "slacker" else 0) + p.limit_bonus)

    def slash_left(self, p):
        return max(0, 1 - self.slashes)

    def finish(self, now):
        if self.status != "playing":
            return
        current = self.player(self.active)
        nxt = next((p for p in self.neighbors(current) if p.alive), None) if current else None
        if nxt is None:
            self.end_game(None, "场上已无存活角色。")
            return
        self.begin(nxt, now)

    def end_game(self, winner, reason, *, side="", winners=None, empty=False):
        self.status, self.phase = "done", "done"
        self.discard.extend(self.processing.values())
        self.discard.extend(self.pool)
        self.processing, self.pool = {}, []
        self.effect = None
        self.deadline = 0.0
        if empty:
            self.winner, self.winner_name = None, side
            self.winners, self.winner_side = [], side
            self.result = f"{reason} {side}达成胜利、无人获胜。"
        elif winners:
            self.winner = winner.id if winner else None
            self.winner_name = side or (winner.name if winner else "")
            self.winners = [p.id for p in winners]
            self.winner_side = side
            self.result = f"{reason} 获胜：{self.winner_name}。"
        elif winner is not None:
            self.winner, self.winner_name = winner.id, winner.name
            self.winners, self.winner_side = [winner.id], ""
            self.result = f"{reason} 获胜：{winner.name}。"
        else:
            self.winner, self.winner_name = None, ""
            self.winners, self.winner_side = [], ""
            self.result = f"{reason} 本局平局。"
        self.write(self.result, "campus")

    # ---------- death and victory ----------

    def eliminate(self, victim, source, done, now):
        if not victim.alive:
            done(now)
            return
        victim.alive, victim.hp = False, 0
        victim.wine, victim.double_dodge = False, False
        self.discard.extend(victim.hand + list(victim.gear.values()) + list(victim.judging.values()))
        victim.hand, victim.gear, victim.judging = [], {}, {}
        victim.limit_bonus = 0
        self.escorts = [e for e in self.escorts if e["giver"] != victim.id and e["target"] != victim.id]
        self.write(f"{victim.name} 过劳出局"
                   + (f"，亮出身份「{ROLES[victim.role]}」。" if self.mode == "identity" and victim.role else "。"),
                   "damage")
        self.death_log.append({"victim": victim.id, "source": source.id if source else None})
        self.death_depth += 1

        def finish(when):
            self.death_depth -= 1
            if self.death_depth == 0:
                self.settle_deaths(when)
                if self.status != "playing":
                    return
            done(when)

        finish(now)

    def settle_deaths(self, now):
        deaths, self.death_log = self.death_log, []
        if self.mode == "free":
            living = [p for p in self.players if p.alive]
            if len(living) <= 1:
                self.end_game(living[0] if living else None, "牌局落幕。")
            return
        lord = self.lord()
        draws, discard_lord = [], None
        for entry in deaths:
            victim, source = self.player(entry["victim"]), self.player(entry["source"])
            if victim is None or source is None or not source.alive:
                continue
            if victim.role == "rebel":
                draws.append(source)
            if victim.role == "loyal" and source.role == "lord":
                discard_lord = source
        for p in draws:
            self.draw(p, 3, trigger=False)
            self.write(f"{p.name} 令 DDL 过劳，摸三张牌。")
        if discard_lord is not None:
            self.discard.extend(discard_lord.hand)
            discard_lord.hand = []
            self.write(f"{discard_lord.name} 误令同门过劳，弃置全部手牌。")
        if self.status != "playing":
            return

        living = [p for p in self.players if p.alive]
        if lord is None:
            return
        if not lord.alive:
            spy = next((p for p in self.players if p.role == "spy"), None)
            lord_death = next((e for e in deaths if e["victim"] == lord.id), None)
            if (spy is not None and spy.alive and len(living) == 1 and living[0] is spy
                    and lord_death is not None and lord_death["source"] == spy.id):
                self.end_game(spy, "摸鱼王亲手令毕业生过劳，且为唯一生还者。", side="摸鱼王", winners=[spy])
            else:
                rebels = [p for p in self.players if p.role == "rebel"]
                if any(p.alive for p in rebels):
                    self.end_game(None, "毕业生过劳。", side="DDL 阵营", winners=rebels)
                else:
                    self.end_game(None, "毕业生过劳，但 DDL 已全灭。", side="DDL 阵营", empty=True)
            return
        if not any(p.alive for p in self.players if p.role in ("rebel", "spy")):
            winners = [p for p in self.players if p.role in ("lord", "loyal")]
            self.end_game(lord, "所有 DDL 与摸鱼王均已过劳。", side="毕业生＋同门", winners=winners)

    # ---------- helpers ----------

    def cost(self, player, ids):
        cards = [c for c in player.hand if c.id in ids]
        require(len(cards) == len(ids), "所选牌已不在你的手牌中。", 409)
        player.hand = [c for c in player.hand if c.id not in ids]
        return cards

    def used_turn(self, player, name):
        return player.uses.get(name) == self.turn

    def mark_skill(self, player, name):
        player.uses[name] = self.turn

    def used_round(self, player, name):
        return player.round_uses.get(name) == self.round

    def mark_round(self, player, name):
        player.round_uses[name] = self.round

    def can_use_as(self, player, card, kind, rescue=False):
        if card.kind == kind:
            return True
        if kind == "dodge":
            return (player.hero == "youth" and card.kind == "slash"
                    and not self.used_turn(player, "全才"))
        if kind == "peach" and rescue and card.kind == "wine":
            return (self.effect is not None and self.effect.get("kind") == "rescue"
                    and self.effect.get("target") == player.id)
        return False

    # ---------- options ----------

    def options(self, player):
        if self.driver() != player.id:
            return {}
        if self.phase == "response":
            return self.response_options(player)
        if self.phase == "discard":
            return {"pick": {"kind": "discard", "count": max(0, len(player.hand) - self.limit(player))}}
        opponents = [p for p in self.players if p.alive and p != player]
        targets = [p.id for p in opponents]
        atk = self.slash_targets(player) if self.slash_left(player) > 0 else []
        plays = {}
        for c in player.hand:
            result = {}
            if c.kind == "slash":
                if atk:
                    result["slash"] = atk
            elif c.kind == "dodge":
                if atk and not self.used_turn(player, "全才") and player.hero == "youth":
                    result["slash"] = atk
            elif c.kind == "peach":
                if player.hp < player.max_hp:
                    result["peach"] = []
            elif c.kind == "wine":
                if not player.wine and player.wine_used < 1:
                    result["wine"] = []
            elif c.kind in ORDINARY:
                if c.kind == "insight" or c.kind not in self.used_trick:
                    if c.kind == "insight":
                        result[c.kind] = []
                    elif c.kind == "blackout":
                        if opponents:
                            result[c.kind] = []
                    elif c.kind == "meeting":
                        if opponents:
                            result[c.kind] = targets
                    elif c.kind == "plagiarism":
                        if len(player.hand) >= 2:
                            eligible = [p.id for p in opponents
                                        if p.hand and p.hero != "otaku"]
                            if eligible:
                                result[c.kind] = eligible
                    elif c.kind == "cleanup":
                        eligible = [p.id for p in opponents if p.gear]
                        if eligible:
                            result[c.kind] = eligible
                    else:
                        if targets:
                            result[c.kind] = targets
            elif c.kind in DELAYED:
                if c.kind not in self.used_trick:
                    eligible = [p.id for p in opponents if c.kind not in p.judging]
                    if eligible:
                        result[c.kind] = eligible
            elif c.kind in EQUIPMENT:
                result[c.kind] = []
            if result:
                plays[c.id] = result
        return {"plays": plays, "skills": self.skill_options(player), "end": True}

    def skill_options(self, p):
        if p.id != self.active or self.phase != "play" or not p.alive:
            return []
        others = [q for q in self.players if q.alive and q != p]
        target_ids = [q.id for q in others]
        wounded = [q.id for q in self.players if q.alive and q.hp < q.max_hp]
        slashes = [c.id for c in p.hand if c.kind == "slash"]
        coffees = [c.id for c in p.hand if c.kind == "peach"]
        cards_all = [c.id for c in p.hand]
        lord = self.mode == "identity" and p.role == "lord"
        skills = []

        def add(name, targets=None, cards=None):
            if cards == [] and targets == []:
                return
            skills.append({"name": name, "targets": targets or [], "cards": cards or []})

        if p.hero == "senior":
            if (not self.used_round(p, "毕设答辩") and slashes
                    and (in_range := [pid for pid in self.slash_targets(p)])):
                add("毕设答辩", in_range, slashes)
        elif p.hero == "roommate":
            if not self.used_turn(p, "你的就是我的") and target_ids:
                add("你的就是我的", target_ids)
            if lord and not self.used_turn(p, "全寝同乐"):
                camp = [q.id for q in self.players if q.alive and HEROES[q.hero]["camp"] == "中区"]
                if camp:
                    add("全寝同乐", camp)
        elif p.hero == "lab-senior":
            if not self.used_turn(p, "带新人") and coffees and wounded:
                add("带新人", wounded, coffees)
            if lord and not self.used_turn(p, "实验室的话"):
                camp = [q.id for q in others if HEROES[q.hero]["camp"] == "高新"]
                if camp:
                    add("实验室的话", camp)
        elif p.hero == "coauthor":
            if not self.used_turn(p, "联名") and target_ids:
                add("联名", target_ids)
        elif p.hero == "programmer":
            if not self.used_turn(p, "重构") and (self.deck or self.discard):
                add("重构")
        elif p.hero == "grind-king":
            if not self.used_turn(p, "多线作战") and slashes and (rng := self.slash_targets(p)):
                add("多线作战", rng, slashes)
        elif p.hero == "competitor":
            if not self.used_turn(p, "决赛冲刺") and not p.double_dodge:
                add("决赛冲刺")
        elif p.hero == "thesis":
            if not self.used_turn(p, "查重检测") and cards_all:
                eligible = [q.id for q in others if q.hand and q.hero != "otaku"]
                if eligible:
                    add("查重检测", eligible, cards_all)
        elif p.hero == "part-timer":
            if not self.used_turn(p, "赚外快") and slashes:
                add("赚外快", cards=slashes)
        elif p.hero == "night-owl":
            if not self.used_turn(p, "通宵") and slashes:
                add("通宵", cards=slashes)
        elif p.hero == "gamer":
            if not self.used_turn(p, "带飞") and target_ids:
                add("带飞", target_ids)
        elif p.hero == "socialite":
            if not self.used_turn(p, "人脉") and cards_all and target_ids:
                add("人脉", target_ids, cards_all)
        elif p.hero == "civil-servant":
            if not self.used_turn(p, "备考计划") and (self.deck or self.discard):
                add("备考计划")
        elif p.hero == "founder":
            if not self.used_turn(p, "拉投资") and target_ids:
                add("拉投资", target_ids)
        elif p.hero == "artist":
            if not self.used_turn(p, "即兴演出") and (self.deck or self.discard):
                add("即兴演出")
        elif p.hero == "international":
            if not self.used_turn(p, "交换项目") and p.hand:
                eligible = [q.id for q in others if q.hand and q.hero != "otaku"]
                if eligible:
                    add("交换项目", eligible)
        elif p.hero == "lab-convict":
            if not self.used_turn(p, "无偿加班") and p.hp > 1:
                add("无偿加班")
        elif p.hero == "union-staff":
            if not self.used_turn(p, "借用物资"):
                eligible = [q.id for q in others if q.gear and self.seat_distance(p, q) == 1]
                if eligible:
                    add("借用物资", eligible)
        return skills

    # ---------- play ----------

    def shown(self, p, card, kind, target=None, response=False):
        self.move_seq += 1
        self.last = {**card.view(), "as": kind, "from": p.name, "to": target.name if target else None,
                     "seq": self.move_seq, "turn": self.turn, "response": response}
        p.played += 1
        p.river = (p.river + [self.last])[-RIVER_LIMIT:]

    def description(self, card, as_kind):
        return f"「{CARDS[as_kind]['name']}」" + (f"（由「{CARDS[card.kind]['name']}」转化）" if card.kind != as_kind else "")

    def play(self, p, card_id, kind, target_id, now, choices, *, ids=None, targets_ids=None, second_id=None):
        require(isinstance(kind, str), "请选择有效的牌。")
        require(type(card_id) is int, "请选择有效的手牌。")
        permits = choices.get("plays", {}).get(card_id, {}).get(kind)
        require(permits is not None, "当前不能这样使用这张牌。")
        if kind == "meeting":
            require(isinstance(targets_ids, list) and 1 <= len(targets_ids) <= 3
                    and all(isinstance(t, str) and t in permits for t in targets_ids)
                    and len(set(targets_ids)) == len(targets_ids), "组会需要选择 1 到 3 名其他角色。")
            target = None
            aimed_ids = targets_ids
        else:
            require(target_id in permits if permits else target_id is None, "请选择一个可用的目标。")
            target = self.player(target_id) if target_id else None
            aimed_ids = [target_id] if target_id else []
        material = self.cost(p, [card_id])
        card = material[0]
        self.shown(p, card, kind, target or (self.player(aimed_ids[0]) if aimed_ids else None))
        aimed = "，目标是 " + "、".join(self.player(pid).name for pid in aimed_ids) if aimed_ids else ""
        self.write(f"{p.name} 使用{self.description(card, kind)}{aimed}。")

        if kind == "slash":
            require(self.slashes < 1, "出牌阶段从手牌只能使用一张「卷」。", 409)
            if card.kind == "dodge":
                require(p.hero == "youth" and not self.used_turn(p, "全才"), "不能用这张牌当作「卷」。", 409)
                self.mark_skill(p, "全才")
                self.write(f"{p.name} 发动「全才」，将「摆」当作「卷」使用。")
            self.slashes += 1
            self.played_slash = True
            bonus, double = int(p.wine), p.double_dodge
            if bonus:
                self.write("「红牛」使下一张「卷」伤害 +1。")
            p.wine, p.double_dodge = False, False
            self.hold(material)
            self.pause_play(now)
            targets = [q for q in self.neighbors(p) if q.id in aimed_ids]

            def finished(when):
                self.release(material)
                self.continue_turn(when)

            self.series(targets, lambda victim, done, when: self.attack(
                p, victim, card, material, done, when, bonus=bonus, double=double), finished, now)
            return

        if kind in ORDINARY:
            if kind != "insight":
                require(kind not in self.used_trick, "每种锦囊每回合限使用一次。", 409)
                self.used_trick.add(kind)
            self.hold(material)
            self.pause_play(now)

            def finished(when):
                self.release(material)
                self.continue_turn(when)

            if kind == "meeting":
                picked = [self.player(pid) for pid in aimed_ids]
                self.meeting(p, picked, material, finished, now)
            else:
                self.ordinary(p, kind, material, target, finished, now)
            return

        if kind in DELAYED:
            require(kind not in self.used_trick, "每种锦囊每回合限使用一次。", 409)
            self.used_trick.add(kind)
            require(target is not None and target is not p and kind not in target.judging, "延时锦囊只能贴给其他角色。")
            card.moves = 0
            target.judging[kind] = card
            self.write(f"「{CARDS[kind]['name']}」置于 {target.name} 的判定区。")
            self.bot_at = now + BOT_STEP
            return

        if kind in EQUIPMENT:
            slot = CARDS[kind]["slot"]
            if old := p.gear.get(slot):
                require(not (self.shield_lock == p.id and old.kind == "advisor-shield"),
                        "导师护盾判定期间不能操作装备区的护盾。", 409)
                self.discard.append(old)
                self.write(f"替换下 {p.name} 的「{CARDS[old.kind]['name']}」。")
            p.gear[slot] = card
            self.write(f"{p.name} 装备了「{CARDS[kind]['name']}」。")
            self.bot_at = now + BOT_STEP
            return

        if kind == "peach":
            p.hp = min(p.max_hp, p.hp + 1)
            self.write(f"{p.name} 饮用「咖啡」，回复至 {p.hp}/{p.max_hp} 点能量。")
            self.discard.append(card)
        elif kind == "wine":
            p.wine = True
            p.wine_used += 1
            self.write(f"{p.name} 喝下「红牛」，下一张「卷」伤害 +1。")
            self.discard.append(card)
        else:
            raise GameError("这张牌不能在出牌阶段这样使用。")
        self.bot_at = now + BOT_STEP

    def skill(self, p, name, card_id, target_id, now, choices):
        spec = next((s for s in choices.get("skills", []) if s["name"] == name), None)
        require(spec is not None, "当前不能发动这个技能。")
        if spec["cards"]:
            require(type(card_id) is int and card_id in spec["cards"], "请选择可用于该技能的手牌。")
        else:
            require(card_id is None, "这个技能不需要手牌。")
        if spec["targets"]:
            require(target_id in spec["targets"], "请选择一个可用的技能目标。")
            target = self.player(target_id)
        else:
            require(target_id is None, "这个技能不需要目标。")
            target = None

        if name == "毕设答辩":
            self.mark_round(p, name)
            self.skill_slash(p, name, card_id, target, now, heal=True)
        elif name == "多线作战":
            self.mark_skill(p, name)
            self.skill_slash(p, name, card_id, target, now, draw=True)
        elif name == "你的就是我的":
            self.mark_skill(p, name)
            self.draw(p, 1)
            self.draw(target, 1)
            self.write(f"{p.name} 与 {target.name} 各摸一张牌。")
            self.bot_at = now + BOT_STEP
        elif name == "全寝同乐":
            self.mark_skill(p, name)
            target.limit_bonus += 1
            self.write(f"{target.name} 的手牌上限 +1，直到其下一次弃牌阶段结束。")
            self.bot_at = now + BOT_STEP
        elif name == "带新人":
            self.mark_skill(p, name)
            self.discard.extend(self.cost(p, [card_id]))
            target.hp = min(target.max_hp, target.hp + 1)
            self.write(f"{p.name} 发动「带新人」，{target.name} 回复 1 点能量。")
            self.bot_at = now + BOT_STEP
        elif name == "实验室的话":
            self.mark_skill(p, name)
            self.draw(target, 1)
            self.write(f"{p.name} 发动「实验室的话」，{target.name} 摸一张牌。")
            self.bot_at = now + BOT_STEP
        elif name == "联名":
            self.mark_skill(p, name)
            self.bond(p, target, now)
        elif name == "重构":
            self.mark_skill(p, name)
            self.reforge(p, now)
        elif name == "决赛冲刺":
            self.mark_skill(p, name)
            p.double_dodge = True
            self.write(f"{p.name} 发动「决赛冲刺」：下一张「卷」需要 2 张「摆」。")
            self.bot_at = now + BOT_STEP
        elif name == "查重检测":
            self.mark_skill(p, name)
            self.inspect(p, target, card_id, now)
        elif name == "赚外快":
            self.mark_skill(p, name)
            self.discard.extend(self.cost(p, [card_id]))
            self.draw(p, 2)
            self.write(f"{p.name} 发动「赚外快」，弃一张「卷」摸两张牌。")
            self.bot_at = now + BOT_STEP
        elif name == "通宵":
            self.mark_skill(p, name)
            self.discard.extend(self.cost(p, [card_id]))
            p.limit_bonus += 2
            self.write(f"{p.name} 发动「通宵」，本回合手牌上限 +2。")
            self.bot_at = now + BOT_STEP
        elif name == "带飞":
            self.mark_skill(p, name)
            self.escorts.append({"giver": p.id, "target": target.id, "used": False})
            self.write(f"{p.name} 对 {target.name} 发动「带飞」：直到 {p.name} 的下个回合开始，其无「摆」时可视为打出一次「摆」。")
            self.bot_at = now + BOT_STEP
        elif name == "人脉":
            self.mark_skill(p, name)
            card = self.cost(p, [card_id])[0]
            target.hand.append(card)
            self.write(f"{p.name} 将一张手牌交给 {target.name}。")
            self.draw(p, 1)
            self.bot_at = now + BOT_STEP
        elif name == "备考计划":
            self.mark_skill(p, name)
            self.study(p, now)
        elif name == "拉投资":
            self.mark_skill(p, name)
            self.invest(p, target, now)
        elif name == "即兴演出":
            self.mark_skill(p, name)
            self.perform(p, now)
        elif name == "交换项目":
            self.mark_skill(p, name)
            self.swap_project(p, target, now)
        elif name == "无偿加班":
            self.mark_skill(p, name)
            p.hp -= 1
            self.write(f"{p.name} 发动「无偿加班」，失去 1 点能量，摸三张牌。")
            self.draw(p, 3)
            self.bot_at = now + BOT_STEP
        elif name == "借用物资":
            self.mark_skill(p, name)
            self.borrow_gear(p, target, now)
        else:
            raise GameError("这名武将的技能尚未实现。")

    def skill_slash(self, p, name, card_id, target, now, *, heal=False, draw=False):
        material = tuple(self.cost(p, [card_id]))
        card = material[0]
        self.shown(p, card, "slash", target)
        bonus, double = int(p.wine), p.double_dodge
        p.wine, p.double_dodge = False, False
        self.hold(material)
        self.pause_play(now)

        def on_hit(when, at):
            if p.alive and heal:
                p.hp = min(p.max_hp, p.hp + 1)
                self.write(f"{p.name} 因「{name}」回复 1 点能量。")
            if p.alive and draw:
                self.draw(p, 1)
                self.write(f"{p.name} 因「{name}」摸一张牌。")
            when(at)

        def finished(when):
            self.release(material)
            self.continue_turn(when)

        self.attack(p, target, card, material, finished, now, bonus=bonus, double=double, on_hit=on_hit)

    def bond(self, p, target, now):
        self.draw(p, 1)
        self.draw(target, 1)
        self.write(f"{p.name} 与 {target.name} 通过「联名」各摸一张牌。")
        if target.hero == "otaku":
            self.write(f"{target.name} 拥有「次元壁」，交换环节跳过。")
            self.bot_at = now + BOT_STEP
            return

        def target_pick(ids, later):
            wait = ids[0] if ids else None

            def actor_pick(chosen, at):
                take = chosen[0] if chosen else None
                if take and wait:
                    mine = next(c for c in p.hand if str(c.id) == take)
                    theirs = next(c for c in target.hand if str(c.id) == wait)
                    p.hand.remove(mine)
                    target.hand.remove(theirs)
                    p.hand.append(theirs)
                    target.hand.append(mine)
                    self.write(f"「联名」交换完成：{p.name} 亮出「{CARDS[mine.kind]['name']}」，{target.name} 亮出「{CARDS[theirs.kind]['name']}」。")
                else:
                    self.write("「联名」有一方未选牌，无人交出牌。")
                self.continue_turn(at)

            if not p.hand:
                self.write("「联名」有一方未选牌，无人交出牌。")
                self.continue_turn(now)
                return
            items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()} for c in p.hand]
            self.ask_choice(p, "bond-actor", "联名 · 秘密选择一张牌（双方都选才交换）", items, actor_pick, now,
                            target=target, skip=True)

        if not target.hand:
            self.bot_at = now + BOT_STEP
            self.write("「联名」交换环节：对方没有手牌。")
            return
        items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()} for c in target.hand]
        self.ask_choice(target, "bond-target", "联名 · 秘密选择一张牌（双方都选才交换）", items, target_pick, now,
                        target=target, skip=True)

    def reforge(self, p, now):
        self.refill()
        top = self.deck[-5:]
        if not top:
            self.end_game(None, "牌堆与弃牌堆已尽，不足以完成观看。")
            return
        self.deck = self.deck[:-len(top)]
        top = list(reversed(top))
        self.hold(top)
        items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()} for c in top]

        def reorder(ids, when):
            chosen = next(c for c in top if str(c.id) == ids[0])
            rest = [c for c in top if c is not chosen]
            self.processing.pop(chosen.id, None)
            p.hand.append(chosen)
            self.write(f"{p.name} 发动「重构」，取走一张牌（此取牌不算摸牌）。")

            def order(ids2, at):
                if ids2:
                    first = next(c for c in rest if str(c.id) == ids2[0])
                else:
                    first = rest[0]
                for c in rest:
                    self.processing.pop(c.id, None)
                self.deck.extend([c for c in rest if c is not first] + [first])
                self.continue_turn(at)

            if not rest:
                self.continue_turn(when)
            elif len(rest) == 1:
                self.processing.pop(rest[0].id, None)
                self.deck.append(rest[0])
                self.continue_turn(when)
            else:
                rest_items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}（置于牌堆顶）",
                               "card": c.view()} for c in rest]
                self.ask_choice(p, "reforge-order", "重构 · 选择最后放回牌堆顶的一张", rest_items, order, when,
                                target=p, skip=True)

        self.ask_choice(p, "reforge-pick", "重构 · 观看牌堆顶五张，取一张", items, reorder, now, target=p)

    def inspect(self, p, target, card_id, now):
        self.discard.extend(self.cost(p, [card_id]))
        self.write(f"{p.name} 发动「查重检测」，弃置一张手牌。")

        def view(when):
            if not target.alive or not target.hand:
                self.continue_turn(when)
                return
            items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                     for c in target.hand]

            def choose(ids, later):
                self.discard.extend(self.cost(target, [int(ids[0])]))
                self.write(f"{target.name} 的一张手牌被「查重检测」弃置。")
                self.continue_turn(later)

            self.ask_choice(p, "plagiarism", f"查重检测 · 观看并弃置 {target.name} 的一张手牌", items, choose, when,
                            target=target)

        view(now)

    def study(self, p, now):
        self.draw(p, 2)
        if not p.hand:
            self.bot_at = now + BOT_STEP
            return

        def choose(ids, when):
            self.discard.extend(self.cost(p, [int(ids[0])]))
            self.write(f"{p.name} 通过「备考计划」弃置一张手牌。")
            self.continue_turn(when)

        items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()} for c in p.hand]
        self.ask_choice(p, "study", "备考计划 · 弃置一张手牌", items, choose, now, target=p)

    def invest(self, p, target, now):
        if not target.hand:
            self.write(f"{p.name} 发动「拉投资」，但 {target.name} 没有手牌。")
            self.bot_at = now + BOT_STEP
            return
        items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                 for c in target.hand]

        def give(ids, when):
            if not ids:
                self.write(f"{target.name} 拒绝投资。")
                self.continue_turn(when)
                return
            card = self.cost(target, [int(ids[0])])[0]
            p.hand.append(card)
            self.write(f"{target.name} 交给 {p.name} 一张手牌。")
            self.draw(p, 2)
            if not p.hand:
                self.continue_turn(when)
                return

            def back(ids2, at):
                card2 = self.cost(p, [int(ids2[0])])[0]
                target.hand.append(card2)
                self.write(f"{p.name} 回交给 {target.name} 一张手牌。")
                self.continue_turn(at)

            back_items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                          for c in p.hand]
            self.ask_choice(p, "invest-back", "拉投资 · 交给对方一张手牌", back_items, back, when, target=target)

        self.ask_choice(target, "invest-give", "拉投资 · 是否交给对方一张手牌？", items, give, now,
                        target=target, skip=True)

    def perform(self, p, now):
        suits = [{"value": "♠", "label": "♠ 课题"}, {"value": "♥", "label": "♥ 状态"},
                 {"value": "♣", "label": "♣ 知识"}, {"value": "♦", "label": "♦ 生活"}]

        def choose(ids, when):
            self.refill()
            card = self.pop_deck()
            if card is None:
                self.end_game(None, "牌堆与弃牌堆已尽，不足以完成展示。")
                return
            self.write(f"{p.name} 声明 {ids[0]}，展示牌堆顶：{card.suit} · {CARDS[card.kind]['name']}。")
            if card.suit == ids[0]:
                p.hand.append(card)
                self.draw(p, 1)
                self.write(f"花色一致！{p.name} 获得此牌并摸一张牌。")
            else:
                self.discard.append(card)
                self.write("花色不一致，展示牌进入弃牌堆。")
            self.continue_turn(when)

        self.ask_choice(p, "perform", "即兴演出 · 声明一种花色", suits, choose, now, target=p)

    def swap_project(self, p, target, now):
        mine_items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                      for c in p.hand]

        def mine(ids, when):
            ours = self.cost(p, [int(ids[0])])[0]
            self.hold([ours])
            theirs_items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                            for c in target.hand]

            def theirs(ids2, at):
                other = self.cost(target, [int(ids2[0])])[0]
                self.processing.pop(ours.id, None)
                p.hand.append(other)
                target.hand.append(ours)
                self.write(f"「交换项目」：{p.name} 亮出「{CARDS[ours.kind]['name']}」，"
                           f"{target.name} 亮出「{CARDS[other.kind]['name']}」，双方交换。")
                self.continue_turn(at)

            self.ask_choice(target, "swap-other", "交换项目 · 选择交给对方的手牌", theirs_items, theirs, when,
                            target=target)

        self.ask_choice(p, "swap-self", "交换项目 · 选择交给对方的手牌", mine_items, mine, now, target=p)

    def borrow_gear(self, p, target, now):
        items = self.items(target, hand=False, judge=False)

        def choose(ids, when):
            card = self.remove_item(target, ids[0])
            slot = CARDS[card.kind]["slot"]
            if old := p.gear.get(slot):
                self.discard.append(old)
            p.gear[slot] = card
            self.write(f"{p.name} 借用 {target.name} 的「{CARDS[card.kind]['name']}」，{target.name} 摸一张牌。")
            self.draw(target, 1)
            self.continue_turn(when)

        self.ask_choice(p, "borrow-gear", f"借用物资 · 获得 {target.name} 的一件装备", items, choose, now, target=target)

    # ---------- discard and actions ----------

    def end_turn(self, p, now):
        if self.status != "playing":
            return
        if not p.alive:
            self.finish(now)
            return
        p.wine, p.double_dodge = False, False
        if len(p.hand) > self.limit(p):
            self.set_phase("discard", now, 25)
        else:
            p.limit_bonus = 0
            self.finish(now)

    def select(self, p, ids, now, choices):
        pick = choices.get("pick")
        require(pick and isinstance(ids, list) and len(ids) == pick["count"]
                and all(type(cid) is int for cid in ids) and len(set(ids)) == len(ids), "请选择指定数量的不同手牌。")
        cards = self.cost(p, ids)
        self.discard.extend(cards)
        self.write(f"{p.name} 弃置 {len(cards)} 张牌，结束回合。")
        p.limit_bonus = 0
        self.finish(now)

    def act(self, p, params, now):
        require(not self.paused, "牌局已暂停，请先继续。", 409)
        require(self.status == "playing" and self.driver() == p.id, "还没轮到你操作。", 409)
        require(type(params.get("rev")) is int and params["rev"] == self.rev, "牌局已经更新，请重新选择。", 409)
        choices = self.options(p)
        action = params.get("action")
        if action == "play":
            self.play(p, params.get("card"), params.get("kind"), params.get("target"), now, choices,
                      targets_ids=params.get("targets"))
        elif action == "skill":
            self.skill(p, params.get("skill"), params.get("card"), params.get("target"), now, choices)
        elif action == "end":
            require(choices.get("end"), "请先完成当前操作。", 409)
            self.end_turn(p, now)
        elif action == "respond":
            self.respond(p, params.get("card"), now, choices)
        elif action == "choice":
            self.apply_choice(p, params, now, choices)
        elif action == "pick":
            self.select(p, params.get("ids"), now, choices)
        else:
            raise GameError("无效的牌局操作。")
        self.rev += 1

    # ---------- bot ----------

    @staticmethod
    def knows_ally(actor, other):
        return actor is other or {actor.role, other.role} == {"lord", "loyal"}

    def ai_target(self, actor, candidates):
        if not candidates:
            return None
        lord = self.lord()
        prefer_lord = actor.role == "rebel" or (actor.role == "spy" and sum(p.alive for p in self.players) == 2)
        return min(candidates, key=lambda p: (p is not lord if prefer_lord else False, p.hp, len(p.hand)))

    def ai_ally(self, actor, candidates):
        allies = [p for p in candidates if self.knows_ally(actor, p)]
        pool = allies or candidates
        return min(pool, key=lambda p: (p.hp, len(p.hand)))

    def automate(self, player, now, timeout=False):
        options = self.options(player)
        if "pick" in options:
            n = options["pick"]["count"]
            ids = [c.id for c in sorted(player.hand, key=self.keep_priority)[:n]]
            self.select(player, ids, now, options)
            return
        if (spec := options.get("choice")) is not None:
            self.bot_choice(player, spec, timeout, now, options)
            return
        if (spec := options.get("response")) is not None:
            self.bot_response(player, spec, timeout, now, options)
            return
        if timeout:
            self.end_turn(player, now)
            return
        moves = options["plays"]
        order = ["peach", "wine", *sorted(EQUIPMENT), "insight", "answer", "notes", "meeting", "blackout",
                 "final", "slash", "drop", "plagiarism", "cleanup", "delay", "offline", "virus"]
        for kind in order:
            allowed = sorted((c for c in player.hand if kind in moves.get(c.id, {})), key=self.keep_priority)
            if kind == "wine" and not any("slash" in v for v in moves.values()):
                continue
            if kind == "peach" and player.hp >= player.max_hp:
                continue
            if kind == "blackout" and player.hp <= 1:
                continue
            if not allowed:
                continue
            card = next((c for c in allowed if c.kind == kind), allowed[0])
            if kind in ("peach", "wine", "insight") or kind in EQUIPMENT:
                self.play(player, card.id, kind, None, now, options)
                return
            candidates = [self.player(pid) for pid in moves[card.id][kind]]
            if kind == "meeting":
                picked = self.play_targets(candidates, player, 3)
                if picked:
                    self.play(player, card.id, kind, None, now, options, targets_ids=picked)
                    return
                continue
            if kind in ("slash", "drop", "plagiarism", "cleanup", "delay", "offline", "virus", "final"):
                if player.role == "loyal":
                    candidates = [p for p in candidates if p.role != "lord"] or candidates
            target = self.ai_ally(player, candidates) if kind in ("notes", "answer") else self.ai_target(player, candidates)
            if target is None:
                continue
            self.play(player, card.id, kind, target.id, now, options)
            return
        if (skills := options.get("skills")):
            for spec in skills:
                if self.bot_skill(player, spec, now, options):
                    return
        self.end_turn(player, now)

    def play_targets(self, candidates, actor, cap):
        ordered = [p.id for p in self.neighbors(actor) if p in candidates][:cap]
        return ordered

    def keep_priority(self, card):
        return KEEP_PRIORITY.get(card.kind, 4)

    def bot_choice(self, player, spec, timeout, now, options):
        key = self.effect["kind"] if self.effect else ""
        items = spec["items"]
        count = spec["count"]
        if key in ("shield", "blanket", "escort", "lord-ward", "grinder"):
            picks = [i["value"] for i in items[:count]] if not timeout else []
            self.apply_choice(player, {"choices": [] if timeout and key in ("escort", "grinder") else picks}, now, options)
            return
        if timeout and spec["skip"]:
            self.apply_choice(player, {"choices": []}, now, options)
            return
        if key in ("bond-actor", "bond-target", "invest-give") and len(items) > 2:
            self.apply_choice(player, {"choices": []}, now, options)
            return
        if key == "answer":
            heal = next((i for i in items if i["value"] == "heal"), None)
            self.apply_choice(player, {"choices": [heal["value"] if heal else items[0]["value"]]}, now, options)
            return
        if key == "perform":
            self.apply_choice(player, {"choices": [self.rng.choice(items)["value"]]}, now, options)
            return
        if key == "reforge-order":
            self.apply_choice(player, {"choices": []}, now, options)
            return
        if key in ("cost", "study", "plagiarism", "swap-self", "swap-other", "invest-back", "reforge-pick", "notes"):
            reverse = key in ("plagiarism", "notes")
            ordered = sorted(items, key=lambda i: self.keep_priority(self.card_by_id(i, options)), reverse=reverse)
            self.apply_choice(player, {"choices": [ordered[0]["value"]]}, now, options)
            return
        ordered = sorted(items, key=lambda i: self.keep_priority(self.card_by_id(i, options)))
        if spec["skip"] and timeout:
            self.apply_choice(player, {"choices": []}, now, options)
            return
        self.apply_choice(player, {"choices": [i["value"] for i in ordered[:count]]}, now, options)

    def card_by_id(self, item, options):
        value = item["value"]
        if value.startswith("c:"):
            return Card(int(value[2:]), "slash", "", "")
        cid = item.get("card", {}).get("id")
        if cid is None and value.isdigit():
            cid = int(value)
        if cid is not None:
            for p in self.players:
                for c in p.hand:
                    if c.id == cid:
                        return c
            for c in [*self.deck, *self.discard, *self.processing.values(), *self.pool]:
                if c.id == cid:
                    return c
        return Card(0, "slash", "", "")

    def bot_response(self, player, spec, timeout, now, options):
        key = self.effect["kind"] if self.effect else ""
        wanted = spec["kind"]
        candidates = [c for c in player.hand if c.id in spec["cards"]]
        if timeout:
            self.respond(player, None, now, options)
            return
        if key == "rescue":
            victim = self.player(self.effect["target"])
            cooperate = self.knows_ally(player, victim)
            if not cooperate:
                self.respond(player, None, now, options)
                return
        if key == "null":
            target = self.player(self.effect.get("target"))
            trick = self.effect.get("trick")
            positive = trick in POSITIVE_TRICKS
            cooperate = (not positive) if self.knows_ally(player, target) else positive
            if not cooperate:
                self.respond(player, None, now, options)
                return
        if candidates:
            best = min(candidates, key=lambda c: (c.kind != wanted, self.keep_priority(c)))
            self.respond(player, best.id, now, options)
        else:
            self.respond(player, None, now, options)

    def bot_skill(self, player, spec, now, options):
        name, targets, cards = spec["name"], spec["targets"], spec["cards"]
        if name in ("全才",):
            return False
        if name == "毕设答辩" or name == "多线作战":
            candidates = [self.player(pid) for pid in targets]
            if player.role == "loyal":
                candidates = [p for p in candidates if p.role != "lord"] or candidates
            target = self.ai_target(player, candidates)
            if target and cards:
                card = min((c for c in player.hand if c.id in cards), key=self.keep_priority)
                self.skill(player, name, card.id, target.id, now, options)
                return True
            return False
        if name in ("你的就是我的", "联名", "带飞", "实验室的话", "全寝同乐"):
            candidates = [self.player(pid) for pid in targets]
            target = self.ai_ally(player, candidates) if candidates else None
            if target:
                self.skill(player, name, None, target.id, now, options)
                return True
            return False
        if name == "带新人":
            candidates = [self.player(pid) for pid in targets]
            target = self.ai_ally(player, candidates)
            card = min((c for c in player.hand if c.id in cards), key=self.keep_priority)
            if target and card:
                self.skill(player, name, card.id, target.id, now, options)
                return True
            return False
        if name == "查重检测":
            candidates = [self.player(pid) for pid in targets if self.player(pid).hand]
            target = self.ai_target(player, candidates)
            card = min((c for c in player.hand if c.id in cards), key=self.keep_priority)
            if target and card:
                self.skill(player, name, card.id, target.id, now, options)
                return True
            return False
        if name == "人脉":
            candidates = [self.player(pid) for pid in targets]
            target = self.ai_ally(player, candidates)
            card = min((c for c in player.hand if c.id in cards), key=self.keep_priority)
            if target and card:
                self.skill(player, name, card.id, target.id, now, options)
                return True
            return False
        if name in ("赚外快", "通宵"):
            if name == "通宵" and len(player.hand) <= self.limit(player):
                return False
            card = min((c for c in player.hand if c.id in cards), key=self.keep_priority)
            self.skill(player, name, card.id, None, now, options)
            return True
        if name in ("重构", "备考计划", "即兴演出", "无偿加班"):
            if name == "无偿加班" and player.hp <= 2:
                return False
            self.skill(player, name, None, None, now, options)
            return True
        if name == "决赛冲刺":
            if not any(c.kind == "slash" for c in player.hand) and self.slashes >= 1:
                return False
            self.skill(player, name, None, None, now, options)
            return True
        if name == "拉投资":
            candidates = [self.player(pid) for pid in targets if self.player(pid).hand]
            target = self.ai_target(player, candidates)
            if target:
                self.skill(player, name, None, target.id, now, options)
                return True
            return False
        if name == "交换项目":
            candidates = [self.player(pid) for pid in targets]
            target = self.ai_target(player, candidates)
            if target:
                self.skill(player, name, None, target.id, now, options)
                return True
            return False
        if name == "借用物资":
            candidates = [self.player(pid) for pid in targets]
            target = self.ai_target(player, candidates)
            if target:
                self.skill(player, name, None, target.id, now, options)
                return True
            return False
        if name == "老板的话":
            return False
        return False

    def tick(self, now):
        if self.paused:
            return
        p = self.player(self.driver())
        expired = now >= self.deadline
        if p and (expired or (p.bot and now >= self.bot_at)):
            if expired and not p.bot:
                self.write(f"{p.name} 操作超时，系统自动处理。")
            self.automate(p, now, timeout=expired)
            self.rev += 1

    # ---------- view ----------

    def view(self, me, now):
        effect = {k: v for k, v in self.effect.items() if k in ("kind", "source", "target", "actor", "title")} if self.effect else None
        return {
            "code": self.code, "name": self.name, "size": self.size, "me": me.id, "host": self.host,
            "practice": self.practice, "mode": self.mode, "rolesAssigned": self.roles_assigned, "kick": self.kick_allowed,
            "assignable": self.can_assign(now), "rev": self.rev, "status": self.status, "phase": self.phase,
            "active": self.active, "actor": self.driver(), "turn": self.turn, "round": self.round,
            "maxRounds": MAX_ROUNDS, "effect": effect, "paused": self.paused,
            "seconds": round(max(0.0, self.deadline - (self.paused_at if self.paused else now)), 2) if self.status == "playing" else 0,
            "phaseSeconds": self.phase_limit, "visited": list(self.visited),
            "startable": self.status == "waiting" and self.can_start(now),
            "deck": len(self.deck), "discard": len(self.discard), "last": self.last,
            "pool": [c.view() for c in self.pool],
            "match": self.match, "moveSeq": self.move_seq,
            "hand": [c.view() for c in me.hand], "limit": self.limit(me), "slashLeft": self.slash_left(me),
            "players": [{"id": p.id, "name": p.name, "hero": p.hero, "bot": p.bot, "seat": p.seat, "online": p.online(now),
                         "departed": p.departed, "ready": p.ready or p.id == self.host, "hp": p.hp, "maxHp": p.max_hp,
                         "role": p.role if p is me or p.role == "lord" or not p.alive or self.status == "done" else "",
                         "distance": self.distance(me, p) if p.alive and me.alive else None,
                         "range": self.attack_range(p), "gear": {slot: c.view() for slot, c in p.gear.items()},
                         "judging": {kind: {**c.view(), "as": kind} for kind, c in p.judging.items()},
                         "alive": p.alive, "count": len(p.hand), "limit": self.limit(p),
                         "played": p.played, "river": list(p.river)} for p in self.players],
            "options": self.options(me), "winner": self.winner, "winnerName": self.winner_name,
            "winners": list(self.winners), "winnerSide": self.winner_side,
            "result": self.result, "logs": list(self.logs), "chat": self.chat[-60:],
        }
