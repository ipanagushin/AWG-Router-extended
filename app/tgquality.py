"""Отображение уже измеренного качества в обоих меню Telegram."""
from __future__ import annotations

import html

from . import uitext
from .i18n import Msg

AVAILABLE = ("available", "slow", "lossy")
ICONS = {"available": "🟢", "loaded": "🔵", "node_loaded": "🔵", "udp_unknown": "🟡",
         "slow": "🟡", "lossy": "🟡", "unavailable": "🔴", "transport_down": "🔴",
         "checking": "⚪", "monitor_unavailable": "⚪", "disabled": "⚪", "quota": "📦"}


def summary(status, health):
    condition = health.get("condition")
    if health.get("group_probe_stale") and status in AVAILABLE:
        status, condition = "available", "checking"
    return {"status": status, "condition": condition, "latency": health.get("group_latency_ms")}


def counts(rows):
    up = disabled = pending = 0
    for row in rows:
        status = row["status"]
        if not row.get("enabled", True) or status == "disabled":
            disabled += 1
        elif status in AVAILABLE:
            up += 1
        elif status in ("checking", "monitor_unavailable"):
            pending += 1
    return {"up": up, "total": len(rows), "disabled": disabled, "pending": pending}


def display(status, condition=None):
    """Уточнение успешной проверки не меняет доступность маршрута."""
    if status in ("available", "stable"):
        return condition or "available"
    return "unavailable" if status == "unreachable" else status


def label(lang, key, **params):
    return uitext.text(lang, Msg(key, **params))


def description(lang, state, latency=None):
    if state == "disabled":
        return label(lang, "gj.reason_exit_disabled")
    if state in ("monitor_unavailable", "transport_down"):
        return label(lang, "quality." + state)
    text = label(lang, "pool." + state)
    if latency is not None and state not in ("checking", "unavailable"):
        text += " · " + label(lang, "probe.ms", n=round(latency))
    return text


def button(lang, name, marker, state, latency):
    detail = ""
    if state == "available" and latency is not None:
        detail = label(lang, "probe.ms", n=round(latency))
    elif state not in ("available", "disabled", "quota"):
        detail = description(lang, state)
    suffix = " · " + detail if detail else ""
    limit = max(12, min(34, 48 - len(marker) - len(suffix)))
    if len(name) > limit:
        name = name[:limit - 1] + "…"
    return f"{ICONS[state]} {name}{marker}{suffix}"


def probe_tone(card, protocol):
    """Одинаковая оценка отдельного протокола для PNG и текста, как в qualityChecks."""
    probes = card["probes"]
    pair = probes.get(protocol)
    if not pair or not pair[1]:
        return "idle"
    received, sent = pair
    if received == sent:
        return "warn" if protocol == "TLS" and card.get("slow") else "ok"
    tls = probes.get("TLS")
    if received or protocol == "ICMP" or (protocol == "UDP" and tls and tls[0] == tls[1] > 0):
        return "warn"
    return "bad"


def readings(data):
    timeline = []
    for slot in data["timeline"]:
        checks, aggregate = slot.get("checks", (0,) * 3), slot.get("aggregated", (0,) * 3)
        severity = max((i for i, (n, m) in enumerate(zip(checks, aggregate), 1) if n or m), default=0)
        timeline.append(severity)
    probes = {}
    if data["status"] not in ("disabled", "monitor_unavailable"):
        probe = data.get("probe") or {}
        icmp = (data.get("icmp_probe") or probe).get("endpoint")
        udp = [sum(counts) for counts in zip(*(pair for pair in probe.get("udp") or [] if pair))]
        probes = {"ICMP": icmp, "TLS": probe.get("tls"), "UDP": udp if data["udp_enabled"] else None}
    return {"probes": probes, "udp_enabled": data["udp_enabled"], "timeline": timeline,
            "slow": "latency" in data.get("issues", ())}


def probe_lines(lang, card, latency):
    icons = {"idle": "⚪", "ok": "🟢", "warn": "🟡", "bad": "🔴"}
    for protocol, pair in card["probes"].items():
        tone = probe_tone(card, protocol)
        if protocol == "UDP" and not card["udp_enabled"]:
            yield "⚪ " + html.escape(label(lang, "quality.udp_off"))
            continue
        value = label(lang, "quality.no_sample") if tone == "idle" else f"{pair[0]}/{pair[1]}"
        if protocol == "TLS" and latency is not None and tone != "idle":
            value += " · " + label(lang, "probe.ms", n=round(latency))
        yield f"{icons[tone]} {protocol} · {html.escape(value)}"
