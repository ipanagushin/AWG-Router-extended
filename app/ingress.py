"""IP-адреса входа AWG и правила для сервера под awg-quick на хосте."""
from __future__ import annotations

import ipaddress
import re

LABEL = "io.awg-router.ingress-ips"
FILE = "awgr-ingress-{iface}.nft"
_PREFIX = "# awgr ingress: "
DEMO_ADDRESSES = ("203.0.113.5", "198.51.100.20")


def load_ips(value: str) -> tuple[str, ...]:
    """IPv4 из сохранённых правил и меток Docker, в том числе смешанных в старых версиях."""
    return tuple(str(ipaddress.IPv4Address(item)) for item in value.split(",") if item and ":" not in item)


def file_ips(text: str | None) -> tuple[str, ...]:
    first = (text or "").partition("\n")[0]
    return load_ips(first.removeprefix(_PREFIX)) if first.startswith(_PREFIX) else ()


def host_table(iface: str) -> str:
    return "awgr_ingress_" + re.sub(r"[^a-zA-Z0-9_]", "_", iface)


def host_rules(iface: str, ips: tuple[str, ...]) -> str:
    """Заменяет только таблицу входа AWG, одной транзакцией nftables."""
    table = host_table(iface)
    addresses = ", ".join(str(ipaddress.IPv4Address(ip)) for ip in ips)
    out = [_PREFIX + ",".join(ips), f"add table inet {table}", f"delete table inet {table}", f"table inet {table} {{"]
    match = "        meta nfproto ipv4 udp dport $awgr_port"
    if ips:
        # REDIRECT делает вход локальным для приложения, а conntrack возвращает ответ с адреса назначения клиента.
        # AmneziaWG-Go без этого может ответить с основного адреса интерфейса, даже если запрос пришёл на alias.
        out += ["    chain redirect_awg {", "        type nat hook prerouting priority dstnat; policy accept;",
                f"{match} ip daddr {{ {addresses} }} redirect to :$awgr_port", "    }"]
    out += ["    chain input {", "        type filter hook input priority -5; policy accept;",
            "        meta nfproto ipv6 udp dport $awgr_port drop",
            f'        meta nfproto ipv6 iifname "{iface}" reject with icmpv6 type admin-prohibited']
    if ips:
        # Проверяем первоначальный адрес, включая ещё живые записи после изменения списка IP.
        out += [f"{match} ct status dnat ct original ip daddr != {{ {addresses} }} drop",
                f"{match} ct status dnat accept", f"{match} ip daddr != {{ {addresses} }} drop"]
    out += ["    }", "    chain forward {", "        type filter hook forward priority -5; policy accept;",
            f'        meta nfproto ipv6 iifname "{iface}" reject with icmpv6 type admin-prohibited',
            f'        meta nfproto ipv6 oifname "{iface}" drop', "    }", "}"]
    return "\n".join(out) + "\n"
