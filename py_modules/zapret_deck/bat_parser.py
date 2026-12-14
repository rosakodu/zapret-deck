"""
bat_parser.py - Parser for Windows .bat/.cmd scripts and winws2/nfqws2 arguments.
Converts Windows winws2 strategies and batch files into Linux nfqws2 arguments,
extracts TCP and UDP ports, adapts path variables, expands GameFilter placeholders,
and cleans incompatible flags.
"""

import os
import re
from dataclasses import dataclass, field
from typing import List, Tuple, Dict, Any, Union

DEFAULT_TCP_PORTS = "80,443"
DEFAULT_UDP_PORTS = "443"
DEFAULT_GAMEFILTER_PORTS = "1024-65535"

# Windows, daemon, and legacy v1 flags to strip from Linux nfqws2 arguments
STRIP_FLAG_PREFIXES = (
    "--wf-",
    "--windivert=",
    "--daemon",
    "--pidfile",
    "--user=",
    "--uid=",
    "--qnum=",
    "--fwmark=",
    "--dpi-desync",
)

# Empty filters that crash nfqws/nfqws2 or widen desync unintentionally
EMPTY_FILTER_FLAGS = (
    "--filter-tcp=",
    "--filter-udp=",
    "--filter-l7=",
)

# Executables and launcher keywords to strip
LAUNCHER_TOKENS = {
    "winws",
    "winws.exe",
    "winws2",
    "winws2.exe",
    "nfqws",
    "nfqws2",
    "start",
    "call",
    "/min",
    "/b",
    "/high",
    "/realtime",
    "/abovenormal",
    "/belownormal",
    "/low",
    "/wait",
}

_KNOWN_PATH_PLACEHOLDERS = {"%BIN%", "%LISTS%", "%LUA%"}
_PATH_FLAG_PREFIXES = (
    "--hostlist=",
    "--hostlist-exclude=",
    "--hostlist-auto=",
    "--ipset=",
    "--ipset-exclude=",
    "--blob=",
    "--lua-init=",
)
_V2_TTL_SUBKEYS = {"ip_autottl", "ip6_autottl", "ip_ttl", "ip6_ttl"}
_BATCH_VAR_RE = re.compile(r"^%[A-Za-z0-9_~:-]+%$")
_DELAYED_EXPANSION_RE = re.compile(r"=\^!")


@dataclass
class ParsedStrategy:
    name: str
    tcp_ports: str
    udp_ports: str
    clean_args: str
    clean_args_list: List[str] = field(default_factory=list)
    raw_cmd: str = ""
    generation: str = "v2"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "tcp_ports": self.tcp_ports,
            "udp_ports": self.udp_ports,
            "clean_args": self.clean_args,
            "clean_args_list": list(self.clean_args_list),
            "raw_cmd": self.raw_cmd,
            "generation": self.generation,
        }


def replace_delayed_expansion(text: str) -> str:
    """Заменяет экранирование отложенного раскрытия Windows cmd (`=^!` -> `=!`)."""
    return _DELAYED_EXPANSION_RE.sub("=!", text)


def _resolve_gamefilter_value(value: Union[bool, str, None]) -> str:
    if isinstance(value, bool):
        return DEFAULT_GAMEFILTER_PORTS if value else ""
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in ("", "0", "false", "no", "off", "disabled"):
        return ""
    if text.lower() in ("1", "true", "yes", "on", "enabled"):
        return DEFAULT_GAMEFILTER_PORTS
    return text


def _replace_placeholder(text: str, placeholder: str, replacement: str) -> str:
    if replacement:
        return re.sub(re.escape(placeholder), replacement, text, flags=re.IGNORECASE)
    # Remove placeholder together with adjoining comma before standalone removal
    out = re.sub(r"," + re.escape(placeholder), "", text, flags=re.IGNORECASE)
    out = re.sub(re.escape(placeholder) + r",", "", out, flags=re.IGNORECASE)
    return re.sub(re.escape(placeholder), "", out, flags=re.IGNORECASE)


def expand_game_filter(
    text: str,
    gamefilter_tcp: Union[bool, str] = False,
    gamefilter_udp: Union[bool, str] = False,
) -> str:
    """
    Раскрывает или удаляет плейсхолдеры %GameFilter%, %GameFilterTCP%, %GameFilterUDP%.
    При отключении удаляет прилегающую запятую из списков портов.
    """
    tcp_val = _resolve_gamefilter_value(gamefilter_tcp)
    udp_val = _resolve_gamefilter_value(gamefilter_udp)
    any_val = tcp_val or udp_val

    out = _replace_placeholder(text, "%GameFilterTCP%", tcp_val)
    out = _replace_placeholder(out, "%GameFilterUDP%", udp_val)
    out = _replace_placeholder(out, "%GameFilter%", any_val)
    return out


def split_command_tokens(cmd: str) -> List[str]:
    """
    Разбивает командную строку winws/winws2/nfqws на токены с учетом двойных кавычек.
    В отличие от POSIX shlex, сохраняет обратные слэши Windows путей буквально.
    """
    tokens: List[str] = []
    current: List[str] = []
    quoted = False
    has_token = False

    for ch in cmd:
        if ch == '"':
            quoted = not quoted
            has_token = True
        elif ch in (" ", "\t", "\r", "\n") and not quoted:
            if has_token:
                tokens.append("".join(current))
                current.clear()
                has_token = False
        else:
            current.append(ch)
            has_token = True

    if has_token:
        tokens.append("".join(current))

    return tokens


def detect_generation(raw_cmd: str, tokens: List[str] = None) -> str:
    """
    Проверяет поколение стратегии. Возвращает 'v2' (nfqws2), или 'v1' для устаревших
    строк без признаков nfqws2 (используется для миграции и фильтрации).
    """
    lower_cmd = raw_cmd.lower()
    if "winws2" in lower_cmd or "nfqws2" in lower_cmd:
        return "v2"

    check_tokens = tokens if tokens is not None else split_command_tokens(raw_cmd)
    has_v1_desync = False
    for tok in check_tokens:
        t_low = tok.lower()
        if t_low.startswith(("--lua-init", "--lua-desync", "--wf-tcp-out=", "--wf-udp-out=")):
            return "v2"
        if t_low.startswith("--dpi-desync"):
            has_v1_desync = True
    if "winws" in lower_cmd or "nfqws" in lower_cmd or has_v1_desync:
        return "v1"
    return "v2"


def _deduplicate_ports(port_strings: List[str]) -> str:
    """Нормализует и дедуплицирует список портов и диапазонов с сохранением порядка."""
    seen = set()
    result = []
    for item in port_strings:
        if not item:
            continue
        for p in item.split(","):
            p = p.strip()
            if p and p not in seen:
                seen.add(p)
                result.append(p)
    return ",".join(result)


def extract_ports(tokens: List[str]) -> Tuple[str, str]:
    """
    Извлекает порты TCP и UDP из аргументов.
    Приоритет:
    1. Явные флаги --wf-tcp-out / --wf-udp-out (v2) или --wf-tcp / --wf-udp (v1).
    2. Флаги --filter-tcp и --filter-udp.
    3. Значения по умолчанию (80,443 для TCP, 443 для UDP).
    """
    wf_tcp_list = []
    wf_udp_list = []
    filter_tcp_list = []
    filter_udp_list = []

    for token in tokens:
        if token.startswith("--wf-tcp-out="):
            val = token.split("=", 1)[1].strip()
            if val:
                wf_tcp_list.append(val)
        elif token.startswith("--wf-udp-out="):
            val = token.split("=", 1)[1].strip()
            if val:
                wf_udp_list.append(val)
        elif token.startswith("--wf-tcp="):
            val = token.split("=", 1)[1].strip()
            if val:
                wf_tcp_list.append(val)
        elif token.startswith("--wf-udp="):
            val = token.split("=", 1)[1].strip()
            if val:
                wf_udp_list.append(val)
        elif token.startswith("--filter-tcp="):
            val = token.split("=", 1)[1].strip()
            if val and val != "*" and not val.startswith("~"):
                filter_tcp_list.append(val)
        elif token.startswith("--filter-udp="):
            val = token.split("=", 1)[1].strip()
            if val and val != "*" and not val.startswith("~"):
                filter_udp_list.append(val)

    if wf_tcp_list:
        tcp_ports = _deduplicate_ports(wf_tcp_list)
    elif filter_tcp_list:
        tcp_ports = _deduplicate_ports(filter_tcp_list)
    else:
        tcp_ports = DEFAULT_TCP_PORTS

    if wf_udp_list:
        udp_ports = _deduplicate_ports(wf_udp_list)
    elif filter_udp_list:
        udp_ports = _deduplicate_ports(filter_udp_list)
    else:
        udp_ports = DEFAULT_UDP_PORTS

    return tcp_ports, udp_ports


def _strip_outer_quotes(val: str) -> str:
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return val[1:-1]
    return val


def _is_path_like_token(key: str, val: str) -> bool:
    if key == "--lua-init":
        return val.startswith("@")
    if key.startswith(_PATH_FLAG_PREFIXES):
        return True
    low = val.lower()
    return (
        val.startswith("@")
        or "%bin%" in low
        or "%lists%" in low
        or "%lua%" in low
        or "%~dp0" in low
        or "bin/" in low
        or "bin\\" in low
        or "lists/" in low
        or "lists\\" in low
        or "lua/" in low
        or "lua\\" in low
    )


def _normalize_token_pair(token: str) -> Tuple[str, str]:
    """
    Возвращает (clean_str_token, exec_token) для одного аргумента.
    Адаптирует Windows-пути, заменяет =^! -> =!, сохраняет кавычки для пробелов/плейсхолдеров.
    """
    token = replace_delayed_expansion(token)
    if not token.startswith("--") or "=" not in token:
        return token, token

    key, raw_val = token.split("=", 1)
    val = _strip_outer_quotes(raw_val)

    if _is_path_like_token(key, val):
        # Also remove inner quotes around path after @ (e.g. @"%LUA%blobs.lua")
        if val.startswith('@"') and val.endswith('"'):
            val = "@" + val[2:-1]
        val = val.replace("\\\\", "/").replace("\\", "/")
        val = re.sub(r"(^|@|:)(?:%~dp0|\.\./)?bin/", r"\1%BIN%", val, flags=re.IGNORECASE)
        val = re.sub(r"%BIN%/", "%BIN%", val, flags=re.IGNORECASE)
        val = re.sub(r"(^|@)(?:%~dp0|\.\./)?lists/", r"\1%LISTS%", val, flags=re.IGNORECASE)
        val = re.sub(r"%LISTS%/", "%LISTS%", val, flags=re.IGNORECASE)
        val = re.sub(r"(^|@)(?:%~dp0|\.\./)?lua/", r"\1%LUA%", val, flags=re.IGNORECASE)
        val = re.sub(r"%LUA%/", "%LUA%", val, flags=re.IGNORECASE)

    exec_token = f"{key}={val}"
    if any(p in val for p in _KNOWN_PATH_PLACEHOLDERS) or " " in val or "\t" in val:
        str_token = f'{key}="{val}"'
    else:
        str_token = exec_token
    return str_token, exec_token


def normalize_path_token(token: str) -> str:
    """
    Адаптирует пути к файлам в аргументах для Linux.
    Преобразует Windows пути и переменные (%~dp0, %BIN%, %LISTS%, %LUA%) в стандартные плейсхолдеры.
    """
    str_token, _ = _normalize_token_pair(token)
    return str_token


def _group_only_empty_port_filter(group_tokens: List[str]) -> bool:
    """
    Возвращает True, если в группе --new все флаги --filter-tcp=/--filter-udp=
    оказались пустыми (отключённый GameFilter). Такую группу нужно целиком отбросить.
    """
    saw_empty = False
    for tok in group_tokens:
        if tok.startswith("--filter-tcp="):
            if tok.split("=", 1)[1].strip():
                return False
            saw_empty = True
        elif tok.startswith("--filter-udp="):
            if tok.split("=", 1)[1].strip():
                return False
            saw_empty = True
    return saw_empty


def _clean_tokens_with_exec(tokens: List[str]) -> Tuple[List[str], List[str]]:
    """
    Разбивает аргументы по --new группам, отбрасывает группы с пустым GameFilter,
    удаляет Windows-флаги, нераскрытые %VAR% переменные и пустые фильтры.
    Возвращает (clean_str_tokens, exec_tokens).
    """
    groups: List[List[str]] = []
    current_group: List[str] = []
    group_separators: List[str] = []

    for raw_tok in tokens:
        stripped = replace_delayed_expansion(raw_tok.strip())
        if not stripped:
            continue

        if stripped == "--new" or stripped.startswith("--new="):
            groups.append(current_group)
            group_separators.append(stripped)
            current_group = []
            continue

        current_group.append(stripped)

    groups.append(current_group)

    cleaned_groups_str: List[List[str]] = []
    cleaned_groups_exec: List[List[str]] = []
    kept_separators: List[str] = []

    for idx, grp in enumerate(groups):
        if not grp or _group_only_empty_port_filter(grp):
            continue

        str_items: List[str] = []
        exec_items: List[str] = []
        for stripped in grp:
            if stripped in EMPTY_FILTER_FLAGS:
                continue
            if (
                any(stripped.startswith(prefix) for prefix in ("--filter-tcp=", "--filter-udp=", "--filter-l7="))
                and not stripped.split("=", 1)[1].strip()
            ):
                continue

            if any(stripped.startswith(prefix) for prefix in STRIP_FLAG_PREFIXES):
                continue
            if stripped in ("--daemon", "--pidfile"):
                continue

            if _BATCH_VAR_RE.match(stripped) and stripped.upper() not in _KNOWN_PATH_PLACEHOLDERS:
                continue

            norm_name = os.path.basename(stripped.strip("\"'")).lower()
            if norm_name in LAUNCHER_TOKENS:
                continue

            str_tok, exec_tok = _normalize_token_pair(stripped)
            str_items.append(str_tok)
            exec_items.append(exec_tok)

        if str_items:
            cleaned_groups_str.append(str_items)
            cleaned_groups_exec.append(exec_items)
            sep = group_separators[idx] if idx < len(group_separators) else "--new"
            kept_separators.append(sep)

    final_str: List[str] = []
    final_exec: List[str] = []
    for i, (s_grp, e_grp) in enumerate(zip(cleaned_groups_str, cleaned_groups_exec)):
        if i > 0:
            sep = kept_separators[i - 1]
            final_str.append(sep)
            final_exec.append(sep)
        final_str.extend(s_grp)
        final_exec.extend(e_grp)

    return final_str, final_exec


def clean_tokens(tokens: List[str]) -> List[str]:
    """
    Удаляет Windows-специфичные флаги, пустые GameFilter-группы и некорректные токены.
    """
    str_tokens, _ = _clean_tokens_with_exec(tokens)
    return str_tokens


def inject_v2_ttl(args_list: List[str], ttl: int) -> List[str]:
    """
    Внедряет или заменяет `ip_autottl=1,{ttl}-20:ip6_autottl=1,{ttl}-20` внутри
    токенов `--lua-desync=` для nfqws2 без добавления v1 флагов `--dpi-desync-*`.
    """
    clamped = max(1, min(255, int(ttl)))
    upper_bound = max(20, clamped)
    result: List[str] = []

    for tok in args_list:
        if tok.startswith("--dpi-desync-ttl") or tok.startswith("--dpi-desync-autottl"):
            continue
        if tok.startswith("--lua-desync=") and "=" in tok:
            flag, value = tok.split("=", 1)
            parts = [
                part
                for part in value.split(":")
                if part and part.split("=", 1)[0] not in _V2_TTL_SUBKEYS
            ]
            parts.append(f"ip_autottl=1,{clamped}-{upper_bound}")
            parts.append(f"ip6_autottl=1,{clamped}-{upper_bound}")
            result.append(f"{flag}={':'.join(parts)}")
        else:
            result.append(tok)

    return result


def join_bat_lines(content: str) -> List[str]:
    """
    Обрабатывает содержимое .bat/.cmd скрипта:
    - объединяет строки с символом продолжения ^
    - фильтрует комментарии (REM, ::) и команды оболочки (@echo, set, chcp и др.)
    """
    lines = content.splitlines()
    joined_lines: List[str] = []
    current_acc = ""

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.startswith("::") or stripped.upper().startswith(("REM ", "@REM")):
            continue

        upper = stripped.upper()
        if upper.startswith((
            "@ECHO",
            "ECHO ",
            "ECHO:",
            "ECHO.",
            "CHCP",
            "CLS",
            "PAUSE",
            "EXIT",
            "TITLE",
            "CD ",
            "PUSHD ",
            "POPD ",
            "SETLOCAL",
            "ENDLOCAL",
        )):
            continue
        if upper.startswith("CALL SERVICE.BAT"):
            continue
        if upper.startswith("SET ") and "=" in stripped:
            continue

        if current_acc:
            current_acc += " " + stripped
        else:
            current_acc = stripped

        if current_acc.endswith("^"):
            current_acc = current_acc[:-1].rstrip()
        else:
            joined_lines.append(current_acc)
            current_acc = ""

    if current_acc:
        if current_acc.endswith("^"):
            current_acc = current_acc[:-1].rstrip()
        joined_lines.append(current_acc)

    return joined_lines


def _find_command_line(lines: List[str]) -> str:
    """Находит основную строку вызова winws2/nfqws2 или блок аргументов."""
    markers = (
        "winws2",
        "nfqws2",
        "--lua-init",
        "--lua-desync",
        "--wf-tcp-out",
        "--wf-udp-out",
        "--filter-tcp",
        "--filter-udp",
    )
    for idx, line in enumerate(lines):
        lower = line.lower()
        if any(m in lower for m in markers):
            # Join contiguous raw option lines if caller passed multiline flags without ^
            collected = [line]
            for extra in lines[idx + 1 :]:
                extra_s = extra.strip()
                if extra_s.startswith("--"):
                    collected.append(extra_s)
                else:
                    break
            return " ".join(collected)
    return lines[0] if lines else ""


def parse_bat_content(
    content: str,
    name: str = "",
    gamefilter_tcp: Union[bool, str] = False,
    gamefilter_udp: Union[bool, str] = False,
) -> ParsedStrategy:
    """
    Парсит текст .bat/.cmd файла или строку аргументов winws/winws2/nfqws/nfqws2.
    """
    joined_lines = join_bat_lines(content)
    raw_cmd = _find_command_line(joined_lines)
    if not raw_cmd:
        raw_cmd = content.strip()

    normalized_cmd = replace_delayed_expansion(raw_cmd)
    normalized_cmd = expand_game_filter(
        normalized_cmd,
        gamefilter_tcp=gamefilter_tcp,
        gamefilter_udp=gamefilter_udp,
    )

    raw_tokens = split_command_tokens(normalized_cmd)
    generation = detect_generation(normalized_cmd, raw_tokens)

    # Отрезаем префикс запуска (start, title, /min, %BIN%winws2.exe)
    start_idx = 0
    for idx, tok in enumerate(raw_tokens):
        if tok.startswith("--"):
            start_idx = idx
            break
    tokens = raw_tokens[start_idx:]

    # Извлекаем порты до очистки --wf-tcp* / --wf-udp*
    tcp_ports, udp_ports = extract_ports(tokens)

    # Очищаем аргументы от Windows/устаревших флагов, пустых GameFilter-групп и адаптируем пути
    clean_arg_tokens, exec_args_list = _clean_tokens_with_exec(tokens)
    clean_args_str = " ".join(clean_arg_tokens)

    return ParsedStrategy(
        name=name or "parsed_strategy",
        tcp_ports=tcp_ports,
        udp_ports=udp_ports,
        clean_args=clean_args_str,
        clean_args_list=exec_args_list,
        raw_cmd=raw_cmd,
        generation=generation,
    )


def parse_bat_file(
    file_path: str,
    gamefilter_tcp: Union[bool, str] = False,
    gamefilter_udp: Union[bool, str] = False,
) -> ParsedStrategy:
    """
    Читает и парсит .bat/.cmd файл стратегии.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Strategy file not found: {file_path}")

    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()

    base_name = os.path.splitext(os.path.basename(file_path))[0]
    return parse_bat_content(
        content,
        name=base_name,
        gamefilter_tcp=gamefilter_tcp,
        gamefilter_udp=gamefilter_udp,
    )


def parse_strategy_string(
    strategy_input: str,
    name: str = "",
    gamefilter_tcp: Union[bool, str] = False,
    gamefilter_udp: Union[bool, str] = False,
) -> ParsedStrategy:
    """
    Универсальная точка входа: парсит путь к файлу или строку аргументов.
    """
    stripped = strategy_input.strip()
    if os.path.isfile(stripped) or stripped.lower().endswith((".bat", ".cmd")):
        if os.path.isfile(stripped):
            return parse_bat_file(
                stripped,
                gamefilter_tcp=gamefilter_tcp,
                gamefilter_udp=gamefilter_udp,
            )

    return parse_bat_content(
        stripped,
        name=name,
        gamefilter_tcp=gamefilter_tcp,
        gamefilter_udp=gamefilter_udp,
    )
