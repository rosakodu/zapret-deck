"""
Test script for Zapret-Deck IPC API Server and API Client.
Verifies server lifecycle, endpoint responses, and client methods.
"""

import os
import sys
import json
import asyncio
import http.client
import tempfile
import unittest

# Ensure root dir and py_modules are in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_MODULES = os.path.join(BASE_DIR, "py_modules")
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if PY_MODULES not in sys.path:
    sys.path.insert(0, PY_MODULES)

from zapret_deck.server import ZapretDeckApiServer
from tray.api_client import ZapretDeckApiClient
from tray.desktop_integration import get_desktop_paths, generate_autostart_content


class MockPlugin:
    def __init__(self):
        self.plugin_dir = BASE_DIR
        self.settings = {
            "zapret_enabled": False,
            "warp_enabled": False,
            "current_strategy": "--filter-tcp=443 --dpi-desync=split2",
            "desktop_tray_enabled": True,
        }
        self.autotune_in_progress = False

    async def get_status(self):
        return {
            "zapret_enabled": self.settings["zapret_enabled"],
            "warp_enabled": self.settings["warp_enabled"],
            "zapret_active": self.settings["zapret_enabled"],
            "warp_active": self.settings["warp_enabled"],
            "warp_registered": True,
            "autotune_in_progress": self.autotune_in_progress,
            "current_strategy": self.settings["current_strategy"],
            "current_strategy_name": "Test Strategy",
        }

    async def get_strategies(self):
        return [
            {"name": "General (split2)", "args": "--filter-tcp=443 --dpi-desync=split2"},
            {"name": "Discord & Youtube (fake)", "args": "--filter-tcp=443 --dpi-desync=fake"},
        ]

    async def set_service_state(self, service: str, enabled: bool):
        self.settings[f"{service}_enabled"] = enabled
        return {"success": True, "service": service, "enabled": enabled}

    async def apply_strategy(self, strategy: str):
        self.settings["current_strategy"] = strategy
        return {"success": True, "strategy": strategy}

    async def start_autotune(self):
        self.autotune_in_progress = True
        return {"success": True}

    async def generate_warp(self):
        return {"success": True}

    async def get_discord_openh264_status(self):
        return {
            "success": True,
            "status": "needs_fix",
            "profiles_found": 1,
            "already_ok": 0,
            "patched": 0,
            "paths": [],
            "error": None,
        }

    async def fix_discord_openh264(self, restart: bool = False):
        return {
            "success": True,
            "status": "patched",
            "profiles_found": 1,
            "already_ok": 0,
            "patched": 1,
            "restarted": restart,
        }

    async def sync_remote_strategies(self, repo=None, branch=None, generation="v1"):
        return {
            "success": True,
            "count": 2,
            "downloaded_count": 2,
            "repo": repo,
            "branch": branch,
            "generations": [generation],
        }


class TestZapretDeckApi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.plugin = MockPlugin()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, "tray.sock")
        self.server = ZapretDeckApiServer(
            self.plugin, socket_path=path, allowed_uid=os.geteuid()
        )
        await self.server.start()
        self.client = ZapretDeckApiClient(socket_path=path)

    async def test_rejects_unexpected_peer_uid(self):
        self.server.allowed_uid = os.geteuid() + 1
        self.assertFalse(
            await asyncio.to_thread(self.client.set_service_state, "zapret", True)
        )
        self.assertFalse(self.plugin.settings["zapret_enabled"])

    def test_socket_mode(self):
        self.assertEqual(os.stat(self.server.socket_path).st_mode & 0o777, 0o600)

    async def asyncTearDown(self):
        await self.server.stop()

    async def test_daemon_status(self):
        status = await asyncio.to_thread(self.client.get_status)
        self.assertIsNotNone(status)
        self.assertFalse(status.get("zapret_enabled"))
        self.assertEqual(status.get("current_strategy_name"), "Test Strategy")
        self.assertEqual(status.get("version"), "1.3.0")

    async def test_daemon_strategies(self):
        strategies = await asyncio.to_thread(self.client.get_strategies)
        self.assertEqual(len(strategies), 2)
        self.assertEqual(strategies[0]["name"], "General (split2)")

    async def test_daemon_service_toggle(self):
        res = await asyncio.to_thread(self.client.set_service_state, "zapret", True)
        self.assertTrue(res)
        status = await asyncio.to_thread(self.client.get_status)
        self.assertTrue(status.get("zapret_enabled"))

        res = await asyncio.to_thread(self.client.set_service_state, "zapret", False)
        self.assertTrue(res)
        status = await asyncio.to_thread(self.client.get_status)
        self.assertFalse(status.get("zapret_enabled"))

    async def test_daemon_strategy_apply(self):
        new_strat = "--filter-tcp=443 --dpi-desync=fake"
        res = await asyncio.to_thread(self.client.apply_strategy, new_strat)
        self.assertTrue(res)
        status = await asyncio.to_thread(self.client.get_status)
        self.assertEqual(status.get("current_strategy"), new_strat)

    async def test_daemon_autotune_and_warp(self):
        res_at = await asyncio.to_thread(self.client.start_autotune)
        self.assertTrue(res_at)
        status = await asyncio.to_thread(self.client.get_status)
        self.assertTrue(status.get("autotune_in_progress"))

        res_warp = await asyncio.to_thread(self.client.generate_warp)
        self.assertTrue(res_warp)

    def _raw_request(self, method: str, path: str, payload=None):
        from tray.api_client import UnixHTTPConnection
        conn = UnixHTTPConnection(self.client.socket_path, timeout=5.0)
        headers = {}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=body, headers=headers)
            with conn.getresponse() as resp:
                return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    async def test_discord_openh264_and_sync_endpoints(self):
        status_res = await asyncio.to_thread(self.client.get_discord_openh264_status)
        self.assertIsNotNone(status_res)
        self.assertEqual(status_res["status"], "needs_fix")

        fix_res = await asyncio.to_thread(self.client.fix_discord_openh264, True)
        self.assertIsNotNone(fix_res)
        self.assertTrue(fix_res["success"])
        self.assertTrue(fix_res["restarted"])

        sync_default = await asyncio.to_thread(self._raw_request, "POST", "/api/sync_strategies")
        self.assertEqual(sync_default[0], 200)
        self.assertEqual(sync_default[1]["generations"], ["v1"])

        sync_v2 = await asyncio.to_thread(
            self.client.sync_strategies,
            "Flowseal/zapret-discord-youtube",
            "2.0.0",
            "v2",
        )
        self.assertIsNotNone(sync_v2)
        self.assertTrue(sync_v2["success"])
        self.assertEqual(sync_v2["generations"], ["v2"])
        self.assertEqual(sync_v2["branch"], "2.0.0")

        bad_gen = await asyncio.to_thread(
            self._raw_request, "POST", "/api/sync_strategies", {"generation": "v3"}
        )
        self.assertEqual(bad_gen[0], 400)

        bad_restart = await asyncio.to_thread(
            self._raw_request, "POST", "/api/fix_discord_openh264", {"restart": "yes"}
        )
        self.assertEqual(bad_restart[0], 400)

    def test_autostart_generation(self):
        content = generate_autostart_content(BASE_DIR)
        self.assertIn("Name=Zapret Deck Tray", content)
        self.assertIn("NoDisplay=true", content)
        self.assertIn("Exec=python3", content)
        self.assertIn("tray/tray_app.py", content)
        self.assertIn("assets/logo.png", content)


if __name__ == "__main__":
    unittest.main()
