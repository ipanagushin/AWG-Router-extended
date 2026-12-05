"""Выходы: добавить, изменить, удалить, проверить. Окно выхода меняет и общие правила
(apply_exit_routing)."""
from __future__ import annotations

import time

from .. import (awgconf, checks, group_access, lists)
from ..checks import bad, field
from ..engine import Engine
from ..i18n import Msg
from ..panel import (app, engine, store)
from ..store import Store, new_id
from . import auth, routing

# ---------------------------------------------------------------- upstreams
def apply_exit_routing(st: dict, uid: str, r: dict, name: str) -> tuple[str | None, str | None]:
    """Маршрутизация через выход из его окна: общие правила «списки доменов → выход»
    и «списки сетей → выход» заменяются выбранными; свои домены выхода — его собственный
    список доменов (u["own_list"]); «основной выход». → (список, который нужно обновить;
    список, который нужно удалить)."""
    out = "up:" + uid
    u = Store.upstream(st, uid)
    if not isinstance(r, dict) or not u:
        bad("err.bad_rules")
    pick = lambda key, dom: list(dict.fromkeys(
        lid for lid in (r.get(key) or []) if isinstance(lid, str) and Store.lst(st, lid)
        and (Store.lst(st, lid)["kind"] == "domains") == dom))
    dl, nl = pick("domain_lists", True), pick("net_lists", False)
    text = str(r.get("domains") or "").strip()
    own = u.get("own_list") if Store.lst(st, u.get("own_list") or "") else None
    refresh = drop = None
    if text:
        text = checks.list_fields({"kind": "domains", "source": text, "name": name})["source"]
        if own:
            l = Store.lst(st, own)
            if store.list_text(own) != text or l.get("name") != name:
                l.update(source=text, name=name)
                refresh = own
        else:
            own = new_id("l")
            st["lists"].append({"id": own, "kind": "domains", "source": text, "name": name})
            u["own_list"] = own
            refresh = own
        dl = [own] + [x for x in dl if x != own]
    elif own:
        dl = [x for x in dl if x != own]
        drop = own
    st["routing"]["rules"] = checks.rules(st, merge_exit_rules(st, out, dl, nl, name))
    if r.get("default") is True:
        st["routing"]["default"] = out
    elif r.get("default") is False and st["routing"]["default"] == out:
        st["routing"]["default"] = "direct"
    if drop and not Store.list_refs(st, drop):
        st["lists"] = [x for x in st["lists"] if x["id"] != drop]
        u.pop("own_list", None)
    else:
        drop = None
    return refresh, drop


def merge_exit_rules(st: dict, out: str, dl: list[str], nl: list[str], name: str) -> list[dict]:
    """Общие правила после окна выхода: окно показывает списки ВКЛЮЧЁННЫХ правил на этот выход,
    поэтому меняются только они и только точечно. Снятый список убирается из правила (пустое
    правило — целиком), новый дописывается в первое включённое правило того же вида на этот выход,
    а если такого нет — в новое правило сразу после последнего правила на выход (иначе в начало).
    Поле outbound правила с балансировкой хранит первый выход для совместимости; такое правило окно выхода не меняет."""
    dom = Engine.domain_lists(st)
    want = set(dl) | set(nl)
    rules = [dict(r) for r in st["routing"]["rules"]]
    def single_exit(rule):
        return rule["outbound"] == out and not rule.get("balance")

    def mine(rule):
        return single_exit(rule) and rule.get("enabled", True)

    have = {lid for r in rules if mine(r) for lid in r["lists"]}
    for r in rules:
        if mine(r):
            r["lists"] = [lid for lid in r["lists"] if lid in want]
    keep = [r for r in rules if not (mine(r) and not r["lists"])]
    new_rules = []
    for add in ([x for x in dl if x not in have], [x for x in nl if x not in have]):
        if not add:
            continue
        is_dom = add[0] in dom
        host = next((r for r in keep if mine(r) and (r["lists"][0] in dom) == is_dom), None)
        if host:
            host["lists"] = host["lists"] + add
        else:
            # без подписи: строка правила сама показывает, что ловит правило и куда ведёт
            new_rules.append({"lists": add, "outbound": out, "enabled": True, "comment": ""})
    if new_rules:
        last = max((i for i, r in enumerate(keep) if single_exit(r)), default=-1)
        keep[last + 1:last + 1] = new_rules
    return keep


def _after_exit_routing(lists_changed: tuple) -> None:
    refresh, drop = lists_changed
    if drop:
        lists.delete_cidrs(drop)
    if refresh:
        routing.refresh_now_or_bg(refresh)           # свои сайты выхода со ссылками скачиваются в фоне


def _group_request(req, body, *, editing: bool = False) -> str | None:
    account = auth.request_account(req)
    allowed = {"name", "config", "quota_gb", "rate_down", "rate_up", "quic", "primary", "group_preference"}
    if editing:
        allowed.add("enabled")
    if account and body.keys() - allowed:
        bad("err.forbidden", 403)
    return account


def _group_capacity(u) -> None:
    for key in ("rate_down", "rate_up"):
        if not u.get(key):
            bad("err.exit_capacity_required", field=key)


def _set_primary(st: dict, u: dict, body: dict) -> None:
    if "primary" in body:
        account = st.get("panel_accounts", {}).get(u.get("owner"))
        with field("primary"):
            if account is None or not checks.flag(body["primary"]):
                bad("err.bad_value")
        account["primary_exit"] = u["id"]


def _set_group_preference(u: dict, body: dict) -> None:
    if "group_preference" not in body:
        return
    if not u.get("owner"):
        bad("err.bad_value", field="group_preference")
    preference = checks.group_preference(body["group_preference"])
    if preference == "normal":
        u.pop("group_preference", None)
    else:
        u["group_preference"] = preference


def _set_pool_access(u: dict, body: dict) -> None:
    if "pool_access" in body:
        access = checks.pool_access(body["pool_access"])
        if access == u.get("pool_access"):
            return
        if access is None:
            u.pop("pool_access", None)
        else:
            if access["scope"] == "selected" and u.get("shared_groups"):
                bad("err.exit_unshare_first", 409)
            u["pool_access"] = access
        if u.get("owner"):
            u["share_revision"] = new_id("s")


def exit_sharing_view(u: dict, engine: Engine, *, system: bool) -> dict | None:
    if not u.get("owner"):
        return None
    revision = u.get("share_revision")
    mode = (u.get("pool_access") or {}).get("scope", "shared")
    return {"groups": u.get("shared_groups", []), "revision": revision,
            "pending": bool(revision and engine.applied_exit_shares.get(u["id"]) != revision),
            "can_grant": mode != "selected", **({"mode": mode} if system else {})}


def _sharing_impacts(st: dict, u: dict) -> dict:
    owners = st.get("client_owners", {})
    impacts = {group: {"auto": 0, "block": 0, "last": False} for group in u.get("shared_groups", ())}
    if not impacts:
        return impacts
    for pk, policy in st["clients"].items():
        if policy.get("shared_fixed_exit") == u["id"] and (group := owners.get(pk)) in impacts:
            fallback = "auto" if policy.get("fixed_fallback") == "auto" else "block"
            impacts[group][fallback] += 1
    client_groups = set(owners.values())
    for group, impact in impacts.items():
        impact["last"] = group in client_groups and not group_access.can_create(engine, st, group, excluding=u["id"])
    return impacts


def _sharing_exit(st: dict, req, uid: str) -> dict:
    u = Store.upstream(st, uid)
    if not u or not u.get("owner"):
        bad("err.not_found", 404)
    if (actor := auth.request_account(req)) and actor != u["owner"]:
        bad("err.forbidden", 403)
    return u


@app.get("/api/upstreams/{uid}/sharing", scope="exit")
def get_exit_sharing(req, uid):
    st = store.snapshot()
    u = _sharing_exit(st, req, uid)
    return {**exit_sharing_view(u, engine, system=auth.request_account(req) is None),
            "impacts": _sharing_impacts(st, u)}


@app.put("/api/upstreams/{uid}/sharing", scope="exit")
def edit_exit_sharing(req, uid):
    body = req.json()
    actor = auth.request_account(req)
    group = auth.group_username(body.get("group"))
    enabled = checks.flag(body.get("enabled"))
    if "expected_revision" not in body:
        bad("err.bad_value", field="expected_revision")

    def view(st, u):
        return {**exit_sharing_view(u, engine, system=actor is None), "impacts": _sharing_impacts(st, u)}

    def change(st):
        u = _sharing_exit(st, req, uid)
        if actor:
            auth._active_account(st, actor, req.account_generation)
        if group == u["owner"]:
            bad("err.exit_share_group", field="group")
        groups = set(u.get("shared_groups", ()))
        if enabled == (group in groups):
            return False, u["name"], view(st, u)
        if body["expected_revision"] != u.get("share_revision"):
            bad("err.exit_shares_changed", 409)
        if enabled:
            if group not in st.get("panel_accounts", {}):
                bad("err.exit_share_group", field="group")
            if (u.get("pool_access") or {}).get("scope") == "selected":
                bad("err.exit_share_unavailable" if actor else "err.exit_share_selected", 409)
            groups.add(group)
        else:
            if "expected_impact" in body and body["expected_impact"] != _sharing_impacts(st, u)[group]:
                bad("err.exit_share_impact_changed", 409)
            rates = Store.group_default_rates(st).get(group)
            groups.remove(group)
        u["shared_groups"] = sorted(groups)
        u["share_revision"] = new_id("s")
        if not enabled:
            if rates and (record := st.get("panel_accounts", {}).get(group)):
                record["last_rates"] = rates
            group_access.removed(engine, st, group, time.time(), reason="revoked")
        return True, u["name"], view(st, u)

    with engine.lock:
        changed, name, sharing = store.mutate(change)
    if changed:
        engine.event("info", Msg("ev.exit_shared" if enabled else "ev.exit_unshared", name=name, group=group,
                                 actor=actor or auth.SYSTEM_ACCOUNT))
        engine.trigger()
    return {"ok": True, "sharing": sharing}


@app.post("/api/upstreams", scope="session")
def add_upstream(req):
    body = req.json()
    owner = _group_request(req, body)
    with field("quota_gb"):
        quota = checks.quota_gb(body.get("quota_gb"))
    rates = _exit_rates(body)
    with field("quic"):
        quic = checks.quic(body["quic"]) if "quic" in body else None
    pc = checks.exit_config(body.get("config", ""))
    with field("name"):
        name = checks.name(body.get("name"))

    def fn(st):
        with field("fallback"):
            fb = checks.fallback(st, None, body.get("fallback") or "block")      # по умолчанию — «Блокировать» (2026-11-21)
        with field("quota_action"):
            action = checks.quota_action(st, body.get("quota_action"), None)
        u = {"id": new_id("u"), "name": name, "num": Store.free_num(st), "config": pc.raw,
             "enabled": True, "fallback": fb, "created": time.time(),
             "quota": quota, "quota_action": action}
        u.update({k: v for k, v in rates.items() if v})
        if owner:
            u["owner"] = owner
            _group_capacity(u)
        if quic and pc.kind == "socks5":
            u["quic"] = True
        st["upstreams"].append(u)
        _set_primary(st, u, body)
        _set_group_preference(u, body)
        _set_pool_access(u, body)
        if body.get("make_default") and st["routing"]["default"] in ("direct", "block"):
            st["routing"]["default"] = "up:" + u["id"]
        with field("routing"):
            ch = apply_exit_routing(st, u["id"], body["routing"], name) if body.get("routing") else (None, None)
        return u["id"], ch
    uid, ch = store.mutate(fn)
    _after_exit_routing(ch)
    engine.trigger()
    return {"id": uid}


def _managed_exit(st: dict, uid: str, account: str | None) -> dict:
    u = Store.upstream(st, uid)
    if not u:
        bad("err.not_found", 404)
    if account and account not in Store.full_exit_groups(u):
        bad("err.forbidden", 403)
    return u


@app.get("/api/upstreams/{uid}/config", scope="manage-exit")
def get_upstream_config(req, uid):
    account = auth.request_account(req)
    return {"config": store.peek(lambda st: _managed_exit(st, uid, account)["config"])}


def _exit_rates(body: dict) -> dict:
    """Ограничения скорости выхода — каждое со своим полем формы."""
    out = {}
    for k in ("rate_down", "rate_up"):
        with field(k):
            out.update(checks.rates({k: body[k]}) if k in body else {})
    return out


@app.put("/api/upstreams/{uid}", scope="manage-exit")
def edit_upstream(req, uid):
    body = req.json()
    account = _group_request(req, body, editing=True)
    quota = None
    if "quota_gb" in body:
        with field("quota_gb"):
            quota = checks.quota_gb(body.get("quota_gb"))
    rates = _exit_rates(body)
    with field("quic"):
        quic = checks.quic(body["quic"]) if "quic" in body else None

    def fn(st):
        u = _managed_exit(st, uid, account)
        if account and account != u.get("owner") and "primary" in body:
            bad("err.forbidden", 403)
        _set_primary(st, u, body)
        _set_group_preference(u, body)
        _set_pool_access(u, body)
        if "name" in body:
            with field("name"):
                u["name"] = checks.name(body["name"])
            own = Store.lst(st, u.get("own_list") or "")
            if own:
                own["name"] = u["name"]          # свой список сайтов выхода называется как выход
        if "enabled" in body:
            u["enabled"] = checks.flag(body["enabled"])
        if "fallback" in body:
            with field("fallback"):
                u["fallback"] = checks.fallback(st, uid, body["fallback"])
        if body.get("config"):
            pc = checks.exit_config(body["config"])
            # тип выхода не меняется: у AWG и SOCKS5 разные туннели, проверки и поля — это новый выход
            try:
                old_kind = engine.parsed(u).kind
            except awgconf.ConfigError:
                old_kind = None
            if old_kind and pc.kind != old_kind:
                bad("err.exit_kind_change", field="config")
            if pc.raw != u["config"]:
                u["config"] = pc.raw
                u.pop("verified", None)
        if "quota_gb" in body:
            with field("quota_action"):
                action = checks.quota_action(st, "notify" if u.get("owner") else body.get("quota_action"), uid)
            if quota != u.get("quota") or action != (engine.quota_target(u) or "notify"):
                u["quota_hit"] = u["quota_warned"] = None   # события квоты — заново
            u["quota"], u["quota_action"] = quota, action
        for k, v in rates.items():
            if v:
                u[k] = v
            else:
                u.pop(k, None)
        if u.get("owner") and ("quota_gb" in body or rates):
            _group_capacity(u)
        if quic is not None:
            try:
                socks = engine.parsed(u).kind == "socks5"
            except awgconf.ConfigError:
                socks = False
            if quic and socks:
                u["quic"] = True
            else:
                u.pop("quic", None)
        if body.get("routing"):
            with field("routing"):
                return apply_exit_routing(st, uid, body["routing"], u["name"])
        return None, None
    _after_exit_routing(store.mutate(fn))
    engine.trigger()
    return {"ok": True}


def _delete_exit_refs(st, u, owner):
    uid = u["id"]
    refs = Store.outbound_refs(st, "up:" + uid)
    pins = sorted(pk for pk, c in st["clients"].items() if Store.fixed_exit(c) == uid)
    if owner and (owner != u.get("owner") or refs or u.get("own_list")
                  or any(st.get("client_owners", {}).get(pk) != owner for pk in pins)):
        bad("err.exit_delete_system", 403)
    return refs, pins


def _pin_replacement(st, old, candidate, pins) -> bool:
    owners = st.get("client_owners", {})
    return (candidate["id"] != old["id"] and candidate.get("owner") == old.get("owner")
            and all(Store.pool_allows(candidate, pk, owners.get(pk))
                    and (not st["clients"][pk].get("shared_fixed_exit")
                         or owners.get(pk) in Store.full_exit_groups(candidate)) for pk in pins))


@app.get("/api/upstreams/{uid}/delete-info", scope="exit")
def get_exit_delete_info(req, uid):
    st = store.snapshot()
    u = Store.upstream(st, uid)
    if not u:
        bad("err.not_found", 404)
    refs, pins = _delete_exit_refs(st, u, auth.request_account(req))
    names = {c["public_key"]: c.get("name") or c.get("ip") for c in engine.clients}
    return {"refs": refs, "pins": [{"key": pk, "name": names.get(pk) or st["clients"][pk].get("name") or pk[:8]} for pk in pins],
            "shared_count": len(u.get("shared_groups", ())), "share_revision": u.get("share_revision"),
            "pin_choices": [{"id": x["id"], "name": x["name"]} for x in st["upstreams"]
                            if pins and _pin_replacement(st, u, x, pins)]}


@app.delete("/api/upstreams/{uid}", scope="exit")
def del_upstream(req, uid):
    """Удаление выхода с явной заменой ссылок в правилах и закреплений клиентов."""
    body = req.json() if req else {}
    repl = body.get("replace")
    owner = auth.request_account(req)

    def fn(st):
        u = Store.upstream(st, uid)
        if not u:
            bad("err.not_found", 404)
        target = "up:" + uid
        refs, pins = _delete_exit_refs(st, u, owner)
        if owner and repl is not None:
            bad("err.forbidden", 403)
        if "expected_share_revision" in body and body["expected_share_revision"] != u.get("share_revision"):
            bad("err.exit_shares_changed", 409)
        if "expected_pins" in body and body["expected_pins"] != pins:
            bad("err.exit_pins_changed", 409)
        if pins and "replace_fixed" not in body:
            bad("err.exit_in_use_pins", 409)
        fixed = body.get("replace_fixed")
        if pins and fixed is not None:
            replacement = Store.upstream(st, fixed) if isinstance(fixed, str) else None
            if not replacement or not _pin_replacement(st, u, replacement, pins):
                bad("err.bad_value", field="fixed_exit")
        if refs and repl is None:
            bad(Msg("err.upstream_in_use", refs=refs[:6]))
        if repl is not None:
            new = checks.outbound(st, repl)
            if new == target:
                bad("err.bad_outbound")
            Store.replace_outbound(st, target, new, u.get("fallback"))
        shared_groups = Store.full_exit_groups(u) - {u.get("owner")}
        shared_rates = Store.group_default_rates(st) if shared_groups else {}
        for pk in pins:
            if fixed is None:
                st["clients"][pk].pop("fixed_exit")
                st["clients"][pk].pop("fixed_fallback", None)
                st["clients"][pk].pop("shared_fixed_exit", None)
            else:
                st["clients"][pk].update(Store.pin_fields(fixed, bool(st["clients"][pk].get("shared_fixed_exit"))))
        st["upstreams"] = [x for x in st["upstreams"] if x["id"] != uid]
        if (account := st.get("panel_accounts", {}).get(u.get("owner"))) is not None:
            if not any(x.get("owner") == u["owner"] for x in st["upstreams"]):
                account["last_rates"] = {k: u[k] for k in ("rate_down", "rate_up") if u.get(k)}
            if account.get("primary_exit") == uid:
                account.pop("primary_exit")
            group_access.removed(engine, st, u["owner"], time.time())
        for name in shared_groups & st.get("panel_accounts", {}).keys():
            if name in shared_rates:
                st["panel_accounts"][name]["last_rates"] = shared_rates[name]
            group_access.removed(engine, st, name, time.time())
        bal = st["routing"].get("balance")
        if bal and uid in (bal.get("skip") or []):
            bal["skip"] = [x for x in bal["skip"] if x != uid]
        own = u.get("own_list")
        if own:
            # свои сайты выхода уходят вместе с ним, а не на замену: список назван по выходу и
            # заполнялся в его окне. Правило, где остался только он, удаляется целиком
            def strip(rules):
                out = []
                for r in rules or []:
                    if own in (r.get("lists") or []):
                        r = {**r, "lists": [x for x in r["lists"] if x != own]}
                        if not r["lists"]:
                            continue
                    out.append(r)
                return out
            st["routing"]["rules"] = strip(st["routing"]["rules"])
            for c in st["clients"].values():
                if c.get("rules"):
                    c["rules"] = strip(c["rules"])
        if own and Store.lst(st, own) and not Store.list_refs(st, own):
            st["lists"] = [x for x in st["lists"] if x["id"] != own]
            return own
        return None
    with engine.lock:
        own = store.mutate(fn)
    if own:
        lists.delete_cidrs(own)
    engine.traffic.forget_out(uid)
    engine.trigger()
    return {"ok": True}


@app.post("/api/probe")
def probe(req):
    body = req.json()
    st = store.snapshot()
    out = checks.outbound(st, body.get("outbound"))
    try:
        return engine.probe(out)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
