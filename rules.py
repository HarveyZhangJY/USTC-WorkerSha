"""Shared card data and identity tables for 蜗壳杀 v0.9."""

from dataclasses import dataclass
import json
from pathlib import Path


CATALOG = json.loads((Path(__file__).with_name("static") / "catalog.json").read_text(encoding="utf-8"))
HEROES, CARDS = CATALOG["heroes"], CATALOG["cards"]
SUITS = {"S": "♠", "H": "♥", "C": "♣", "D": "♦"}
PLAY_SECONDS, ONLINE_SECONDS, MAX_ROUNDS, RIVER_LIMIT = 65, 20, 50, 18
MIN_PLAYERS, MAX_PLAYERS = 2, 8
ROLES = {"lord": "毕业生", "loyal": "同门", "rebel": "DDL", "spy": "摸鱼王"}
IDENTITIES = {4: (1, 1, 1, 1), 5: (1, 1, 2, 1), 6: (1, 1, 3, 1), 7: (1, 2, 3, 1), 8: (1, 2, 4, 1)}
ORDINARY = frozenset(k for k, c in CARDS.items() if c["group"] == "锦囊牌")
DELAYED = frozenset(k for k, c in CARDS.items() if c["group"] == "延时锦囊")
EQUIPMENT = frozenset(k for k, c in CARDS.items() if c.get("slot"))
TRICKS = ORDINARY | DELAYED
SKILLS = {
    "senior": ("毕设答辩", "老板的话"),
    "youth": ("全才",),
    "roommate": ("你的就是我的", "全寝同乐"),
    "lab-senior": ("带新人", "实验室的话"),
    "coauthor": ("联名",),
    "programmer": ("重构",),
    "grind-king": ("多线作战",),
    "competitor": ("决赛冲刺",),
    "thesis": ("查重检测",),
    "finals": ("崩了",),
    "part-timer": ("赚外快",),
    "night-owl": ("通宵",),
    "slacker": ("摸鱼",),
    "gamer": ("带飞",),
    "athlete": ("元气满满",),
    "socialite": ("人脉",),
    "civil-servant": ("备考计划",),
    "overseas": ("远渡重洋",),
    "founder": ("拉投资",),
    "artist": ("即兴演出",),
    "otaku": ("次元壁",),
    "international": ("交换项目",),
    "single": ("酸了",),
    "lab-convict": ("无偿加班",),
    "activist": ("积极响应",),
    "union-staff": ("借用物资",),
}


class GameError(Exception):
    def __init__(self, message, status=400, code=""):
        super().__init__(message)
        self.status = status
        self.code = code


def require(condition, message, status=400):
    if not condition:
        raise GameError(message, status)


@dataclass
class Card:
    id: int
    kind: str
    suit: str
    rank: str = ""
    moves: int = 0

    @property
    def red(self):
        return self.suit in ("♥", "♦", "红")

    @property
    def dark(self):
        return self.suit in ("♠", "♣", "黑")

    def view(self):
        return {"id": self.id, "kind": self.kind, "suit": self.suit, "rank": self.rank}


def deck_faces():
    for kind, spec in CARDS.items():
        faces = spec["faces"].split()
        if len(faces) != spec["count"]:
            raise ValueError(f"Inconsistent face count: {kind}")
        for face in faces:
            yield kind, SUITS[face[0]], face[1:]
