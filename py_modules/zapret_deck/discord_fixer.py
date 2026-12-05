"""
discord_fixer.py - Restore Discord's pinned OpenH264 decoder on Linux / SteamOS.

Downloads, bz2-decompresses, SHA-256-verifies, and atomically installs
libopenh264-2.7.0-linux64.8.so into existing Discord profile caches.
"""

import bz2
import hashlib
import logging
import os
import pwd
import shutil
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("zapret-deck.discord-fixer")

PIN_FILE = "libopenh264-2.7.0-linux64.8.so"
PIN_SHA256 = "1522f873a482923c5ec018a4415e1866898197528828c50f90fd300c94620df3"
PRIMARY_URL = "https://ciscobinary.openh264.org/libopenh264-2.7.0-linux64.8.so.bz2"
FALLBACK_URL = (
    "https://web.archive.org/web/20261103174600id_/"
    "https://ciscobinary.openh264.org/libopenh264-2.7.0-linux64.8.so.bz2"
)

DATA_DIRS = (
    "snap/discord/current/.config/discord",
    ".var/app/com.discordapp.Discord/config/discord",
    ".config/discord",
)
CACHE_REL_PARTS = ("discord_asset_cache", "openh264")
CACHE_DIR = os.path.join(*CACHE_REL_PARTS)
FLATPAK_ID = "com.discordapp.Discord"
HOME_ROOT = "/home"
DEFAULT_TIMEOUT = 60


def _classify_install_kind(rel_or_path: str) -> str:
    """Return Discord installation kind ('snap', 'flatpak', or 'native')."""
    normalized = rel_or_path.replace("\\", "/")
    if "snap/discord/" in normalized:
        return "snap"
    if "com.discordapp.Discord" in normalized:
        return "flatpak"
    return "native"


def _compute_file_sha256(path: str) -> Optional[str]:
    """Compute lowercase SHA-256 hex digest of an existing file, or None on error."""
    if not os.path.isfile(path):
        return None
    hasher = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest().lower()
    except OSError:
        return None


def discover_discord_data_dirs(home_root: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Scan /home/*, HOME, and XDG_CONFIG_HOME for existing Discord profile dirs.
    Never creates missing profile directories.
    """
    root = home_root if home_root is not None else HOME_ROOT
    homes: List[str] = []
    seen_homes = set()

    def _add_home(path: Optional[str]) -> None:
        if not path or not os.path.isdir(path):
            return
        real = os.path.realpath(path)
        if real not in seen_homes:
            seen_homes.add(real)
            homes.append(os.path.normpath(path))

    if os.path.isdir(root):
        try:
            for entry in sorted(os.listdir(root)):
                if entry == "lost+found":
                    continue
                _add_home(os.path.join(root, entry))
        except OSError as exc:
            logger.debug(f"Could not list {root}: {exc}")

    own_home = os.environ.get("HOME", "").strip()
    if own_home:
        _add_home(own_home)

    candidates: List[Tuple[str, str]] = []
    for home in homes:
        for rel in DATA_DIRS:
            candidates.append((os.path.join(home, rel), _classify_install_kind(rel)))

    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg_config:
        candidates.append((os.path.join(xdg_config, "discord"), "native"))

    profiles: List[Dict[str, Any]] = []
    seen_dirs = set()
    for data_dir, kind in candidates:
        if not os.path.isdir(data_dir):
            continue
        real_dir = os.path.realpath(data_dir)
        if real_dir in seen_dirs:
            continue
        seen_dirs.add(real_dir)

        norm_dir = os.path.normpath(data_dir)
        target_path = os.path.join(norm_dir, CACHE_DIR, PIN_FILE)
        actual_sha = _compute_file_sha256(target_path)
        try:
            st = os.stat(norm_dir)
            uid, gid = st.st_uid, st.st_gid
        except OSError:
            uid, gid = os.geteuid(), os.getegid()

        profiles.append({
            "data_dir": norm_dir,
            "target_path": target_path,
            "kind": kind,
            "uid": uid,
            "gid": gid,
            "ok": actual_sha == PIN_SHA256,
        })

    return profiles


def _create_ssl_context(verified: bool = True) -> ssl.SSLContext:
    """Create verified default SSL context, or unverified fallback for SteamOS."""
    if verified:
        try:
            return ssl.create_default_context()
        except Exception:
            pass
    return ssl._create_unverified_context()


def _is_ssl_error(exc: BaseException) -> bool:
    """Return True if an exception indicates a TLS/certificate verification failure."""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, ssl.SSLError):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ssl.SSLError):
            return True
        text = str(reason or exc).upper()
        return "SSL" in text or "CERTIFICATE" in text
    return False


def _fetch_url_bytes(url: str, timeout: int = DEFAULT_TIMEOUT) -> Tuple[Optional[bytes], Optional[str]]:
    """Fetch raw bytes from URL using verified SSL first, falling back to unverified SSL."""
    req = urllib.request.Request(url, headers={"User-Agent": "zapret-deck/1.0"})

    def _read_with_context(ctx: ssl.SSLContext) -> bytes:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read()

    try:
        data = _read_with_context(_create_ssl_context(verified=True))
    except Exception as exc:
        if not _is_ssl_error(exc):
            return None, f"{url}: {exc}"
        logger.warning(f"SSL verification failed for {url}, retrying unverified context: {exc}")
        try:
            data = _read_with_context(_create_ssl_context(verified=False))
        except Exception as fallback_exc:
            return None, f"{url}: {fallback_exc}"

    if not data:
        return None, f"{url}: empty response"
    return data, None


def _download_and_verify_library(timeout: int = DEFAULT_TIMEOUT) -> Tuple[Optional[bytes], Optional[str]]:
    """Download .bz2 from primary (or fallback), decompress, and verify PIN_SHA256."""
    compressed, err_primary = _fetch_url_bytes(PRIMARY_URL, timeout=timeout)
    if compressed is None:
        logger.info(f"Primary OpenH264 download failed ({err_primary}); trying fallback URL")
        compressed, err_fallback = _fetch_url_bytes(FALLBACK_URL, timeout=timeout)
        if compressed is None:
            return None, f"Download failed (primary: {err_primary}; fallback: {err_fallback})"

    try:
        library_bytes = bz2.decompress(compressed)
    except (OSError, EOFError, ValueError) as exc:
        return None, f"Failed to decompress OpenH264 bz2 archive: {exc}"

    if not library_bytes:
        return None, "Decompressed OpenH264 library is empty"

    actual_sha = hashlib.sha256(library_bytes).hexdigest().lower()
    if actual_sha != PIN_SHA256:
        return None, f"SHA-256 mismatch: expected {PIN_SHA256}, got {actual_sha}"

    return library_bytes, None


def _install_library(profile: Dict[str, Any], library_bytes: bytes) -> None:
    """Create missing cache subdirs, write temp file, set mode/uid/gid, and replace atomically."""
    data_dir = profile["data_dir"]
    target_path = profile["target_path"]
    target_uid = profile["uid"]
    target_gid = profile["gid"]
    is_root = os.geteuid() == 0

    current_dir = data_dir
    created_dirs: List[str] = []
    for part in CACHE_REL_PARTS:
        current_dir = os.path.join(current_dir, part)
        if not os.path.lexists(current_dir):
            os.mkdir(current_dir, 0o755)
            os.chmod(current_dir, 0o755)
            created_dirs.append(current_dir)
        elif not os.path.isdir(current_dir):
            raise NotADirectoryError(f"Expected directory at {current_dir}")

    if is_root:
        for created in created_dirs:
            os.chown(created, target_uid, target_gid)

    fd, tmp_path = tempfile.mkstemp(prefix=f".{PIN_FILE}.", suffix=".tmp", dir=current_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(library_bytes)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o755)
        if is_root:
            os.chown(tmp_path, target_uid, target_gid)
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _build_user_env(uid: int, username: Optional[str], home_dir: Optional[str]) -> Dict[str, str]:
    """Build desktop session environment variables for a non-root user."""
    env = os.environ.copy()
    if home_dir:
        env["HOME"] = home_dir
    if username:
        env["USER"] = username
        env["LOGNAME"] = username
    env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
    env.setdefault("DISPLAY", ":0")
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    return env


def _is_process_running(cmd: List[str]) -> bool:
    """Check whether pgrep matches at least one process."""
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return res.returncode == 0 and bool(res.stdout.strip())
    except Exception:
        return False


def _detect_running_kind(uid: int, kinds: set) -> Optional[str]:
    """Detect which Discord installation type is currently running for uid."""
    if not shutil.which("pgrep"):
        return None
    uid_str = str(uid)
    checks = [
        ("flatpak", ["pgrep", "-u", uid_str, "-f", FLATPAK_ID]),
        ("snap", ["pgrep", "-u", uid_str, "-f", r"/snap/discord/.*/usr/share/discord/Discord"]),
        ("native", ["pgrep", "-u", uid_str, "-x", "Discord"]),
        ("native", ["pgrep", "-u", uid_str, "-x", "discord"]),
    ]
    for kind, cmd in checks:
        if kind in kinds and _is_process_running(cmd):
            return kind
    return None


def _resolve_launch_cmd(preferred_kind: str, kinds: set) -> Optional[List[str]]:
    """Select an available launch command matching the user's Discord install."""
    order = [preferred_kind] + [k for k in ("flatpak", "snap", "native") if k != preferred_kind]
    for kind in order:
        if kind not in kinds:
            continue
        if kind == "flatpak" and shutil.which("flatpak"):
            return ["flatpak", "run", FLATPAK_ID]
        if kind == "snap" and os.path.exists("/snap/bin/discord"):
            return ["/snap/bin/discord"]
        if kind == "native":
            binary = shutil.which("discord") or shutil.which("Discord")
            if binary:
                return [binary]
    return None


def _restart_single_owner(uid: int, gid: int, kinds: set, euid: int) -> bool:
    """Safely kill and relaunch Discord for one non-root user."""
    if uid == 0:
        return False

    username: Optional[str] = None
    home_dir: Optional[str] = None
    try:
        pw = pwd.getpwuid(uid)
        username = pw.pw_name
        home_dir = pw.pw_dir
    except KeyError:
        pass

    user_env = _build_user_env(uid, username, home_dir)
    as_user_kwargs: Dict[str, Any] = {"user": uid, "group": gid, "env": user_env} if euid == 0 else {}
    running_kind = _detect_running_kind(uid, kinds)

    killed = False
    if "flatpak" in kinds and shutil.which("flatpak"):
        try:
            res = subprocess.run(
                ["flatpak", "kill", FLATPAK_ID],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                **as_user_kwargs,
            )
            if res.returncode == 0:
                killed = True
        except Exception:
            pass

    if shutil.which("pkill"):
        uid_str = str(uid)
        kill_cmds: List[List[str]] = []
        if "snap" in kinds:
            kill_cmds.append(["pkill", "-u", uid_str, "-f", r"/snap/discord/.*/usr/share/discord/Discord"])
        if "native" in kinds:
            kill_cmds.append(["pkill", "-u", uid_str, "-x", "Discord"])
            kill_cmds.append(["pkill", "-u", uid_str, "-x", "discord"])
        for cmd in kill_cmds:
            try:
                res = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
                if res.returncode == 0:
                    killed = True
            except Exception:
                pass

    if killed:
        time.sleep(2)

    launch_cmd = _resolve_launch_cmd(running_kind or "flatpak", kinds)
    if not launch_cmd:
        return False

    if euid == 0 and username and shutil.which("systemd-run") and os.path.isdir(f"/run/user/{uid}/systemd"):
        try:
            res = subprocess.run(
                ["systemd-run", "--user", "-M", f"{username}@", *launch_cmd],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            if res.returncode == 0:
                return True
        except Exception:
            pass

    try:
        subprocess.Popen(
            launch_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            **as_user_kwargs,
        )
        return True
    except Exception as exc:
        logger.warning(f"Failed to relaunch Discord for uid={uid}: {exc}")
        return False


def _restart_discord_for_profiles(profiles: List[Dict[str, Any]]) -> bool:
    """Restart Discord only for eligible non-root profile owners."""
    euid = os.geteuid()
    owners: Dict[Tuple[int, int], set] = {}
    for profile in profiles:
        uid = profile["uid"]
        gid = profile["gid"]
        if uid == 0:
            continue
        if euid != 0 and uid != euid:
            continue
        owners.setdefault((uid, gid), set()).add(profile["kind"])

    if not owners:
        logger.info("Skipping Discord restart: no eligible non-root profile owner found")
        return False

    any_restarted = False
    for (uid, gid), kinds in owners.items():
        if _restart_single_owner(uid, gid, kinds, euid):
            any_restarted = True
    return any_restarted


def get_discord_openh264_status(home_root: Optional[str] = None) -> Dict[str, Any]:
    """Inspect existing Discord profiles and report pinned OpenH264 status."""
    profiles = discover_discord_data_dirs(home_root=home_root)
    profiles_found = len(profiles)
    already_ok = sum(1 for p in profiles if p["ok"])
    paths = [p["target_path"] for p in profiles]

    if profiles_found == 0:
        status = "no_profiles"
    elif already_ok == profiles_found:
        status = "ok"
    else:
        status = "needs_fix"

    return {
        "success": True,
        "status": status,
        "profiles_found": profiles_found,
        "already_ok": already_ok,
        "patched": 0,
        "paths": paths,
        "error": None,
        "profiles": [
            {
                "data_dir": p["data_dir"],
                "target_path": p["target_path"],
                "kind": p["kind"],
                "ok": p["ok"],
            }
            for p in profiles
        ],
    }


def fix_discord_openh264(
    restart: bool = False,
    home_root: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> Dict[str, Any]:
    """
    Download, verify SHA-256, and atomically install pinned OpenH264 into existing Discord profiles.
    """
    profiles = discover_discord_data_dirs(home_root=home_root)
    profiles_found = len(profiles)
    if profiles_found == 0:
        return {
            "success": False,
            "status": "no_profiles",
            "profiles_found": 0,
            "already_ok": 0,
            "patched": 0,
            "paths": [],
            "error": "No Discord profile directories found",
            "restarted": False,
        }

    ok_set = {p["target_path"] for p in profiles if p["ok"]}
    pending_profiles = [p for p in profiles if not p["ok"]]
    already_ok = len(ok_set)

    if not pending_profiles:
        restarted = _restart_discord_for_profiles(profiles) if restart else False
        return {
            "success": True,
            "status": "already_ok",
            "profiles_found": profiles_found,
            "already_ok": already_ok,
            "patched": 0,
            "paths": [p["target_path"] for p in profiles if p["target_path"] in ok_set],
            "error": None,
            "restarted": restarted,
        }

    library_bytes, download_err = _download_and_verify_library(timeout=timeout)
    if library_bytes is None:
        return {
            "success": False,
            "status": "error",
            "profiles_found": profiles_found,
            "already_ok": already_ok,
            "patched": 0,
            "paths": [p["target_path"] for p in profiles if p["target_path"] in ok_set],
            "error": download_err or "Failed to download verified OpenH264 library",
            "restarted": False,
        }

    patched = 0
    write_errors: List[str] = []
    for profile in pending_profiles:
        try:
            _install_library(profile, library_bytes)
            patched += 1
            ok_set.add(profile["target_path"])
        except Exception as exc:
            msg = f"{profile['target_path']}: {exc}"
            logger.warning(f"Failed to install OpenH264 to {msg}")
            write_errors.append(msg)

    ordered_paths = [p["target_path"] for p in profiles if p["target_path"] in ok_set]
    if patched == 0:
        return {
            "success": False,
            "status": "error",
            "profiles_found": profiles_found,
            "already_ok": already_ok,
            "patched": 0,
            "paths": ordered_paths,
            "error": "; ".join(write_errors) or "Failed to write OpenH264 library",
            "restarted": False,
        }

    restarted = _restart_discord_for_profiles(profiles) if restart else False
    return {
        "success": True,
        "status": "partial" if write_errors else "patched",
        "profiles_found": profiles_found,
        "already_ok": already_ok,
        "patched": patched,
        "paths": ordered_paths,
        "error": None,
        "warnings": write_errors,
        "restarted": restarted,
    }
