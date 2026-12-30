"""Offline dual-stack compatibility tests, no host or network calls."""
import copy
import socket
import unittest
from unittest.mock import patch
import pctx_isolation_verify as v


def fixture():
    cs = {name: {"Id": str(i)*64, "NetworkSettings": {"Networks": {}}}
          for i, name in enumerate(v.PROJECTS, 1)}
    nets = {}
    for i, (name, (internal, members)) in enumerate(v.NETWORKS.items(), 1):
        nets[name] = {"EnableIPv6": True, "Internal": internal}
        for j, key in enumerate(sorted(members), 2):
            cs[key]["NetworkSettings"]["Networks"][v.PREFIX+name] = {
                "GlobalIPv6Address": f"fd00:{i}::{j}"}
    cs["admin"]["NetworkSettings"]["Networks"]["admin"] = {
        "GlobalIPv6Address": "fd00:9::2"}
    cs["diagnostics"]["Config"] = {"Env": ["DIAGNOSTICS_TRUENAS_URL=https://nas.invalid"]}
    return cs, nets


class DualStackTests(unittest.TestCase):
    def test_layout(self):
        cs, nets = fixture()
        for name, (_, members) in v.NETWORKS.items():
            self.assertTrue(v.ipv6_layout(cs, nets[name], name, members))
        for bad in ("", "::", "::1", "fe80::1", "::ffff:192.0.2.1", "ff02::1", "192.0.2.1"):
            changed = copy.deepcopy(cs)
            changed["pctx"]["NetworkSettings"]["Networks"][v.PREFIX+"execution"]["GlobalIPv6Address"] = bad
            self.assertFalse(v.ipv6_layout(changed, nets["execution"], "execution",
                                           v.NETWORKS["execution"][1]))
        self.assertFalse(v.ipv6_layout(cs, {"EnableIPv6": False}, "execution",
                                       v.NETWORKS["execution"][1]))
        self.assertFalse(v.ipv6_layout(cs, {}, "execution", v.NETWORKS["execution"][1]))

    def test_restricted_outcomes(self):
        p = fixture()[0]["pctx"]
        with patch.object(v, "probe", return_value=False) as probe, \
             patch.object(v, "host_reachable", return_value=True) as baseline:
            self.assertEqual(v.restricted_ipv6(p, [], 443), "NO_TARGET")
            probe.assert_not_called()
            self.assertEqual(v.restricted_ipv6(p, ["2001:db8::1"], 443), "BLOCKED")
            baseline.return_value = False
            self.assertEqual(v.restricted_ipv6(p, ["2001:db8::1"], 443), "BASELINE_UNAVAILABLE")
            probe.return_value = True
            self.assertEqual(v.restricted_ipv6(p, ["2001:db8::1"], 443), "REACHABLE")

    def test_full_ipv6_checks(self):
        cs, nets = fixture()
        with patch.object(v, "source_ipv6", return_value=True) as source, \
             patch.object(v, "probe", return_value=False) as probe, \
             patch.object(v, "host_reachable", return_value=True), \
             patch.object(v, "resolved_ipv6", return_value=[]), \
             patch.object(v, "lan_ipv6", return_value=["2001:db8::3"]):
            result = v.ipv6_connectivity_checks(cs, nets, "192.0.2.1")
            self.assertEqual(result["ipv6_admin"], "BLOCKED")
            self.assertEqual(result["ipv6_nas_api"], "NO_TARGET")
            self.assertEqual(result["ipv6_nas_lan_https"], "BLOCKED")
            self.assertEqual(result["ipv6_external"], "BLOCKED")
            self.assertTrue(result["ipv6_raw_peer_unreachable"])
            self.assertEqual(source.call_count, 3)
            raw = [call for call in probe.call_args_list if call.args[-1] == 18080]
            self.assertEqual(len(raw), 2)
            self.assertEqual(v.assessment(result), "PASS")
            source.return_value = False
            self.assertEqual(v.assessment(v.ipv6_connectivity_checks(cs, nets, "192.0.2.1")),
                             "UNVERIFIED")
            source.return_value = True
            probe.return_value = True
            self.assertEqual(v.assessment(v.ipv6_connectivity_checks(cs, nets, "192.0.2.1")), "FAIL")

    def test_absent_and_partial_networks(self):
        cs, nets = fixture()
        for n in nets.values():
            n["EnableIPv6"] = False
        self.assertEqual(v.ipv6_connectivity_checks(cs, nets, "192.0.2.1"),
                         {"ipv6_scope": "NO_CONFIGURED_IPV6"})
        nets["execution"]["EnableIPv6"] = True
        self.assertEqual(v.ipv6_connectivity_checks(cs, nets, "192.0.2.1"),
                         {"ipv6_scope": "UNVERIFIED"})

    def test_dns_no_target_vs_failure(self):
        self.assertEqual(v.resolved_ipv6("192.0.2.1", 443), [])
        self.assertEqual(v.resolved_ipv6("2001:db8::1", 443), ["2001:db8::1"])
        with patch.object(socket, "getaddrinfo", side_effect=socket.gaierror(socket.EAI_NONAME, "none")):
            self.assertEqual(v.resolved_ipv6("nas.invalid", 443), [])
        with patch.object(socket, "getaddrinfo", side_effect=socket.gaierror(socket.EAI_AGAIN, "retry")):
            with self.assertRaises(socket.gaierror):
                v.resolved_ipv6("nas.invalid", 443)

    def test_unknown_never_qualifies_as_blocked(self):
        self.assertEqual(v.assessment({}), "UNVERIFIED")
        for value in ("BASELINE_UNAVAILABLE", "UNVERIFIED", None):
            self.assertEqual(v.assessment({"ipv4": True, "ipv6": value}), "UNVERIFIED")
        self.assertEqual(v.assessment({"ipv4": False, "ipv6": "BLOCKED"}), "FAIL")
        self.assertEqual(v.assessment({"ipv4": True, "ipv6": "REACHABLE"}), "FAIL")
