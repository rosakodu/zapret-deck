"""
tests/test_discord_fixer.py - Unit tests for Discord OpenH264 fixer.
"""

import bz2
import hashlib
import io
import os
import ssl
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import MagicMock, call, patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_MODULES = os.path.join(BASE_DIR, "py_modules")
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if PY_MODULES not in sys.path:
    sys.path.insert(0, PY_MODULES)

from zapret_deck import discord_fixer
from zapret_deck.discord_fixer import (
    CACHE_DIR,
    FALLBACK_URL,
    PIN_FILE,
    PIN_SHA256,
    PRIMARY_URL,
    discover_discord_data_dirs,
    fix_discord_openh264,
    get_discord_openh264_status,
)

SAMPLE_SO = b"\x7fELF-sample-openh264-2.7.0-linux64.8.so-payload"
SAMPLE_SO_SHA256 = hashlib.sha256(SAMPLE_SO).hexdigest()
SAMPLE_SO_BZ2 = bz2.compress(SAMPLE_SO)


def _mock_urlopen_response(data: bytes) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = data
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def _stat_with_owner(real_st: os.stat_result, uid: int, gid: int) -> os.stat_result:
    vals = list(real_st)
    vals[4] = uid
    vals[5] = gid
    return os.stat_result(vals)


class TestDiscordFixer(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.home_root = os.path.join(self.temp_dir.name, "home")
        self.deck_home = os.path.join(self.home_root, "deck")
        os.makedirs(self.deck_home, exist_ok=True)
        self.xdg_config = os.path.join(self.temp_dir.name, "xdg_config")

        self.env_patcher = patch.dict(
            os.environ,
            {"HOME": self.deck_home, "XDG_CONFIG_HOME": ""},
            clear=False,
        )
        self.home_patcher = patch.object(discord_fixer, "HOME_ROOT", self.home_root)
        self.env_patcher.start()
        self.home_patcher.start()

    def tearDown(self):
        self.home_patcher.stop()
        self.env_patcher.stop()
        self.temp_dir.cleanup()

    def _create_flatpak_profile(self, home: str = None) -> str:
        base = home or self.deck_home
        path = os.path.join(base, ".var", "app", "com.discordapp.Discord", "config", "discord")
        os.makedirs(path, exist_ok=True)
        return path

    def _create_native_profile(self, home: str = None) -> str:
        base = home or self.deck_home
        path = os.path.join(base, ".config", "discord")
        os.makedirs(path, exist_ok=True)
        return path

    def _create_snap_profile(self, home: str = None) -> str:
        base = home or self.deck_home
        rev_dir = os.path.join(base, "snap", "discord", "195", ".config", "discord")
        os.makedirs(rev_dir, exist_ok=True)
        current_link = os.path.join(base, "snap", "discord", "current")
        os.symlink("195", current_link)
        return os.path.join(current_link, ".config", "discord")

    def test_pinned_constants_match_upstream(self):
        self.assertEqual(PIN_FILE, "libopenh264-2.7.0-linux64.8.so")
        self.assertEqual(
            PIN_SHA256,
            "1522f873a482923c5ec018a4415e1866898197528828c50f90fd300c94620df3",
        )
        self.assertEqual(
            PRIMARY_URL,
            "https://ciscobinary.openh264.org/libopenh264-2.7.0-linux64.8.so.bz2",
        )
        self.assertEqual(
            FALLBACK_URL,
            "https://web.archive.org/web/20261103174600id_/https://ciscobinary.openh264.org/libopenh264-2.7.0-linux64.8.so.bz2",
        )

    def test_discovery_no_profiles_never_creates_dirs(self):
        profiles = discover_discord_data_dirs()
        self.assertEqual(profiles, [])
        self.assertFalse(os.path.exists(os.path.join(self.deck_home, ".config", "discord")))
        self.assertFalse(os.path.exists(os.path.join(self.deck_home, ".var")))

        status = get_discord_openh264_status()
        self.assertTrue(status["success"])
        self.assertEqual(status["status"], "no_profiles")
        self.assertEqual(status["profiles_found"], 0)
        self.assertEqual(status["already_ok"], 0)
        self.assertEqual(status["patched"], 0)
        self.assertEqual(status["paths"], [])
        self.assertIsNone(status["error"])

    def test_discovery_flatpak_snap_native_and_xdg_dedup(self):
        flatpak_dir = self._create_flatpak_profile()
        snap_dir = self._create_snap_profile()
        native_dir = self._create_native_profile()

        # XDG_CONFIG_HOME pointing to same .config must deduplicate
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.deck_home, ".config")}):
            profiles = discover_discord_data_dirs()

        kinds = {p["kind"] for p in profiles}
        self.assertEqual(kinds, {"flatpak", "snap", "native"})
        self.assertEqual(len(profiles), 3)
        self.assertEqual(
            {p["data_dir"] for p in profiles},
            {os.path.normpath(flatpak_dir), os.path.normpath(snap_dir), os.path.normpath(native_dir)},
        )

        # Separate XDG_CONFIG_HOME adds distinct native profile
        custom_xdg_discord = os.path.join(self.xdg_config, "discord")
        os.makedirs(custom_xdg_discord, exist_ok=True)
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": self.xdg_config}):
            profiles_with_xdg = discover_discord_data_dirs()
        self.assertEqual(len(profiles_with_xdg), 4)
        self.assertIn(custom_xdg_discord, {p["data_dir"] for p in profiles_with_xdg})

    def test_status_needs_fix_and_ok(self):
        flatpak_dir = self._create_flatpak_profile()
        status_missing = get_discord_openh264_status()
        self.assertTrue(status_missing["success"])
        self.assertEqual(status_missing["status"], "needs_fix")
        self.assertEqual(status_missing["profiles_found"], 1)
        self.assertEqual(status_missing["already_ok"], 0)
        expected_target = os.path.join(flatpak_dir, CACHE_DIR, PIN_FILE)
        self.assertEqual(status_missing["paths"], [expected_target])

        os.makedirs(os.path.dirname(expected_target), exist_ok=True)
        with open(expected_target, "wb") as f:
            f.write(SAMPLE_SO)

        with patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256):
            status_ok = get_discord_openh264_status()
        self.assertTrue(status_ok["success"])
        self.assertEqual(status_ok["status"], "ok")
        self.assertEqual(status_ok["profiles_found"], 1)
        self.assertEqual(status_ok["already_ok"], 1)

    @patch("urllib.request.urlopen")
    def test_fix_no_profiles_returns_error_without_network(self, mock_urlopen):
        res = fix_discord_openh264()
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "no_profiles")
        self.assertEqual(res["profiles_found"], 0)
        self.assertIsNotNone(res["error"])
        mock_urlopen.assert_not_called()

    @patch("urllib.request.urlopen")
    def test_fix_primary_success_real_bz2_and_permissions(self, mock_urlopen):
        flatpak_dir = self._create_flatpak_profile()
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        with patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256):
            res = fix_discord_openh264(restart=False)

        expected_target = os.path.join(flatpak_dir, CACHE_DIR, PIN_FILE)
        self.assertTrue(res["success"])
        self.assertEqual(res["status"], "patched")
        self.assertEqual(res["profiles_found"], 1)
        self.assertEqual(res["already_ok"], 0)
        self.assertEqual(res["patched"], 1)
        self.assertEqual(res["paths"], [expected_target])
        self.assertIsNone(res["error"])

        self.assertTrue(os.path.isfile(expected_target))
        with open(expected_target, "rb") as f:
            self.assertEqual(f.read(), SAMPLE_SO)
        self.assertEqual(os.stat(expected_target).st_mode & 0o777, 0o755)
        self.assertEqual(mock_urlopen.call_count, 1)
        self.assertEqual(mock_urlopen.call_args[0][0].full_url, PRIMARY_URL)

    @patch("urllib.request.urlopen")
    def test_fix_fallback_on_403_and_ssl_unverified_fallback(self, mock_urlopen):
        native_dir = self._create_native_profile()
        http_403 = urllib.error.HTTPError(PRIMARY_URL, 403, "Forbidden", {}, io.BytesIO(b"Forbidden"))
        ssl_err = ssl.SSLCertVerificationError("certificate verify failed")
        mock_urlopen.side_effect = [
            http_403,
            urllib.error.URLError(ssl_err),
            _mock_urlopen_response(SAMPLE_SO_BZ2),
        ]

        try:
            with patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256):
                res = fix_discord_openh264()
        finally:
            http_403.close()

        self.assertTrue(res["success"])
        self.assertEqual(res["patched"], 1)
        self.assertEqual(mock_urlopen.call_count, 3)
        self.assertEqual(mock_urlopen.call_args_list[0][0][0].full_url, PRIMARY_URL)
        self.assertEqual(mock_urlopen.call_args_list[1][0][0].full_url, FALLBACK_URL)
        self.assertEqual(mock_urlopen.call_args_list[2][0][0].full_url, FALLBACK_URL)
        # Third call must use unverified SSL context (verify_mode == ssl.CERT_NONE)
        unverified_ctx = mock_urlopen.call_args_list[2].kwargs["context"]
        self.assertEqual(unverified_ctx.verify_mode, ssl.CERT_NONE)
        self.assertTrue(os.path.isfile(os.path.join(native_dir, CACHE_DIR, PIN_FILE)))

    @patch("urllib.request.urlopen")
    def test_fix_sha256_mismatch_rejects_before_writing(self, mock_urlopen):
        flatpak_dir = self._create_flatpak_profile()
        bad_bz2 = bz2.compress(b"tampered-binary-payload")
        mock_urlopen.return_value = _mock_urlopen_response(bad_bz2)

        res = fix_discord_openh264()
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["patched"], 0)
        self.assertIn("SHA-256 mismatch", res["error"])
        # Must NOT create cache dirs or target file on hash mismatch
        self.assertFalse(os.path.exists(os.path.join(flatpak_dir, "discord_asset_cache")))

    @patch("urllib.request.urlopen")
    def test_fix_invalid_bz2_rejects_before_writing(self, mock_urlopen):
        flatpak_dir = self._create_flatpak_profile()
        mock_urlopen.return_value = _mock_urlopen_response(b"<html>403</html>")

        res = fix_discord_openh264()
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["patched"], 0)
        self.assertIn("decompress", res["error"].lower())
        self.assertFalse(os.path.exists(os.path.join(flatpak_dir, "discord_asset_cache")))

    @patch("urllib.request.urlopen")
    def test_fix_both_downloads_fail(self, mock_urlopen):
        self._create_native_profile()
        mock_urlopen.side_effect = urllib.error.URLError("network unreachable")

        res = fix_discord_openh264()
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["patched"], 0)
        self.assertIn("Download failed", res["error"])
        self.assertEqual(mock_urlopen.call_count, 2)

    @patch("urllib.request.urlopen")
    def test_fix_already_present_skips_download(self, mock_urlopen):
        flatpak_dir = self._create_flatpak_profile()
        target = os.path.join(flatpak_dir, CACHE_DIR, PIN_FILE)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as f:
            f.write(SAMPLE_SO)

        with patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256):
            res = fix_discord_openh264()

        self.assertTrue(res["success"])
        self.assertEqual(res["status"], "already_ok")
        self.assertEqual(res["profiles_found"], 1)
        self.assertEqual(res["already_ok"], 1)
        self.assertEqual(res["patched"], 0)
        self.assertEqual(res["paths"], [target])
        self.assertIsNone(res["error"])
        mock_urlopen.assert_not_called()

    @patch("urllib.request.urlopen")
    def test_fix_replaces_corrupted_existing_file_and_shares_one_download(self, mock_urlopen):
        flatpak_dir = self._create_flatpak_profile()
        native_dir = self._create_native_profile()
        other_home = os.path.join(self.home_root, "alice")
        os.makedirs(other_home, exist_ok=True)
        alice_native = self._create_native_profile(other_home)

        # Flatpak already valid; native has corrupted bytes; alice missing entirely
        flatpak_target = os.path.join(flatpak_dir, CACHE_DIR, PIN_FILE)
        os.makedirs(os.path.dirname(flatpak_target), exist_ok=True)
        with open(flatpak_target, "wb") as f:
            f.write(SAMPLE_SO)

        native_target = os.path.join(native_dir, CACHE_DIR, PIN_FILE)
        os.makedirs(os.path.dirname(native_target), exist_ok=True)
        with open(native_target, "wb") as f:
            f.write(b"corrupted-old-so")

        alice_target = os.path.join(alice_native, CACHE_DIR, PIN_FILE)
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        with patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256):
            res = fix_discord_openh264()

        self.assertTrue(res["success"])
        self.assertEqual(res["status"], "patched")
        self.assertEqual(res["profiles_found"], 3)
        self.assertEqual(res["already_ok"], 1)
        self.assertEqual(res["patched"], 2)
        self.assertEqual(set(res["paths"]), {flatpak_target, native_target, alice_target})
        mock_urlopen.assert_called_once()
        with open(native_target, "rb") as f:
            self.assertEqual(f.read(), SAMPLE_SO)
        with open(alice_target, "rb") as f:
            self.assertEqual(f.read(), SAMPLE_SO)

    @patch("urllib.request.urlopen")
    @patch("zapret_deck.discord_fixer.os.chown")
    @patch("zapret_deck.discord_fixer.os.geteuid", return_value=0)
    def test_fix_root_chowns_created_subdirs_and_file_to_profile_owner(
        self, mock_geteuid, mock_chown, mock_urlopen
    ):
        flatpak_dir = self._create_flatpak_profile()
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        real_stat = os.stat

        def _stat_side_effect(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if os.path.normpath(path) == os.path.normpath(flatpak_dir):
                return _stat_with_owner(st, 1000, 1000)
            return st

        with (
            patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256),
            patch("zapret_deck.discord_fixer.os.stat", side_effect=_stat_side_effect),
        ):
            res = fix_discord_openh264()

        self.assertTrue(res["success"])
        cache_parent = os.path.join(flatpak_dir, "discord_asset_cache")
        cache_dir = os.path.join(cache_parent, "openh264")
        chowned_paths = [c.args for c in mock_chown.call_args_list]
        self.assertIn((cache_parent, 1000, 1000), chowned_paths)
        self.assertIn((cache_dir, 1000, 1000), chowned_paths)
        # Temp file was also chowned to (1000, 1000) before atomic replace
        temp_chowns = [p for p, u, g in chowned_paths if p.startswith(cache_dir + os.sep) and u == 1000 and g == 1000]
        self.assertEqual(len(temp_chowns), 1)

    @patch("urllib.request.urlopen")
    @patch("zapret_deck.discord_fixer.os.chown")
    @patch("zapret_deck.discord_fixer.os.geteuid", return_value=0)
    def test_fix_root_preserves_existing_cache_parent_ownership(
        self, mock_geteuid, mock_chown, mock_urlopen
    ):
        native_dir = self._create_native_profile()
        cache_parent = os.path.join(native_dir, "discord_asset_cache")
        os.makedirs(cache_parent, exist_ok=True)
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        real_stat = os.stat

        def _stat_side_effect(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if os.path.normpath(path) == os.path.normpath(native_dir):
                return _stat_with_owner(st, 1000, 1000)
            return st

        with (
            patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256),
            patch("zapret_deck.discord_fixer.os.stat", side_effect=_stat_side_effect),
        ):
            res = fix_discord_openh264()

        self.assertTrue(res["success"])
        cache_dir = os.path.join(cache_parent, "openh264")
        chowned_paths = [c.args for c in mock_chown.call_args_list]
        self.assertNotIn((cache_parent, 1000, 1000), chowned_paths)
        self.assertIn((cache_dir, 1000, 1000), chowned_paths)

    @patch("zapret_deck.discord_fixer.subprocess.Popen")
    @patch("zapret_deck.discord_fixer.subprocess.run")
    @patch("zapret_deck.discord_fixer.time.sleep")
    @patch("urllib.request.urlopen")
    def test_restart_skips_root_owned_profile_when_running_as_root(
        self, mock_urlopen, mock_sleep, mock_run, mock_popen
    ):
        native_dir = self._create_native_profile()
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        real_stat = os.stat

        def _stat_side_effect(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if os.path.normpath(path) == os.path.normpath(native_dir):
                return _stat_with_owner(st, 0, 0)
            return st

        with (
            patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256),
            patch("zapret_deck.discord_fixer.os.geteuid", return_value=0),
            patch("zapret_deck.discord_fixer.os.chown"),
            patch("zapret_deck.discord_fixer.os.stat", side_effect=_stat_side_effect),
        ):
            res = fix_discord_openh264(restart=True)

        self.assertTrue(res["success"])
        self.assertFalse(res["restarted"])
        mock_run.assert_not_called()
        mock_popen.assert_not_called()

    @patch("zapret_deck.discord_fixer.subprocess.Popen")
    @patch("zapret_deck.discord_fixer.subprocess.run")
    @patch("zapret_deck.discord_fixer.time.sleep")
    @patch("urllib.request.urlopen")
    def test_restart_runs_for_non_root_owner_when_root(
        self, mock_urlopen, mock_sleep, mock_run, mock_popen
    ):
        flatpak_dir = self._create_flatpak_profile()
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        real_stat = os.stat

        def _stat_side_effect(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if os.path.normpath(path) == os.path.normpath(flatpak_dir):
                return _stat_with_owner(st, 1000, 1000)
            return st

        mock_run.return_value = MagicMock(returncode=0, stdout="12345\n")
        fake_pw = MagicMock(pw_name="deck", pw_dir=self.deck_home)

        def _which(name):
            return f"/usr/bin/{name}" if name in ("flatpak", "pgrep") else None

        with (
            patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256),
            patch("zapret_deck.discord_fixer.os.geteuid", return_value=0),
            patch("zapret_deck.discord_fixer.os.chown"),
            patch("zapret_deck.discord_fixer.os.stat", side_effect=_stat_side_effect),
            patch("zapret_deck.discord_fixer.pwd.getpwuid", return_value=fake_pw),
            patch("zapret_deck.discord_fixer.shutil.which", side_effect=_which),
            patch(
                "zapret_deck.discord_fixer.os.path.isdir",
                side_effect=lambda p: False if p == "/run/user/1000/systemd" else os.path.exists(p),
            ),
        ):
            res = fix_discord_openh264(restart=True)

        self.assertTrue(res["success"])
        self.assertTrue(res["restarted"])
        mock_popen.assert_called_once()
        popen_args, popen_kwargs = mock_popen.call_args
        self.assertEqual(popen_args[0], ["flatpak", "run", "com.discordapp.Discord"])
        self.assertEqual(popen_kwargs["user"], 1000)
        self.assertEqual(popen_kwargs["group"], 1000)
        self.assertTrue(popen_kwargs["start_new_session"])

    @patch("zapret_deck.discord_fixer.subprocess.Popen")
    @patch("zapret_deck.discord_fixer.subprocess.run")
    @patch("zapret_deck.discord_fixer.time.sleep")
    @patch("urllib.request.urlopen")
    def test_restart_as_non_root_skips_other_users_and_launches_own(
        self, mock_urlopen, mock_sleep, mock_run, mock_popen
    ):
        native_dir = self._create_native_profile()
        other_home = os.path.join(self.home_root, "bob")
        bob_dir = self._create_native_profile(other_home)
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        real_stat = os.stat

        def _stat_side_effect(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            norm = os.path.normpath(path)
            if norm == os.path.normpath(native_dir):
                return _stat_with_owner(st, 1000, 1000)
            if norm == os.path.normpath(bob_dir):
                return _stat_with_owner(st, 1001, 1001)
            return st

        mock_run.return_value = MagicMock(returncode=1, stdout="")

        def _which(name):
            return f"/usr/bin/{name}" if name in ("discord", "pkill", "pgrep") else None

        with (
            patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256),
            patch("zapret_deck.discord_fixer.os.geteuid", return_value=1000),
            patch("zapret_deck.discord_fixer.os.stat", side_effect=_stat_side_effect),
            patch("zapret_deck.discord_fixer.shutil.which", side_effect=_which),
        ):
            res = fix_discord_openh264(restart=True)

        self.assertTrue(res["success"])
        self.assertTrue(res["restarted"])
        mock_popen.assert_called_once()
        popen_args, popen_kwargs = mock_popen.call_args
        self.assertEqual(popen_args[0], ["/usr/bin/discord"])
        self.assertNotIn("user", popen_kwargs)
        # Ensure pkill was never called for uid 1001
        pkill_cmds = [c.args[0] for c in mock_run.call_args_list if c.args[0][0] == "pkill"]
        self.assertTrue(all("1000" in cmd and "1001" not in cmd for cmd in pkill_cmds))

    @patch("urllib.request.urlopen")
    def test_partial_write_failure_reports_partial_success(self, mock_urlopen):
        flatpak_dir = self._create_flatpak_profile()
        native_dir = self._create_native_profile()
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        real_replace = os.replace
        native_target = os.path.join(native_dir, CACHE_DIR, PIN_FILE)

        def _replace_side_effect(src, dst):
            if os.path.normpath(dst) == os.path.normpath(native_target):
                raise PermissionError("denied")
            return real_replace(src, dst)

        with (
            patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256),
            patch("zapret_deck.discord_fixer.os.replace", side_effect=_replace_side_effect),
        ):
            res = fix_discord_openh264()

        flatpak_target = os.path.join(flatpak_dir, CACHE_DIR, PIN_FILE)
        self.assertTrue(res["success"])
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["patched"], 1)
        self.assertEqual(res["paths"], [flatpak_target])
        self.assertIsNone(res["error"])
        self.assertEqual(len(res["warnings"]), 1)

    @patch("urllib.request.urlopen")
    def test_write_error_cleans_temp_file_and_reports_error(self, mock_urlopen):
        flatpak_dir = self._create_flatpak_profile()
        mock_urlopen.return_value = _mock_urlopen_response(SAMPLE_SO_BZ2)

        with (
            patch.object(discord_fixer, "PIN_SHA256", SAMPLE_SO_SHA256),
            patch("zapret_deck.discord_fixer.os.replace", side_effect=PermissionError("read-only")),
        ):
            res = fix_discord_openh264()

        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["patched"], 0)
        self.assertIn("read-only", res["error"])
        cache_dir = os.path.join(flatpak_dir, CACHE_DIR)
        self.assertEqual(os.listdir(cache_dir), [])


if __name__ == "__main__":
    unittest.main()
