"""Сквозная проверка схемы маршрутизации в сетевых пространствах (нужен root, nft, pyroute2).

   cli ──(awg0)── amz ──(eth0)── inet      «интернет напрямую»  → отвечает DIRECT
                   └──(awgr1)── up1        «выходной сервер»     → отвечает UP1

В amz применяются ровно те правила nftables, ip rule и маршруты, что создаёт панель.
Туннель AWG заменён veth — для маршрутизации разницы нет.
Запуск: PYTHONPATH=<pyroute2>:. python3 tests/netns_e2e.py
"""
import copy
import http.client
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

from pyroute2 import IPRoute, NetNS, netns

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import balance, config, nftgen, web  # noqa: E402
from app.engine.diag import DiagMixin  # noqa: E402
from app.engine.routes import RoutesMixin  # noqa: E402
from app.store import DEFAULT_STATE, Store  # noqa: E402

NS = ["cli", "amz", "inet", "up1", "up2"]
TARGETS = {"foreign": "8.8.8.8", "russian": "77.88.55.242", "metadata": "169.254.169.254",
           "exception": "155.212.173.99"}
SERVER = r"""
import socket,sys
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("0.0.0.0",80)); s.listen(16)
while True:
    c,a=s.accept(); c.sendall((sys.argv[1]+" from "+a[0]).encode()); c.close()
"""
CLIENT = r"""
import socket,sys
s=socket.socket(); s.settimeout(2)
if len(sys.argv) > 2: s.bind((sys.argv[2], 0))
try:
    s.connect((sys.argv[1],80)); print(s.recv(100).decode())
except OSError as e: print("FAIL", type(e).__name__, e.errno)
"""
STREAM_SERVER = """
import socket
with socket.create_server(('0.0.0.0', 8080), reuse_port=False) as listener:
    print('ready', flush=True)
    peer, _ = listener.accept()
    with peer:
        while data := peer.recv(1):
            peer.sendall(data)
"""
STREAM_CLIENT = """
import socket, sys
with socket.create_connection((sys.argv[1], 8080), timeout=1, source_address=('10.8.1.2', 0)) as conn:
    while sys.stdin.buffer.read(1):
        try:
            conn.sendall(b'x')
            print('ok' if conn.recv(1) == b'x' else 'blocked', flush=True)
        except OSError:
            print('blocked', flush=True)
"""
UDP_SERVER = """
import socket, sys
with socket.socket(type=socket.SOCK_DGRAM) as sock:
    sock.bind((sys.argv[1], 9987))
    print("ready", flush=True)
    while True:
        _, peer = sock.recvfrom(1024)
        sock.sendto(sys.argv[2].encode(), peer)
"""
UDP_CLIENT = """
import socket, sys
with socket.socket(type=socket.SOCK_DGRAM) as sock:
    sock.settimeout(2)
    sock.sendto(b"test", (sys.argv[1], 9987))
    print(sock.recv(100).decode())
"""


@contextmanager
def stream_peer(ns, script, *args):
    with subprocess.Popen(["nsenter", f"--net=/var/run/netns/{ns}", "--", sys.executable, "-c", script, *args],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()


def stream_reply(proc):
    ready, _, _ = select.select([proc.stdout], [], [], 4)
    return proc.stdout.readline().strip() if ready else b""


def sh(ns, *cmd, **kw):
    return subprocess.run(["nsenter", f"--net=/var/run/netns/{ns}", "--", *cmd],
                          capture_output=True, text=True, **kw)


def sysctl(ns, key, val):
    sh(ns, "sh", "-c", f"echo {val} > /proc/sys/{key.replace('.', '/')}")


def setup():
    for n in NS:
        if n in netns.listnetns():
            netns.remove(n)
        netns.create(n)
    with IPRoute() as ip:
        # временные имена (в корневом пространстве eth0 уже есть), затем переименование
        for a, b in (("c0", "awg0"), ("eth0", "i0"), ("awgr1", "u0"), ("awgr2", "u2")):
            ip.link("add", ifname="t_" + a, kind="veth", peer="t_" + b)
        moves = {"c0": "cli", "awg0": "amz", "eth0": "amz", "i0": "inet",
                 "awgr1": "amz", "u0": "up1", "awgr2": "amz", "u2": "up2"}
        for ifn, ns in moves.items():
            ip.link("set", index=ip.link_lookup(ifname="t_" + ifn)[0], net_ns_fd=ns)
    for ifn, ns in moves.items():
        with NetNS(ns) as nip:
            nip.link("set", index=nip.link_lookup(ifname="t_" + ifn)[0], ifname=ifn)

    def conf(ns, addrs, routes=()):
        with NetNS(ns) as ip:
            for ifn in ["lo"] + [x[0] for x in addrs]:
                ip.link("set", index=ip.link_lookup(ifname=ifn)[0], state="up")
            for ifn, a, p in addrs:
                if a:
                    ip.addr("add", index=ip.link_lookup(ifname=ifn)[0], address=a, prefixlen=p)
            for r in routes:
                ip.route("add", **r)

    conf("cli", [("c0", "10.8.1.2", 24)], [dict(dst="0.0.0.0/0", gateway="10.8.1.1")])
    with NetNS("cli") as ip:  # второй клиент с тем же адресом, что у нас на выходном сервере
        ip.addr("add", index=ip.link_lookup(ifname="c0")[0], address="10.8.1.3", prefixlen=24)
    conf("amz", [("awg0", "10.8.1.1", 24), ("eth0", "172.20.0.2", 24),
                 ("awgr1", "169.254.200.1", 32), ("awgr2", "169.254.200.2", 32)],
         [dict(dst="0.0.0.0/0", gateway="172.20.0.1")])
    for ns, ifn in (("inet", "i0"), ("up1", "u0"), ("up2", "u2")):
        addrs = [(ifn, "172.20.0.1", 24)] if ns == "inet" else [(ifn, None, 0)]
        conf(ns, addrs)
        with NetNS(ns) as ip:
            lo = ip.link_lookup(ifname="lo")[0]
            for t in TARGETS.values():
                ip.addr("add", index=lo, address=t, prefixlen=32)
    with NetNS("up1") as ip:
        u0 = ip.link_lookup(ifname="u0")[0]
        ip.route("add", dst="10.8.1.3/32", oif=u0)  # адрес «нашего клиента» на выходном сервере
        # Обратный путь к адресу туннеля в amz. Настоящему туннелю AWG он не нужен (там нет ARP), а veth,
        # которым туннель здесь заменён, нужен: без него up1 не отвечал на ARP от 169.254.200.1 (так было
        # на машинах GitHub, ядро 7.0), и пакеты в выход падали с «host unreachable».
        ip.route("add", dst="169.254.200.1/32", oif=u0)
        with NetNS("amz") as ip2:
            mac = ip2.get_links(ip2.link_lookup(ifname="awgr1")[0])[0].get_attr("IFLA_ADDRESS")
        ip.neigh("add", dst="10.8.1.3", lladdr=mac, ifindex=u0, state=0x80)
    with NetNS("up2") as ip:
        ip.route("add", dst="169.254.200.2/32", oif=ip.link_lookup(ifname="u2")[0])
    sysctl("amz", "net.ipv4.ip_forward", 1)
    # как у Docker по умолчанию — строгая проверка источника; панель переключает на «loose»
    for k in ("all", "awgr1", "eth0", "awg0"):
        sysctl("amz", f"net.ipv4.conf.{k}.rp_filter", 1)
    # имитация iptables Amnezia: MASQUERADE клиентов через eth0
    nft("amz", "table ip amnezia {\n chain c_post {\n  type nat hook postrouting priority 100;\n"
               "  oifname \"eth0\" ip saddr 10.8.1.0/24 masquerade\n }\n}\n")
    procs = []
    for ns, name in (("inet", "DIRECT"), ("up1", "UP1"), ("up2", "UP2")):
        procs.append(subprocess.Popen(["nsenter", f"--net=/var/run/netns/{ns}", "--",
                                       sys.executable, "-c", SERVER, name]))
    time.sleep(0.5)
    return procs


def nft(ns, text):
    with tempfile.NamedTemporaryFile("w", suffix=".nft", delete=False) as f:
        f.write(text)
    p = sh(ns, "nft", "-f", f.name)
    assert p.returncode == 0, p.stderr


def panel_apply(global_policy, clients, upstream_alive=True, labels=False, balance=frozenset()):
    """То, что делает engine.reconcile() внутри контейнера Amnezia. labels — учёт трафика по правилам (1.24.0)."""
    for k in ("all", "default", "awgr1"):
        sysctl("amz", f"net.ipv4.conf.{k}.rp_filter", 2)
    ups = [{"num": 1, "snat": "10.8.1.3", "mtu": 1280}] if upstream_alive else []
    lists = {"ru": ["77.88.0.0/18", "5.3.0.0/16"], "extra": ["5.3.0.0/17", "8.8.8.8/32"]}
    nft("amz", nftgen.generate("awg0", lists, ups,
                               global_policy, clients, balance, labels=labels))
    exit_route(1, upstream_alive)


def exit_route(num, upstream_alive=True):
    iface = f"awgr{num}"
    sysctl("amz", f"net.ipv4.conf.{iface}.rp_filter", 2)
    with NetNS("amz") as ip:
        table = config.TABLE_BASE + num
        if not ip.get_rules(priority=config.RULE_PRIO_BASE + num):
            ip.rule("add", fwmark=nftgen.mark_for(num), table=table, priority=config.RULE_PRIO_BASE + num)
        ip.route("replace", dst="0.0.0.0/0", type="unreachable", table=table, priority=4096)
        idx = ip.link_lookup(ifname=iface)
        if idx:
            try:
                ip.route("replace", dst="0.0.0.0/0", oif=idx[0], table=table)
            except Exception as e:  # интерфейс лежит — панель тоже игнорирует (check=False)
                if upstream_alive:  # а когда выход жив, это ошибка самого теста: не прятать её
                    raise RuntimeError(f"route to {iface} in table {table}: {e!r}") from e


def acct():
    """Счётчики таблицы учёта трафика по выходам в amz."""
    p = sh("amz", "nft", "-j", "list", "table", "ip", nftgen.ACCT_TABLE)
    assert p.returncode == 0, p.stderr
    return nftgen.parse_acct(json.loads(p.stdout), "awg0")


def racct():
    """Счётчики таблицы учёта трафика по правилам в amz (1.24.0)."""
    p = sh("amz", "nft", "-j", "list", "table", "ip", nftgen.RACCT_TABLE)
    assert p.returncode == 0, p.stderr
    return nftgen.parse_racct(json.loads(p.stdout), "awg0")


def check(label, ok):
    print(f"{'OK ' if ok else 'BAD'} {label}")
    return ok


def probe(target, src="10.8.1.2"):
    return sh("cli", sys.executable, "-c", CLIENT, TARGETS[target], src, timeout=10).stdout.strip()


def expect(label, target, want, src="10.8.1.2"):
    got = probe(target, src)
    ok = got.startswith(want)
    print(f"{'OK ' if ok else 'BAD'} {label:58} {target:8} → {got}")
    return ok


def panel_ipv4_only():
    """Привязка к 0.0.0.0 принимает IPv4 и не открывает порт на IPv6."""
    app = web.App()

    @app.get("/ping")
    def ping(req):
        return {"ip": req.client_ip}

    srv = app.serve("0.0.0.0", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    port = srv.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", "/ping")
        ipv4 = json.loads(connection.getresponse().read())["ip"]
        try:
            with socket.create_connection(("::1", port), timeout=2):
                ipv6_open = True
        except OSError:
            ipv6_open = False
        return [check("панель слушает IPv4", srv.address_family == socket.AF_INET),
                check(f"панель по IPv4: {ipv4}", ipv4 == "127.0.0.1"),
                check("порт панели закрыт на IPv6", not ipv6_open)]
    finally:
        connection.close()
        srv.shutdown()
        srv.server_close()


def shared_exit_routes():
    with NetNS("cli") as ip:
        for addr in ("10.8.1.4", "10.8.1.5"):
            ip.addr("add", index=ip.link_lookup(ifname="c0")[0], address=addr, prefixlen=24)
    rt = RoutesMixin()
    rt.balancer, rt.group_balancer = balance.Balancer(), balance.GroupBalancer()
    rt.bal_nums, rt.rbal_nums, rt._sniff_slots = set(), set(), {}
    rt.over_quota = lambda _: False
    rt.labels_on = lambda: False
    rt.parsed = lambda _: SimpleNamespace(address="10.8.1.3", mtu=1280, kind="awg")
    rt.rt = {"u1": object()}
    rt.health = {"u1": {"healthy": True}}
    rt.clients = [{"public_key": group, "ip": ip} for group, ip in
                  (("anna", "10.8.1.4"), ("boris", "10.8.1.2"), ("vera", "10.8.1.5"))]
    st = copy.deepcopy(DEFAULT_STATE)
    u = {"id": "u1", "num": 1, "name": "Shared", "owner": "anna", "verified": True, "shared_groups": ["boris"]}
    st["upstreams"] = [u]
    st["client_owners"] = {peer["public_key"]: peer["public_key"] for peer in rt.clients}
    st["clients"] = {"boris": {**Store.pin_fields("u1", shared=True), "fixed_fallback": "block"}}

    def apply():
        rt._assign_groups(st)
        nft("amz", rt.build_ruleset(SimpleNamespace(iface="awg0"), st))

    apply()
    checks = [expect("предоставленный выход доступен закреплённому клиенту", "foreign", "UP1"),
              expect("публичный выход доступен через пул", "foreign", "UP1", src="10.8.1.5")]
    u["pool_access"] = {"scope": "owner", "clients": []}
    apply()
    checks += [expect("закрытие пула сохраняет доступ получателя", "foreign", "UP1"),
               expect("закрытие пула убирает маршрут гостя", "foreign", "FAIL", src="10.8.1.5")]
    u["shared_groups"].clear()
    st["clients"]["boris"]["fixed_fallback"] = "auto"
    apply()
    checks += [expect("отзыв закрытого выхода убирает маршрут получателя", "foreign", "FAIL"),
               expect("отзыв сохраняет выход владельца", "foreign", "UP1", src="10.8.1.4")]
    u.pop("pool_access")
    st["clients"]["boris"]["fixed_fallback"] = "block"
    apply()
    checks += [expect("отозванное закрепление блокирует трафик при публичном выходе", "foreign", "FAIL")]
    u["shared_groups"].append("boris")
    apply()
    with stream_peer("up1", STREAM_SERVER) as server:
        assert stream_reply(server) == b"ready", "stream server did not start"
        with stream_peer("cli", STREAM_CLIENT, TARGETS["foreign"]) as client:
            client.stdin.write(b"x")
            client.stdin.flush()
            checks += [check("закреплённый клиент открыл TCP-соединение", stream_reply(client) == b"ok")]
            u["shared_groups"].clear()
            apply()
            client.stdin.write(b"x")
            client.stdin.flush()
            checks += [check("отзыв останавливает уже открытое TCP-соединение", stream_reply(client) == b"blocked")]
    st["clients"]["boris"]["fixed_fallback"] = "auto"
    apply()
    return checks + [expect("автовыбор после отзыва использует публичный пул", "foreign", "UP1")]


def automatic_rule_routes():
    class Engine(RoutesMixin, DiagMixin):
        pass

    rt = Engine()
    rt.balancer, rt.group_balancer = balance.Balancer(), balance.GroupBalancer()
    rt._sniff_slots = {}
    rt.over_quota = lambda _: False
    rt.event = lambda *_: None
    rt.traffic = SimpleNamespace(take_recent_rules=lambda: {})
    rt.parsed = lambda u: SimpleNamespace(address=f"169.254.200.{u['num']}", mtu=1280, kind="awg")
    rt.rt = {"u1": object(), "u2": object()}
    rt.health = {uid: {"healthy": True, "state": "up"} for uid in rt.rt}
    rt.clients = [{"public_key": "boris", "ip": "10.8.1.2"}]
    rt.sni_state = None
    ip = TARGETS["exception"]
    prefixes = {"exception": [ip + "/32"], "ru": ["155.212.0.0/16", "77.88.0.0/18"]}
    rt._cidrs = prefixes.get
    rt.matcher = SimpleNamespace(contains=lambda lid, addr: prefixes[lid][0]
                                 if addr == ip or lid == "ru" and addr == TARGETS["russian"] else None)
    st = copy.deepcopy(DEFAULT_STATE)
    rt.store = SimpleNamespace(snapshot=lambda: st)
    st["upstreams"] = [{"id": uid, "name": uid.upper(), "num": n} for n, uid in enumerate(rt.rt, 1)]
    st["routing"].update(default="direct", balance={"on": True, "skip": []}, rules=[
        {"id": "r_auto", "lists": ["exception"], "outbound": "auto"},
        {"id": "r_block", "lists": ["ru"], "outbound": "block"},
    ])
    exit_route(1)
    exit_route(2)

    def apply(scope, uid):
        rt._manual_exit_moves = {"boris": (scope, uid)} if uid else {}
        rt._balance(st)
        nft("amz", rt.build_ruleset(SimpleNamespace(iface="awg0"), st))

    def trace(status, effective):
        result = rt.trace("boris", ip)
        return (result["rule"], result["steps"][-1].key, result["effective"]) == ("r_auto", status, effective)

    checks = []
    with stream_peer("up1", UDP_SERVER, ip, "UP1") as udp1, stream_peer("up2", UDP_SERVER, ip, "UP2") as udp2:
        assert stream_reply(udp1) == stream_reply(udp2) == b"ready"
        for scope in ("default", "group"):
            if scope == "group":
                st["client_owners"] = {"boris": "boris"}
                st["upstreams"][0].update(owner="anna", verified=True, shared_groups=["boris"],
                                          pool_access={"scope": "owner", "clients": []})
                st["upstreams"][1].update(owner="boris", verified=True)
            apply(scope, "u1")
            checks += [
                check(f"{scope}: проверка правила и штатный маршрут совпадают",
                      trace("tr.auto_assigned", 1) and rt.default_out(st, "boris") == "up:u1"),
                expect(f"{scope}: исключение выше блокировки", "exception", "UP1"),
                expect(f"{scope}: нижнее правило блокирует другой адрес", "russian", "FAIL"),
                check(f"{scope}: UDP 9987 через UP1",
                      sh("cli", sys.executable, "-c", UDP_CLIENT, ip, timeout=5).stdout.strip() == "UP1"),
            ]
            with stream_peer("up1", STREAM_SERVER) as server:
                assert stream_reply(server) == b"ready"
                with stream_peer("cli", STREAM_CLIENT, ip) as client:
                    client.stdin.write(b"x")
                    client.stdin.flush()
                    checks.append(check(f"{scope}: открыта TCP-сессия через UP1", stream_reply(client) == b"ok"))
                    apply(scope, "u2")
                    client.stdin.write(b"x")
                    client.stdin.flush()
                    checks += [
                        check(f"{scope}: TCP-сессия осталась на UP1", stream_reply(client) == b"ok"),
                        expect(f"{scope}: новое TCP-соединение через UP2", "exception", "UP2"),
                        check(f"{scope}: проверка маршрута показывает UP2", trace("tr.auto_assigned", 2)),
                        check(f"{scope}: новый UDP 9987 через UP2",
                              sh("cli", sys.executable, "-c", UDP_CLIENT, ip, timeout=5).stdout.strip() == "UP2"),
                    ]
    st["upstreams"][0]["shared_groups"].clear()
    st["routing"]["balance"]["skip"] = ["u2"]
    apply("group", None)
    checks += [
        check("группа: отзыв доступа и исключение оставляют штатный резерв", trace("tr.auto_fallback", "block")),
        expect("группа: недоступные выходы не используются", "exception", "FAIL"),
    ]
    st["client_owners"].clear()
    st["routing"]["balance"]["skip"] = ["u1", "u2"]
    apply("default", None)
    checks += [
        check("общая балансировка: проверка маршрута показывает штатный резерв", trace("tr.auto_fallback", "direct")),
        expect("общая балансировка: правило использует резерв", "exception", "DIRECT"),
    ]
    st["routing"]["balance"]["on"] = False
    apply("default", None)
    return checks + [
        check("отключена балансировка: проверка маршрута объясняет блокировку", trace("tr.auto_disabled", "block")),
        expect("отключена балансировка: правило блокирует", "exception", "FAIL"),
    ]


def main():
    results = panel_ipv4_only()
    procs = setup()
    try:
        # таблица учёта стоит с самого начала: все проверки маршрутов ниже идут с ней
        nft("amz", nftgen.acct_ruleset("awg0"))
        g = {"rules": [(["ru"], "direct")], "default": 1}
        panel_apply(g, {})
        results += [expect("глобально: всё через выход, RU напрямую", "foreign", "UP1 from 10.8.1.3"),
                    expect("глобально: всё через выход, RU напрямую", "russian", "DIRECT from 172.20.0.2"),
                    # служебный адрес облака есть «в интернете» (inet), но клиенту закрыт
                    expect("служебный адрес облака 169.254.169.254 закрыт", "metadata", "FAIL")]
        panel_apply({"rules": [], "default": "direct"}, {})
        results += [expect("всё напрямую: служебный адрес облака всё равно закрыт", "metadata", "FAIL"),
                    expect("всё напрямую: остальное открыто", "foreign", "DIRECT")]
        panel_apply(g, {})
        panel_apply(g, {"10.8.1.3": {"rules": [], "default": "direct"}})
        results += [expect("клиент .2 через выход (SNAT в 10.8.1.3)", "foreign", "UP1 from 10.8.1.3"),
                    expect("клиент .3 с тем же адресом — напрямую, без конфликта", "foreign",
                           "DIRECT from 172.20.0.2", src="10.8.1.3")]
        panel_apply(g, {"10.8.1.2": {"rules": [], "default": "direct"}})
        results += [expect("клиенту назначено «напрямую»", "foreign", "DIRECT")]
        before = acct()
        panel_apply(g, {"10.8.1.2": {"rules": [], "default": "block"}})
        results += [expect("клиенту назначено «блокировать»", "foreign", "FAIL")]
        a = acct()
        results += [
            check("учёт: клиент .2 через выход — счётчики в обе стороны",
                  all(a.get(("10.8.1.2", "awgr1"), [0, 0]))),
            check("учёт: клиент .2 напрямую (RU) — счётчики в обе стороны",
                  all(a.get(("10.8.1.2", "eth0"), [0, 0]))),
            check("учёт: клиент .3 напрямую", all(a.get(("10.8.1.3", "eth0"), [0, 0]))),
            check("учёт: заблокированный трафик не считается", a == before),
            check("учёт: таблица пережила 4 пересоздания основной таблицы", a.get(("10.8.1.2", "awgr1"))
                  is not None and a[("10.8.1.2", "awgr1")] >= before[("10.8.1.2", "awgr1")])]
        # учёт по правилам (1.24.0): метки соединений (ct label) в цепочках политик и таблица awgr_racct
        d = config.RULE_DEFAULT_SLOT
        nft("amz", nftgen.racct_ruleset("awg0", [0, d]))
        lg = {**g, "slots": [0], "dslots": []}
        panel_apply(lg, {}, labels=True)
        results += [expect("с метками правил: всё через выход", "foreign", "UP1 from 10.8.1.3"),
                    expect("с метками правил: RU напрямую", "russian", "DIRECT from 172.20.0.2")]
        r = racct()
        results += [check("учёт по правилам: правило RU (номер 0) — в обе стороны", all(r.get(("10.8.1.2", 0), [0, 0]))),
                    check("учёт по правилам: «По умолчанию» — в обе стороны", all(r.get(("10.8.1.2", d), [0, 0])))]
        panel_apply(lg, {}, labels=True)
        slots = [*range(48), d]
        nft("amz", nftgen.racct_ruleset("awg0", slots))
        r2 = racct()
        results += [check("учёт по правилам: счётчики пережили новую основную таблицу и новые строки",
                          r2.get(("10.8.1.2", 0), [0, 0])[1] >= r[("10.8.1.2", 0)][1] > 0)]
        merged = {"rules": [(["ru", "extra"], "direct")], "slots": [47], "default": 1}
        panel_apply(merged, {}, labels=True)
        results += [expect("объединённые сети, первая часть", "russian", "DIRECT"),
                    expect("объединённые сети, вторая часть", "foreign", "DIRECT")]
        r3 = racct()
        results += [check("метка 47 в обе стороны", all(r3.get(("10.8.1.2", 47), [0, 0])))]
        nft("amz", nftgen.racct_ruleset("awg0", []))
        results += [expect("лёгкий режим сохраняет маршрут", "foreign", "DIRECT"),
                    check("счётчики правил на паузе", racct() == r3)]
        nft("amz", nftgen.racct_ruleset("awg0", slots))
        results += [expect("возврат полного учёта", "foreign", "DIRECT"),
                    check("учёт возобновился", racct()[("10.8.1.2", 47)][0] > r3[("10.8.1.2", 47)][0])]
        nft("amz", """table ip extra_labels {
            chain f {
                type filter hook forward priority 10; policy accept;
                iifname "awg0" ct label set 7 ct label set 35 ct label set 63 ct label set 71
            }
        }
        """)
        before = racct()
        results += [expect("несколько меток на одном соединении", "russian", "DIRECT")]
        after = racct()
        results += [check("в обе стороны учитывается только младшая метка",
                          all(after.pop(("10.8.1.2", 7), [0, 0])) and before == after)]
        assert sh("amz", "nft", "delete", "table", "ip", "extra_labels").returncode == 0
        # балансировка в правиле (1.24.0): правило по адресам ведёт в Sticky-выход — соединение держится на выходе
        panel_apply({"rules": [(["ru"], nftgen.Sticky(1))], "default": "direct"}, {}, balance={1})
        results += [expect("балансировка в правиле: RU через выход группы", "russian", "UP1 from 10.8.1.3"),
                    expect("балансировка в правиле: остальное напрямую", "foreign", "DIRECT from 172.20.0.2")]
        # чужая программа на сервере «на хосте» метит пересылаемые пакеты теми же битами, что и номер ограничения
        # скорости правила (Tailscale: 0x40000 — пересылка, 0x80000 — свои соединения): защита панели их не трогает
        panel_apply({"rules": [], "default": "direct"}, {}, labels=True)
        nft("amz", "table ip ts {\n chain f {\n  type filter hook forward priority 10; policy accept;\n"
                   '  iifname "awg0" meta mark set meta mark or 0x40000\n }\n}\n')
        results += [expect("чужая метка 0x40000 (Tailscale) на пересылке — проходит", "foreign", "DIRECT")]
        assert sh("amz", "nft", "delete", "table", "ip", "ts").returncode == 0
        panel_apply({"rules": [], "default": 1}, {})
        results += [expect("без правил: RU тоже через выход", "russian", "UP1")]
        results += shared_exit_routes()
        results += automatic_rule_routes()
        # туннель исчез (упал amneziawg-go): маршрут по таблице → unreachable, утечки нет
        panel_apply(g, {})
        with NetNS("amz") as ip:
            ip.link("set", index=ip.link_lookup(ifname="awgr1")[0], state="down")
        results += [expect("туннель упал до реакции панели: не утекает напрямую", "foreign", "FAIL"),
                    expect("туннель упал: RU по-прежнему напрямую", "russian", "DIRECT")]
        # панель заметила и переключила на резерв «напрямую»
        panel_apply({"rules": [(["ru"], "direct")], "default": "direct"}, {}, upstream_alive=False)
        results += [expect("резерв «напрямую» после переключения", "foreign", "DIRECT")]
    finally:
        for p in procs:
            p.kill()
        for n in NS:
            netns.remove(n)
    print(f"\n{sum(results)}/{len(results)} проверок пройдено")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
