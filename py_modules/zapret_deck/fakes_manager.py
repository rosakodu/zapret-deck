"""
fakes_manager.py - Management and updates for binary fake packets (.bin) in zapret-deck.
Handles Discord UDP fakes, active fake payload selection, integrity checks, and GameFilter.
"""

import os
import shutil
import hashlib
import logging
from typing import List, Dict, Any, Optional

logger = logging.getLogger("zapret-deck.fakes")

ACTIVE_DISCORD_FAKE_NAME = "ACTIVE_DISCORD_UDP.bin"
ACTIVE_GAME_FAKE_NAME = "ACTIVE_GAME_UDP.bin"
DEFAULT_DISCORD_FAKE_SOURCE = "quic_initial_www_google_com.bin"
DEFAULT_GAME_FAKE_SOURCE = "quic_initial_www_google_com.bin"
DEFAULT_GAME_FAKE_FALLBACKS = (
    "quic_initial_www_google_com.bin",
    "quic_initial_4pda_to.bin",
)
ACTIVE_FAKE_NAMES = (ACTIVE_DISCORD_FAKE_NAME, ACTIVE_GAME_FAKE_NAME)
FAKE_TARGETS = {
    "discord": ACTIVE_DISCORD_FAKE_NAME,
    "game": ACTIVE_GAME_FAKE_NAME,
}
SHARED_BASE_DIR = "/var/lib/zapret-deck"

# Standard ports used for Discord voice / game filter UDP traffic
GAME_FILTER_UDP_PORTS = "19294-19344,50000-50100"
GAME_FILTER_TCP_PORTS = "2053,2083,2087,2096,8443"


def compute_file_sha256(filepath: str) -> str:
    """Вычисляет хэш SHA256 для файла."""
    if not os.path.isfile(filepath):
        return ""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


class FakesManager:
    """Менеджер бинарных фейков (.bin) для zapret-deck."""

    def __init__(self, bin_dir: Optional[str] = None, shared_dir: str = SHARED_BASE_DIR):
        if bin_dir is None:
            # По умолчанию берем bin из корневой структуры плагина
            current_dir = os.path.dirname(os.path.abspath(__file__))
            bin_dir = os.path.abspath(os.path.join(current_dir, "..", "..", "bin"))

        self.bin_dir = bin_dir
        self.shared_dir = shared_dir
        self.shared_bin_dir = os.path.join(shared_dir, "bin")

    @staticmethod
    def _normalize_target(target: str = "discord") -> str:
        """Нормализует имя цели активного фейка ('discord' или 'game')."""
        norm = (target or "discord").strip().lower()
        if norm in ("discord", "discord_udp", ACTIVE_DISCORD_FAKE_NAME.lower()):
            return "discord"
        if norm in ("game", "game_udp", ACTIVE_GAME_FAKE_NAME.lower()):
            return "game"
        raise ValueError(f"Unknown fake target: {target!r}. Expected 'discord' or 'game'.")

    @classmethod
    def _resolve_target_filename(cls, target: str = "discord") -> str:
        """Возвращает имя активного .bin файла для указанной цели."""
        return FAKE_TARGETS[cls._normalize_target(target)]

    def _sync_file_to_shared(self, src_path: str, filename: str):
        """Копирует файл в shared_bin_dir, если каталог доступен для записи."""
        try:
            if os.path.exists(self.shared_bin_dir) and os.access(self.shared_bin_dir, os.W_OK):
                dst_path = os.path.join(self.shared_bin_dir, filename)
                shutil.copy2(src_path, dst_path)
                logger.debug(f"Synced {filename} to shared bin directory")
        except Exception as e:
            logger.warning(f"Could not sync {filename} to shared dir: {e}")

    def list_available_fakes(self, target: str = "discord") -> List[Dict[str, Any]]:
        """
        Возвращает список всех доступных .bin файлов в bin_dir с хэшами
        и флагом активности для выбранной цели ('discord' или 'game').
        """
        norm_target = self._normalize_target(target)
        if not os.path.exists(self.bin_dir):
            return []

        discord_path = os.path.join(self.bin_dir, ACTIVE_DISCORD_FAKE_NAME)
        game_path = os.path.join(self.bin_dir, ACTIVE_GAME_FAKE_NAME)
        discord_hash = compute_file_sha256(discord_path) if os.path.isfile(discord_path) else ""
        game_hash = compute_file_sha256(game_path) if os.path.isfile(game_path) else ""
        active_hash = game_hash if norm_target == "game" else discord_hash

        fakes: List[Dict[str, Any]] = []
        for filename in sorted(os.listdir(self.bin_dir)):
            if filename.endswith(".bin") and filename not in ACTIVE_FAKE_NAMES:
                file_path = os.path.join(self.bin_dir, filename)
                if os.path.isfile(file_path):
                    f_hash = compute_file_sha256(file_path)
                    fakes.append({
                        "name": filename,
                        "path": file_path,
                        "size": os.path.getsize(file_path),
                        "sha256": f_hash,
                        "is_active": (bool(active_hash) and f_hash == active_hash),
                        "is_active_discord": (bool(discord_hash) and f_hash == discord_hash),
                        "is_active_game": (bool(game_hash) and f_hash == game_hash),
                    })

        return fakes

    def get_active_fake(self, target: str = "discord") -> Optional[Dict[str, Any]]:
        """Возвращает информацию о текущем активном фейке для цели ('discord' или 'game')."""
        norm_target = self._normalize_target(target)
        active_name = FAKE_TARGETS[norm_target]
        active_path = os.path.join(self.bin_dir, active_name)
        if not os.path.isfile(active_path):
            return None

        active_hash = compute_file_sha256(active_path)
        matched_source = None
        for fake in self.list_available_fakes(target=norm_target):
            if fake["sha256"] == active_hash:
                matched_source = fake["name"]
                break

        return {
            "name": active_name,
            "target": norm_target,
            "path": active_path,
            "size": os.path.getsize(active_path),
            "sha256": active_hash,
            "matched_source": matched_source,
        }

    def set_active_fake(self, fake_name: str, target: str = "discord") -> bool:
        """
        Устанавливает указанный .bin файл в качестве активного фейка
        (ACTIVE_DISCORD_UDP.bin или ACTIVE_GAME_UDP.bin) и синхронизирует в shared_bin_dir.
        """
        norm_target = self._normalize_target(target)
        active_name = FAKE_TARGETS[norm_target]
        if not fake_name or os.path.basename(fake_name) != fake_name:
            logger.error(f"Invalid fake filename: {fake_name!r}")
            return False

        src_path = os.path.join(self.bin_dir, fake_name)
        if not os.path.isfile(src_path):
            logger.error(f"Cannot set active fake: source file not found {src_path}")
            return False

        dst_path = os.path.join(self.bin_dir, active_name)
        if os.path.abspath(src_path) != os.path.abspath(dst_path):
            shutil.copy2(src_path, dst_path)
        self._sync_file_to_shared(dst_path, active_name)
        label = "Game UDP" if norm_target == "game" else "Discord UDP"
        logger.info(f"Set active {label} fake to: {fake_name}")
        return True

    def ensure_active_fake(
        self,
        default_source: Optional[str] = None,
        target: str = "discord",
    ) -> str:
        """
        Гарантирует существование активного фейка для цели ('discord' или 'game').
        Если отсутствует, инициализирует его из default_source или резервного .bin файла.
        """
        norm_target = self._normalize_target(target)
        active_name = FAKE_TARGETS[norm_target]
        os.makedirs(self.bin_dir, exist_ok=True)
        active_path = os.path.join(self.bin_dir, active_name)

        if not os.path.isfile(active_path):
            if default_source:
                preferred_sources = [default_source]
            elif norm_target == "game":
                preferred_sources = list(DEFAULT_GAME_FAKE_FALLBACKS)
            else:
                preferred_sources = [DEFAULT_DISCORD_FAKE_SOURCE]

            initialized = False
            for candidate in preferred_sources:
                src_path = os.path.join(self.bin_dir, candidate)
                if os.path.isfile(src_path):
                    shutil.copy2(src_path, active_path)
                    logger.info(f"Initialized {active_name} from {candidate}")
                    initialized = True
                    break

            if not initialized:
                candidates = sorted(
                    f for f in os.listdir(self.bin_dir)
                    if f.endswith(".bin") and f not in ACTIVE_FAKE_NAMES
                )
                if candidates:
                    fallback_source = candidates[0]
                    shutil.copy2(os.path.join(self.bin_dir, fallback_source), active_path)
                    logger.info(f"Initialized {active_name} from fallback {fallback_source}")
                else:
                    with open(active_path, "wb") as f:
                        f.write(b"\x00" * 32)
                    logger.warning(f"Created minimal stub for {active_name}")

        self._sync_file_to_shared(active_path, active_name)
        return active_path

    def ensure_all_active_fakes(self) -> Dict[str, str]:
        """Гарантирует существование и синхронизацию обоих активных фейков (discord и game)."""
        return {
            "discord": self.ensure_active_fake(target="discord"),
            "game": self.ensure_active_fake(target="game"),
        }

    def install_fake_from_bytes(
        self,
        filename: str,
        data: bytes,
        set_as_active: bool = False,
        target: str = "discord",
    ) -> str:
        """Сохраняет бинарный фейк из байтов."""
        if not filename.endswith(".bin"):
            filename += ".bin"

        os.makedirs(self.bin_dir, exist_ok=True)
        target_path = os.path.join(self.bin_dir, filename)
        with open(target_path, "wb") as f:
            f.write(data)

        self._sync_file_to_shared(target_path, filename)

        if set_as_active:
            self.set_active_fake(filename, target=target)

        logger.info(f"Installed fake payload: {filename} ({len(data)} bytes)")
        return target_path

    def download_fake(self, url: str, target_filename: Optional[str] = None, timeout: int = 10) -> Optional[str]:
        """Загружает бинарный фейк по сетевому URL."""
        import urllib.request

        if not target_filename:
            target_filename = os.path.basename(url.split("?")[0])
            if not target_filename.endswith(".bin"):
                target_filename = "downloaded_fake.bin"

        try:
            req = urllib.request.Request(url, headers={"User-Agent": "zapret-deck/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            return self.install_fake_from_bytes(target_filename, data)
        except Exception as e:
            logger.error(f"Failed to download fake from {url}: {e}")
            return None

    @staticmethod
    def get_game_filter_ports() -> Dict[str, str]:
        """Возвращает диапазоны портов GameFilter."""
        return {
            "tcp": GAME_FILTER_TCP_PORTS,
            "udp": GAME_FILTER_UDP_PORTS,
        }
