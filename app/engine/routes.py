"""Куда идёт трафик: выход клиента и резервы (resolve), балансировка, политики для nftables (build_ruleset),
ip rule и маршруты таблиц выходов, sysctl."""
from __future__ import annotations

import json
import os
import time

from .. import balance, config, nftgen, shaping, system
from ..i18n import Msg
from ..store import Store
from .common import RUN_DIR, log

ROUTES_EVERY = 60                                # маршруты таблиц выходов ставятся заново не реже, с
UNSCOPED = object()


class RoutesMixin:
    """Маршрутизация: решения и правила nftables / ip rule (часть Engine)."""

    # --------------------------------------------------------------- policy
    def resolve(self, out: str | int, st: dict, depth: int = 0, *, client=UNSCOPED):
        """Выход из настроек → фактический: 'direct' | 'block' | номер туннеля."""
        if isinstance(out, int) or out in ("direct", "block"):
            return out
        if depth > 6:
            return "block"
        if out.startswith("up:"):
            u = Store.upstream(st, out[3:])
            if not u or (client is not UNSCOPED and not self._pool_allows(st, u, client)):
                return "block"
            known = u["id"] in self.health     # нет записи: проверки ещё не было (первый проход после запуска панели)
            h = self.health.get(u["id"], {})
            if u.get("enabled", True) and h.get("healthy"):
                if not self.over_quota(u):
                    return u["num"]
                return self.resolve(self.quota_target(u), st, depth + 1, client=client)
            if u.get("enabled", True) and (not known or h.get("state") == "connecting"):
                # выход только что запущен и ещё не ответил (запуск и обновление панели, перезапуск сервера, правка
                # выхода): обычно это доли секунды — блок, а не резерв, иначе с резервом «Напрямую» клиенты до
                # следующего прохода шли бы мимо выхода. Не ответил за CONNECTING_SECS — резерв, как раньше.
                # Выход без записи — тоже блок: правила до запуска туннелей (_hold_rules) ставятся раньше первой
                # проверки, и с резервом «Напрямую» после запуска панели клиенты 1–2 с шли мимо выхода
                return "block"
            return self.resolve(u.get("fallback") or "direct", st, depth + 1, client=client)
        return "block"

    @staticmethod
    def _pool_allows(st: dict, u: dict, pk: str | None) -> bool:
        return Store.pool_allows(u, pk, st.get("client_owners", {}).get(pk))

    def resolve_client(self, out: str | int, st: dict, pk: str | None):
        return self.resolve(out, st, client=pk) if any(u.get("pool_access") for u in st["upstreams"]) else \
            self.resolve(out, st)

    def _member(self, st: dict, u: dict) -> dict:
        member = {"id": u["id"], "num": u["num"], "up": shaping.mbit(u.get("rate_up")),
                  "down": shaping.mbit(u.get("rate_down")),
                  "quality": self.health.get(u["id"], {}).get("group_quality", "stable")}
        health = self.health.get(u["id"], {})
        if health.get("condition") == "checking" or health.get("group_probe_stale"):
            member["pending_probe"] = True
        if not health.get("group_probe_stale") and health.get("group_latency_ms") is not None:
            member["latency_ms"] = health["group_latency_ms"]
            member["load_threshold"] = (st.get("routing", {}).get("balance") or {}).get(
                "group_load", balance.GROUP_DEFAULTS["group_load"]) / 100
            runtime = getattr(self, "rt", {}).get(u["id"])
            if hasattr(runtime, "latency_profile"):
                member["profile"] = runtime.latency_profile.prediction(time.time())
        if u.get("pool_access"):
            member["allowed_clients"] = {c["public_key"] for c in self.clients
                                         if self._pool_allows(st, u, c["public_key"])}
        return member

    def policy_for(self, st: dict, pk: str | None) -> dict:
        """Политика в терминах настроек (до резолва), с учётом настроек клиента."""
        g = st["routing"]
        cp = st["clients"].get(pk or "", {})
        if fixed := Store.fixed_exit(cp):
            automatic = cp.get("fixed_fallback") == "auto" and not self._fixed_exit_available(
                st, fixed, pk, prefer_stable=True)
            return {"rules": [], "group": True if automatic else None, "default": "up:" + fixed, "custom": True,
                    "balanced": False, "rbal": False, "own": False, "fixed_exit": fixed}
        rules = g["rules"]
        if cp.get("rules_mode") == "custom":
            rules = cp.get("rules") or []
        default = g["default"]
        if cp.get("outbound") and cp["outbound"] != "inherit":
            default = cp["outbound"]
        group = st.get("client_owners", {}).get(pk) if cp.get("outbound", "inherit") == "inherit" else None
        rules = [r for r in rules if r.get("enabled", True) and r.get("lists")]
        return {"rules": rules, "group": group,
                "default": "block" if group else default, "custom": bool(group) or bool(cp) and (
                    cp.get("rules_mode") == "custom" or cp.get("outbound", "inherit") != "inherit"),
                # выход по умолчанию — общий, и включена балансировка: выход выбирает она
                "balanced": not group and self.balance_on(st) and cp.get("outbound", "inherit") == "inherit",
                # правило с балансировкой (1.24.0): выход правила у каждого клиента свой — нужна его политика
                "rbal": any(r.get("balance") for r in rules), "own": cp.get("rules_mode") == "custom"}

    # ---------------------------------------------------------- балансировка
    @staticmethod
    def balance_on(st: dict) -> bool:
        return bool((st["routing"].get("balance") or {}).get("on"))

    def balance_members(self, st: dict) -> list[dict]:
        """Рабочие выходы балансировки: включены, в списке, запущены, работают и не исчерпали квоту
        (иначе resolve вёл бы на их резерв). Ограничения скорости — мощность для расчёта загрузки."""
        if not self.balance_on(st):
            return []
        skip = set((st["routing"].get("balance") or {}).get("skip") or [])
        return [self._member(st, u) for u in st["upstreams"] if self._balance_exit_available(st, u, skip)]

    def _balance_exit_available(self, st: dict, u: dict, skip: set[str]) -> bool:
        uid = u["id"]
        return (uid not in skip and uid in self.rt and (not u.get("owner") or u.get("verified"))
                and self.resolve("up:" + uid, st) == u["num"])

    def client_balance_scope(self, st: dict, client: dict) -> str | None:
        if not client.get("ip") or not client.get("enabled", True):
            return None
        policy = self.policy_for(st, client["public_key"])
        if policy.get("fixed_exit"):
            return None
        if policy["group"]:
            return "group"
        return "default" if policy["balanced"] else None

    # ------------------------------------------------- балансировка в правиле (1.24.0, #53)
    def rule_members(self, st: dict, r: dict) -> list[dict]:
        """Рабочие выходы балансировки правила — как balance_members, в порядке, отмеченном в правиле."""
        ids = r.get("balance") or []
        ups = [u for u in st["upstreams"] if u["id"] in ids and u["id"] in self.rt
               and self.resolve("up:" + u["id"], st) == u["num"]]
        return [self._member(st, u) for u in sorted(ups, key=lambda u: ids.index(u["id"]))]

    def rule_pending(self, st: dict, ids, pk: str | None = None) -> bool:
        """Среди выходов есть включённый, который ещё не ответил (только что запущен, проверки ещё не было): пока
        рабочих нет — блок, а не резерв (решение Н1 и Г1: с резервом «Напрямую» клиенты шли бы мимо выхода)."""
        return any(u["id"] in ids and self._pool_allows(st, u, pk) and u.get("enabled", True) and
                   (u["id"] not in self.health or self.health[u["id"]].get("state") == "connecting")
                   for u in st["upstreams"])

    @staticmethod
    def rule_group(r: dict, pk: str | None, own: bool) -> str:
        """Ключ балансировки правила: общее правило — его id, своё правило клиента — «клиент|id»."""
        return f"{pk}|{r['id']}" if own else r["id"]

    def rule_used(self, r: dict, pk: str | None, own: bool) -> int:
        """Трафик правила за месяц (оба направления) для его лимита: общее правило — по всем клиентам с общими
        правилами, своё правило клиента — только его."""
        if own and pk:
            return sum(self.traffic.client_rules(pk).get(r["id"]) or [0, 0])
        return self.traffic.rule_used(r["id"])

    def rule_over(self, r: dict, pk: str | None, own: bool) -> bool:
        """Месячный лимит правила исчерпан (1.24.0), и его трафик должен уйти по quota_action (не «только сообщить»)."""
        q = r.get("quota")
        return bool(q) and (r.get("quota_action") or "notify") != "notify" and self.rule_used(r, pk, own) >= q

    def automatic_rule_out(self, st: dict, r: dict, pk: str | None, pol: dict) -> tuple[str, str]:
        out, status = self.automatic_out(st, pk, pol)
        if status != "disabled" and self.rule_over(r, pk, pol.get("own", False)):
            return r["quota_action"], "quota"
        return out, status

    def rule_out(self, st: dict, r: dict, pk: str | None, own: bool = False, *,
                 policy: dict | None = None) -> tuple[str, bool]:
        """Выход правила для клиента в терминах настроек и «держать открытые соединения на выходе» (Sticky). С
        балансировкой — назначенный ей выход; рабочих выходов нет — резерв правила (balance_fb), а пока какой-то из
        отмеченных выходов только подключается — блок. Лимит правила исчерпан — его quota_action до нового месяца."""
        if r["outbound"] == "auto":
            out, status = self.automatic_rule_out(st, r, pk, policy or self.policy_for(st, pk))
            return out, status == "assigned"
        if self.rule_over(r, pk, own):
            return r["quota_action"], False
        if not r.get("balance"):
            return r["outbound"], False
        g = self.rule_group(r, pk, own)
        uid = ((getattr(self, "rbal_plan", None) or {}).get(g) or {}).get(pk) if pk else \
            (getattr(self, "rbal_new", None) or {}).get(g)
        if uid and uid in r["balance"] and (u := Store.upstream(st, uid)) and self._pool_allows(st, u, pk):
            return "up:" + uid, True
        if self.rule_pending(st, r["balance"], pk):
            return "block", False
        return r.get("balance_fb") or "block", False

    def _balance_rules(self, st: dict, now: float) -> None:
        """Распределение клиентов правил с балансировкой. У каждого правила (у своего правила клиента — у пары
        «клиент, правило») свой Balancer: клиенты — те, кто идёт по этому правилу, скорость клиента — его трафик по
        правилу (учёт по правилам), загрузка выхода — весь трафик выхода (из основной балансировки)."""
        ips = {c["public_key"] for c in self.clients if c.get("ip")
               and not st["clients"].get(c["public_key"], {}).get("fixed_exit")}
        own = {pk for pk, cp in st["clients"].items() if cp.get("rules_mode") == "custom"}
        general = sorted(pk for pk in ips if pk not in own)
        groups = {}
        for r in st["routing"]["rules"]:
            if r.get("balance") and r.get("enabled", True) and r.get("lists"):
                groups[r["id"]] = (r, general)
        for pk in sorted(own & ips):
            for r in st["clients"][pk].get("rules") or []:
                if r.get("balance") and r.get("enabled", True) and r.get("lists"):
                    groups[self.rule_group(r, pk, True)] = (r, [pk])
        recent = self.traffic.take_recent_rules()
        hold = getattr(self, "node_health", {}).get("hold", False)
        old = getattr(self, "rbal", None) or {}
        self.rbal, plans, news, nums = {}, {}, {}, set()
        for g, (r, pks) in groups.items():
            b = old.get(g) or balance.Balancer()
            b.exit_rate = self.balancer.exit_rate
            b.feed_clients({(b.assign.get(pk), pk): d for (rid, pk), d in recent.items()
                            if rid == r["id"] and pk in pks}, now)
            members = self.rule_members(st, r)
            plans[g] = b.plan(members, pks, now, hold=hold)
            news[g] = b.pick([m for m in members if balance.eligible(m, None)])
            nums |= {m["num"] for m in members}
            self.rbal[g] = b
            mv = b.last_move
            if mv and mv.get("logged") is None:
                mv["logged"] = True
                name = lambda uid: (Store.upstream(st, uid) or {}).get("name", uid)
                c = next((x for x in self.clients if x["public_key"] == mv["pk"]), {})
                self.event("info", Msg("ev.rule_balance_move", client=c.get("name") or c.get("ip") or mv["pk"][:8],
                                       rule=r.get("comment") or ", ".join(r.get("lists") or []),
                                       **{"from": name(mv["from"])}, to=name(mv["to"])))
        self.rbal_plan, self.rbal_new, self.rbal_nums = plans, news, nums

    def sticky_nums(self, st: dict) -> set[int]:
        """Выходы, у которых открытые соединения держатся на выходе (Sticky): рабочие выходы основной балансировки и
        балансировок в правилах. Одинаково для nftables, sniproxy.py и DNS на сервере (nftgen.layout)."""
        # Запомненная метка общая для всех политик. Ограниченный выход нельзя принять по старой метке.
        restricted = {u["num"] for u in st["upstreams"] if u.get("pool_access")}
        return (set(self.bal_nums) | set(getattr(self, "rbal_nums", None) or ())) - restricted

    def default_sticky_nums(self, st: dict) -> set[int]:
        skip = set((st["routing"].get("balance") or {}).get("skip") or ())
        return {u["num"] for u in st["upstreams"] if u["num"] in self.bal_nums and not u.get("pool_access")
                and self._balance_exit_available(st, u, skip)}

    def _balance(self, st: dict) -> None:
        try:
            self._balance_rules(st, time.time())
        except Exception:  # noqa: BLE001  — без распределения правила идут на свой резерв, остальное как обычно
            log.exception("rule balance")
            self.rbal, self.rbal_plan, self.rbal_new, self.rbal_nums = {}, {}, {}, set()
        members = self.balance_members(st)
        pks = [c["public_key"] for c in self.clients if c.get("ip")
               and self.policy_for(st, c["public_key"])["balanced"]]
        manual: dict[str, dict[str, str]] = {"default": {}, "group": {}}
        requests = getattr(self, "_manual_exit_moves", {})
        if requests:
            for client in self.clients:
                pk = client["public_key"]
                if pk in requests:
                    scope, uid = requests[pk]
                    if self.client_balance_scope(st, client) == scope:
                        manual[scope][pk] = uid
        self.bal = self.balancer.plan(members, pks, time.time(), hold=getattr(self, "node_health", {}).get("hold", False),
                                      manual=manual["default"])
        self.bal_new = self.balancer.pick([m for m in members if balance.eligible(m, None)])
        self.bal_nums = {m["num"] for m in members}
        self._assign_groups(st, manual["group"])
        mv = self.balancer.last_move
        if mv and mv.get("logged") is None:
            mv["logged"] = True
            name = lambda uid: (Store.upstream(st, uid) or {}).get("name", uid)
            c = next((x for x in self.clients if x["public_key"] == mv["pk"]), {})
            self.event("info", Msg("ev.balance_move", client=c.get("name") or c.get("ip") or mv["pk"][:8],
                                   **{"from": name(mv["from"])}, to=name(mv["to"])))

    def _verify_owned_exits(self, st: dict) -> None:
        ready = {u["id"]: u["config"] for u in st["upstreams"] if u.get("owner") and not u.get("verified")
                 and u.get("enabled", True) and (h := self.health.get(u["id"], {})).get("healthy")
                 and not h.get("group_probe_stale")
                 and h.get("group_quality", "stable") in balance.USABLE_QUALITY}
        if not ready:
            return

        def mark(current):
            verified = set()
            for u in current["upstreams"]:
                if u["id"] in ready and u["config"] == ready[u["id"]] and u.get("owner") and u.get("enabled", True):
                    u["verified"] = True
                    verified.add(u["id"])
            return verified
        verified = self.store.mutate(mark)
        for u in st["upstreams"]:
            if u["id"] in verified:
                u["verified"] = True

    def _assign_groups(self, st: dict, manual: dict[str, str] | None = None) -> None:
        options = st["routing"].get("balance") or {}
        owners = {c["public_key"]: st.get("client_owners", {}).get(c["public_key"])
                  for c in self.clients if c.get("ip") and c.get("enabled", True)
                  and self.policy_for(st, c["public_key"])["group"]}
        members = self.group_balance_members(st) if owners else []
        threshold = options.get("group_load", balance.GROUP_DEFAULTS["group_load"]) / 100
        self.group_balance_owners = owners
        self.group_bal = self.group_balancer.plan(members, owners, self.balancer, threshold, time.monotonic(),
                                                  all_owners=st.get("client_owners", {}),
                                                  hold=getattr(self, "node_health", {}).get("hold", False), manual=manual)

    def group_balance_members(self, st: dict) -> list[dict]:
        skip = set((st["routing"].get("balance") or {}).get("skip") or [])
        members = []
        for u in st["upstreams"]:
            uid = u["id"]
            quality = self.health.get(uid, {}).get("group_quality", "stable")
            if not self._group_exit_available(st, u, skip):
                continue
            quota = min(1, self.traffic.out_used(uid) / u["quota"]) if u.get("quota") else 0
            members.append({**self._member(st, u), "owner": u.get("owner"), "quality": quality, "quota_used": quota,
                            "preference": u.get("group_preference"),
                            "shared_groups": Store.full_exit_groups(u) - {u.get("owner")}})
        return members

    def _group_exit_available(self, st: dict, u: dict, skip) -> bool:
        uid = u["id"]
        return (uid not in skip and uid in self.rt and (not u.get("owner") or u.get("verified"))
                and self.health.get(uid, {}).get("group_quality", "stable") in balance.USABLE_QUALITY
                and self.resolve("up:" + uid, st) == u["num"])

    def group_balance_snapshot(self, st: dict, pk: str) -> dict:
        now = time.monotonic()
        group = st.get("client_owners", {}).get(pk)
        planned = self.group_balancer.assign.get(pk)
        applied = self._group_applied.get(pk)
        options = st["routing"].get("balance") or {}
        threshold = options.get("group_load", balance.GROUP_DEFAULTS["group_load"])
        skip = set(options.get("skip") or [])
        members, exits = [], []
        for u in st["upstreams"]:
            uid = u["id"]
            health = self.health.get(uid, {})
            available = self._group_exit_available(st, u, skip)
            allowed = self._pool_allows(st, u, pk)
            if available:
                members.append({"id": uid, "up": shaping.mbit(u.get("rate_up")), "down": shaping.mbit(u.get("rate_down"))})
            exits.append({"id": uid, "name": u["name"], "owner": u.get("owner"),
                          "available": available, "allowed": allowed, "excluded": uid in skip,
                          "latency_ms": health.get("group_latency_ms"), "quality": health.get("group_quality"),
                          "probe": health.get("path_probe"),
                          "preference": u.get("group_preference", "normal")})
        loads = self.balancer.loads(members)
        for candidate in exits:
            load = loads.get(candidate["id"])
            candidate["load_pct"] = round(load * 100, 1) if load is not None else None
        active_on = {p for (p, uid), rate in self.balancer.client_rate.copy().items()
                     if uid == planned and max(rate) >= balance.ACTIVE_BPS}
        sustained = max(0, now - self.group_balancer.overloaded.get(planned, now))
        client_pause = max(0, balance.CLIENT_PAUSE - (now - self.group_balancer.moved.get(pk, -float("inf"))))
        pool_pause = max(0, balance.STEP - (now - self.group_balancer.last_move))
        if pk not in self.group_balance_owners:
            hold = "not_in_group_balance"
        elif applied != planned:
            hold = "awaiting_application"
        elif not planned:
            hold = "no_route"
        elif getattr(self, "node_health", {}).get("hold"):
            hold = "node_health"
        elif pk in active_on and len(active_on) == 1 and loads.get(planned, 0) * 100 >= threshold:
            hold = "only_active_client_on_exit"
        elif client_pause or pool_pause:
            hold = "cooldown"
        elif loads.get(planned, 0) * 100 < threshold:
            hold = "below_load_threshold"
        elif sustained < balance.SUSTAIN:
            hold = "waiting_for_sustained_load"
        else:
            hold = "see_candidate_metrics"
        return {"client": pk, "group": group, "planned_exit": planned, "applied_exit": applied,
                "observed_exits": self.recent_client_exits.get(pk, []), "hold": hold,
                "threshold_pct": threshold, "latency_threshold_ms": options.get("group_latency", balance.GROUP_DEFAULTS["group_latency"]),
                "active_on_exit": len(active_on), "sustained_seconds": round(sustained),
                "client_cooldown_seconds": round(client_pause), "pool_cooldown_seconds": round(pool_pause),
                "exits": exits}

    def _fixed_exit_available(self, st: dict, uid: str, pk: str | None, *, prefer_stable: bool = False) -> bool:
        u = Store.upstream(st, uid)
        quality = self.health.get(uid, {}).get("group_quality", "stable")
        if not (u is not None and uid in self.rt and quality in balance.USABLE_QUALITY
                and self.resolve_client("up:" + uid, st, pk) == u["num"]):
            return False
        if st["clients"].get(pk, {}).get("shared_fixed_exit") and (
                st.get("client_owners", {}).get(pk) not in Store.full_exit_groups(u)):
            return False
        if quality != "lossy" or not prefer_stable or self.node_health.get("hold"):
            return True
        skip = (st["routing"].get("balance") or {}).get("skip") or ()
        return not any(self.health.get(v["id"], {}).get("group_quality") == "stable"
                       and self._group_exit_available(st, v, skip) and self._pool_allows(st, v, pk)
                       for v in st["upstreams"])

    def automatic_out(self, st: dict, pk: str | None, pol: dict) -> tuple[str, str]:
        """Решение штатной балансировки и причина для проверки маршрута."""
        skip = set((st["routing"].get("balance") or {}).get("skip") or ())
        if pol.get("group"):
            uid = getattr(self, "group_bal", {}).get(pk)
            u = Store.upstream(st, uid) if uid else None
            if u and self._pool_allows(st, u, pk) and self._group_exit_available(st, u, skip):
                return "up:" + uid, "assigned"
            return "block", "fallback"
        if pol.get("balanced"):
            uid = self.bal.get(pk) if pk else self.bal_new
            if uid and (u := Store.upstream(st, uid)) and self._pool_allows(st, u, pk) and \
                    self._balance_exit_available(st, u, skip):
                return "up:" + uid, "assigned"
            # рабочих выходов балансировки нет, а какой-то из отмеченных только подключается (запуск панели, проверки ещё
            # не было): блок, а не запасной выход — с запасным «Напрямую» клиенты шли бы мимо выходов (решения Н1, Г1)
            if self.rule_pending(st, {u["id"] for u in st["upstreams"] if u["id"] not in skip}, pk):
                return "block", "checking"
            return pol["default"], "fallback"
        return "block", "disabled"

    def default_out(self, st: dict, pk: str | None, pol: dict | None = None) -> str:
        """Выход по умолчанию клиента до резолва."""
        pol = pol or self.policy_for(st, pk)
        if pol.get("group") or pol.get("balanced"):
            return self.automatic_out(st, pk, pol)[0]
        if uid := pol.get("fixed_exit"):
            return "up:" + uid if self._fixed_exit_available(st, uid, pk) else "block"
        return pol["default"]

    @staticmethod
    def domain_lists(st: dict) -> set[str]:
        return {l["id"] for l in st["lists"] if l.get("kind") == "domains"}

    def labels_on(self) -> bool:
        """Учёт трафика по правилам (1.24.0) действует: ядро цели приняло метки соединений (_probe_labels)."""
        return getattr(self, "_labels", None) is True

    def _probe_labels(self, t: system.Target) -> bool:
        """Умеет ли ядро цели метки соединений (ct label) и наборы с номером правила: `nft -c` — проверка ядром без
        применения. Нет (OpenVZ/LXC, урезанные сборки) — учёта по правилам нет, остальное работает как раньше."""
        if config.DRY_RUN:
            return True
        path = os.path.join(RUN_DIR, "labels-probe.nft")
        with open(path, "w") as f:
            f.write("table ip awgr_probe {\n\tset s {\n\t\ttype ipv4_addr . mark\n\t\tflags dynamic\n\t}\n"
                    "\tchain c {\n\t\tct label set 1\n\t\tct label 1 update @s { ip saddr . 0x1 counter }\n\t}\n}\n")
        p = t.ns(["nft", "-c", "-f", path], check=False, timeout=30)
        if p.returncode != 0:
            log.info("rule traffic: no conntrack labels here: %s", (p.stderr or p.stdout or "").strip()[-200:])
        return p.returncode == 0

    def limits_on(self) -> bool:
        """Ограничение скорости правил (1.24.0) действует: метки соединений есть, а ядро не отказало в «limit»."""
        return self.labels_on() and getattr(self, "_rlim_ok", None) is not False

    def rule_limits(self, st: dict) -> dict[str, tuple[int, float | None, float | None]]:
        """Ограничения скорости правил: {ключ правила (rule_group): (номер j, к клиентам, от клиентов — Мбит/с)}.
        Номер у правила тот же, пока оно с ограничением (_rlim_ids между проходами): метка j остаётся на открытых
        соединениях, и новое правило на освободившемся номере ограничивало бы их чужим пределом. Номер ушедшего правила
        занимается снова не раньше следующего прохода. Больше RULE_LIM_MAX правил — у лишних ограничения нет."""
        if not self.limits_on():
            return {}
        want: list[tuple[str, float | None, float | None]] = []

        def add(key: str, r: dict) -> None:
            d, u = shaping.mbit(r.get("rate_down")), shaping.mbit(r.get("rate_up"))
            if (d or u) and r.get("enabled", True) and r.get("lists"):
                want.append((key, d, u))
        for r in st["routing"]["rules"]:
            if r.get("id"):
                add(r["id"], r)
        for pk in sorted(c["public_key"] for c in self.clients if c.get("ip")):
            cp = st["clients"].get(pk) or {}
            if cp.get("rules_mode") == "custom":
                for r in cp.get("rules") or []:
                    if r.get("id"):
                        add(f"{pk}|{r['id']}", r)
        prev = getattr(self, "_rlim_ids", None)
        if prev is None:
            prev = self._rlim_ids = {}
        busy = set(prev.values())
        ids = {k: prev[k] for k, _, _ in want if k in prev}
        # новые номера — по кругу, с места после последнего выданного: освободившийся номер снова выдаётся не скоро, а
        # открытые соединения ушедшего правила (метки соединения не снимаются) не попадают под чужой предел
        start, lost = getattr(self, "_rlim_next", 0), 0
        out = {}
        for k, d, u in want:
            if k not in ids:
                j = next((x for x in ((start + n) % config.RULE_LIM_MAX for n in range(config.RULE_LIM_MAX))
                          if x not in busy), None)
                if j is None:
                    lost += 1
                    continue
                ids[k] = j
                busy.add(j)
                start = (j + 1) % config.RULE_LIM_MAX
            out[k] = (ids[k], d, u)
        self._rlim_next = start
        if lost and not getattr(self, "_rlim_full", False):
            # больше RULE_LIM_MAX ограничений (свои правила многих клиентов): у лишних ограничения нет — сказать один раз
            self.event("warn", Msg("ev.rlim_full", n=lost, max=config.RULE_LIM_MAX))
        self._rlim_full = bool(lost)
        prev.clear()
        prev.update(ids)
        return out

    def _policies(self, st: dict, labels: bool | None = None) -> tuple[dict, dict]:
        """Общая и личные политики для nftables и sniproxy.py: правила по адресам — с выходом
        после резолва; правила со списками доменов — отдельно (их выход резолвит sniproxy-конфиг).
        labels (по умолчанию — labels_on): у политики номера её правил (slots — у правил по адресам, dslots — по
        доменам; номер — место правила среди включённых правил клиента) для учёта трафика по правилам."""
        dl = self.domain_lists(st)
        if labels is None:
            labels = self.labels_on()
        rl = self.rule_limits(st) if labels else {}
        scoped = any(u.get("pool_access") for u in st["upstreams"])

        def conv(pol: dict, pk: str | None) -> dict:
            ip_rules, dom, dns, slots, dslots, lims, dlims = [], [], [], [], [], [], []
            keep = False          # правило по сайтам с ограничением скорости или лимитом: посредник нужен, чтобы их считать
            for k, r in enumerate(pol["rules"]):
                own = pol.get("own", False)
                out, sticky = self.rule_out(st, r, pk, own, policy=pol)
                eff = self.resolve_client(out, st, pk)
                lim = rl.get(self.rule_group(r, pk, own) if r.get("id") else "", (None,))[0]
                if any(lid in dl for lid in r["lists"]):
                    dom.append(([lid for lid in r["lists"] if lid in dl], eff if scoped else out))
                    dns.append((dom[-1][0], dom[-1][1], list(r.get("dns") or ())))
                    dslots.append(k)
                    dlims.append(lim)
                    keep = keep or r["outbound"] == "auto" or lim is not None or bool(labels and r.get("quota"))
                else:
                    if sticky and isinstance(eff, int):
                        if r["outbound"] == "auto":
                            eff = nftgen.GroupSticky(eff) if pol.get("group") else nftgen.DefaultSticky(eff)
                        elif eff in (getattr(self, "rbal_nums", None) or ()):
                            eff = nftgen.Sticky(eff)
                    ip_rules.append((r["lists"], eff))
                    slots.append(k)
                    lims.append(lim)
            if pol.get("balanced"):
                out, status = self.automatic_out(st, pk, pol)
                default = self.resolve_client(out, st, pk)
                if status == "assigned" and isinstance(default, int):
                    default = nftgen.DefaultSticky(default)
            else:
                default = self.resolve_client(self.default_out(st, pk, pol), st, pk)
            # правила по доменам, которые ведут туда же, куда всё остальное, ничего не меняют —
            # но включили бы перехват всего HTTPS/HTTP клиента посредником. Только если и правила по
            # адресам ведут туда же: домен проверяется раньше них и мог бы увести сайт мимо правила по
            # адресу. Так готовые правила страны на новой установке («всё — напрямую») не включают перехват
            plain = int(default) if isinstance(default, int) else default
            if dom and not keep and all(self.resolve(o, st) == plain for _, o in dom) and \
                    all((int(o) if isinstance(o, int) else o) == plain for _, o in ip_rules):
                dom, dslots, dlims = [], [], []
            # «dns» — все правила по сайтам по порядку со своим DNS (engine/dns.py), только если он у кого-то
            # задан; не выбрасываются вместе с dom выше: правило, ведущее туда же, нужно ради своего DNS
            out = {"rules": ip_rules, "default": default, "domain": dom,
                   "dns": dns if any(x[2] for x in dns) else []}
            if pol.get("group"):
                out["group"] = True
            if labels:
                out["slots"], out["dslots"] = slots, dslots
                if any(x is not None for x in lims + dlims):      # без ограничений ключи политик — прежние
                    out["lims"], out["dlims"] = lims, dlims
            return out

        gp = conv(self.policy_for(st, None), None)
        cps = {}
        for c in self.clients:
            if not c.get("ip"):
                continue
            pol = self.policy_for(st, c["public_key"])
            if scoped or pol["custom"] or pol["balanced"] or pol.get("rbal"):
                cps[c["ip"]] = conv(pol, c["public_key"])
        return gp, cps

    def _group_tcp(self, st: dict, policies: dict) -> dict[str, tuple[int, tuple[int, ...]]]:
        """Рабочие выходы группы для уже открытых TCP-соединений каждого клиента."""
        grouped = [c for c in self.clients if c.get("ip") and policies.get(c["ip"], {}).get("group")]
        if not grouped:
            return {}
        skip = set((st["routing"].get("balance") or {}).get("skip") or ())
        available = [u for u in st["upstreams"] if self._group_exit_available(st, u, skip)]
        pools = {}
        for c in grouped:
            ip = c["ip"]
            selected = policies[ip]["default"]
            allowed = tuple(sorted(u["num"] for u in available if self._pool_allows(st, u, c["public_key"])))
            if selected in allowed:
                pools[ip] = (selected, allowed)
        return pools

    def _up_list(self, st: dict) -> list[dict]:
        ups = []
        for u in st["upstreams"]:
            if u["id"] in self.rt:
                try:
                    pc = self.parsed(u)
                except Exception:  # noqa: BLE001
                    continue
                # QUIC через SOCKS5 — только с галочкой: многие прокси без UDP, и браузер ждал бы
                # QUIC впустую, прежде чем перейти на TCP
                ups.append({"num": u["num"], "snat": pc.address, "mtu": pc.mtu,
                            "no_quic": pc.kind == "socks5" and not u.get("quic")})
                if u.get("pool_access"):
                    ups[-1]["allowed_ips"] = sorted({c["ip"] for c in self.clients if c.get("ip")
                                                    and self._pool_allows(st, u, c["public_key"])})
        return ups

    def build_ruleset(self, t: system.Target, st: dict, sniff_port: int | None = None, quic: bool = False,
                      hold: bool = False) -> str:
        """quic — первые пакеты QUIC клиентов с правилами по доменам в очередь sniproxy.py (если
        ядро это умеет — иначе QUIC у них блокируется, как раньше). hold — как будто ни одного туннеля
        ещё нет (правила «до панели», _save_hold): трафик на выходы — в блок, «напрямую» — напрямую. Правила «до
        панели» — без меток учёта по правилам: их ставит nft самого сервера, а ядро и nft там могут их не знать."""
        labels = self.labels_on() and not hold
        gp, cps = self._policies(st, labels)
        used = {lid for p in [gp, *cps.values()] for l, _ in p["rules"] for lid in l}
        lst = {lid: self._cidrs(lid) for lid in used}
        return nftgen.generate(t.iface, lst, [] if hold else self._up_list(st), gp, cps, sniff_port,
                               frozenset() if hold else self.sticky_nums(st),
                               dom_filter=sniff_port is not None and self.dom_filter_on(st), quic=quic,
                               strict=sniff_port is None and self.strict(st), slots=self._sniff_slots, labels=labels,
                               limits=self.limit_rates(st) if labels else None,
                               fixed_ips={c["ip"] for c in self.clients if c.get("ip")
                                          and st["clients"].get(c["public_key"], {}).get("fixed_exit")},
                               group_tcp=None if hold else self._group_tcp(st, cps),
                               route_cache=not hold and getattr(self, "_route_cache", True),
                               default_balance=self.default_sticky_nums(st) if not hold else set())

    def limit_rates(self, st: dict) -> dict[int, tuple[int, int]]:
        """Ограничения скорости правил для nftgen: {номер j: (к клиентам, от клиентов) байт/с; 0 — без ограничения}."""
        bps = lambda m: int(m * 125_000) if m else 0  # noqa: E731
        return {j: (bps(d), bps(u)) for j, d, u in self.rule_limits(st).values()}

    @staticmethod
    def strict(st: dict) -> bool:
        """«Правила по доменам не работают — блокировать весь трафик их клиентов» (routing.strict)."""
        return bool((st.get("routing") or {}).get("strict"))

    def strict_blocked(self, st: dict, sniff: int | None) -> bool:
        """Блок из-за неработающих правил по доменам сейчас действует: галочка, есть клиенты с
        правилами по доменам, а посредника нет."""
        if sniff is not None or not self.strict(st):
            return False
        gp, cps = self._policies(st)
        return any(p.get("domain") for p in [gp, *cps.values()])

    def dom_filter(self, st: dict) -> bool:
        """Режим «фильтр по DNS» выбран (settings.dom_filter) и DNS на сервере включён."""
        s = st["settings"]
        return bool(s.get("dom_filter")) and bool(s.get("panel_dns"))

    def dom_filter_on(self, st: dict) -> bool:
        """…и DNS на сервере работает: без него набор адресов пуст, и правила по доменам не
        действовали бы совсем — тогда перехват, как без фильтра."""
        return (self.dom_filter(st) and bool(self._dom_key and self._dom_key[2])
                and (self.dns_state or {}).get("state") == "on")

    def quic_wanted(self, sniff: int | None) -> bool:
        """Очередь QUIC в наборе правил: посредник работает и поднял её, а ядро её принимает."""
        if sniff is None or self._quic_nft is False:
            return False
        return config.DRY_RUN or (self.sni_stats().get("quic") == "on")

    # -------------------------------------------------------- ip rule/route
    def _sync_rules(self, t: system.Target, add_only: bool = False) -> None:
        """ip rule и маршруты таблиц выходов — одной командой `ip -batch` (раньше — по два процесса на выход
        каждый проход). Маршруты заново ставятся, когда изменился набор туннелей (новый туннель — новое
        время запуска) или прошло ROUTES_EVERY: исчезнуть сами они могут только вместе с интерфейсом.
        add_only — проход сразу после запуска туннелей, до правил nftables с их метками (метка без своего
        ip rule ушла бы по основной таблице, мимо выхода): только добавить недостающее. Лишнее убирается в
        конце прохода, когда новые правила nftables уже не ставят метку остановленного выхода."""
        want = {r.num: r for r in self.rt.values()}
        key = (t.key, tuple(sorted((n, r.iface, r.started) for n, r in want.items())))
        if add_only and getattr(self, "_rules_ok", None) == key:
            return              # туннели те же, что при прошлой сверке: правила и маршруты уже на месте
        lo, hi = config.RULE_PRIO_BASE + 1, config.RULE_PRIO_BASE + config.MAX_UPSTREAMS
        have = self._ip_rules(t)
        present = set()
        cmds, adds = [], []
        for rule in have:
            prio = rule.get("priority", 0)
            if not lo <= prio <= hi:
                continue
            num = prio - config.RULE_PRIO_BASE
            ok = num in want and str(rule.get("table")) == str(config.TABLE_BASE + num) and \
                int(str(rule.get("fwmark", "0")), 0) == nftgen.mark_for(num)
            if ok and num not in present:
                present.add(num)
            elif not add_only or num in want:
                # add_only не трогает правила остановленных выходов: их метку nftables ещё ставит, и без
                # правила (таблица с unreachable) она ушла бы по основной таблице
                cmds.append(f"rule del priority {prio}")
                if num not in want:
                    cmds.append(f"route flush table {config.TABLE_BASE + num}")
        for num in sorted(want):
            if num not in present:
                adds.append((num, ["rule", "add", "fwmark", hex(nftgen.mark_for(num)), "lookup",
                                   str(config.TABLE_BASE + num), "priority", str(config.RULE_PRIO_BASE + num)]))
        cmds += [" ".join(a) for _, a in adds]
        now = time.time()
        routes = key != getattr(self, "_routes_key", None) or now - getattr(self, "_routes_at", 0) >= ROUTES_EVERY
        if routes:
            for num in sorted(want):
                table = config.TABLE_BASE + num
                # Если туннель исчезнет, останется unreachable — трафик не утечёт мимо
                cmds.append(f"route replace unreachable default metric 4096 table {table}")
                cmds.append(f"route replace default dev {want[num].iface} table {table}")
        if not cmds:
            self._rules_ok = key
            return
        p = t.ns(["ip", "-force", "-batch", "-"], input="\n".join(cmds) + "\n", check=False)
        self._rules_ok = None
        if p.returncode != 0:
            # Что-то не прошло (интерфейс как раз пропал и т. п.). Маршруты — заново на следующем проходе;
            # недостающее правило — отдельной командой, и её ошибка видна, как раньше.
            self._routes_key = None
            if adds:
                got = {r.get("priority", 0) - config.RULE_PRIO_BASE for r in self._ip_rules(t)}
                for num, a in adds:
                    if num not in got:
                        t.ns(["ip", *a])
            return
        if routes:
            self._routes_key, self._routes_at = key, now
        self._rules_ok = key

    @staticmethod
    def _ip_rules(t: system.Target) -> list[dict]:
        p = t.ns(["ip", "-j", "rule", "show"], check=False)
        try:
            return json.loads(p.stdout or "[]")
        except ValueError:
            return []

    def _sysctl(self, t: system.Target) -> None:
        kvs = ["net.ipv4.ip_forward=1", "net.ipv4.conf.all.src_valid_mark=1"]
        if t.kind == "host":
            # На хосте all / default — это проверка обратного пути у всех его интерфейсов (её мог включить
            # администратор): мягкая проверка нужна только интерфейсу сервера и туннелям выходов (им она
            # ставится при запуске). Действует большее из all и своего значения, поэтому своего хватает.
            kvs.append(f"net.ipv4.conf.{t.iface}.rp_filter=2")
        else:
            kvs += ["net.ipv4.conf.all.rp_filter=2", "net.ipv4.conf.default.rp_filter=2"]
        for kv in kvs:
            t.ns(["sysctl", "-qw", kv], check=False)
