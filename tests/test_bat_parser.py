"""
Tests for bat_parser, fakes_manager, and ZapretManager integration.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

# Ensure root dir and py_modules are in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_MODULES = os.path.join(BASE_DIR, "py_modules")
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if PY_MODULES not in sys.path:
    sys.path.insert(0, PY_MODULES)

from zapret_deck.bat_parser import (
    parse_strategy_string,
    parse_bat_content,
    parse_bat_file,
    extract_ports,
    clean_tokens,
    normalize_path_token,
    inject_v2_ttl,
    DEFAULT_TCP_PORTS,
    DEFAULT_UDP_PORTS,
)
from zapret_deck.fakes_manager import (
    FakesManager,
    ACTIVE_DISCORD_FAKE_NAME,
    DEFAULT_DISCORD_FAKE_SOURCE,
    GAME_FILTER_UDP_PORTS,
    GAME_FILTER_TCP_PORTS,
)
from zapret_deck.zapret_manager import ZapretManager, FWMARK, ACTIVE_GAME_FAKE_NAME


class TestBatParser(unittest.TestCase):
    def test_parse_simple_strategy(self):
        cmd = "--filter-tcp=80,443 --lua-desync=multisplit:pos=1"
        res = parse_strategy_string(cmd)
        self.assertEqual(res.tcp_ports, "80,443")
        self.assertEqual(res.udp_ports, DEFAULT_UDP_PORTS)
        self.assertIn("--filter-tcp=80,443", res.clean_args)
        self.assertIn("--lua-desync=multisplit:pos=1", res.clean_args)
        self.assertEqual(res.clean_args_list, ["--filter-tcp=80,443", "--lua-desync=multisplit:pos=1"])

    def test_extract_wf_ports(self):
        cmd = (
            "--wf-tcp=80,443,2053,8443 --wf-udp=443,19294-19344,50000-50100 "
            "--filter-tcp=80,443 --dpi-desync=fake"
        )
        res = parse_strategy_string(cmd)
        self.assertEqual(res.tcp_ports, "80,443,2053,8443")
        self.assertEqual(res.udp_ports, "443,19294-19344,50000-50100")
        self.assertNotIn("--wf-tcp", res.clean_args)
        self.assertNotIn("--wf-udp", res.clean_args)
        self.assertNotIn("--wf-tcp", " ".join(res.clean_args_list))
        self.assertNotIn("--wf-udp", " ".join(res.clean_args_list))

    def test_port_fallback_from_filter(self):
        cmd = (
            "--filter-tcp=80,443 --dpi-desync=fake --new "
            "--filter-tcp=8443,2053 --dpi-desync=split2 --new "
            "--filter-udp=443,50000-50100 --dpi-desync=fake"
        )
        res = parse_strategy_string(cmd)
        self.assertEqual(res.tcp_ports, "80,443,8443,2053")
        self.assertEqual(res.udp_ports, "443,50000-50100")

    def test_default_ports_fallback(self):
        cmd = "--dpi-desync=fake --dpi-desync-fooling=ts"
        res = parse_strategy_string(cmd)
        self.assertEqual(res.tcp_ports, DEFAULT_TCP_PORTS)
        self.assertEqual(res.udp_ports, DEFAULT_UDP_PORTS)

    def test_bat_file_line_continuation_and_comments(self):
        bat_content = """@echo off
chcp 65001 >nul
:: Discord and Youtube bypass
REM Flowseal style config
set BIN=%~dp0bin\\
set LISTS=%~dp0lists\\
set LUA=%~dp0lua\\
call service.bat load_game_filter

start "zapret" /min "%BIN%winws2.exe" ^
--wf-tcp-out=80,443,2053,8443 --wf-udp-out=443,50000-50100 ^
--lua-init=@"%LUA%blobs.lua" ^
--filter-udp=443 --hostlist="%LISTS%\\list-general.txt" --lua-desync=fake:blob=quic_google:repeats=6 --new ^
--filter-tcp=80,443 --hostlist="%~dp0lists\\list-general.txt" --lua-desync=multisplit:pos=1
"""
        res = parse_bat_content(bat_content, name="flowseal_test")
        self.assertEqual(res.name, "flowseal_test")
        self.assertEqual(res.tcp_ports, "80,443,2053,8443")
        self.assertEqual(res.udp_ports, "443,50000-50100")
        self.assertNotIn("start", res.clean_args)
        self.assertNotIn("winws2", res.clean_args)
        self.assertNotIn("/min", res.clean_args)
        self.assertNotIn("--wf-tcp-out", res.clean_args)
        self.assertIn('--lua-init="@%LUA%blobs.lua"', res.clean_args)
        self.assertIn('--hostlist="%LISTS%list-general.txt"', res.clean_args)
        self.assertIn("--lua-desync=fake:blob=quic_google:repeats=6", res.clean_args)

    def test_clean_empty_filters(self):
        cmd = (
            "--filter-tcp=80,443 --dpi-desync=fake --new "
            "--filter-tcp= --filter-udp= --filter-l7= --dpi-desync=fake"
        )
        res = parse_strategy_string(cmd)
        self.assertNotIn("--filter-tcp=", [t for t in res.clean_args_list if t == "--filter-tcp="])
        self.assertNotIn("--filter-udp=", [t for t in res.clean_args_list if t == "--filter-udp="])
        self.assertNotIn("--filter-l7=", [t for t in res.clean_args_list if t == "--filter-l7="])

    def test_path_normalization(self):
        tokens = [
            '--dpi-desync-fake-quic="%BIN%\\quic_initial.bin"',
            '--hostlist="%~dp0lists\\list-general.txt"',
            '--dpi-desync-fake-discord=bin/ACTIVE_DISCORD_UDP.bin',
            '--filter-tcp=80,443',
        ]
        norm = [normalize_path_token(t) for t in tokens]
        self.assertEqual(norm[0], '--dpi-desync-fake-quic="%BIN%quic_initial.bin"')
        self.assertEqual(norm[1], '--hostlist="%LISTS%list-general.txt"')
        self.assertEqual(norm[2], '--dpi-desync-fake-discord="%BIN%ACTIVE_DISCORD_UDP.bin"')
        self.assertEqual(norm[3], '--filter-tcp=80,443')

    def test_parse_bat_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".bat", delete=False) as f:
            f.write("""@echo off
start "%BIN%winws.exe" --wf-tcp=80,443 --filter-tcp=80,443 --dpi-desync=fake
""")
            temp_path = f.name

        try:
            res = parse_bat_file(temp_path)
            self.assertEqual(res.tcp_ports, "80,443")
            self.assertEqual(res.udp_ports, DEFAULT_UDP_PORTS)
            self.assertIn("--filter-tcp=80,443", res.clean_args)
        finally:
            os.remove(temp_path)

    def test_delayed_expansion_unescaping(self):
        bat = (
            '@echo off\n'
            'start "zapret" /min "%BIN%winws2.exe" --wf-tcp-out=80,443 --wf-udp-out=443 ^\n'
            '--filter-tcp=80 --lua-desync=fake:pattern=^!foo --hostlist-exclude=^!list.txt\n'
        )
        res = parse_bat_content(bat, name="delayed_test")
        self.assertEqual(res.generation, "v2")
        self.assertIn("--lua-desync=fake:pattern=!foo", res.clean_args_list)
        self.assertIn("--hostlist-exclude=!list.txt", res.clean_args_list)
        self.assertNotIn("=^!", res.clean_args)

    def test_empty_gamefilter_drops_entire_new_group(self):
        bat = """@echo off
start "zapret" /min "%BIN%winws2.exe" --wf-tcp-out=80,443,%GameFilterTCP% --wf-udp-out=443,%GameFilterUDP% %YoutubeWSOptions% ^
--lua-init=@"%LUA%blobs.lua" ^
--new ^
%YoutubeWSProfile% ^
--name="Domain TLS" ^
--filter-tcp=80,443 ^
--lua-desync=multisplit:pos=1 ^
--new ^
--name="GameFilter TCP" ^
--filter-tcp=%GameFilterTCP% ^
--ipset="%LISTS%ipset-all.txt" ^
--out-range=-n3 ^
--lua-desync=multisplit:pos=1:payload=all ^
--new ^
--name="GameFilter UDP" ^
--filter-udp=%GameFilterUDP% ^
--ipset="%LISTS%ipset-all.txt" ^
--lua-desync=fake:blob=ACTIVE_GAME:payload=all
"""
        # Disabled GameFilter (default): both GameFilter --new groups must be dropped completely
        res_off = parse_bat_content(bat, name="gf_off")
        self.assertEqual(res_off.tcp_ports, "80,443")
        self.assertEqual(res_off.udp_ports, "443")
        self.assertNotIn("GameFilter TCP", res_off.clean_args)
        self.assertNotIn("GameFilter UDP", res_off.clean_args)
        self.assertNotIn("ACTIVE_GAME", res_off.clean_args)
        self.assertNotIn("%YoutubeWSOptions%", res_off.clean_args)
        self.assertNotIn("%YoutubeWSProfile%", res_off.clean_args)
        self.assertNotEqual(res_off.clean_args_list[-1], "--new")

        # Only TCP GameFilter enabled: TCP group kept with 1024-65535, UDP group dropped
        res_tcp = parse_bat_content(bat, name="gf_tcp", gamefilter_tcp=True, gamefilter_udp=False)
        self.assertEqual(res_tcp.tcp_ports, "80,443,1024-65535")
        self.assertEqual(res_tcp.udp_ports, "443")
        self.assertIn("--name=GameFilter TCP", res_tcp.clean_args_list)
        self.assertIn("--filter-tcp=1024-65535", res_tcp.clean_args_list)
        self.assertNotIn("--name=GameFilter UDP", res_tcp.clean_args_list)

        # Legacy v1 strategy flags are stripped so they never reach nfqws2
        v1_empty = (
            "--wf-tcp=80,443 --wf-udp=443 "
            "--filter-tcp=80,443 --dpi-desync=split2 --new "
            "--filter-tcp= --ipset=\"%LISTS%ipset-all.txt\" --dpi-desync=fake,fakedsplit --new "
            "--filter-udp= --ipset=\"%LISTS%ipset-all.txt\" --dpi-desync=fake"
        )
        res_v1 = parse_strategy_string(v1_empty)
        self.assertEqual(res_v1.generation, "v1")
        self.assertEqual(res_v1.clean_args_list, ["--filter-tcp=80,443"])

    def test_v2_parsing_and_quoted_name_token(self):
        bat = """@echo off
start "zapret: general" /min "%BIN%winws2.exe" --wf-tcp-out=80,443,2053 --wf-udp-out=443,19294-19344 --wf-tcp-empty=1 ^
--lua-init=@"%LUA%blobs.lua" ^
--lua-init="zero256=string.rep(string.char(0),256)" ^
--new ^
--name="Discord media" ^
--filter-tcp=2053 ^
--out-range=-n4 ^
--payload=tls_client_hello ^
--lua-desync=multisplit:pos=1:seqovl=681:seqovl_pattern=tls_google
"""
        res = parse_bat_content(bat, name="v2_test")
        self.assertEqual(res.generation, "v2")
        self.assertEqual(res.to_dict()["generation"], "v2")
        self.assertEqual(res.tcp_ports, "80,443,2053")
        self.assertEqual(res.udp_ports, "443,19294-19344")
        self.assertNotIn("--wf-tcp-out", res.clean_args)
        self.assertNotIn("--wf-udp-out", res.clean_args)
        self.assertNotIn("--wf-tcp-empty", res.clean_args)
        self.assertIn("--lua-init=@%LUA%blobs.lua", res.clean_args_list)
        self.assertIn("--lua-init=zero256=string.rep(string.char(0),256)", res.clean_args_list)
        self.assertIn("--out-range=-n4", res.clean_args_list)
        self.assertIn("--name=Discord media", res.clean_args_list)
        self.assertNotIn("media", res.clean_args_list)

        # Round-trip through parse_strategy_string preserves generation and quoted token
        reparsed = parse_strategy_string(res.clean_args)
        self.assertEqual(reparsed.generation, "v2")
        self.assertIn("--name=Discord media", reparsed.clean_args_list)

    def test_inject_v2_ttl(self):
        args = [
            "--lua-init=@%LUA%blobs.lua",
            "--template=i",
            "--new",
            "--lua-desync=fake:blob=quic_google",
            "--filter-udp=443",
            "--new",
            "--lua-desync=udplen:autottl2=9:ip_autottl=2,10-20:ip6_ttl=4:blob=x",
            "--dpi-desync-ttl=9",
            "--out-range=-n4",
        ]
        updated = inject_v2_ttl(args, 5)
        self.assertIn(
            "--lua-desync=fake:blob=quic_google:ip_autottl=1,5-20:ip6_autottl=1,5-20",
            updated,
        )
        self.assertIn(
            "--lua-desync=udplen:autottl2=9:blob=x:ip_autottl=1,5-20:ip6_autottl=1,5-20",
            updated,
        )
        self.assertFalse(any(t.startswith("--dpi-desync-") for t in updated))
        self.assertIn("--template=i", updated)
        self.assertIn("--out-range=-n4", updated)
        clamped = inject_v2_ttl(["--lua-desync=fake:blob=x"], 0)
        self.assertEqual(clamped, ["--lua-desync=fake:blob=x:ip_autottl=1,1-20:ip6_autottl=1,1-20"])


class TestFakesManager(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.bin_dir = os.path.join(self.temp_dir.name, "bin")
        self.shared_dir = os.path.join(self.temp_dir.name, "shared")
        os.makedirs(self.bin_dir, exist_ok=True)
        os.makedirs(os.path.join(self.shared_dir, "bin"), exist_ok=True)

        # Create sample fakes
        self.fake1_path = os.path.join(self.bin_dir, DEFAULT_DISCORD_FAKE_SOURCE)
        with open(self.fake1_path, "wb") as f:
            f.write(b"DBANK_FAKE_DATA_12345")

        self.fake2_path = os.path.join(self.bin_dir, "stun.bin")
        with open(self.fake2_path, "wb") as f:
            f.write(b"STUN_DATA_67890")

        self.fakes_mgr = FakesManager(bin_dir=self.bin_dir, shared_dir=self.shared_dir)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_ensure_active_fake(self):
        active_path = self.fakes_mgr.ensure_active_fake()
        self.assertTrue(os.path.isfile(active_path))
        self.assertEqual(os.path.basename(active_path), ACTIVE_DISCORD_FAKE_NAME)

        # Check content matches DEFAULT_DISCORD_FAKE_SOURCE
        with open(active_path, "rb") as f:
            content = f.read()
        self.assertEqual(content, b"DBANK_FAKE_DATA_12345")

        # Verify synced to shared dir
        shared_active = os.path.join(self.shared_dir, "bin", ACTIVE_DISCORD_FAKE_NAME)
        self.assertTrue(os.path.isfile(shared_active))

    def test_set_active_fake_and_list(self):
        self.fakes_mgr.ensure_active_fake()
        fakes = self.fakes_mgr.list_available_fakes()
        self.assertEqual(len(fakes), 2)

        # Default source should be marked active
        dbank_fake = next(f for f in fakes if f["name"] == DEFAULT_DISCORD_FAKE_SOURCE)
        self.assertTrue(dbank_fake["is_active"])

        # Switch active fake to stun.bin
        success = self.fakes_mgr.set_active_fake("stun.bin")
        self.assertTrue(success)

        # Re-list and verify active changed
        fakes_after = self.fakes_mgr.list_available_fakes()
        stun_fake = next(f for f in fakes_after if f["name"] == "stun.bin")
        self.assertTrue(stun_fake["is_active"])

        dbank_after = next(f for f in fakes_after if f["name"] == DEFAULT_DISCORD_FAKE_SOURCE)
        self.assertFalse(dbank_after["is_active"])

    def test_game_filter_ports(self):
        ports = self.fakes_mgr.get_game_filter_ports()
        self.assertEqual(ports["tcp"], GAME_FILTER_TCP_PORTS)
        self.assertEqual(ports["udp"], GAME_FILTER_UDP_PORTS)


class TestZapretManagerIntegration(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.plugin_dir = self.temp_dir.name
        self.bin_dir = os.path.join(self.plugin_dir, "bin")
        self.lists_dir = os.path.join(self.plugin_dir, "lists")
        os.makedirs(self.bin_dir, exist_ok=True)
        os.makedirs(self.lists_dir, exist_ok=True)

        # Fake nfqws2 binary, lua script, and sample fakes
        with open(os.path.join(self.bin_dir, "nfqws2"), "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        self.lua_dir = os.path.join(self.plugin_dir, "lua")
        os.makedirs(self.lua_dir, exist_ok=True)
        with open(os.path.join(self.lua_dir, "blobs.lua"), "w") as f:
            f.write("-- test lua\n")
        with open(os.path.join(self.bin_dir, DEFAULT_DISCORD_FAKE_SOURCE), "wb") as f:
            f.write(b"SAMPLE_FAKE")

        self.manager = ZapretManager(self.plugin_dir, shared_dir=os.path.join(self.plugin_dir, "shared"))

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("subprocess.Popen")
    @patch.object(ZapretManager, "_owns_queue", return_value=True)
    @patch.object(ZapretManager, "is_nfqueue_busy", return_value=False)
    @patch.object(ZapretManager, "setup_nftables")
    @patch.object(ZapretManager, "clear_nftables")
    @patch.object(ZapretManager, "_run_cmd", return_value=(0, "", ""))
    def test_start_with_bat_parsing(
        self, mock_run_cmd, mock_clear_nft, mock_setup_nft, mock_busy, mock_owns_queue, mock_popen
    ):
        mock_popen.return_value.poll.return_value = None
        strategy = (
            '--wf-tcp-out=80,443,2053 --wf-udp-out=443,50000-50100 '
            '--lua-init=@"%LUA%blobs.lua" '
            '--filter-tcp=80,443 --hostlist="%LISTS%list.txt" '
            '--blob=q:"%BIN%quic.bin" --lua-desync=fake:blob=q'
        )
        self.manager.start(strategy)

        # setup_nftables must be called with parsed ports
        mock_setup_nft.assert_called_once_with("80,443,2053", "443,50000-50100")

        # Popen must be called with resolved shared paths and without --wf-* flags
        self.assertTrue(mock_popen.called)
        called_args = mock_popen.call_args[0][0]
        self.assertNotIn("--daemon", called_args)
        self.assertNotIn("--wf-tcp-out=80,443,2053", called_args)
        self.assertNotIn("--wf-udp-out=443,50000-50100", called_args)
        expected_shared_lists = os.path.join(self.plugin_dir, "shared", "lists", "list.txt")
        expected_shared_bin = os.path.join(self.plugin_dir, "shared", "bin", "quic.bin")
        self.assertIn(f"--hostlist={expected_shared_lists}", called_args)
        self.assertIn(f"--blob=q:{expected_shared_bin}", called_args)

    @patch("subprocess.Popen")
    @patch.object(ZapretManager, "is_nfqueue_busy", return_value=False)
    @patch.object(ZapretManager, "setup_nftables")
    @patch.object(ZapretManager, "clear_nftables")
    @patch.object(ZapretManager, "_run_cmd", return_value=(0, "", ""))
    def test_early_exit_cleans_up_without_installing_rules(
        self, mock_run_cmd, mock_clear_nft, mock_setup_nft, mock_busy, mock_popen
    ):
        mock_popen.return_value.poll.return_value = 2
        with self.assertRaisesRegex(RuntimeError, "nfqws2 exited with code 2"):
            self.manager.start("--filter-tcp=443")
        mock_setup_nft.assert_not_called()
        mock_clear_nft.assert_called_once()
        self.assertFalse(self.manager.is_running())

    def test_parse_strategy_method(self):
        parsed = self.manager.parse_strategy("--wf-tcp-out=80,443 --filter-tcp=80,443 --lua-desync=multisplit:pos=1")
        self.assertEqual(parsed.tcp_ports, "80,443")
        self.assertIn("--lua-desync=multisplit:pos=1", parsed.clean_args)

    @patch("subprocess.Popen")
    @patch.object(ZapretManager, "_owns_queue", return_value=True)
    @patch.object(ZapretManager, "is_nfqueue_busy", return_value=False)
    @patch.object(ZapretManager, "setup_nftables")
    @patch.object(ZapretManager, "clear_nftables")
    @patch.object(ZapretManager, "_run_cmd", return_value=(0, "", ""))
    def test_start_v2_uses_nfqws2_rewrites_lua_and_syncs_assets(
        self, mock_run_cmd, mock_clear_nft, mock_setup_nft, mock_busy, mock_owns_queue, mock_popen
    ):
        mock_popen.return_value.poll.return_value = None
        v2_strategy = (
            '--wf-tcp-out=80,443 --wf-udp-out=443 '
            '--lua-init=@lua/blobs.lua '
            '--lua-init=@"%LUA%zapret-lib.lua" '
            '--name="Discord media" --filter-tcp=443 '
            '--lua-desync=fake:blob=ACTIVE_GAME'
        )
        self.manager.start(v2_strategy)

        mock_setup_nft.assert_called_once_with("80,443", "443")
        called_args = mock_popen.call_args[0][0]
        called_kwargs = mock_popen.call_args[1]

        expected_bin = os.path.join(self.plugin_dir, "bin", "nfqws2")
        expected_lua_dir = os.path.join(self.plugin_dir, "shared", "lua")
        self.assertEqual(called_args[0], expected_bin)
        self.assertIn("--qnum=220", called_args)
        self.assertIn("--user=nobody", called_args)
        self.assertIn(f"--fwmark={FWMARK}", called_args)
        self.assertIn(f"--lua-init=@{expected_lua_dir}/blobs.lua", called_args)
        self.assertIn(f"--lua-init=@{expected_lua_dir}/zapret-lib.lua", called_args)
        self.assertIn("--name=Discord media", called_args)
        self.assertEqual(called_kwargs.get("cwd"), os.path.join(self.plugin_dir, "shared"))
        self.assertEqual(called_kwargs.get("env", {}).get("EXEDIR"), os.path.join(self.plugin_dir, "shared"))

        # Verify lua script, ACTIVE_DISCORD_UDP.bin and ACTIVE_GAME_UDP.bin copied to shared dir
        self.assertTrue(os.path.isfile(os.path.join(expected_lua_dir, "blobs.lua")))
        self.assertTrue(os.path.isfile(os.path.join(self.plugin_dir, "shared", "bin", ACTIVE_DISCORD_FAKE_NAME)))
        self.assertTrue(os.path.isfile(os.path.join(self.plugin_dir, "shared", "bin", ACTIVE_GAME_FAKE_NAME)))

    @patch.object(ZapretManager, "clear_nftables")
    @patch.object(ZapretManager, "_run_cmd", return_value=(0, "", ""))
    def test_setup_nftables_includes_fwmark_loop_guard(self, mock_run_cmd, mock_clear):
        self.manager.setup_nftables(tcp_ports="80,443", udp_ports="443", enable_game_filter=True)
        add_rule_cmds = [
            c[0][0] for c in mock_run_cmd.call_args_list
            if c[0][0][:3] == ["nft", "add", "rule"]
        ]
        self.assertEqual(len(add_rule_cmds), 3)
        for cmd in add_rule_cmds:
            joined = " ".join(cmd)
            self.assertIn("meta skuid != nobody", joined)
            self.assertIn(f"meta mark != {FWMARK}", joined)


if __name__ == "__main__":
    unittest.main()
