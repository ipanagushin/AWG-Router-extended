"""Выбор входных IP и запасные конфиги клиента."""
import base64
import json
import os
import tempfile
import unittest
import zlib
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("DRY_RUN", "1")
os.environ.setdefault("PANEL_PASSWORD", "test-password")

from app import config, hostnet, ingress, system  # noqa: E402
from app.engine import Engine  # noqa: E402
from app.engine.server import docker_v6_ruleset  # noqa: E402
from app.store import Store  # noqa: E402
from app.users import UserError  # noqa: E402


class IngressTest(unittest.TestCase):
    def test_host_addresses_include_multiple_ips_on_one_interface(self):
        links = [
            {"ifname": "ens3", "addr_info": [{"scope": "global", "local": "192.0.2.6"},
                                          {"scope": "global", "local": "192.0.2.9", "label": "ens3:0"},
                                          {"scope": "global", "local": "2001:db8::5"},
                                          {"scope": "link", "local": "fe80::1"}]},
            {"ifname": "docker0", "addr_info": [{"scope": "global", "local": "172.17.0.1"}]},
        ]
        self.assertEqual(hostnet.ingress_addresses(links), ["192.0.2.6", "192.0.2.9"])

    def test_docker_bindings_survive_port_change_and_can_be_cleared(self):
        ips = ("192.0.2.2", "192.0.2.3")
        body = system.recreate_body({}, "old", 2098, 2098, ingress_ips=ips)
        self.assertEqual(body["Labels"][ingress.LABEL], ",".join(ips))
        info = {"Config": {"Labels": body["Labels"]}, "HostConfig": body["HostConfig"]}
        info["Config"]["Labels"][ingress.LABEL] += ",2001:db8::5"
        info["HostConfig"]["PortBindings"]["2098/udp"].append({"HostIp": "2001:db8::5", "HostPort": "2098"})
        moved = system.recreate_body(info, "old", 2098, 32400)
        self.assertEqual(moved["Labels"][ingress.LABEL], ",".join(ips))
        self.assertEqual(moved["HostConfig"]["PortBindings"], {
            "32400/udp": [{"HostIp": ip, "HostPort": "32400"} for ip in ips],
        })
        cleared = system.recreate_body(info, "old", 2098, 2098, ingress_ips=())
        self.assertNotIn(ingress.LABEL, cleared["Labels"])
        self.assertEqual(cleared["HostConfig"]["PortBindings"], {"2098/udp": [{"HostIp": "0.0.0.0", "HostPort": "2098"}]})

    def test_legacy_docker_proxy_is_blocked_on_the_published_udp_port(self):
        target = system.ContainerTarget("gateway", 123, "awg0", "/etc/awg0.conf", "now")
        target.published_ports = {
            "2098/udp": [{"HostIp": "::", "HostPort": "3077"}, {"HostIp": "192.0.2.3", "HostPort": "3077"}],
            "2048/tcp": [{"HostIp": "::", "HostPort": "2048"}],
        }
        bindings = target.ipv6_publications(2098)
        self.assertEqual(bindings, (("::", 3077),))
        rules = docker_v6_ruleset(bindings)
        self.assertIn("hook prerouting priority dstnat - 1", rules)
        self.assertIn("hook output priority dstnat - 1", rules)
        self.assertEqual(rules.count("fib daddr type local udp dport 3077 drop"), 2)
        self.assertNotIn("2048", rules)

    def test_host_applies_restrictions_before_saving_and_rolls_back_on_error(self):
        ips = ("192.0.2.7", "192.0.2.8")
        t = system.HostTarget("awg0")
        rules = ingress.host_rules(t.iface, ips)
        with mock.patch.object(t, "native") as native, mock.patch.object(t, "read_file", return_value=None), \
                mock.patch.object(t, "write_file", side_effect=OSError("read only")):
            with self.assertRaises(OSError):
                t.change_ingress(47823, ips)
        self.assertEqual(native.call_args_list, [
            mock.call(["nft", "-f", "-"], input="define awgr_port = 47823\n" + rules),
            mock.call(["nft", "-f", "-"], input="define awgr_port = 47823\n" + ingress.host_rules(t.iface, ())),
        ])
        self.assertIn("udp dport $awgr_port ip daddr != { 192.0.2.7, 192.0.2.8 } drop", rules)
        self.assertEqual(ingress.file_ips(rules), ips)

    def test_host_redirect_checks_original_destination_of_tracked_packets(self):
        lines = [line.strip() for line in ingress.host_rules("awg0", ("192.0.2.7",)).splitlines()]
        match = "meta nfproto ipv4 udp dport $awgr_port"
        self.assertIn(f"{match} ip daddr {{ 192.0.2.7 }} redirect to :$awgr_port", lines)
        dropped = f"{match} ct status dnat ct original ip daddr != {{ 192.0.2.7 }} drop"
        self.assertLess(lines.index(dropped), lines.index(f"{match} ct status dnat accept"))
        self.assertIn("meta nfproto ipv6 udp dport $awgr_port drop", lines)

    def test_automatic_host_ingress_blocks_ipv6_without_restricting_ipv4(self):
        rules = ingress.host_rules("awg0", ())
        self.assertIn("meta nfproto ipv6 udp dport $awgr_port drop", rules)
        self.assertNotIn("meta nfproto ipv4", rules)

    def test_host_updates_old_rules_without_changing_ingress_ips(self):
        target = system.HostTarget("awg0")
        ips = ("192.0.2.9", "192.0.2.10")
        files = {target.ingress_path: "# awgr ingress: " + ",".join(ips) + ",2001:db8::5\nold rules\n",
                 target.conf_path: "[Interface]\nListenPort = 47823\n"}
        with (mock.patch.object(target, "read_file", side_effect=lambda path: files.get(path)),
              mock.patch.object(target, "native") as native,
              mock.patch.object(target, "write_file", side_effect=lambda path, text: files.__setitem__(path, text))):
            self.assertTrue(target.upgrade_ingress())
            self.assertFalse(target.upgrade_ingress())
        self.assertEqual(ingress.file_ips(files[target.ingress_path]), ips)
        native.assert_called_once_with(["nft", "-f", "-"], input="define awgr_port = 47823\n" + files[target.ingress_path])

    def test_demo_config_variants_share_client_but_follow_enabled_ips(self):
        first, second = ingress.DEMO_ADDRESSES
        with tempfile.TemporaryDirectory() as data, mock.patch.multiple(config, DATA_DIR=data, DRY_RUN=True, PUBLIC_HOST=first):
            e = Engine(Store(os.path.join(data, "state.json")))
            e.target = e._fake
            self.assertEqual(e.srv.update_ingress([first, second]), {"ips": (first, second)})
            pk = e.srv.add_client("Demo")
            e.store.mutate(lambda st: st.setdefault("client_dns", {}).update({pk: ["2001:db8::53", "9.9.9.9"]}))
            a = e.srv.client_config(pk, host=first)
            b = e.srv.client_config(pk, host=second)
            self.assertIn("DNS = 9.9.9.9\n", a["conf"])
            self.assertEqual(a["conf"].replace(f"Endpoint = {first}:", f"Endpoint = {second}:"), b["conf"])
            self.assertNotEqual(a["filename"], b["filename"])
            self.assertIn(f"Endpoint = {first}:", e.srv.client_config(pk)["conf"])
            self.assertEqual(system.DemoTarget().ingress_ips(), (first, second))
            e.srv.update_ingress([second])
            self.assertIn(f"Endpoint = {second}:", e.srv.client_config(pk)["conf"])
            with self.assertRaises(UserError):
                e.srv.client_config(pk, host=first)
            for invalid in ("192.0.2.9", "2001:db8::5"):
                with self.assertRaises(UserError):
                    e.srv.update_ingress([invalid])
            e.srv.update_ingress([])
            self.assertEqual(e.srv.host_choices(e.store.snapshot()), [first])

    def test_domain_is_preserved_for_all_clients_with_selected_ingress_ips(self):
        first, second = ingress.DEMO_ADDRESSES
        domain = "vpn.example.com"
        with tempfile.TemporaryDirectory() as data, mock.patch.multiple(config, DATA_DIR=data, DRY_RUN=True, PUBLIC_HOST=first):
            e = Engine(Store(os.path.join(data, "state.json")))
            e.target = e._fake
            e.srv.update_ingress([first, second])
            pinned = e.srv.add_client("Pinned endpoint")
            inherited = e.srv.add_client("Default endpoint")
            e.store.mutate(lambda st: st.setdefault("chost", {}).update({pinned: second}))
            self.assertIn(f"Endpoint = {second}:", e.srv.client_config(pinned)["conf"])
            e.store.mutate(lambda st: st["settings"].update(awg_domain=domain))
            self.assertEqual(e.srv.host_choices(e.store.snapshot()), [first, second])
            with mock.patch("app.awgconf.resolve_host", side_effect=AssertionError("Export must keep the domain")):
                for pk in (pinned, inherited):
                    profile = e.srv.client_config(pk)
                    self.assertIn(f"Endpoint = {domain}:", profile["conf"])
                    encoded = profile["link"].removeprefix("vpn://")
                    raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
                    doc = json.loads(zlib.decompress(raw[4:]))
                    client = json.loads(doc["containers"][0]["awg"]["last_config"])
                    self.assertEqual(doc["hostName"], domain)
                    self.assertEqual(client["hostName"], domain)
                    self.assertEqual(client["config"], profile["conf"])
                    for address in (first, second):
                        self.assertEqual(e.srv.client_config(pk, host=address), profile)
            e.store.mutate(lambda st: st["settings"].pop("awg_domain"))
            self.assertIn(f"Endpoint = {second}:", e.srv.client_config(pinned)["conf"])
            self.assertIn(f"Endpoint = {first}:", e.srv.client_config(inherited)["conf"])
            self.assertIn(f"Endpoint = {second}:", e.srv.client_config(inherited, host=second)["conf"])
