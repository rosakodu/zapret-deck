"""
remote_fetcher.py - Download and parse Windows .bat strategies and lists from GitHub upstream.
Converts remote nfqws2 .bat files to Linux arguments and saves them to custom_strategies.json.
"""

import os
import ssl
import json
import logging
import tempfile
import urllib.parse
import urllib.request
import urllib.error
from typing import List, Dict, Any, Optional

try:
    from zapret_deck.bat_parser import parse_bat_content
except ImportError:
    from .bat_parser import parse_bat_content

logger = logging.getLogger("zapret-deck.fetcher")

DEFAULT_UPSTREAM_REPO = "Flowseal/zapret-discord-youtube"
DEFAULT_BRANCH = "2.0.0"
DEFAULT_V2_TAG = "2.0.0"

# Default nfqws2 strategy files from Flowseal 2.0.0 repo
DEFAULT_BAT_FILES = [
    "general.bat",
    "general (ALT).bat",
    "general (ALT2).bat",
    "general (ALT3).bat",
    "general (ALT4).bat",
    "general (ALT5).bat",
    "general (ALT6).bat",
    "general (ALT7).bat",
    "general (ALT8).bat",
    "general (ALT9).bat",
    "general (ALT10).bat",
    "general (ALT11).bat",
    "general (ALT12).bat",
    "general (ALT13).bat",
    "general (ALT14).bat",
    "general (EXP).bat",
    "general (FAKE TLS AUTO).bat",
    "general (FAKE TLS AUTO ALT).bat",
    "general (FAKE TLS AUTO ALT2).bat",
    "general (FAKE TLS AUTO ALT3).bat",
    "general (FAKE TLS AUTO ALT4).bat",
    "general (SIMPLE FAKE).bat",
    "general (SIMPLE FAKE ALT).bat",
    "general (SIMPLE FAKE ALT2).bat",
]

DEFAULT_LIST_FILES = [
    "list-general.txt",
    "list-google.txt",
    "list-exclude.txt",
    "ipset-all.txt",
    "ipset-all.txt.backup",
    "ipset-exclude.txt",
]


def _get_ssl_context() -> ssl.SSLContext:
    """Создает SSL контекст без строгой верификации для совместимости со SteamOS."""
    try:
        return ssl._create_unverified_context()
    except Exception:
        return ssl.create_default_context()


def download_text(url: str, timeout: int = 10) -> Optional[str]:
    """Загружает текстовое содержимое по HTTP/HTTPS URL."""
    req = urllib.request.Request(url, headers={"User-Agent": "zapret-deck/1.0"})
    try:
        ctx = _get_ssl_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw_bytes = resp.read()
            # Windows .bat файлы часто в cp1251 или utf-8
            try:
                return raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                return raw_bytes.decode("cp1251", errors="replace")
    except Exception as e:
        logger.warning(f"Failed to download {url}: {e}")
        return None


def get_repo_bat_files(repo: str = DEFAULT_UPSTREAM_REPO, branch: str = DEFAULT_BRANCH, timeout: int = 10) -> List[str]:
    """Получает список .bat файлов из репозитория (ветка или тег) через GitHub API или fallback."""
    quoted_ref = urllib.parse.quote(branch, safe="")
    api_url = f"https://api.github.com/repos/{repo}/contents?ref={quoted_ref}"
    req = urllib.request.Request(api_url, headers={
        "User-Agent": "zapret-deck/1.0",
        "Accept": "application/vnd.github.v3+json",
    })
    try:
        ctx = _get_ssl_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list):
                files = [
                    item["name"]
                    for item in data
                    if isinstance(item, dict)
                    and item.get("name", "").lower().endswith(".bat")
                    and item.get("name", "").lower() != "service.bat"
                ]
                if files:
                    return files
    except Exception as e:
        logger.debug(f"GitHub API listing failed for {repo}@{branch}: {e}, using default fallback list")

    return list(DEFAULT_BAT_FILES)


def fetch_bat_strategy(
    repo: str,
    branch: str,
    filename: str,
    timeout: int = 10,
    gamefilter_tcp: bool = False,
    gamefilter_udp: bool = False,
) -> Optional[Dict[str, str]]:
    """Скачивает и парсит один .bat файл стратегии (v1 или v2)."""
    quoted_ref = urllib.parse.quote(branch, safe="")
    quoted = urllib.parse.quote(filename)
    raw_url = f"https://raw.githubusercontent.com/{repo}/{quoted_ref}/{quoted}"
    content = download_text(raw_url, timeout=timeout)
    if not content:
        return None

    clean_name = filename
    if clean_name.lower().endswith((".bat", ".cmd")):
        clean_name = clean_name[:-4]

    parsed = parse_bat_content(
        content,
        name=clean_name,
        gamefilter_tcp=gamefilter_tcp,
        gamefilter_udp=gamefilter_udp,
    )
    if parsed and parsed.clean_args:
        return {
            "name": clean_name,
            "args": parsed.clean_args,
            "generation": parsed.generation,
        }
    return None


def fetch_remote_lists(
    lists_dir: str,
    repo: str = DEFAULT_UPSTREAM_REPO,
    branch: str = DEFAULT_BRANCH,
    files: Optional[List[str]] = None,
    timeout: int = 10,
) -> int:
    """Скачивает актуальные списки доменов/IP из upstream репозитория."""
    os.makedirs(lists_dir, exist_ok=True)
    target_files = files or DEFAULT_LIST_FILES
    quoted_ref = urllib.parse.quote(branch, safe="")
    updated_count = 0
    ctx = _get_ssl_context()

    for lst in target_files:
        quoted_name = urllib.parse.quote(lst)
        url = f"https://raw.githubusercontent.com/{repo}/{quoted_ref}/lists/{quoted_name}"
        req = urllib.request.Request(url, headers={"User-Agent": "zapret-deck/2.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                content = resp.read()
            with open(os.path.join(lists_dir, lst), "wb") as f:
                f.write(content)
            logger.info(f"Successfully updated list: {lst}")
            updated_count += 1
        except Exception as e:
            logger.error(f"Failed to update list {lst}: {e}")

    return updated_count


def fetch_remote_strategies(
    repo: str = DEFAULT_UPSTREAM_REPO,
    branch: str = DEFAULT_BRANCH,
    files: Optional[List[str]] = None,
    timeout: int = 10,
    generation: Optional[str] = "v2",
    gamefilter_tcp: bool = False,
    gamefilter_udp: bool = False,
) -> List[Dict[str, str]]:
    """Скачивает и конвертирует список .bat стратегий nfqws2 из репозитория (ветка или тег)."""
    bat_list = files or get_repo_bat_files(repo, branch, timeout=timeout)
    strategies: List[Dict[str, str]] = []

    for fname in bat_list:
        if gamefilter_tcp or gamefilter_udp:
            strat = fetch_bat_strategy(
                repo,
                branch,
                fname,
                timeout=timeout,
                gamefilter_tcp=gamefilter_tcp,
                gamefilter_udp=gamefilter_udp,
            )
        else:
            strat = fetch_bat_strategy(repo, branch, fname, timeout=timeout)
        if strat:
            if generation and strat.get("generation", "v2") != generation:
                continue
            strategies.append(strat)

    return strategies


def save_strategies_to_json(
    strategies: List[Dict[str, str]],
    target_path: str,
    merge: bool = True,
) -> int:
    """Сохраняет стратегии в файл custom_strategies.json (с поддержкой слияния)."""
    existing_list: List[Dict[str, Any]] = []
    if merge and os.path.isfile(target_path):
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    existing_list = data
        except Exception as e:
            logger.warning(f"Could not load existing strategies: {e}")

    strat_map: Dict[str, Dict[str, Any]] = {}
    for item in existing_list + list(strategies):
        if not isinstance(item, dict) or "name" not in item or "args" not in item:
            continue
        entry: Dict[str, Any] = {"name": item["name"], "args": item["args"]}
        if "generation" in item and item["generation"]:
            entry["generation"] = item["generation"]
        strat_map[item["name"]] = entry

    merged = list(strat_map.values())

    os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
    temp_fd, temp_file = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(target_path)), suffix=".json")
    try:
        with os.fdopen(temp_fd, "w", encoding="utf-8") as f:
            json.dump(merged, f, indent=2, ensure_ascii=False)
        os.replace(temp_file, target_path)
    except Exception as e:
        if os.path.exists(temp_file):
            os.remove(temp_file)
        raise e

    return len(merged)


class RemoteFetcher:
    """Менеджер синхронизации внешних стратегий zapret2 (nfqws2)."""

    def __init__(
        self,
        custom_file: str,
        repo: str = DEFAULT_UPSTREAM_REPO,
        branch: str = DEFAULT_BRANCH,
    ):
        self.custom_file = custom_file
        self.repo = repo
        self.branch = branch

    def sync(
        self,
        repo: Optional[str] = None,
        branch: Optional[str] = None,
        tag: Optional[str] = None,
        files: Optional[List[str]] = None,
        merge: bool = True,
        generation: Optional[str] = "v2",
        gamefilter_tcp: bool = False,
        gamefilter_udp: bool = False,
    ) -> Dict[str, Any]:
        """Загружает свежие стратегии nfqws2 из репозитория и сохраняет в custom_strategies.json."""
        target_repo = repo or self.repo
        target_ref = tag or branch or self.branch

        try:
            downloaded = fetch_remote_strategies(
                target_repo,
                target_ref,
                files=files,
                generation=generation,
                gamefilter_tcp=gamefilter_tcp,
                gamefilter_udp=gamefilter_udp,
            )
            if not downloaded:
                return {
                    "success": False,
                    "count": 0,
                    "strategies": [],
                    "error": "No valid strategies downloaded",
                }

            total_saved = save_strategies_to_json(downloaded, self.custom_file, merge=merge)
            generations = sorted({s.get("generation", "v2") for s in downloaded})
            return {
                "success": True,
                "count": total_saved,
                "downloaded_count": len(downloaded),
                "ref": target_ref,
                "generations": generations,
                "strategies": downloaded,
            }
        except Exception as e:
            logger.error(f"Failed to sync remote strategies: {e}")
            return {
                "success": False,
                "count": 0,
                "strategies": [],
                "error": str(e),
            }

    def sync_v2(
        self,
        repo: Optional[str] = None,
        tag: str = DEFAULT_V2_TAG,
        files: Optional[List[str]] = None,
        merge: bool = True,
        gamefilter_tcp: bool = False,
        gamefilter_udp: bool = False,
    ) -> Dict[str, Any]:
        """Совместимый алиас для синхронизации стратегий nfqws2."""
        return self.sync(
            repo=repo,
            tag=tag,
            files=files,
            merge=merge,
            generation="v2",
            gamefilter_tcp=gamefilter_tcp,
            gamefilter_udp=gamefilter_udp,
        )
