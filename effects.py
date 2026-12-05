"""Interruptible card resolution for 蜗壳杀 v0.9."""

from rules import CARDS, require


class Effects:
    def hold(self, cards):
        self.processing.update((card.id, card) for card in cards)

    def release(self, cards):
        for card in cards:
            taken = self.processing.pop(card.id, None)
            if taken:
                self.discard.append(taken)

    def series(self, items, resolve, done, now):
        items = tuple(items)

        def step(index, when):
            if self.status != "playing":
                return
            if index >= len(items):
                done(when)
                return
            resolve(items[index], lambda later: step(index + 1, later), when)

        step(0, now)

    def gear_kind(self, p, slot):
        return p.gear[slot].kind if slot in p.gear else None

    def seat_distance(self, a, b):
        if a is b:
            return 0
        living = [p.id for p in self.players if p.alive]
        if a.id not in living or b.id not in living:
            return 999
        raw = abs(living.index(a.id) - living.index(b.id))
        return min(raw, len(living) - raw)

    def distance(self, a, b):
        if a is b:
            return 0
        living = [p.id for p in self.players if p.alive]
        if a.id not in living or b.id not in living:
            return 999
        raw = abs(living.index(a.id) - living.index(b.id))
        return max(1, min(raw, len(living) - raw) + int("plus" in b.gear)
                   + int(b.hero == "overseas") - int("minus" in a.gear))

    def attack_range(self, p):
        weapon = self.gear_kind(p, "weapon")
        return CARDS[weapon]["range"] if weapon else 1

    def slash_targets(self, actor):
        return [p.id for p in self.players if p is not actor and p.alive
                and self.distance(actor, p) <= self.attack_range(actor)]

    def adjacent_alive(self, p):
        before = [q for q in reversed(self.players[:self.players.index(p)]) if q.alive]
        after = [q for q in self.players[self.players.index(p) + 1:] if q.alive]
        found = []
        if after:
            found.append(after[0])
        if before and before[0] not in found:
            found.append(before[0])
        return found

    def items(self, p, hand=True, gear=True, judge=True):
        choices = []
        if hand and p.hand:
            choices.append({"value": "hand", "label": "随机一张手牌"})
        if gear:
            choices.extend({"value": f"gear:{slot}", "label": CARDS[c.kind]["name"], "card": c.view()}
                           for slot, c in p.gear.items()
                           if not (self.shield_lock == p.id and c.kind == "advisor-shield"))
        if judge:
            choices.extend({"value": f"judge:{kind}", "label": CARDS[kind]["name"], "card": {**c.view(), "as": kind}}
                           for kind, c in p.judging.items())
        return choices

    def remove_item(self, p, key):
        if key == "hand":
            return p.hand.pop(self.rng.randrange(len(p.hand)))
        zone, slot = key.split(":", 1)
        return (p.gear if zone == "gear" else p.judging).pop(slot)

    def ask_choice(self, actor, kind, title, items, after, now, *, count=1, target=None, seconds=18, skip=False):
        self.effect = {"kind": kind, "actor": actor.id, "target": target.id if target else actor.id,
                       "choice": {"title": title, "items": items, "count": count, "skip": skip}, "after": after}
        self.set_phase("response", now, seconds)

    def apply_choice(self, actor, params, now, choices):
        spec = choices.get("choice")
        require(spec is not None, "当前没有需要选择的效果。")
        ids = params.get("choices")
        allowed = {item["value"] for item in spec["items"]}
        require(isinstance(ids, list) and
                (ids == [] and spec["skip"] or len(ids) == spec["count"] and
                 all(isinstance(v, str) and v in allowed for v in ids) and len(set(ids)) == len(ids)),
                "请选择指定数量的有效选项。")
        after = self.effect["after"]
        self.effect = None
        after(ids, now)

    def zone_choice(self, actor, victim, title, now, after, *, items=None, skip=False):
        offered = self.items(victim) if items is None else items
        if not offered:
            after(None, now)
        elif len(offered) == 1 and not skip:
            after(self.remove_item(victim, offered[0]["value"]), now)
        else:
            def choose(ids, when):
                after(self.remove_item(victim, ids[0]) if ids else None, when)

            self.ask_choice(actor, "zone", title, offered, choose, now, target=victim, skip=skip)

    def wait_card(self, actor, kind, wanted, after, now, *, source=None, target=None,
                  title="", seconds=20):
        self.effect = {"kind": kind, "actor": actor.id, "wanted": wanted, "after": after,
                       "source": source.id if source else None, "target": target.id if target else actor.id,
                       "title": title}
        self.set_phase("response", now, seconds)

    def response_options(self, actor):
        e = self.effect
        if "choice" in e:
            return {"choice": e["choice"]}
        wanted = e["wanted"]
        return {"response": {"kind": wanted, "title": e["title"],
                             "cards": [c.id for c in actor.hand if self.can_use_as(actor, c, wanted, rescue=e["kind"] == "rescue")]}}

    def judge(self, p, reason):
        card = self.pop_deck()
        if card is None:
            self.end_game(None, "牌堆与弃牌堆已尽，不足以完成判定。")
            return None
        self.discard.append(card)
        self.write(f"{p.name}「{reason}」判定：{card.suit} · {CARDS[card.kind]['name']}。", "turn")
        return card

    def respond(self, player, card_id, now, choices):
        spec = choices.get("response")
        require(spec is not None, "现在不需要你打出牌。", 409)
        e = self.effect
        if card_id is None:
            self.effect = None
            e["after"]((None, ()), now)
            return
        require(type(card_id) is int and card_id in spec["cards"], "这张牌不能用来响应。")
        material = tuple(self.cost(player, [card_id]))
        card = material[0]
        self.hold(material)
        target = self.player(e.get("target")) if e["kind"] == "rescue" else None
        self.shown(player, card, spec["kind"], target, response=True)
        if spec["kind"] == "dodge" and card.kind == "slash" and player.hero == "youth":
            self.mark_skill(player, "全才")
            self.write(f"{player.name} 发动「全才」，将「卷」当作「摆」打出。")
        if e["kind"] == "rescue" and card.kind == "wine":
            self.write(f"{player.name} 用「红牛」自救。")
        self.write(f"{player.name} 打出{self.description(card, spec['kind'])}。")
        self.effect = None
        e["after"]((card, material), now)

    def negate(self, kind, victim, now, apply, cancel):
        """Single appeal pass, victim first, counterclockwise; appeals never nest."""
        order = [victim] + [p for p in self.neighbors(victim) if p.alive]

        def seek(index, when):
            if self.status != "playing":
                return
            if index >= len(order):
                apply(when)
                return
            p = order[index]
            if not p.alive or not any(c.kind == "nullify" for c in p.hand):
                seek(index + 1, when)
                return

            def answer(move, later):
                card, material = move
                if card:
                    self.release(material)
                    cancel(later)
                else:
                    seek(index + 1, later)

            self.wait_card(p, "null", "nullify", answer, when, target=victim,
                           title=f"是否打出「申诉」，令「{CARDS[kind]['name']}」对 {victim.name} 无效？", seconds=12)
            self.effect["trick"] = kind

        seek(0, now)

    def escort_ready(self, p):
        return next((e for e in self.escorts if e["target"] == p.id and not e["used"]), None)

    def ask_dodge(self, victim, title, source, after, now):
        """Return after(True) when a real or virtual dodge was produced."""
        cards = [c for c in victim.hand if self.can_use_as(victim, c, "dodge")]

        def hand(when):
            if cards:
                def answer(move, later):
                    self.release(move[1])
                    after(bool(move[0]), later)

                self.wait_card(victim, "slash", "dodge", answer, when, source=source,
                               title=title, seconds=20)
                return
            charge = self.escort_ready(victim)
            if charge:
                def choose(ids, later):
                    if ids:
                        charge["used"] = True
                        self.write(f"{victim.name} 借「带飞」视为打出「摆」。", "campus")
                        after(True, later)
                    else:
                        after(False, later)

                giver = self.player(charge["giver"])
                self.ask_choice(victim, "escort", f"带飞 · {giver.name if giver else ''}可令你视为打出 1 张「摆」",
                                [{"value": "yes", "label": "视为打出「摆」"}], choose, when, target=victim, skip=True)
                return
            after(False, when)

        shielded = (self.gear_kind(victim, "armor") == "advisor-shield"
                    and not (source and self.gear_kind(source, "weapon") == "paper-mill"))
        if not shielded:
            hand(now)
            return

        def choose(ids, later):
            self.shield_lock = None
            if not ids:
                hand(later)
                return
            card = self.judge(victim, "导师护盾")
            if card is None:
                return
            if card.suit in ("♥", "♦"):
                self.write(f"{victim.name} 的「导师护盾」判定红色，视为打出「摆」。", "campus")
                after(True, later)
            else:
                self.write(f"{victim.name} 的「导师护盾」判定黑色，仍须正常响应。")
                hand(later)

        self.shield_lock = victim.id
        self.ask_choice(victim, "shield", "导师护盾 · 判定出「摆」（红色成功）",
                        [{"value": "yes", "label": "判定"}], choose, now, target=victim, skip=True)

    def attack(self, source, victim, card, material, done, now, *, bonus=0, double=False,
               no_dodge=False, redo=False, on_hit=None):
        if not victim.alive or not source.alive or self.status != "playing":
            done(now)
            return
        weapon = self.gear_kind(source, "weapon")
        ignores = weapon == "paper-mill"

        def finish(at):
            done(at)

        def hit(when):
            amount = 1 + bonus
            dealt_info = []

            def after_effects(later):
                if weapon == "thesis-project" and victim.alive and victim.gear:
                    def choose(ids, at):
                        if ids:
                            self.discard.append(self.remove_item(victim, ids[0]))
                            self.write(f"「毕业设计」弃置了 {victim.name} 的装备。")
                        finish(at)

                    self.ask_choice(source, "gear", "毕业设计 · 可弃置目标一张装备", self.items(victim, hand=False),
                                    choose, later, target=victim, skip=True)
                else:
                    finish(later)

            def dealt(later):
                if dealt_info and dealt_info[0] > 0:
                    if on_hit:
                        on_hit(after_effects, later)
                    else:
                        after_effects(later)
                else:
                    finish(later)

            self.harm(victim, source, material, amount, dealt, when, armor=not ignores, info=dealt_info)

        def canceled(when):
            self.write("「卷」被抵消。")
            if source.hero == "activist":
                self.draw(source, 1)
                self.write(f"{source.name} 发动「积极响应」，摸一张牌。")
            if victim.hero == "athlete" and played[0]:
                self.draw(victim, 1)
                self.write(f"{victim.name} 发动「元气满满」，摸一张牌。")
            if weapon == "grinder" and not redo and not self.used_turn(source, "自动刷题机") and source.hand:
                offered = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                           for c in source.hand]

                def spend(ids, later):
                    if not ids:
                        finish(later)
                        return
                    self.discard.extend(self.cost(source, [int(ids[0])]))
                    self.mark_skill(source, "自动刷题机")
                    self.write("「自动刷题机」弃一张手牌，此「卷」重新结算，目标不能再出「摆」。")
                    self.attack(source, victim, card, material, finish, later, bonus=bonus,
                                no_dodge=True, redo=True, on_hit=on_hit)

                self.ask_choice(source, "grinder", "自动刷题机 · 弃一张手牌令此「卷」重新结算",
                                offered, spend, when, target=victim, skip=True)
            else:
                finish(when)

        played = [False]

        def after_dodges(count, when):
            if count >= (2 if double else 1):
                canceled(when)
                return

            def step(ok, later):
                if not ok:
                    hit(later)
                    return
                played[0] = True
                after_dodges(count + 1, later)

            self.ask_dodge(victim, "「卷」：请打出「摆」" + ("（决赛冲刺：需要 2 张）" if double else ""),
                           source, step, when)

        def defend(when):
            if no_dodge:
                hit(when)
            elif double:
                after_dodges(0, when)
            else:
                def step(ok, later):
                    if ok:
                        played[0] = True
                        canceled(later)
                    else:
                        hit(later)

                self.ask_dodge(victim, "「卷」：请打出「摆」", source, step, when)

        def shield(when):
            if not redo and self.mode == "identity" and victim.hero == "senior" and victim.role == "lord" and not self.used_turn(victim, "老板的话"):
                def choose(ids, later):
                    if ids:
                        self.mark_skill(victim, "老板的话")
                        self.draw(source, 1)
                        self.write(f"{victim.name} 发动「老板的话」：{source.name} 摸一张牌，此「卷」无效。")
                        finish(later)
                    else:
                        defend(later)

                self.ask_choice(victim, "lord-ward", "老板的话 · 令此「卷」无效，使用者摸一张牌",
                                [{"value": "yes", "label": "发动"}], choose, when, target=victim, skip=True)
            else:
                defend(when)

        shield(now)

    def ordinary(self, actor, kind, source_cards, target, done, now):
        def resolve(at, apply, victim=None):
            victim = target if victim is None else victim
            if victim is None or not victim.alive:
                done(at)
                return

            def canceled(later):
                self.write(f"「{CARDS[kind]['name']}」对 {victim.name} 的效果被抵消。")
                done(later)

            self.negate(kind, victim, at, apply, canceled)

        def hurt(when, amount=1):
            self.harm(target, actor, source_cards, amount, done, when)

        if kind == "insight":
            resolve(now, lambda when: (self.draw(actor, 2), done(when)), victim=actor)
            return

        if kind == "drop":
            def apply(when):
                if not target.hand:
                    hurt(when)
                    return
                offered = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                           for c in target.hand]

                def choose(ids, later):
                    if ids:
                        self.discard.extend(self.cost(target, [int(ids[0])]))
                        self.write(f"{target.name} 弃置一张手牌，「退课」失效。")
                        done(later)
                    else:
                        hurt(later)

                self.ask_choice(target, "drop", "退课 · 弃一张手牌，否则受 1 点伤害", offered, choose, when,
                                target=target, skip=True)

            resolve(now, apply)
            return

        if kind == "notes":
            def apply(when):
                offered = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                           for c in actor.hand if c.kind in ("slash", "dodge")]
                if not offered:
                    self.draw(target, 1)
                    self.write(f"{actor.name} 没有「卷/摆」可给，{target.name} 摸一张牌。")
                    done(when)
                    return

                def choose(ids, later):
                    card = next(c for c in actor.hand if str(c.id) == ids[0])
                    actor.hand.remove(card)
                    target.hand.append(card)
                    self.write(f"{target.name} 从 {actor.name} 的手牌中取走「{CARDS[card.kind]['name']}」。")
                    done(later)

                self.ask_choice(target, "notes", "借笔记 · 从对方手牌中选一张", offered, choose, when, target=target)

            resolve(now, apply)
            return

        if kind == "answer":
            def apply(when):
                offered = []
                if target.hp < target.max_hp:
                    offered.append({"value": "heal", "label": f"回复 1 点能量（{max(0, target.hp)}/{target.max_hp}）"})
                offered.append({"value": "draw", "label": "摸 1 张牌"})

                def choose(ids, later):
                    if ids[0] == "heal":
                        target.hp += 1
                        self.write(f"{target.name} 通过「答疑」回复 1 点能量。")
                    else:
                        self.draw(target, 1)
                        self.write(f"{target.name} 通过「答疑」摸一张牌。")
                    done(later)

                self.ask_choice(target, "answer", "答疑 · 请选择", offered, choose, when, target=target)

            resolve(now, apply)
            return

        if kind == "blackout":
            def effect(victim, next_target, when):
                if not victim.alive:
                    next_target(when)
                    return

                def apply(at):
                    def step(ok, later):
                        if ok:
                            next_target(later)
                        else:
                            self.harm(victim, actor, source_cards, 1, next_target, later)

                    self.ask_dodge(victim, "开黑 · 请打出「摆」", actor, step, at)

                self.negate(kind, victim, when, apply, next_target)

            self.series([p for p in self.neighbors(actor) if p.alive], effect, done, now)
            return

        if kind == "plagiarism":
            def cost(when):
                if not actor.hand:
                    done(when)
                    return
                offered = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                           for c in actor.hand]

                def drop(ids, later):
                    if ids:
                        self.discard.extend(self.cost(actor, [int(ids[0])]))
                        self.write(f"{actor.name} 为「查重」弃置一张手牌。")
                    view(later)

                def view(at):
                    if not target.alive or not target.hand:
                        done(at)
                        return
                    items = [{"value": str(c.id), "label": f"{c.suit} · {CARDS[c.kind]['name']}", "card": c.view()}
                             for c in target.hand]

                    def choose(ids, later):
                        self.discard.extend(self.cost(target, [int(ids[0])]))
                        self.write(f"{target.name} 的一张手牌被「查重」弃置。")
                        done(later)

                    self.ask_choice(actor, "plagiarism", f"查重 · 观看并弃置 {target.name} 的一张手牌",
                                    items, choose, at, target=target)

                self.ask_choice(actor, "cost", "查重 · 先弃置一张手牌", offered, drop, when, target=actor)

            cost(now)
            return

        if kind == "cleanup":
            def apply(when):
                if not target.gear:
                    done(when)
                    return
                offered = self.items(target, hand=False, judge=False)

                def choose(ids, later):
                    if ids:
                        self.discard.append(self.remove_item(target, ids[0]))
                        self.write(f"{actor.name} 清理了 {target.name} 的一件装备。")
                    done(later)

                self.ask_choice(actor, "cleanup", f"清理工位 · 弃置 {target.name} 的一件装备",
                                offered, choose, when, target=target)

            resolve(now, apply)
            return

        if kind == "final":
            def apply(when):
                def step(ok, later):
                    if ok:
                        done(later)
                    else:
                        hurt(later, 2)

                self.ask_dodge(target, "期末 · 请打出「摆」，否则受 2 点伤害", actor, step, when)

            resolve(now, apply)
            return

        raise AssertionError(kind)

    def meeting(self, actor, targets, source_cards, done, now):
        ordered = [p for p in self.neighbors(actor) if p in targets]

        def effect(victim, next_target, when):
            if not victim.alive:
                next_target(when)
                return

            def apply(at):
                def answer(move, later):
                    self.release(move[1])
                    if move[0]:
                        next_target(later)
                    else:
                        self.harm(victim, actor, source_cards, 1, done, later)

                self.wait_card(victim, "meeting", "slash", answer, at, source=actor,
                               title="组会 · 请打出一张「卷」，否则受 1 点伤害")

            def canceled(later):
                self.write(f"「组会」对 {victim.name} 的效果被抵消。")
                next_target(later)

            self.negate("meeting", victim, when, apply, canceled)

        self.series(ordered, effect, done, now)

    def delayed(self, p, kind, done, now):
        card = p.judging.pop(kind, None)
        if card is None or not p.alive:
            if card:
                self.discard.append(card)
            done(now)
            return
        # Keep the judged card accounted for while the appeal window is open.
        self.hold([card])

        def apply(when):
            result = self.judge(p, CARDS[kind]["name"])
            if self.status != "playing":
                return
            if kind == "delay":
                if result and result.suit != "♥":
                    self.skip_play = True
                    self.write(f"{p.name} 因「延毕」跳过出牌阶段。", "turn")
                self.release([card])
                done(when)
                return
            if kind == "offline":
                if result and result.suit != "♣":
                    self.skip_draw = True
                    self.write(f"{p.name} 因「断网」跳过摸牌阶段。", "turn")
                self.release([card])
                done(when)
                return
            if result and result.suit == "♠":
                self.release([card])
                self.harm(p, None, (), 1, done, when)
                return
            card.moves += 1
            if card.moves >= 3:
                self.release([card])
                self.write("「系统病毒」累计顺延三次，进入弃牌堆。", "turn")
                done(when)
                return
            dest = next((other for other in self.neighbors(p)
                         if other.alive and "virus" not in other.judging), None)
            if dest:
                self.processing.pop(card.id, None)
                dest.judging["virus"] = card
                self.write(f"「系统病毒」顺延到 {dest.name} 的判定区。", "turn")
            else:
                self.release([card])
                self.write("无人可接「系统病毒」，此牌进入弃牌堆。", "turn")
            done(when)

        def cancel(when):
            self.release([card])
            self.write(f"「{CARDS[kind]['name']}」被「申诉」抵消，进入弃牌堆。")
            done(when)

        self.negate(kind, p, now, apply, cancel)

    def harm(self, victim, source, cards, amount, done, now, *, armor=True, info=None):
        if not victim.alive or self.status != "playing":
            if info is not None:
                info.append(0)
            done(now)
            return

        def damage(when):
            victim.hp -= amount
            self.damage_seq += 1
            if info is not None:
                info.append(amount)
            amount_text = {1: "一点", 2: "两点", 3: "三点"}.get(amount, f"{amount} 点")
            label = f"{source.name} 造成的" if source else "无来源的"
            self.write(f"{victim.name} 受到{label}{amount_text}伤害。", "damage")
            if victim.hp > 0:
                done(when)
            else:
                self.dying(victim, source, done, when)

        blanket = self.gear_kind(victim, "armor") == "blanket" and armor
        if blanket and amount > 0 and not self.used_turn(victim, "宿舍棉被"):
            def choose(ids, later):
                nonlocal amount
                if ids:
                    self.mark_skill(victim, "宿舍棉被")
                    amount = max(0, amount - 1)
                    self.write(f"{victim.name} 的「宿舍棉被」令此伤害减 1。")
                if amount <= 0:
                    if info is not None:
                        info.append(0)
                    done(later)
                else:
                    damage(later)

            self.ask_choice(victim, "blanket", "宿舍棉被 · 令此伤害 −1（最低 0）",
                            [{"value": "yes", "label": "发动"}], choose, now, target=victim, skip=True)
        else:
            damage(now)

    def dying(self, victim, source, done, now):
        order = [victim] + [p for p in self.neighbors(victim) if p.alive]
        self.write(f"{victim.name} 进入濒过劳，从本人开始逆时针求「咖啡」。", "damage")

        def survive(when):
            self.write(f"{victim.name} 获救，回复至一点以上能量。")
            done(when)

        def complete(when):
            self.eliminate(victim, source, done, when)

        def round_start(index, answered, when):
            if victim.hp >= 1:
                survive(when)
                return
            if index >= len(order):
                if answered == 0:
                    complete(when)
                else:
                    round_start(0, 0, when)
                return
            rescuer = order[index]
            if not rescuer.alive:
                round_start(index + 1, answered, when)
                return
            available = [c for c in rescuer.hand
                         if c.kind == "peach" or (rescuer is victim and c.kind == "wine")]
            if not available:
                round_start(index + 1, answered, when)
                return

            def answer(move, later):
                self.release(move[1])
                if move[0]:
                    victim.hp += 1
                    self.write(f"{rescuer.name} 为 {victim.name} 使用一张"
                               f"「{CARDS[move[0].kind]['name']}」，其能量为 {victim.hp}。")
                if victim.hp >= 1:
                    survive(later)
                else:
                    round_start(index + 1, answered + int(bool(move[0])), later)

            self.wait_card(rescuer, "rescue", "peach", answer, when, source=source, target=victim,
                           title=f"{victim.name} 求咖啡 · 还需回复 {1 - victim.hp} 点", seconds=15)

        def start(when):
            round_start(0, 0, when)

        if victim.hero == "finals":
            targets = self.adjacent_alive(victim)
            if targets:
                self.write(f"{victim.name} 发动「崩了」：相邻角色各受 1 点无来源伤害。", "damage")
            self.series(targets, lambda q, nxt, at: self.harm(q, None, (), 1, nxt, at), start, now)
        else:
            start(now)
