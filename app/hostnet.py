"""Адреса хоста без внешних запросов. Панель работает в сети хоста (network_mode: host),
поэтому /proc/net здесь показывает сетевые интерфейсы и сокеты самого сервера."""
import ipaddress
import os
import threading
import time

# флаги адреса в /proc/net/if_inet6: временный, ошибка DAD, устаревший, ещё проверяется
_SKIP_FLAGS = 0x01 | 0x08 | 0x20 | 0x40
# туннели, мосты Docker и виртуальные пары — не внешние адреса сервера
_SKIP_IFACES = ("lo", "docker", "br-", "veth", "awg", "wg", "tun", "tap")


def global_ipv6(path: str = "/proc/net/if_inet6", limit: int = 4) -> list[str]:
    """Публичные IPv6-адреса сервера (глобальные, постоянные; без ULA и служебных)."""
    out = []
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        p = line.split()
        if len(p) < 6 or p[3] != "00":          # 00 — глобальная область
            continue
        try:
            flags = int(p[4], 16)
            ip = ipaddress.IPv6Address(int(p[0], 16))
        except ValueError:
            continue
        if flags & _SKIP_FLAGS or p[5].startswith(_SKIP_IFACES) or not ip.is_global:
            continue
        s = str(ip)
        if s not in out:
            out.append(s)
    return out[:limit]


def ingress_addresses(links: list[dict]) -> list[str]:
    """IPv4-адреса интерфейсов хоста, на которых можно опубликовать AWG."""
    out = {}
    for link in links:
        if link.get("ifname", "").startswith(_SKIP_IFACES):
            continue
        for addr in link.get("addr_info", []):
            if not addr.get("local") or addr.get("scope") != "global" or addr.get("temporary") or addr.get("tentative"):
                continue
            ip = ipaddress.ip_address(addr["local"])
            if ip.version == 4:
                out[str(ip)] = None
    return list(out)


def udp6_listening(port: int, path: str = "/proc/net/udp6") -> bool:
    """Есть ли на хосте UDP-сокет IPv6 на этом порту (AWG в режиме хоста или docker-proxy)."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()[1:]
    except OSError:
        return False
    for line in lines:
        p = line.split()
        if len(p) < 2 or ":" not in p[1]:
            continue
        try:
            if int(p[1].rsplit(":", 1)[1], 16) == port:
                return True
        except ValueError:
            continue
    return False


def uptime(path: str = "/proc/uptime") -> int | None:
    """Сколько секунд работает сервер (pid: host — /proc общий с хостом)."""
    try:
        with open(path) as f:
            return int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def memory(path: str = "/proc/meminfo") -> tuple[int, int] | None:
    """Память сервера в байтах: (занято, всего). Занято — всего минус MemAvailable."""
    vals = {}
    try:
        with open(path) as f:
            for line in f:
                k, _, v = line.partition(":")
                if k in ("MemTotal", "MemAvailable"):
                    vals[k] = int(v.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    if "MemTotal" not in vals or "MemAvailable" not in vals:
        return None
    return vals["MemTotal"] - vals["MemAvailable"], vals["MemTotal"]


class CpuMeter:
    """Загрузка процессоров сервера в процентах между двумя чтениями /proc/stat (не делится по
    контейнерам — это весь хост). Чаще MIN_GAP не пересчитывает: опрос /api/state идёт с каждой вкладки."""
    MIN_GAP = 1.0

    def __init__(self, path: str = "/proc/stat"):
        self.path = path
        self._lock = threading.Lock()
        self._prev = self._read()
        self._at = time.monotonic()
        self._sample = {"cpu": None, "softirq": None, "steal": None}

    def _read(self) -> tuple | None:
        """Всего, idle + iowait, softirq и steal в тиках по строке cpu."""
        try:
            with open(self.path) as f:
                v = [int(x) for x in f.readline().split()[1:]]
        except (OSError, ValueError):
            return None
        if len(v) < 5:
            return None
        return sum(v[:8]), v[3] + v[4], *v[6:8]  # guest уже входит в user

    def percent(self) -> float | None:
        return self.details()["cpu"]

    def details(self) -> dict:
        with self._lock:
            now = time.monotonic()
            if now - self._at < self.MIN_GAP and self._sample["cpu"] is not None:
                return self._sample.copy()
            cur = self._read()
            if cur and self._prev and cur[0] > self._prev[0]:
                total, idle = cur[0] - self._prev[0], cur[1] - self._prev[1]
                self._sample["cpu"] = round(max(0.0, min(100.0, 100.0 * (total - idle) / total)), 1)
                for i, key in enumerate(("softirq", "steal"), 2):
                    delta = cur[i] - self._prev[i] if min(len(cur), len(self._prev)) > i else -1
                    self._sample[key] = round(100 * delta / total, 1) if 0 <= delta <= total else None
            if cur:
                self._prev, self._at = cur, now
            return self._sample.copy()


class UplinkMeter:
    """Интерфейс основного IPv4-маршрута хоста. Без опроса каждого туннеля и внешних команд."""

    def __init__(self, proc="/proc/net", sys_net="/sys/class/net"):
        self.proc, self.sys_net = proc, sys_net
        self._lock = threading.Lock()
        self._prev = self._sample = self._at = None

    def _read(self):
        routes = []
        with open(os.path.join(self.proc, "route")) as f:
            for line in f:
                p = line.split()
                if len(p) >= 8 and p[1] == p[7] == "00000000" and int(p[3], 16) & 1:
                    routes.append((int(p[6]), p[0]))
        if not routes:
            return None
        iface = min(routes)[1]
        if "/" in iface or iface in (".", ".."):
            return None
        with open(os.path.join(self.proc, "dev")) as f:
            for line in f:
                name, _, data = line.rpartition(":")
                if name.strip() == iface:
                    fields = data.split()
                    return iface, int(fields[1]), int(fields[9])

    def sample(self) -> dict | None:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._at if self._at is not None else 0
            if self._at is not None and elapsed < 1:
                return self._sample
            try:
                cur = self._read()
            except (OSError, IndexError, ValueError):
                cur = None
            prev, self._prev, self._at = self._prev, cur, now
            if not cur:
                self._sample = None
                return None
            result = {"iface": cur[0]}
            if prev and cur[0] == prev[0] and 0 < elapsed <= 30:
                for i, key in enumerate(("rx_pps", "tx_pps"), 1):
                    if cur[i] >= prev[i]:
                        result[key] = round((cur[i] - prev[i]) / elapsed)
            path = os.path.join(self.sys_net, cur[0])
            try:
                with open(os.path.join(path, "mtu")) as f:
                    result["mtu"] = int(f.read())
            except (OSError, ValueError):
                pass
            try:
                names = os.listdir(os.path.join(path, "queues"))
                for prefix in ("rx", "tx"):
                    result[prefix + "_queues"] = sum(name.startswith(prefix + "-") for name in names)
            except OSError:
                pass
            self._sample = result
            return result


def loadavg(path: str = "/proc/loadavg") -> list[float] | None:
    try:
        with open(path) as f:
            return [float(x) for x in f.read().split()[:3]]
    except (OSError, ValueError):
        return None


cpu = CpuMeter()
uplink = UplinkMeter()


def system_view() -> dict:
    """Шапка панели: процессор и память сервера. Маленький словарь — уходит в каждый /api/state."""
    mem = memory()
    return {**cpu.details(), "uplink": uplink.sample(), "cores": os.cpu_count(), "load": loadavg(),
            "mem": list(mem) if mem else None}


def awg_module(sys_root: str = "/sys") -> dict:
    """Модуль ядра amneziawg: загружен ли и какой версии (/sys/module общий для всех контейнеров)."""
    d = os.path.join(sys_root, "module", "amneziawg")
    if not os.path.isdir(d):
        return {"loaded": False, "version": None}
    try:
        with open(os.path.join(d, "version")) as f:
            v = f.read().strip() or None
    except OSError:
        v = None
    return {"loaded": True, "version": v}


def module_major(version: str | None) -> int:
    """«3.1.20260812» → 3; неизвестная версия — 0 (считается старой: AWG 3.1 с ней не проверить)."""
    try:
        return int(str(version).split(".", 1)[0])
    except (TypeError, ValueError):
        return 0
