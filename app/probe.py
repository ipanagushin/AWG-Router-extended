"""Проверка выхода. Запускается внутри сети контейнера Amnezia:
    nsenter -t PID -n -- python3 probe.py <fwmark> [--interface IFACE] [--udp] [имя=IP ...]
Помечает свои сокеты fwmark'ом, поэтому идёт тем же путём, что и трафик клиентов.
Печатает JSON: внешний IP, страна, задержка, для --udp — проходит ли UDP (QUIC)."""
import errno
import ipaddress
import json
import os
import socket
import struct
import sys
import time

SO_MARK = 36
MARK = 0          # аргументы — в main(): модуль импортируют и тесты
IFACE = ""        # привязка проверки к интерфейсу даже при смене правил маршрутизации
UDP = False
HOSTS: dict = {}  # адреса, которые панель разобрала сама: резолвера контейнера Amnezia может не быть
TARGETS = ("1.1.1.1", "8.8.8.8")
QUALITY_TIMEOUT = 1.5
BATCH_LIMIT = 8


class RouteError(Exception):
    """The local socket could not be bound. No observation of the remote path."""


def valid_reply_count(pair, maximum):
    return (isinstance(pair, list) and len(pair) == 2 and all(type(n) is int for n in pair)
            and 0 <= pair[0] <= pair[1] <= maximum and pair[1] > 0)


def sock(host, port, timeout=6, kind=socket.SOCK_STREAM, *, route=None):
    mark, iface = route if route is not None else (MARK, IFACE)
    last = None
    for fam, typ, proto, _, addr in socket.getaddrinfo(HOSTS.get(host, host), port, socket.AF_INET, kind):
        try:
            s = socket.socket(fam, typ, proto)
            try:
                if mark:
                    s.setsockopt(socket.SOL_SOCKET, SO_MARK, mark)
                if iface:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode() + b"\0")
            except OSError:
                s.close()
                raise
        except OSError as exc:
            if route is not None:
                raise RouteError from exc
            raise
        try:
            s.settimeout(timeout)
            if kind == socket.SOCK_STREAM:
                s.connect(addr)
            return s, addr
        except OSError as e:
            last = e
            s.close()
    raise last or OSError("connect failed")


def client_hello() -> bytes:
    """Начало TLS 1.2 без имени сервера: сервер на 443 отвечает рукопожатием или ошибкой TLS."""
    ciphers = bytes.fromhex("c02bc02fc02cc030cca9cca8009c009d002f0035")
    exts = (struct.pack("!HH", 0x000A, 8) + struct.pack("!H", 6) + bytes.fromhex("001d00170018")
            + struct.pack("!HH", 0x000D, 8) + struct.pack("!H", 6) + bytes.fromhex("040308040401"))
    body = (b"\x03\x03" + os.urandom(32) + b"\x00" + struct.pack("!H", len(ciphers)) + ciphers
            + b"\x01\x00" + struct.pack("!H", len(exts)) + exts)
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + struct.pack("!H", len(hs)) + hs


def answer_ms(host, port=443, timeout=6, *, include_connect=False, route=None):
    """Время от отправки начала TLS до первого байта ответа. Время connect() не годится: у выхода
    SOCKS5 соединение принимает сам hev-socks5-tunnel на этом сервере (0 мс), а до прокси и цели
    он идёт уже потом. Первый байт ответа приходит только через весь путь."""
    started = time.monotonic()
    s, _ = sock(host, port, timeout, route=route)
    try:
        t0 = started if include_connect else time.monotonic()
        if include_connect:
            s.settimeout(max(0.001, timeout - (time.monotonic() - started)))
        s.sendall(client_hello())
        if include_connect:
            s.settimeout(max(0.001, timeout - (time.monotonic() - started)))
        if s.recv(1) not in (b"\x15", b"\x16"):
            raise OSError("no TLS response")
        return (time.monotonic() - t0) * 1000
    finally:
        s.close()


def http_get(host, path, tls=False):
    s, _ = sock(host, 443 if tls else 80)
    try:
        if tls:
            # без имени (адрес 1.1.1.1): у сертификата Cloudflare адрес есть среди имён
            import ssl
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2     # и так по умолчанию; явно — для проверки кода GitHub
            s = ctx.wrap_socket(s, server_hostname=host)
        s.sendall(f"GET {path} HTTP/1.0\r\nHost: {host}\r\nUser-Agent: awg-router\r\n\r\n".encode())
        data = b""
        while len(data) < 65536:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    finally:
        s.close()
    head, _, body = data.partition(b"\r\n\r\n")
    if b" 200 " not in head.split(b"\r\n", 1)[0]:
        raise OSError(head.split(b"\r\n", 1)[0].decode(errors="replace") or "empty answer")
    return body.decode(errors="replace")


def ip_of(text) -> str:
    """Адрес из ответа сервиса — только сам IP. Ответ по HTTP можно подменить по дороге, а панель кладёт
    этот адрес во «Внешний адрес сервера» и в конфиги клиентов: строка с переводом строки дописала бы
    в каждый конфиг свои строки (например, PostUp, который awg-quick выполняет от root)."""
    s = str(text if text is not None else "").strip()
    return str(ipaddress.ip_address(s))         # ValueError — не адрес


def whoami():
    """Внешний IP и страна — только по HTTPS (ответ по HTTP можно подменить по дороге, а адрес попадает в конфиги
    клиентов). Сначала 1.1.1.1 (без DNS и по 443: многие прокси пускают только 80/443), затем ipinfo.io
    (страна и провайдер) и ifconfig.me. Ответ, в котором не IP-адрес, не принимается."""
    errors = []
    try:
        kv = dict(ln.split("=", 1) for ln in http_get("1.1.1.1", "/cdn-cgi/trace", tls=True).splitlines() if "=" in ln)
        if kv.get("ip"):
            return {"ip": ip_of(kv["ip"]), "cc": kv.get("loc") if kv.get("loc") not in (None, "XX", "T1") else None}
    except Exception as e:  # noqa: BLE001
        errors.append(f"1.1.1.1: {e}")
    try:
        d = json.loads(http_get("ipinfo.io", "/json", tls=True))
        if d.get("ip"):
            cc = d.get("country")
            return {"ip": ip_of(d["ip"]), "cc": cc if isinstance(cc, str) and len(cc) == 2 else None,
                    "isp": str(d.get("org") or "")[:80] or None}
    except Exception as e:  # noqa: BLE001
        errors.append(f"ipinfo.io: {e}")
    try:
        return {"ip": ip_of(http_get("ifconfig.me", "/ip", tls=True))}
    except Exception as e:  # noqa: BLE001
        errors.append(f"ifconfig.me: {e}")
    raise OSError("; ".join(errors))


def quic_probe() -> bytes:
    """Запрос Version Negotiation для зарезервированной версии QUIC (RFC 9000, § 6).
    Сервер может ограничивать ответы. Используем датаграмму в 1200 байт."""
    dcid, scid = os.urandom(8), os.urandom(8)
    p = bytes([0xC0 | (os.urandom(1)[0] & 0x0F)]) + bytes.fromhex("1a2a3a4a") \
        + bytes([len(dcid)]) + dcid + bytes([len(scid)]) + scid
    return p + b"\x00" * (1200 - len(p))


def udp_ok(timeout=3):
    """Проходит ли UDP через выход: ответ на пакет QUIC от 1.1.1.1 или 8.8.8.8 (порт 443)."""
    for host in TARGETS:
        try:
            s, addr = sock(host, 443, timeout, socket.SOCK_DGRAM)
        except OSError:
            continue
        try:
            for _ in range(2):
                s.sendto(quic_probe(), addr)
                try:
                    data, _ = s.recvfrom(2048)
                except socket.timeout:
                    continue
                if data and data[0] & 0x80 and data[1:5] == b"\x00\x00\x00\x00":
                    return True
        except OSError:
            pass
        finally:
            s.close()
    return False


def _reply_count(s, addr, packets, reply_key, timings=None):
    sent = {}
    expected = 0

    def receive(deadline):
        while sent and (remaining := deadline - time.monotonic()) > 0:
            s.settimeout(remaining)
            try:
                data, source = s.recvfrom(2048)
            except OSError:
                break
            if source[0] == addr[0] and (not addr[1] or source[1] == addr[1]):
                started = sent.pop(reply_key(data), None)
                if started is not None and timings is not None:
                    timings.append(round((time.monotonic() - started) * 1000, 1))

    for key, packet in packets:
        started = time.monotonic()
        try:
            s.sendto(packet, addr)
            sent[key] = started
            expected += 1
        except OSError:
            continue
        # Read echoes during the inter-packet pause so the pause isn't counted as RTT.
        if timings is not None:
            receive(started + 0.12)
        time.sleep(max(0, started + 0.12 - time.monotonic()))
    receive(time.monotonic() + QUALITY_TIMEOUT)
    return [expected - len(sent), expected] if expected else None


def _quic_reply_key(data):
    if len(data) >= 27 and data[0] & 0x80 and data[1:5] == bytes(4) and data[5] == data[14] == 8:
        return data[15:23], data[6:14]
    return None


def quic_sample(host, route=None):
    packets = [quic_probe() for _ in range(3)]
    try:
        s, addr = sock(host, 443, QUALITY_TIMEOUT, socket.SOCK_DGRAM, route=route)
        with s:
            return _reply_count(s, addr, [((p[6:14], p[15:23]), p) for p in packets], _quic_reply_key)
    except OSError:
        return None


def _echo_request(payload):
    header = struct.pack("!BBHHH", 8, 0, 0, os.getpid() & 0xffff, 0)
    total = sum(v[0] for v in struct.iter_unpack("!H", header + payload))
    total = (total & 0xffff) + (total >> 16)
    checksum = ~(total + (total >> 16)) & 0xffff
    return header[:2] + struct.pack("!H", checksum) + header[4:] + payload


def _echo_reply_key(data):
    offset = (data[0] & 0x0f) * 4 if data else 0
    if offset >= 20 and data[offset:offset + 2] == b"\0\0":
        return data[offset + 8:]
    return None


def endpoint_sample(host, timings=None):
    try:
        addr = str(ipaddress.IPv4Address(host)), 0
        # No mark or tunnel binding. This is the route used by the outer AWG or SOCKS transport.
        with socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP) as s:
            payloads = [os.urandom(16) for _ in range(4)]
            return _reply_count(s, addr, [(p, _echo_request(p)) for p in payloads], _echo_reply_key, timings)
    except (OSError, ValueError):
        return None


def _counters(iface):
    # The probe runs in the target network namespace. /proc/net/dev reflects that
    # namespace, while /proc/stat describes the entire host.
    cpu = traffic = None
    try:
        with open("/proc/stat") as f:
            cpu = tuple(map(int, f.readline().split()[1:9]))
    except (OSError, ValueError):
        pass
    if iface:
        try:
            with open("/proc/net/dev") as f:
                for line in f:
                    name, _, values = line.partition(":")
                    if name.strip() == iface:
                        fields = values.split()
                        traffic = tuple(int(fields[i]) for i in (0, 8, 1, 9, 3, 11, 2, 10))
                        break
        except (OSError, ValueError, IndexError):
            pass
    return time.monotonic(), cpu, traffic


def _load(before, after):
    elapsed = after[0] - before[0]
    if elapsed <= 0:
        return {}
    result = {"duration_ms": round(elapsed * 1000)}
    if before[1] and after[1] and len(before[1]) == len(after[1]) == 8:
        d = [v - u for u, v in zip(before[1], after[1])]
        total = sum(d)
        if total >= 10 and min(d) >= 0:
            result.update(cpu=round(100 * (total - d[3] - d[4] - d[7]) / total, 1),
                          softirq=round(100 * d[6] / total, 1), steal=round(100 * d[7] / total, 1))
    if before[2] and after[2]:
        for key, old, new in zip(("rx_mbps", "tx_mbps"), before[2], after[2]):
            if new >= old:
                result[key] = round((new - old) * 8e-6 / elapsed, 2)
        for key, old, new in zip(("rx_pps", "tx_pps"), before[2][2:], after[2][2:]):
            if new >= old:
                result[key] = round((new - old) / elapsed)
        for key, old, new in zip(("rx_drops", "tx_drops", "rx_errors", "tx_errors"), before[2][4:], after[2][4:]):
            if new > old:
                result[key] = new - old
    return result


def path_sample(endpoint, check_udp, route=None):
    # Two independent resources keep one target's failure from taking an exit out of service.
    iface = route[1] if route else IFACE
    before = _counters(iface)
    timings = []
    for host in TARGETS:
        try:
            timings.append(answer_ms(host, timeout=QUALITY_TIMEOUT, include_connect=True, route=route))
        except OSError:
            continue
    # UDP/ICMP send their own traffic and can wait seconds for replies. Their
    # observation window must not move the load attached to this TLS timing.
    load = _load(before, _counters(iface))
    observed = time.time()
    datagrams = [quic_sample(host, route) for host in TARGETS] if check_udp else None
    echoes = []
    icmp = endpoint_sample(endpoint, echoes) if endpoint else None
    return {"latency_ms": round(min(timings)) if timings else None,
            "tls": [len(timings), len(TARGETS)],
            "udp": datagrams, "endpoint": icmp, "endpoint_ms": min(echoes, default=None),
            "load": load, "observed": observed}


def batch_sample(jobs, *, spread=False):
    """Share interpreter startup, never socket routing state. Preserve input order on partial failure."""
    import threading

    if not isinstance(jobs, list) or not 1 <= len(jobs) <= BATCH_LIMIT:
        raise ValueError("invalid batch size")
    results = [None] * len(jobs)

    def run(i):
        mark, iface, endpoint, udp = jobs[i]
        if type(mark) is not int or mark <= 0 or not isinstance(iface, str) or not iface:
            return
        try:
            # Spread the first packets without delaying a round past the 12 s parent timeout.
            time.sleep(i * (0.2 if spread else 0.1))
            results[i] = path_sample(endpoint, udp, (mark, iface))
        except (RouteError, OSError, ValueError):
            pass

    threads = []
    for i in range(len(jobs)):
        worker = threading.Thread(target=run, args=(i,))
        try:
            worker.start()
        except RuntimeError:
            continue
        threads.append(worker)
    for worker in threads:
        worker.join()
    return results


def _softnet():
    # Sample the host once per direct check, regardless of the number of exits.
    try:
        with open("/proc/net/softnet_stat") as f:
            rows = [line.split() for line in f]
        if rows and all(len(row) >= 13 for row in rows):
            return tuple(sum(int(row[i], 16) for row in rows) for i in (1, 2, 11))
    except (OSError, ValueError):
        pass
    return None


def direct_sample():
    queues = _softnet()
    before = _counters(None)
    tls_ms = []
    missing_routes = 0
    for host in TARGETS:
        try:
            tls_ms.append(round(answer_ms(host, timeout=QUALITY_TIMEOUT, include_connect=True)))
        except OSError as exc:
            tls_ms.append(None)
            missing_routes += exc.errno in (errno.ENETUNREACH, errno.ENETDOWN)
    timings = [ms for ms in tls_ms if ms is not None]
    load = _load(before, _counters(None))
    after = _softnet()
    if queues and after:
        for i, key in enumerate(("softnet_drops", "time_squeeze")):
            if after[i] > queues[i]:
                load[key] = after[i] - queues[i]
        load["backlog"] = after[2]
    return {"tls": [len(timings), len(TARGETS)], "tls_ms": tls_ms,
            "latency_ms": min(timings, default=None), "max_latency_ms": max(timings, default=None),
            "route_missing": missing_routes == len(TARGETS), "load": load}


def main():
    global MARK, IFACE, UDP, HOSTS
    MARK = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    mode = sys.argv[2] if len(sys.argv) > 2 else ""
    IFACE = sys.argv[3] if mode in ("--health", "--interface") else ""
    if mode == "--worker":
        for line in sys.stdin:
            job = json.loads(line)
            result = direct_sample() if job.get("direct") else batch_sample(job["jobs"], spread=job["spread"])
            print(json.dumps(result), flush=True)
        return
    if mode == "--health-batch":
        print(json.dumps(batch_sample(json.load(sys.stdin), spread="--spread" in sys.argv[3:])))
        return
    if mode == "--node-health":
        print(json.dumps(direct_sample()))
        return
    if mode == "--health":
        endpoint = next((arg.removeprefix("--endpoint=") for arg in sys.argv[4:] if arg.startswith("--endpoint=")), "")
        try:
            sample = path_sample(endpoint, "--udp" in sys.argv[4:], (MARK, IFACE))
        except RouteError:
            sample = None
        print(json.dumps(sample))
        return
    UDP = "--udp" in sys.argv[2:]
    HOSTS = dict(a.split("=", 1) for a in sys.argv[2:] if "=" in a)
    res = {"ok": False}
    lat, err = [], None
    for host in TARGETS:
        for _ in range(3):
            try:
                lat.append(answer_ms(host, timeout=4))
            except OSError as e:
                err = e
                break
        if lat:
            break
    if not lat:
        res.update(err="no_connection", detail=str(err or "?"))
        print(json.dumps(res, ensure_ascii=False))
        return
    res["latency_ms"] = round(min(lat))
    try:
        res.update(ok=True, **whoami())
    except Exception as e:  # noqa: BLE001
        res.update(ok=True, ip=None, warn="no_ip", detail=str(e)[:300])
    if UDP:
        res["udp"] = udp_ok()
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
