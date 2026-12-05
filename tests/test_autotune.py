"""
Tests for autotune.py: TLS 1.3 testing, strategy ranking, and TTL tuning.
"""

import os
import sys
import socket
import threading
import unittest
from unittest.mock import patch, MagicMock

# Ensure root dir and py_modules are in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_MODULES = os.path.join(BASE_DIR, "py_modules")
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if PY_MODULES not in sys.path:
    sys.path.insert(0, PY_MODULES)

from zapret_deck.autotune import (
    clean_host,
    inject_ttl,
    inject_ttl_into_args,
    check_tls_handshake,
    probe_tls13,
    find_best_ttl,
    test_connectivity,
    AutotuneManager,
    AutotuneConfig,
    TLSCheckResult,
    StrategyRankResult,
    CheckStatus,
    QuicEndpoint,
    DomainProtocolCheck,
    HttpProbeResult,
    QUIC_INITIAL_SALT,
    hkdf_extract,
    hkdf_expand_label,
    derive_initial_keys,
    encode_varint,
    decode_varint,
    build_initial_packet,
    build_quic_probe_packet,
    is_quic_probe_response,
    advertised_quic_endpoints,
    probe_quic,
    check_domain_protocols,
    reconcile_support,
)


class TestAutotune(unittest.TestCase):
    def test_clean_host(self):
        self.assertEqual(clean_host("https://www.youtube.com/watch?v=1"), "www.youtube.com")
        self.assertEqual(clean_host("http://google.com"), "google.com")
        self.assertEqual(clean_host("discord.com:443"), "discord.com")
        self.assertEqual(clean_host("  gateway.discord.gg  "), "gateway.discord.gg")

    def test_inject_ttl(self):
        # 1. Single profile without existing TTL
        strat1 = "--filter-tcp=80,443 --dpi-desync=fake --dpi-desync-repeats=6"
        res1 = inject_ttl(strat1, 8)
        self.assertIn("--dpi-desync-ttl=8", res1)

        # 2. Strategy with existing TTL -> replace
        strat2 = "--filter-tcp=80,443 --dpi-desync=fake --dpi-desync-ttl=3 --dpi-desync-fooling=ts"
        res2 = inject_ttl(strat2, 12)
        self.assertIn("--dpi-desync-ttl=12", res2)
        self.assertNotIn("--dpi-desync-ttl=3", res2)

        # 3. Multi-profile with --new
        strat3 = (
            "--filter-tcp=80,443 --dpi-desync=fake --new "
            "--filter-udp=443 --dpi-desync=fake --dpi-desync-ttl=5"
        )
        res3 = inject_ttl(strat3, 10)
        tokens = res3.split()
        ttl_tokens = [t for t in tokens if t.startswith("--dpi-desync-ttl=")]
        self.assertEqual(len(ttl_tokens), 2)
        self.assertTrue(all(t == "--dpi-desync-ttl=10" for t in ttl_tokens))

        # 4. Clamping
        self.assertIn("--dpi-desync-ttl=1", inject_ttl(strat1, -5))
        self.assertIn("--dpi-desync-ttl=255", inject_ttl(strat1, 999))

        # 5. v2 (nfqws2) strategy TTL injection preserves quotes and removes v1 TTL flags
        strat_v2 = (
            '--lua-init="@%LUA%blobs.lua" --name="Discord media" --filter-udp=443 '
            '--dpi-desync-ttl=9 --lua-desync=fake:blob=quic_google:ip_ttl=4'
        )
        res_v2 = inject_ttl(strat_v2, 6)
        self.assertIn('--lua-init="@%LUA%blobs.lua"', res_v2)
        self.assertIn('--name="Discord media"', res_v2)
        self.assertIn("--lua-desync=fake:blob=quic_google:ip_autottl=1,6-20:ip6_autottl=1,6-20", res_v2)
        self.assertNotIn("--dpi-desync-ttl=", res_v2)
        self.assertNotIn("ip_ttl=4", res_v2)

    @patch("ssl.SSLContext.wrap_socket")
    @patch("socket.socket")
    @patch("socket.getaddrinfo")
    def test_check_tls_handshake_mock_success(self, mock_getaddrinfo, mock_socket, mock_wrap):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.180.14", 443))
        ]
        mock_raw_sock = MagicMock()
        mock_socket.return_value = mock_raw_sock

        mock_ssock = MagicMock()
        mock_ssock.version.return_value = "TLSv1.3"
        mock_wrap.return_value.__enter__.return_value = mock_ssock

        res = check_tls_handshake("www.google.com")
        self.assertTrue(res.success)
        self.assertEqual(res.tls_version, "TLSv1.3")
        self.assertEqual(res.host, "www.google.com")
        self.assertGreaterEqual(res.latency_ms, 0.0)

    @patch("socket.socket")
    @patch("socket.getaddrinfo")
    def test_check_tls_handshake_mock_failure(self, mock_getaddrinfo, mock_socket):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.180.14", 443))
        ]
        mock_raw_sock = MagicMock()
        mock_raw_sock.connect.side_effect = TimeoutError("Connection timed out")
        mock_socket.return_value = mock_raw_sock

        res = check_tls_handshake("www.youtube.com")
        self.assertFalse(res.success)
        self.assertIn("timed out", res.error.lower())

    @patch("zapret_deck.autotune.check_tls_handshake")
    def test_test_connectivity(self, mock_check):
        def side_effect(host, **kwargs):
            if "youtube" in host:
                return TLSCheckResult(host=host, port=443, success=True, latency_ms=45.0, tls_version="TLSv1.3")
            return TLSCheckResult(host=host, port=443, success=False, latency_ms=100.0, error="RST")

        mock_check.side_effect = side_effect
        res = test_connectivity(["www.youtube.com", "discord.com"])
        self.assertTrue(res["success"])
        self.assertEqual(res["success_count"], 1)
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["success_rate"], 0.5)
        self.assertEqual(res["avg_latency_ms"], 45.0)

    @patch("zapret_deck.autotune.test_connectivity")
    def test_rank_strategies(self, mock_test):
        mock_manager = MagicMock()

        strategies = [
            {"name": "StratBad", "args": "--filter-tcp=80,443 --dpi-desync=fake"},
            {"name": "StratGood", "args": "--filter-tcp=80,443 --dpi-desync=fake,split2"},
            {"name": "StratBest", "args": "--filter-tcp=80,443 --dpi-desync=multisplit"},
        ]

        def side_effect(targets, **kwargs):
            # Inspect what strategy zapret_manager was started with
            current_call_args = mock_manager.start.call_args[0][0]
            if "multisplit" in current_call_args:
                return {"success": True, "success_rate": 1.0, "avg_latency_ms": 40.0}
            elif "fake,split2" in current_call_args:
                return {"success": True, "success_rate": 1.0, "avg_latency_ms": 95.0}
            else:
                return {"success": False, "success_rate": 0.0, "avg_latency_ms": 0.0}

        mock_test.side_effect = side_effect

        auto_mgr = AutotuneManager(zapret_manager=mock_manager)
        ranked = auto_mgr.rank_strategies(strategies, delay_after_start=0.0)

        self.assertEqual(len(ranked), 3)
        self.assertEqual(ranked[0]["name"], "StratBest")
        self.assertEqual(ranked[1]["name"], "StratGood")
        self.assertEqual(ranked[2]["name"], "StratBad")

    @patch("zapret_deck.autotune.test_connectivity")
    def test_tune_ttl(self, mock_test):
        mock_manager = MagicMock()
        base_args = "--filter-tcp=80,443 --dpi-desync=fake"

        def side_effect(targets, **kwargs):
            current_call_args = mock_manager.start.call_args[0][0]
            # TTL=4 works best
            if "--dpi-desync-ttl=4" in current_call_args:
                return {"success": True, "success_rate": 1.0, "avg_latency_ms": 35.0}
            elif "--dpi-desync-ttl=3" in current_call_args:
                return {"success": True, "success_rate": 0.5, "avg_latency_ms": 60.0}
            else:
                return {"success": False, "success_rate": 0.0, "avg_latency_ms": 0.0}

        mock_test.side_effect = side_effect

        auto_mgr = AutotuneManager(zapret_manager=mock_manager)
        res = auto_mgr.tune_ttl(base_args, ttl_range=range(1, 6), delay_after_start=0.0)

        self.assertTrue(res["success"])
        self.assertEqual(res["best_ttl"], 4)
        self.assertIn("--dpi-desync-ttl=4", res["best_strategy_args"])
        self.assertEqual(res["best_success_rate"], 1.0)
        self.assertEqual(res["best_latency_ms"], 35.0)


class TestAsyncAutotune(unittest.IsolatedAsyncioTestCase):
    @patch("zapret_deck.autotune.test_connectivity_async")
    async def test_rank_strategies_async(self, mock_test_async):
        mock_manager = MagicMock()
        strategies = [
            {"name": "Strat1", "args": "--dpi-desync=fake"},
            {"name": "Strat2", "args": "--dpi-desync=split2"},
        ]

        async def side_effect(targets, **kwargs):
            call_args = mock_manager.start.call_args[0][0]
            if "split2" in call_args:
                return {"success": True, "success_rate": 1.0, "avg_latency_ms": 30.0}
            return {"success": True, "success_rate": 0.5, "avg_latency_ms": 80.0}

        mock_test_async.side_effect = side_effect

        auto_mgr = AutotuneManager(zapret_manager=mock_manager)
        ranked = await auto_mgr.rank_strategies_async(strategies, delay_after_start=0.0)

        self.assertEqual(ranked[0]["name"], "Strat2")
        self.assertEqual(ranked[1]["name"], "Strat1")

    @patch("zapret_deck.autotune.test_connectivity_async")
    async def test_tune_ttl_async(self, mock_test_async):
        mock_manager = MagicMock()
        base_args = "--filter-tcp=80,443 --dpi-desync=fake"

        async def side_effect(targets, **kwargs):
            call_args = mock_manager.start.call_args[0][0]
            if "--dpi-desync-ttl=7" in call_args:
                return {"success": True, "success_rate": 1.0, "avg_latency_ms": 25.0}
            return {"success": False, "success_rate": 0.0, "avg_latency_ms": 0.0}

        mock_test_async.side_effect = side_effect

        auto_mgr = AutotuneManager(zapret_manager=mock_manager)
        res = await auto_mgr.tune_ttl_async(base_args, ttl_range=[5, 6, 7, 8], delay_after_start=0.0)

        self.assertTrue(res["success"])
        self.assertEqual(res["best_ttl"], 7)
        self.assertIn("--dpi-desync-ttl=7", res["best_strategy_args"])


class TestQuicInitialVector(unittest.TestCase):
    """RFC 9001 Appendix A.2 vector and QUIC v1 UDP probe verification."""

    INITIAL_SECRET = "7db5df06e7a69e432496adedb00851923595221596ae2ae9fb8115c1e9ed0a44"
    CLIENT_INITIAL_SECRET = "c00cf151ca5be075ed0ebfb5c80323c42d6b7db67881289af4008f1f6c357aea"
    CLIENT_INITIAL_KEY = "1f369613dd76d5467730efcbe3b1a22d"
    CLIENT_INITIAL_IV = "fa044b2f42a3fd3b46fb255c"
    CLIENT_INITIAL_HP = "9f50449e04a0e810283a1e9933adedd2"
    A2_PAYLOAD = (
        "060040f1010000ed0303ebf8fa56f12939b9584a3896472ec40bb863cfd3e86804fe3a47f06a2b69"
        "484c00000413011302010000c000000010000e00000b6578616d706c652e636f6dff01000100000a"
        "00080006001d0017001800100007000504616c706e000500050100000000003300260024001d0020"
        "9370b2c9caa47fbabaf4559fedba753de171fa71f50f1ce15d43e994ec74d748002b000302030400"
        "0d0010000e0403050306030203080408050806002d00020101001c00024001003900320408ffffffff"
        "ffffffff05048000ffff07048000ffff0801100104800075300901100f088394c8f03e5157080604"
        "8000ffff"
    )
    A2_PACKET = (
        "c000000001088394c8f03e5157080000449e7b9aec34d1b1c98dd7689fb8ec11d242b123dc9bd8ba"
        "b936b47d92ec356c0bab7df5976d27cd449f63300099f3991c260ec4c60d17b31f8429157bb35a12"
        "82a643a8d2262cad67500cadb8e7378c8eb7539ec4d4905fed1bee1fc8aafba17c750e2c7ace01e6"
        "005f80fcb7df621230c83711b39343fa028cea7f7fb5ff89eac2308249a02252155e2347b63d58c5"
        "457afd84d05dfffdb20392844ae812154682e9cf012f9021a6f0be17ddd0c2084dce25ff9b06cde5"
        "35d0f920a2db1bf362c23e596d11a4f5a6cf3948838a3aec4e15daf8500a6ef69ec4e3feb6b1d98e"
        "610ac8b7ec3faf6ad760b7bad1db4ba3485e8a94dc250ae3fdb41ed15fb6a8e5eba0fc3dd60bc8e3"
        "0c5c4287e53805db059ae0648db2f64264ed5e39be2e20d82df566da8dd5998ccabdae053060ae6c"
        "7b4378e846d29f37ed7b4ea9ec5d82e7961b7f25a9323851f681d582363aa5f89937f5a67258bf63"
        "ad6f1a0b1d96dbd4faddfcefc5266ba6611722395c906556be52afe3f565636ad1b17d508b73d874"
        "3eeb524be22b3dcbc2c7468d54119c7468449a13d8e3b95811a198f3491de3e7fe942b330407abf82"
        "a4ed7c1b311663ac69890f4157015853d91e923037c227a33cdd5ec281ca3f79c44546b9d90ca00f0"
        "64c99e3dd97911d39fe9c5d0b23a229a234cb36186c4819e8b9c5927726632291d6a418211cc2962e"
        "20fe47feb3edf330f2c603a9d48c0fcb5699dbfe5896425c5bac4aee82e57a85aaf4e2513e4f0579"
        "6b07ba2ee47d80506f8d2c25e50fd14de71e6c418559302f939b0e1abd576f279c4b2e0feb85c1f2"
        "8ff18f58891ffef132eef2fa09346aee33c28eb130ff28f5b766953334113211996d20011a198e3fc"
        "433f9f2541010ae17c1bf202580f6047472fb36857fe843b19f5984009ddc324044e847a4f4a0ab34"
        "f719595de37252d6235365e9b84392b061085349d73203a4a13e96f5432ec0fd4a1ee65accdd5e390"
        "4df54c1da510b0ff20dcc0c77fcb2c0e0eb605cb0504db87632cf3d8b4dae6e705769d1de35427012"
        "3cb11450efc60ac47683d7b8d0f811365565fd98c4c8eb936bcab8d069fc33bd801b03adea2e1fbc5"
        "aa463d08ca19896d2bf59a071b851e6c239052172f296bfb5e72404790a2181014f3b94a4e97d117b"
        "438130368cc39dbb2d198065ae3986547926cd2162f40a29f0c3c8745c0f50fba3852e566d44575c2"
        "9d39a03f0cda721984b6f440591f355e12d439ff150aab7613499dbd49adabc8676eef023b15b65bf"
        "c5ca06948109f23f350db82123535eb8a7433bdabcb909271a6ecbcb58b936a88cd4e8f2e6ff58001"
        "75f113253d8fa9ca8885c2f552e657dc603f252e1a8e308f76f0be79e2fb8f5d5fbbe2e30ecadd220"
        "723c8c0aea8078cdfcb3868263ff8f0940054da48781893a7e49ad5aff4af300cd804a6b6279ab3ff"
        "3afb64491c85194aab760d58a606654f9f4400e8b38591356fbf6425aca26dc85244259ff2b19c41b"
        "9f96f3ca9ec1dde434da7d2d392b905ddf3d1f9af93d1af5950bd493f5aa731b4056df31bd267b6b9"
        "0a079831aaf579be0a39013137aac6d404f518cfd46840647e78bfe706ca4cf5e9c5453e9f7cfd2b8"
        "b4c8d169a44e55c88d4a9a7f9474241e221af44860018ab0856972e194cd934"
    )

    def test_derive_initial_keys_rfc9001_a2(self):
        dcid = bytes.fromhex("8394c8f03e515708")
        initial_secret = hkdf_extract(QUIC_INITIAL_SALT, dcid)
        self.assertEqual(initial_secret.hex(), self.INITIAL_SECRET)
        client_secret = hkdf_expand_label(initial_secret, "client in", b"", 32)
        self.assertEqual(client_secret.hex(), self.CLIENT_INITIAL_SECRET)
        keys = derive_initial_keys(dcid)
        self.assertEqual(keys.key.hex(), self.CLIENT_INITIAL_KEY)
        self.assertEqual(keys.iv.hex(), self.CLIENT_INITIAL_IV)
        self.assertEqual(keys.hp.hex(), self.CLIENT_INITIAL_HP)

    def test_varint_roundtrip(self):
        self.assertEqual(encode_varint(0).hex(), "00")
        self.assertEqual(encode_varint(1182).hex(), "449e")
        self.assertEqual(encode_varint(37).hex(), "25")
        self.assertEqual(decode_varint(bytes.fromhex("449e")), (1182, 2))

    def test_rfc9001_appendix_a2_full_packet(self):
        dcid = bytes.fromhex("8394c8f03e515708")
        frames = bytes.fromhex(self.A2_PAYLOAD).ljust(1162, b"\x00")
        pkt = build_initial_packet(dcid, b"", 2, 4, frames)
        self.assertEqual(len(pkt), 1200)
        self.assertEqual(pkt.hex(), self.A2_PACKET)

    def test_probe_packet_and_response_validation(self):
        pkt, dcid, scid = build_quic_probe_packet("www.google.com")
        self.assertEqual(len(pkt), 1200)
        # Valid server Initial response (token_len=0, length=20)
        srv_init = bytes([0xC0]) + b"\x00\x00\x00\x01" + bytes([len(scid)]) + scid + b"\x04srv1" + b"\x00" + bytes([20]) + (b"\xAA" * 20)
        self.assertTrue(is_quic_probe_response(srv_init, dcid, scid))
        # Valid Retry response (source != client_dcid, >16 bytes token+tag)
        retry = bytes([0xF0]) + b"\x00\x00\x00\x01" + bytes([len(scid)]) + scid + b"\x04srv2" + (b"\xBB" * 24)
        self.assertTrue(is_quic_probe_response(retry, dcid, scid))
        # Version Negotiation (version=0) must NOT count as reply
        vn = bytes([0xC0]) + b"\x00\x00\x00\x00" + bytes([len(scid)]) + scid + b"\x04srv1\x00\x00\x00\x01"
        self.assertFalse(is_quic_probe_response(vn, dcid, scid))

    def test_live_loopback_udp_probe_reply_and_timeout(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]

        def responder():
            srv.settimeout(2.0)
            try:
                data, client_addr = srv.recvfrom(2048)
                self.assertEqual(len(data), 1200)
                dcid_len = data[5]
                scid_len_off = 6 + dcid_len
                scid_len = data[scid_len_off]
                c_scid = data[scid_len_off + 1 : scid_len_off + 1 + scid_len]
                reply = bytes([0xC0]) + b"\x00\x00\x00\x01" + bytes([len(c_scid)]) + c_scid + b"\x04srv9" + b"\x00" + bytes([24]) + (b"\x55" * 24)
                srv.sendto(reply, client_addr)
            finally:
                srv.close()

        t = threading.Thread(target=responder, daemon=True)
        t.start()
        res = probe_quic("127.0.0.1", port=port, server_name="example.com", attempts=1, timeout=1.0)
        t.join(timeout=2.0)
        self.assertTrue(res.success)
        self.assertEqual(res.status, CheckStatus.PASS)
        self.assertEqual(res.outcome, "Reply")

        # Silent UDP port should report Fail / NoReply
        silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        silent.bind(("127.0.0.1", 0))
        silent_port = silent.getsockname()[1]
        try:
            fail_res = probe_quic("127.0.0.1", port=silent_port, server_name="example.com", attempts=1, timeout=0.15)
        finally:
            silent.close()
        self.assertFalse(fail_res.success)
        self.assertEqual(fail_res.status, CheckStatus.FAIL)
        self.assertEqual(fail_res.outcome, "NoReply")


class TestAltSvcParsing(unittest.TestCase):
    """RFC 7838 Alt-Svc header extraction tests."""

    def test_extracts_h3_endpoints_and_deduplicates(self):
        headers = [
            'h2=":443", h3=":443"; ma=2592000, h3-29=":443"; ma=2592000',
            'h3="edge.youtube.com:8443"; ma=3600, h3=":443"',
        ]
        eps = advertised_quic_endpoints("www.youtube.com", headers)
        self.assertEqual(
            eps,
            [
                QuicEndpoint(host="www.youtube.com", port=443),
                QuicEndpoint(host="edge.youtube.com", port=8443),
            ],
        )

    def test_clear_and_ma_zero_invalidation(self):
        self.assertEqual(
            advertised_quic_endpoints("example.com", ['h3=":443", clear, h3=":8443"']),
            [],
        )
        self.assertEqual(
            advertised_quic_endpoints("example.com", ['h3=":443"; ma=0, h3=":8443"; ma=10']),
            [QuicEndpoint(host="example.com", port=8443)],
        )

    def test_ipv6_quoted_and_malformed_alternatives(self):
        eps = advertised_quic_endpoints(
            "example.com",
            ['h3="[2001:db8::1]:8443", h3="bad:0", h3="unbracketed:ipv6:443", h3="valid.example:443"; persist=1'],
        )
        self.assertEqual(
            eps,
            [
                QuicEndpoint(host="2001:db8::1", port=8443),
                QuicEndpoint(host="valid.example", port=443),
            ],
        )


class TestCheckStatusAggregation(unittest.TestCase):
    """CheckStatus aggregation and support reconciliation tests."""

    def test_aggregate_rules(self):
        self.assertEqual(CheckStatus.aggregate([]), CheckStatus.SKIP)
        self.assertEqual(CheckStatus.aggregate([CheckStatus.PASS, CheckStatus.NOT_ADVERTISED]), CheckStatus.PASS)
        self.assertEqual(CheckStatus.aggregate([CheckStatus.PASS, CheckStatus.UNSUPPORTED, CheckStatus.SKIP]), CheckStatus.PASS)
        self.assertEqual(CheckStatus.aggregate([CheckStatus.NOT_ADVERTISED, CheckStatus.UNSUPPORTED, CheckStatus.SKIP]), CheckStatus.NOT_ADVERTISED)
        self.assertEqual(CheckStatus.aggregate([CheckStatus.PASS, CheckStatus.FAIL]), CheckStatus.FAIL)
        self.assertEqual(CheckStatus.aggregate([CheckStatus.PASS, CheckStatus.UNKNOWN]), CheckStatus.UNKNOWN)
        self.assertEqual(CheckStatus.aggregate([CheckStatus.FAIL, CheckStatus.ERROR]), CheckStatus.ERROR)

    def test_domain_protocol_check_passes(self):
        ok_no_h3 = DomainProtocolCheck(domain="a.com", tls13=CheckStatus.PASS, quic=CheckStatus.NOT_ADVERTISED)
        self.assertTrue(ok_no_h3.passes())

        fail_quic = DomainProtocolCheck(domain="a.com", tls13=CheckStatus.PASS, quic=CheckStatus.FAIL)
        self.assertFalse(fail_quic.passes())

        only_excluded = DomainProtocolCheck(domain="a.com", tls13=CheckStatus.UNSUPPORTED, quic=CheckStatus.NOT_ADVERTISED)
        self.assertFalse(only_excluded.passes())

    def test_reconcile_support_upgrades_contradictions(self):
        s1 = [DomainProtocolCheck(domain="yt.com", tls13=CheckStatus.PASS, quic=CheckStatus.NOT_ADVERTISED)]
        s2 = [DomainProtocolCheck(domain="yt.com", tls13=CheckStatus.PASS, quic=CheckStatus.FAIL)]
        reconcile_support([s1, s2])
        self.assertEqual(s1[0].quic, CheckStatus.UNKNOWN)
        self.assertFalse(s1[0].passes())


class TestMultiprotocolAutotune(unittest.TestCase):
    """Integration tests for HTTPS Alt-Svc -> QUIC probing and AutotuneManager."""

    @patch("zapret_deck.autotune.test_quic_endpoints")
    @patch("zapret_deck.autotune.probe_https")
    def test_check_domain_protocols_discovers_alt_svc_and_probes_quic(self, mock_https, mock_quic):
        mock_https.return_value = HttpProbeResult(
            status=CheckStatus.PASS,
            quic_endpoints=[QuicEndpoint(host="www.youtube.com", port=443)],
            quic_advertised=True,
            latency_ms=22.0,
            tls_version="TLSv1.3",
        )
        mock_quic.return_value = (CheckStatus.PASS, 18.0, None)

        dc = check_domain_protocols("www.youtube.com", check_tls13=True, check_quic=True)
        self.assertTrue(dc.passes())
        self.assertEqual(dc.tls13, CheckStatus.PASS)
        self.assertEqual(dc.quic, CheckStatus.PASS)
        mock_quic.assert_called_once()

    @patch("zapret_deck.autotune.test_quic_endpoints")
    @patch("zapret_deck.autotune.probe_https")
    def test_autotune_manager_with_quic_and_reconciliation(self, mock_https, mock_quic):
        mock_mgr = MagicMock()
        strategies = [
            {"name": "TcpOnly", "args": "--filter-tcp=443 --dpi-desync=split2"},
            {"name": "TcpAndQuic", "args": "--filter-tcp=443 --dpi-desync=split2 --new --filter-udp=443 --dpi-desync=fake"},
        ]

        def https_side_effect(host, **kwargs):
            return HttpProbeResult(
                status=CheckStatus.PASS,
                quic_endpoints=[QuicEndpoint(host=host, port=443)],
                quic_advertised=True,
                latency_ms=25.0,
                tls_version="TLSv1.3",
            )

        def quic_side_effect(domain, endpoints, **kwargs):
            cur_args = mock_mgr.start.call_args[0][0]
            if "--filter-udp=443" in cur_args:
                return CheckStatus.PASS, 15.0, None
            return CheckStatus.FAIL, 200.0, "NoReply"

        mock_https.side_effect = https_side_effect
        mock_quic.side_effect = quic_side_effect

        auto_mgr = AutotuneManager(
            zapret_manager=mock_mgr,
            default_targets=["www.youtube.com", "www.google.com"],
            check_tls13=True,
            check_quic=True,
        )
        ranked = auto_mgr.rank_strategies(strategies, delay_after_start=0.0)
        self.assertEqual(ranked[0]["name"], "TcpAndQuic")
        self.assertTrue(ranked[0]["success"])
        self.assertEqual(ranked[0]["status"], "Pass")
        self.assertIn("TLS13", ranked[0]["protocols_working"])
        self.assertIn("QUIC", ranked[0]["protocols_working"])
        self.assertFalse(ranked[1]["success"])
        self.assertEqual(ranked[1]["protocols"]["quic"], "Fail")

    def test_compatibility_aliases_exist(self):
        self.assertEqual(inject_ttl_into_args("--dpi-desync=fake", 5), inject_ttl("--dpi-desync=fake", 5))
        self.assertTrue(callable(probe_tls13))
        self.assertTrue(callable(find_best_ttl))
        res = StrategyRankResult(name="S1", args="--dpi-desync=fake", success=True, success_rate=1.0, avg_latency_ms=10.0)
        self.assertEqual(res.to_dict()["name"], "S1")
        cfg = AutotuneConfig()
        self.assertTrue(cfg.check_quic and cfg.check_tls13)

    def test_http_header_alt_svc_extraction_via_socketpair(self):
        from zapret_deck.autotune import _send_http_get_headers

        client_sock, server_sock = socket.socketpair()
        try:
            def serve():
                server_sock.recv(1024)
                server_sock.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Alt-Svc: h2=\":443\", h3=\":443\"; ma=3600\r\n"
                    b"Alt-Svc: h3=\"alt.example.org:8443\"\r\n"
                    b"Content-Length: 0\r\n\r\n"
                )
                server_sock.close()

            t = threading.Thread(target=serve, daemon=True)
            t.start()
            status, headers = _send_http_get_headers(client_sock, "example.org")
            t.join(timeout=1.0)
        finally:
            client_sock.close()

        self.assertEqual(status, 200)
        eps = advertised_quic_endpoints("example.org", headers)
        self.assertEqual(
            eps,
            [
                QuicEndpoint(host="example.org", port=443),
                QuicEndpoint(host="alt.example.org", port=8443),
            ],
        )

    @patch("zapret_deck.autotune.test_quic_endpoints")
    @patch("zapret_deck.autotune.probe_https")
    def test_rank_strategies_reconciles_contradictory_not_advertised(self, mock_https, mock_quic):
        mock_mgr = MagicMock()
        strategies = [
            {"name": "StratHiddenAd", "args": "--filter-tcp=443"},
            {"name": "StratAdvertisedFail", "args": "--filter-tcp=443 --dpi-desync=split2"},
        ]

        def https_side_effect(host, **kwargs):
            cur_args = mock_mgr.start.call_args[0][0]
            if "split2" in cur_args:
                return HttpProbeResult(
                    status=CheckStatus.PASS,
                    quic_endpoints=[QuicEndpoint(host=host, port=443)],
                    quic_advertised=True,
                )
            return HttpProbeResult(status=CheckStatus.PASS, quic_endpoints=[], quic_advertised=False)

        mock_https.side_effect = https_side_effect
        mock_quic.return_value = (CheckStatus.FAIL, 50.0, "NoReply")

        mgr = AutotuneManager(zapret_manager=mock_mgr, default_targets=["example.com"], check_tls13=True, check_quic=True)
        ranked = mgr.rank_strategies(strategies, delay_after_start=0.0)
        by_name = {item["name"]: item for item in ranked}
        # StratHiddenAd's NotAdvertised must become Unknown -> strategy must NOT pass
        self.assertFalse(by_name["StratHiddenAd"]["success"])
        self.assertEqual(by_name["StratHiddenAd"]["protocols"]["quic"], "Unknown")

    @patch("zapret_deck.autotune.test_connectivity")
    def test_v2_rank_and_ttl_tune(self, mock_test):
        mock_mgr = MagicMock()
        v2_args = '--lua-init="@%LUA%blobs.lua" --filter-udp=443 --lua-desync=fake:blob=ACTIVE_GAME'

        def rank_side_effect(targets, **kwargs):
            return {"success": True, "success_rate": 1.0, "avg_latency_ms": 20.0}

        mock_test.side_effect = rank_side_effect
        auto_mgr = AutotuneManager(zapret_manager=mock_mgr)
        ranked = auto_mgr.rank_strategies(
            [{"name": "Flowseal v2", "args": v2_args}],
            delay_after_start=0.0,
        )
        self.assertEqual(ranked[0]["generation"], "v2")
        self.assertTrue(ranked[0]["success"])

        def ttl_side_effect(targets, **kwargs):
            cur = mock_mgr.start.call_args[0][0]
            if "ip_autottl=1,5-20" in cur:
                return {"success": True, "success_rate": 1.0, "avg_latency_ms": 18.0}
            return {"success": False, "success_rate": 0.0, "avg_latency_ms": 0.0}

        mock_test.side_effect = ttl_side_effect
        ttl_res = auto_mgr.tune_ttl(v2_args, ttl_range=[4, 5, 6], delay_after_start=0.0)
        self.assertTrue(ttl_res["success"])
        self.assertEqual(ttl_res["best_ttl"], 5)
        self.assertIn("ip_autottl=1,5-20:ip6_autottl=1,5-20", ttl_res["best_strategy_args"])
        self.assertNotIn("--dpi-desync-ttl", ttl_res["best_strategy_args"])


if __name__ == "__main__":
    unittest.main()
