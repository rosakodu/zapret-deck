"""
autotune.py - Direct socket TLS 1.3 / HTTP / Alt-Svc / QUIC v1 testing, strategy ranking, and TTL tuning.
Performs native socket TLS handshakes, HTTPS Alt-Svc HTTP/3 discovery, and RFC 9000/9001 QUIC v1
Initial UDP probing using Python stdlib only (no external crypto dependencies), ranks strategies,
and tunes packet TTL via --dpi-desync-ttl injection for zapret-deck.
"""

import os
import re
import ssl
import hmac
import time
import shlex
import socket
import struct
import asyncio
import hashlib
import http.client
import ipaddress
import logging
from enum import Enum
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Tuple, Union, Sequence, Iterable

try:
    from zapret_deck.bat_parser import (
        detect_generation,
        inject_v2_ttl,
        normalize_path_token,
        replace_delayed_expansion,
        split_command_tokens,
    )
except ImportError:
    from .bat_parser import (
        detect_generation,
        inject_v2_ttl,
        normalize_path_token,
        replace_delayed_expansion,
        split_command_tokens,
    )

logger = logging.getLogger("zapret-deck.autotune")

DEFAULT_TARGET_HOSTS = [
    "www.youtube.com",
    "www.google.com",
    "discord.com",
]

DEFAULT_TIMEOUT_SEC = 3.5
DEFAULT_PORT = 443
MIN_TTL = 1
MAX_TTL = 20

PROTOCOL_NAMES = ("http", "tls12", "tls13", "quic")

# RFC 9001 Section 5.2 initial_salt for QUIC v1
QUIC_INITIAL_SALT = bytes.fromhex("38762cf7f55934b34d179ae6a4c80cadccbb7f0a")
QUIC_TARGET_DATAGRAM = 1200


class CheckStatus(str, Enum):
    """Structured outcome for per-protocol connectivity checks."""

    PASS = "Pass"
    FAIL = "Fail"
    SKIP = "Skip"
    UNSUPPORTED = "Unsupported"
    NOT_ADVERTISED = "NotAdvertised"
    UNKNOWN = "Unknown"
    ERROR = "Error"

    def __str__(self) -> str:
        return self.value

    def is_excluded(self) -> bool:
        """Return True for neutral statuses that neither fail nor establish success alone."""
        return self in (CheckStatus.SKIP, CheckStatus.UNSUPPORTED, CheckStatus.NOT_ADVERTISED)

    def is_pass(self) -> bool:
        return self == CheckStatus.PASS

    @classmethod
    def coerce(cls, value: Union["CheckStatus", str]) -> "CheckStatus":
        if isinstance(value, cls):
            return value
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN

    @classmethod
    def aggregate(cls, statuses: Iterable[Union["CheckStatus", str]]) -> "CheckStatus":
        """
        Combine check statuses without treating an empty or entirely excluded set as success.
        Priority: Error > Fail > Unknown > Pass > NotAdvertised > Unsupported > Skip.
        """
        priority = {
            cls.ERROR: 6,
            cls.FAIL: 5,
            cls.UNKNOWN: 4,
            cls.PASS: 3,
            cls.NOT_ADVERTISED: 2,
            cls.UNSUPPORTED: 1,
            cls.SKIP: 0,
        }
        best: Optional[CheckStatus] = None
        best_rank = -1
        for raw in statuses:
            status = cls.coerce(raw)
            rank = priority[status]
            if rank > best_rank:
                best_rank = rank
                best = status
        return best if best is not None else cls.SKIP


def aggregate_check_statuses(statuses: Iterable[Union[CheckStatus, str]]) -> CheckStatus:
    """Module-level helper delegating to CheckStatus.aggregate."""
    return CheckStatus.aggregate(statuses)


@dataclass
class TLSCheckResult:
    host: str
    port: int
    success: bool
    latency_ms: float
    error: Optional[str] = None
    tls_version: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "success": self.success,
            "latency_ms": round(self.latency_ms, 2),
            "error": self.error,
            "tls_version": self.tls_version,
        }


@dataclass(frozen=True)
class QuicEndpoint:
    """HTTP/3 endpoint extracted from an Alt-Svc header (RFC 7838)."""

    host: str
    port: int


@dataclass
class InitialKeys:
    """QUIC v1 client Initial packet protection keys (RFC 9001 Section 5.1)."""

    key: bytes
    iv: bytes
    hp: bytes


@dataclass
class HttpProbeResult:
    status: CheckStatus
    quic_endpoints: Optional[List[QuicEndpoint]] = None
    quic_advertised: bool = False
    latency_ms: float = 0.0
    tls_version: Optional[str] = None
    http_status: Optional[int] = None
    error: Optional[str] = None


@dataclass
class QUICCheckResult:
    host: str
    port: int
    status: CheckStatus
    success: bool
    latency_ms: float
    outcome: str
    endpoint_ip: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "status": self.status.value,
            "success": self.success,
            "latency_ms": round(self.latency_ms, 2),
            "outcome": self.outcome,
            "endpoint_ip": self.endpoint_ip,
            "error": self.error,
        }


@dataclass
class DomainProtocolCheck:
    domain: str
    http: CheckStatus = CheckStatus.SKIP
    tls12: CheckStatus = CheckStatus.SKIP
    tls13: CheckStatus = CheckStatus.SKIP
    quic: CheckStatus = CheckStatus.SKIP
    latency_ms: float = 0.0
    error: Optional[str] = None

    def passes(self) -> bool:
        """Excluded statuses are neutral; success requires >=1 Pass and no Fail/Unknown/Error."""
        return CheckStatus.aggregate((self.http, self.tls12, self.tls13, self.quic)) == CheckStatus.PASS

    @property
    def status(self) -> CheckStatus:
        return CheckStatus.aggregate((self.http, self.tls12, self.tls13, self.quic))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "domain": self.domain,
            "status": self.status.value,
            "passes": self.passes(),
            "http": self.http.value,
            "tls12": self.tls12.value,
            "tls13": self.tls13.value,
            "quic": self.quic.value,
            "latency_ms": round(self.latency_ms, 2),
            "error": self.error,
        }


@dataclass
class AutotuneConfig:
    check_http: bool = False
    check_tls12: bool = True
    check_tls13: bool = True
    check_quic: bool = True
    num_requests: int = 1
    timeout: float = DEFAULT_TIMEOUT_SEC
    port: int = DEFAULT_PORT


@dataclass
class StrategyRankResult:
    name: str
    args: str
    success: bool
    success_rate: float
    avg_latency_ms: float
    status: CheckStatus = CheckStatus.UNKNOWN
    protocols_working: List[str] = field(default_factory=list)
    domain_checks: List[DomainProtocolCheck] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "name": self.name,
            "args": self.args,
            "success": self.success,
            "success_rate": self.success_rate,
            "avg_latency_ms": self.avg_latency_ms,
            "status": self.status.value,
            "protocols_working": list(self.protocols_working),
            "metrics": self.metrics,
        }
        if self.error is not None:
            data["error"] = self.error
        return data


def clean_host(target: str) -> str:
    """Извлекает имя хоста из URL или строки хост:порт."""
    trimmed = target.strip()
    if "://" in trimmed:
        parsed = urlparse(trimmed)
        return parsed.hostname or trimmed
    if trimmed.startswith("["):
        end_idx = trimmed.find("]")
        if end_idx != -1:
            return trimmed[1:end_idx]
    if ":" in trimmed and trimmed.count(":") == 1:
        return trimmed.split(":", 1)[0]
    return trimmed


# ---------------------------------------------------------------------------
# RFC 7838 Alt-Svc HTTP/3 discovery
# ---------------------------------------------------------------------------

_TOKEN_SPECIAL_CHARS = set("!#$%&'*+-.^_`|~")


def _is_http_token(value: str) -> bool:
    if not value:
        return False
    return all(
        (ch.isascii() and ch.isalnum()) or ch in _TOKEN_SPECIAL_CHARS
        for ch in value
    )


def _split_quoted(value: str, delimiter: str) -> Optional[List[str]]:
    """Split outside quoted strings; reject malformed quotes and control characters."""
    parts: List[str] = []
    start = 0
    quoted = False
    escaped = False
    for idx, ch in enumerate(value):
        code = ord(ch)
        if (code < 0x20 and ch != "\t") or code == 0x7F:
            return None
        if escaped:
            escaped = False
        elif quoted and ch == "\\":
            escaped = True
        elif ch == '"':
            quoted = not quoted
        elif not quoted and ch == delimiter:
            parts.append(value[start:idx])
            start = idx + 1
    if quoted or escaped:
        return None
    parts.append(value[start:])
    return parts


def _unquote(value: str) -> Optional[str]:
    if not value.startswith('"'):
        return None
    out: List[str] = []
    escaped = False
    for idx, ch in enumerate(value[1:], start=1):
        if escaped:
            out.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == '"':
            return "".join(out) if idx == len(value) - 1 else None
        else:
            out.append(ch)
    return None


def _normalize_alt_svc_host(host: str) -> Optional[str]:
    if host.startswith("[") and host.endswith("]"):
        try:
            return str(ipaddress.IPv6Address(host[1:-1]))
        except ValueError:
            return None
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    name = host[:-1] if host.endswith(".") else host
    if not name or len(name) > 253:
        return None
    for label in name.split("."):
        if (
            not label
            or len(label) > 63
            or not (label[0].isascii() and label[0].isalnum())
            or not (label[-1].isascii() and label[-1].isalnum())
            or not all((c.isascii() and c.isalnum()) or c == "-" for c in label)
        ):
            return None
    return host.lower()


def _parse_alt_svc_alternative(origin: str, alternative: str) -> Optional[QuicEndpoint]:
    parts = _split_quoted(alternative, ";")
    if not parts or "=" not in parts[0]:
        return None
    protocol, raw_authority = parts[0].strip(" \t").split("=", 1)
    if protocol != "h3":
        return None
    authority = _unquote(raw_authority)
    if authority is None:
        return None

    max_age_seen = False
    for param in parts[1:]:
        p_trimmed = param.strip(" \t")
        if "=" not in p_trimmed:
            return None
        name, val = p_trimmed.split("=", 1)
        if not _is_http_token(name):
            return None
        if val.startswith('"'):
            parsed_val = _unquote(val)
            if parsed_val is None:
                return None
        elif _is_http_token(val):
            parsed_val = val
        else:
            return None
        if name.lower() == "ma":
            if max_age_seen or not parsed_val or not (parsed_val.isascii() and parsed_val.isdigit()):
                return None
            if all(c == "0" for c in parsed_val):
                return None
            max_age_seen = True

    if ":" not in authority:
        return None
    host_part, port_str = authority.rsplit(":", 1)
    if not port_str or not (port_str.isascii() and port_str.isdigit()):
        return None
    port = int(port_str)
    if port <= 0 or port > 65535:
        return None
    if ":" in host_part and not host_part.startswith("["):
        return None
    norm_host = _normalize_alt_svc_host(host_part if host_part else origin)
    if norm_host is None:
        return None
    return QuicEndpoint(host=norm_host, port=port)


def advertised_quic_endpoints(origin: str, headers: Sequence[str]) -> List[QuicEndpoint]:
    """
    Extract usable HTTP/3 (`h3`) endpoints from Alt-Svc response headers (RFC 7838).
    Respects `clear` and `ma=0` within the response and preserves preference order without duplicates.
    """
    endpoints: List[QuicEndpoint] = []
    for header in headers:
        alternatives = _split_quoted(header, ",")
        if alternatives is None:
            continue
        for alt in alternatives:
            trimmed = alt.strip(" \t")
            if trimmed == "clear":
                return []
            endpoint = _parse_alt_svc_alternative(origin, trimmed)
            if endpoint is not None and endpoint not in endpoints:
                endpoints.append(endpoint)
    return endpoints


# ---------------------------------------------------------------------------
# Pure-Python stdlib crypto (AES-128, AES-128-GCM, HKDF-SHA256)
# ---------------------------------------------------------------------------

_AES_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)
_AES_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(val: int) -> int:
    return ((val << 1) ^ 0x1B) & 0xFF if (val & 0x80) else (val << 1) & 0xFF


_AES_TE0 = tuple(
    (_xtime(_AES_SBOX[i]) << 24)
    | (_AES_SBOX[i] << 16)
    | (_AES_SBOX[i] << 8)
    | (_xtime(_AES_SBOX[i]) ^ _AES_SBOX[i])
    for i in range(256)
)
_AES_TE1 = tuple(((_AES_TE0[i] >> 8) | ((_AES_TE0[i] & 0xFF) << 24)) for i in range(256))
_AES_TE2 = tuple(((_AES_TE0[i] >> 16) | ((_AES_TE0[i] & 0xFFFF) << 16)) for i in range(256))
_AES_TE3 = tuple(((_AES_TE0[i] >> 24) | ((_AES_TE0[i] & 0xFFFFFF) << 8)) for i in range(256))
_GCM_R = 0xE1000000000000000000000000000000


def _aes128_expand_key(key: bytes) -> List[Tuple[int, int, int, int]]:
    words = list(struct.unpack(">4I", key))
    for i in range(10):
        t = words[-1]
        sub = (
            (_AES_SBOX[(t >> 16) & 0xFF] << 24)
            | (_AES_SBOX[(t >> 8) & 0xFF] << 16)
            | (_AES_SBOX[t & 0xFF] << 8)
            | _AES_SBOX[(t >> 24) & 0xFF]
        ) ^ (_AES_RCON[i] << 24)
        words.append(words[-4] ^ sub)
        words.append(words[-4] ^ words[-1])
        words.append(words[-4] ^ words[-1])
        words.append(words[-4] ^ words[-1])
    return [tuple(words[4 * r : 4 * r + 4]) for r in range(11)]


def _aes128_encrypt_block(round_keys: List[Tuple[int, int, int, int]], block: bytes) -> bytes:
    s0, s1, s2, s3 = struct.unpack(">4I", block)
    k0, k1, k2, k3 = round_keys[0]
    s0 ^= k0
    s1 ^= k1
    s2 ^= k2
    s3 ^= k3
    te0, te1, te2, te3, sb = _AES_TE0, _AES_TE1, _AES_TE2, _AES_TE3, _AES_SBOX
    for r in range(1, 10):
        k0, k1, k2, k3 = round_keys[r]
        t0 = te0[s0 >> 24] ^ te1[(s1 >> 16) & 0xFF] ^ te2[(s2 >> 8) & 0xFF] ^ te3[s3 & 0xFF] ^ k0
        t1 = te0[s1 >> 24] ^ te1[(s2 >> 16) & 0xFF] ^ te2[(s3 >> 8) & 0xFF] ^ te3[s0 & 0xFF] ^ k1
        t2 = te0[s2 >> 24] ^ te1[(s3 >> 16) & 0xFF] ^ te2[(s0 >> 8) & 0xFF] ^ te3[s1 & 0xFF] ^ k2
        t3 = te0[s3 >> 24] ^ te1[(s0 >> 16) & 0xFF] ^ te2[(s1 >> 8) & 0xFF] ^ te3[s2 & 0xFF] ^ k3
        s0, s1, s2, s3 = t0, t1, t2, t3
    k0, k1, k2, k3 = round_keys[10]
    o0 = ((sb[s0 >> 24] << 24) | (sb[(s1 >> 16) & 0xFF] << 16) | (sb[(s2 >> 8) & 0xFF] << 8) | sb[s3 & 0xFF]) ^ k0
    o1 = ((sb[s1 >> 24] << 24) | (sb[(s2 >> 16) & 0xFF] << 16) | (sb[(s3 >> 8) & 0xFF] << 8) | sb[s0 & 0xFF]) ^ k1
    o2 = ((sb[s2 >> 24] << 24) | (sb[(s3 >> 16) & 0xFF] << 16) | (sb[(s0 >> 8) & 0xFF] << 8) | sb[s1 & 0xFF]) ^ k2
    o3 = ((sb[s3 >> 24] << 24) | (sb[(s0 >> 16) & 0xFF] << 16) | (sb[(s1 >> 8) & 0xFF] << 8) | sb[s2 & 0xFF]) ^ k3
    return struct.pack(">4I", o0, o1, o2, o3)


def _gf128_mul(x: int, y: int) -> int:
    z = 0
    v = y
    for i in range(127, -1, -1):
        if (x >> i) & 1:
            z ^= v
        v = ((v >> 1) ^ _GCM_R) if (v & 1) else (v >> 1)
    return z


def _ghash(h_int: int, aad: bytes, ciphertext: bytes) -> int:
    y = 0
    for data in (aad, ciphertext):
        rem = len(data) % 16
        padded = data if rem == 0 else data + (b"\x00" * (16 - rem))
        for off in range(0, len(padded), 16):
            y = _gf128_mul(y ^ int.from_bytes(padded[off : off + 16], "big"), h_int)
    lengths_block = ((len(aad) * 8) << 64) | (len(ciphertext) * 8)
    return _gf128_mul(y ^ lengths_block, h_int)


def aes128_ecb_encrypt(key: bytes, block: bytes) -> bytes:
    """Encrypt a single 16-byte block with AES-128-ECB (stdlib pure Python)."""
    return _aes128_encrypt_block(_aes128_expand_key(key), block)


def aes128_gcm_encrypt(key: bytes, nonce: bytes, aad: bytes, plaintext: bytes) -> bytes:
    """Encrypt and authenticate payload using AES-128-GCM (NIST SP 800-38D, pure Python)."""
    rk = _aes128_expand_key(key)
    h_int = int.from_bytes(_aes128_encrypt_block(rk, b"\x00" * 16), "big")
    j0 = nonce + b"\x00\x00\x00\x01"
    ctr = 2
    out = bytearray()
    for off in range(0, len(plaintext), 16):
        keystream = _aes128_encrypt_block(rk, nonce + struct.pack(">I", ctr))
        chunk = plaintext[off : off + 16]
        out.extend(a ^ b for a, b in zip(chunk, keystream))
        ctr = (ctr + 1) & 0xFFFFFFFF
    ciphertext = bytes(out)
    ghash_val = _ghash(h_int, aad, ciphertext)
    tag_mask = int.from_bytes(_aes128_encrypt_block(rk, j0), "big")
    tag = (ghash_val ^ tag_mask).to_bytes(16, "big")
    return ciphertext + tag


def hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    """HKDF-Extract using HMAC-SHA256."""
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def hkdf_expand(prk: bytes, info: bytes, out_len: int) -> bytes:
    """HKDF-Expand using HMAC-SHA256."""
    out = bytearray()
    prev = b""
    counter = 1
    while len(out) < out_len:
        prev = hmac.new(prk, prev + info + bytes([counter]), hashlib.sha256).digest()
        out.extend(prev)
        counter += 1
    return bytes(out[:out_len])


def hkdf_expand_label(secret: bytes, label: str, context: bytes, out_len: int) -> bytes:
    """TLS 1.3 HKDF-Expand-Label (RFC 8446 Section 7.1)."""
    full_label = b"tls13 " + label.encode("ascii")
    info = struct.pack(">HB", out_len, len(full_label)) + full_label + bytes([len(context)]) + context
    return hkdf_expand(secret, info, out_len)


# ---------------------------------------------------------------------------
# RFC 9000 / 9001 QUIC v1 Initial packet builder & UDP probe
# ---------------------------------------------------------------------------

_X25519_BASE_PUBLIC = b"\x09" + (b"\x00" * 31)


def derive_initial_keys(dcid: bytes) -> InitialKeys:
    """Derive client Initial packet protection keys from DCID (RFC 9001 Sections 5.1-5.2)."""
    initial_secret = hkdf_extract(QUIC_INITIAL_SALT, dcid)
    client_secret = hkdf_expand_label(initial_secret, "client in", b"", 32)
    return InitialKeys(
        key=hkdf_expand_label(client_secret, "quic key", b"", 16),
        iv=hkdf_expand_label(client_secret, "quic iv", b"", 12),
        hp=hkdf_expand_label(client_secret, "quic hp", b"", 16),
    )


def encode_varint(value: int) -> bytes:
    """Encode a QUIC variable-length integer (RFC 9000 Section 16)."""
    if value < 0 or value >= (1 << 62):
        raise ValueError(f"QUIC varint out of range: {value}")
    if value < 64:
        return bytes([value])
    if value < 16384:
        return struct.pack(">H", 0x4000 | value)
    if value < 1073741824:
        return struct.pack(">I", 0x80000000 | value)
    return struct.pack(">Q", 0xC000000000000000 | value)


def decode_varint(data: bytes, offset: int = 0) -> Optional[Tuple[int, int]]:
    """Decode a QUIC variable-length integer returning (value, next_offset)."""
    if offset >= len(data):
        return None
    first = data[offset]
    length = 1 << (first >> 6)
    if offset + length > len(data):
        return None
    val = first & 0x3F
    for byte in data[offset + 1 : offset + length]:
        val = (val << 8) | byte
    return val, offset + length


def build_initial_packet(dcid: bytes, scid: bytes, pn: int, pn_len: int, frames: bytes) -> bytes:
    """Build and protect a QUIC v1 Initial packet (RFC 9000 Section 17.2.1)."""
    if not (1 <= pn_len <= 4):
        raise ValueError(f"pn_len must be 1..4, got {pn_len}")
    keys = derive_initial_keys(dcid)
    header = bytearray([0xC0 | (pn_len - 1)])
    header.extend(struct.pack(">I", 1))
    header.append(len(dcid))
    header.extend(dcid)
    header.append(len(scid))
    header.extend(scid)
    header.extend(encode_varint(0))  # zero-length token
    header.extend(encode_varint(pn_len + len(frames) + 16))
    pn_offset = len(header)
    header.extend(pn.to_bytes(pn_len, "big"))

    aad = bytes(header)
    nonce = bytearray(keys.iv)
    pn_bytes = pn.to_bytes(8, "big")
    for idx in range(8):
        nonce[4 + idx] ^= pn_bytes[idx]

    ciphertext = aes128_gcm_encrypt(keys.key, bytes(nonce), aad, frames)
    header.extend(ciphertext)

    sample = bytes(header[pn_offset + 4 : pn_offset + 20])
    mask = aes128_ecb_encrypt(keys.hp, sample)
    header[0] ^= mask[0] & 0x0F
    for idx in range(pn_len):
        header[pn_offset + idx] ^= mask[1 + idx]
    return bytes(header)


def _tls_ext(ext_type: int, data: bytes) -> bytes:
    return struct.pack(">HH", ext_type, len(data)) + data


def build_quic_client_hello(server_name: str, scid: bytes) -> bytes:
    """Build a TLS 1.3 ClientHello carrying QUIC transport parameters (RFC 9001 Section 8.1)."""
    sni_bytes = server_name.encode("idna")
    sni_list = struct.pack(">BH", 0, len(sni_bytes)) + sni_bytes
    sni_ext = _tls_ext(0x0000, struct.pack(">H", len(sni_list)) + sni_list)
    groups_ext = _tls_ext(0x000A, struct.pack(">HHH", 4, 0x001D, 0x0017))
    sig_ext = _tls_ext(0x000D, struct.pack(">HHHH", 6, 0x0403, 0x0804, 0x0401))
    alpn_item = bytes([2]) + b"h3"
    alpn_ext = _tls_ext(0x0010, struct.pack(">H", len(alpn_item)) + alpn_item)
    ks_entry = struct.pack(">HH", 0x001D, 32) + _X25519_BASE_PUBLIC
    ks_ext = _tls_ext(0x0033, struct.pack(">H", len(ks_entry)) + ks_entry)
    ver_ext = _tls_ext(0x002B, struct.pack(">BH", 2, 0x0304))
    tp_payload = bytes([0x0F]) + encode_varint(len(scid)) + scid
    tp_ext = _tls_ext(0x0039, tp_payload)
    extensions = sni_ext + groups_ext + sig_ext + alpn_ext + ks_ext + ver_ext + tp_ext

    body = (
        b"\x03\x03"
        + os.urandom(32)
        + b"\x20"
        + (b"\x00" * 32)
        + struct.pack(">H", 6)
        + b"\x13\x01\x13\x02\x13\x03"
        + b"\x01\x00"
        + struct.pack(">H", len(extensions))
        + extensions
    )
    return bytes([0x01]) + len(body).to_bytes(3, "big") + body


def build_quic_probe_packet(
    server_name: str,
    dcid: Optional[bytes] = None,
    scid: Optional[bytes] = None,
) -> Tuple[bytes, bytes, bytes]:
    """Build a 1200-byte padded QUIC v1 Initial packet ready for UDP probing."""
    dcid = dcid if dcid is not None else os.urandom(8)
    scid = scid if scid is not None else os.urandom(8)
    ch = build_quic_client_hello(server_name, scid)
    frames = b"\x06" + encode_varint(0) + encode_varint(len(ch)) + ch
    fixed_header = 1 + 4 + 1 + len(dcid) + 1 + len(scid) + 1
    pn_len = 1
    max_frames = max(0, QUIC_TARGET_DATAGRAM - (fixed_header + 2 + pn_len + 16))
    if len(frames) < max_frames:
        frames = frames + (b"\x00" * (max_frames - len(frames)))
    return build_initial_packet(dcid, scid, 0, pn_len, frames), dcid, scid


def is_quic_probe_response(packet: bytes, client_dcid: bytes, client_scid: bytes) -> bool:
    """Validate unprotected fields of a QUIC v1 Initial or Retry reply (rejects Version Negotiation)."""
    if len(packet) < 6:
        return False
    first = packet[0]
    if (first & 0xC0) != 0xC0 or packet[1:5] != b"\x00\x00\x00\x01":
        return False
    pkt_type = (first >> 4) & 0x03
    if pkt_type not in (0, 3):
        return False
    dest_len = packet[5]
    dest_end = 6 + dest_len
    if dest_len > 20 or dest_end >= len(packet) or packet[6:dest_end] != client_scid:
        return False
    src_len = packet[dest_end]
    src_start = dest_end + 1
    src_end = src_start + src_len
    if src_len > 20 or src_end > len(packet):
        return False
    source = packet[src_start:src_end]
    if pkt_type == 3:
        return source != client_dcid and (len(packet) - src_end) > 16
    tok = decode_varint(packet, src_end)
    if tok is None or tok[0] != 0:
        return False
    length_dec = decode_varint(packet, tok[1])
    if length_dec is None:
        return False
    declared_len, body_start = length_dec
    return 20 <= declared_len <= (len(packet) - body_start)


def _send_one_quic_probe(sock: socket.socket, server_name: str, timeout: float) -> str:
    pkt, dcid, scid = build_quic_probe_packet(server_name)
    try:
        sock.sendall(pkt)
    except OSError:
        return "Error"

    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "NoReply"
        sock.settimeout(min(remaining, 0.2))
        try:
            data = sock.recv(2048)
        except (socket.timeout, TimeoutError, BlockingIOError):
            continue
        except InterruptedError:
            continue
        except OSError:
            return "Error"
        if is_quic_probe_response(data, dcid, scid):
            return "Reply"


def probe_quic_endpoint(
    addr: Tuple[str, int],
    server_name: str,
    attempts: int = 2,
    timeout: float = 2.0,
    family: int = socket.AF_INET,
) -> Tuple[str, float, Optional[str]]:
    """Send QUIC v1 Initial packets to a resolved endpoint and wait for Initial/Retry."""
    start = time.perf_counter()
    if attempts <= 0 or timeout <= 0:
        return "Error", 0.0, "Invalid probe parameters"
    try:
        sock = socket.socket(family, socket.SOCK_DGRAM)
    except OSError as exc:
        return "Error", (time.perf_counter() - start) * 1000.0, str(exc)

    try:
        sock.connect(addr)
        for _ in range(attempts):
            outcome = _send_one_quic_probe(sock, server_name, timeout)
            if outcome in ("Reply", "Error"):
                latency = (time.perf_counter() - start) * 1000.0
                return outcome, latency, None if outcome == "Reply" else "QUIC socket error"
        return "NoReply", (time.perf_counter() - start) * 1000.0, "QUIC probe timed out"
    except OSError as exc:
        return "Error", (time.perf_counter() - start) * 1000.0, str(exc)
    finally:
        sock.close()


def _resolve_udp_endpoints(host: str, port: int, limit: int = 4) -> List[Tuple[int, Tuple[Any, ...]]]:
    try:
        ip_obj = ipaddress.ip_address(host)
        family = socket.AF_INET6 if ip_obj.version == 6 else socket.AF_INET
        addr = (str(ip_obj), port, 0, 0) if family == socket.AF_INET6 else (str(ip_obj), port)
        return [(family, addr)]
    except ValueError:
        pass
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
    seen = set()
    resolved: List[Tuple[int, Tuple[Any, ...]]] = []
    for family, _, _, _, sockaddr in infos:
        if sockaddr[0] not in seen:
            seen.add(sockaddr[0])
            resolved.append((family, sockaddr))
            if len(resolved) >= limit:
                break
    return resolved


def probe_quic(
    host: str,
    port: int = DEFAULT_PORT,
    server_name: Optional[str] = None,
    attempts: int = 2,
    timeout: float = 2.0,
) -> QUICCheckResult:
    """Resolve host and run a genuine RFC 9000/9001 QUIC v1 Initial UDP probe."""
    clean_hostname = clean_host(host)
    sni = clean_host(server_name) if server_name else clean_hostname
    start = time.perf_counter()
    try:
        targets = _resolve_udp_endpoints(clean_hostname, port)
    except OSError as exc:
        return QUICCheckResult(
            host=clean_hostname,
            port=port,
            status=CheckStatus.UNKNOWN,
            success=False,
            latency_ms=(time.perf_counter() - start) * 1000.0,
            outcome="Error",
            error=str(exc),
        )

    unanswered = False
    last_err: Optional[str] = None
    for family, sockaddr in targets:
        outcome, latency, err = probe_quic_endpoint(
            sockaddr, sni, attempts=attempts, timeout=timeout, family=family
        )
        if outcome == "Reply":
            return QUICCheckResult(
                host=clean_hostname,
                port=port,
                status=CheckStatus.PASS,
                success=True,
                latency_ms=latency,
                outcome="Reply",
                endpoint_ip=sockaddr[0],
            )
        if outcome == "NoReply":
            unanswered = True
        last_err = err

    total_ms = (time.perf_counter() - start) * 1000.0
    status = CheckStatus.FAIL if unanswered else CheckStatus.UNKNOWN
    return QUICCheckResult(
        host=clean_hostname,
        port=port,
        status=status,
        success=False,
        latency_ms=total_ms,
        outcome="NoReply" if unanswered else "Error",
        error=last_err or ("QUIC probe unanswered" if unanswered else "QUIC probe failed"),
    )


def test_quic_endpoints(
    domain: str,
    endpoints: Sequence[QuicEndpoint],
    attempts: int = 1,
    timeout: float = 2.0,
) -> Tuple[CheckStatus, float, Optional[str]]:
    """Probe advertised Alt-Svc h3 endpoints, returning aggregated CheckStatus and latency."""
    if attempts <= 0:
        return CheckStatus.ERROR, 0.0, "Invalid num_requests"
    if not endpoints:
        return CheckStatus.NOT_ADVERTISED, 0.0, None

    unanswered = False
    last_err: Optional[str] = None
    start = time.perf_counter()
    for ep in endpoints:
        res = probe_quic(ep.host, port=ep.port, server_name=domain, attempts=attempts, timeout=timeout)
        if res.status == CheckStatus.PASS:
            return CheckStatus.PASS, res.latency_ms, None
        if res.status == CheckStatus.FAIL:
            unanswered = True
        last_err = res.error

    elapsed = (time.perf_counter() - start) * 1000.0
    if unanswered:
        return CheckStatus.FAIL, elapsed, last_err
    return CheckStatus.UNKNOWN, elapsed, last_err


# ---------------------------------------------------------------------------
# HTTPS / HTTP / TLS probes and Alt-Svc discovery
# ---------------------------------------------------------------------------

def _classify_transport_error(exc: Exception) -> CheckStatus:
    if isinstance(exc, ssl.SSLError):
        reason = (getattr(exc, "reason", "") or "").lower()
        msg = str(exc).lower()
        if any(tok in reason or tok in msg for tok in ("protocol_version", "protocol version", "unsupported_protocol", "unsupported protocol")):
            return CheckStatus.UNSUPPORTED
        return CheckStatus.FAIL
    if isinstance(exc, socket.gaierror):
        return CheckStatus.UNKNOWN
    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionResetError, ConnectionRefusedError, BrokenPipeError, http.client.HTTPException, OSError)):
        return CheckStatus.FAIL
    return CheckStatus.UNKNOWN


def _open_tcp_socket(host: str, port: int, timeout: float) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    addr_infos = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
    if not addr_infos:
        raise OSError(f"No address resolved for {host}:{port}")
    sock_addr = addr_infos[0][4]
    raw_sock = socket.socket(family, socket.SOCK_STREAM)
    raw_sock.settimeout(timeout)
    raw_sock.connect(sock_addr)
    return raw_sock


def _build_ssl_context(tls_version: Optional[str]) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if tls_version == "TLSv1.3":
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    elif tls_version == "TLSv1.2":
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    else:
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _send_http_get_headers(sock: socket.socket, host_header: str) -> Tuple[int, List[str]]:
    request = (
        f"GET / HTTP/1.1\r\n"
        f"Host: {host_header}\r\n"
        f"User-Agent: zapret-deck/1.0\r\n"
        f"Accept: */*\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii", errors="ignore")
    sock.sendall(request)
    resp = http.client.HTTPResponse(sock, method="GET")
    try:
        resp.begin()
        alt_svc_headers = resp.headers.get_all("alt-svc") or []
        return resp.status, alt_svc_headers
    finally:
        resp.close()


def probe_https(
    host: str,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    tls_version: Optional[str] = "TLSv1.3",
    num_requests: int = 1,
) -> HttpProbeResult:
    """Perform an HTTPS GET probe over a specific TLS version and extract Alt-Svc h3 endpoints."""
    clean_hostname = clean_host(host)
    if num_requests <= 0:
        return HttpProbeResult(status=CheckStatus.ERROR, error="Invalid num_requests")

    host_header = f"[{clean_hostname}]" if ":" in clean_hostname else clean_hostname
    if port != DEFAULT_PORT:
        host_header = f"{host_header}:{port}"

    ctx = _build_ssl_context(tls_version)
    result = HttpProbeResult(status=CheckStatus.ERROR)
    start = time.perf_counter()

    for _ in range(num_requests):
        raw_sock: Optional[socket.socket] = None
        try:
            raw_sock = _open_tcp_socket(clean_hostname, port, timeout)
            with ctx.wrap_socket(raw_sock, server_hostname=clean_hostname) as ssock:
                raw_sock = None
                tls_ver = ssock.version()
                http_status, alt_svc_headers = _send_http_get_headers(ssock, host_header)
                endpoints = advertised_quic_endpoints(clean_hostname, alt_svc_headers)
                result.status = CheckStatus.PASS
                result.tls_version = tls_ver
                result.http_status = http_status
                result.quic_advertised = result.quic_advertised or bool(endpoints)
                result.quic_endpoints = endpoints
                result.error = None
        except Exception as exc:
            if raw_sock is not None:
                try:
                    raw_sock.close()
                except OSError:
                    pass
            err_status = _classify_transport_error(exc)
            if err_status == CheckStatus.UNSUPPORTED and result.quic_endpoints is not None:
                err_status = CheckStatus.FAIL
            result.status = err_status
            result.error = str(exc)
            result.latency_ms = (time.perf_counter() - start) * 1000.0
            return result

    result.latency_ms = (time.perf_counter() - start) * 1000.0
    return result


def probe_http(
    host: str,
    port: int = 80,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    num_requests: int = 1,
) -> Tuple[CheckStatus, float, Optional[str]]:
    """Perform a plain HTTP GET probe confirming any valid HTTP response status."""
    clean_hostname = clean_host(host)
    if num_requests <= 0:
        return CheckStatus.ERROR, 0.0, "Invalid num_requests"

    host_header = f"[{clean_hostname}]" if ":" in clean_hostname else clean_hostname
    if port != 80:
        host_header = f"{host_header}:{port}"

    start = time.perf_counter()
    for _ in range(num_requests):
        raw_sock: Optional[socket.socket] = None
        try:
            raw_sock = _open_tcp_socket(clean_hostname, port, timeout)
            _send_http_get_headers(raw_sock, host_header)
        except Exception as exc:
            return _classify_transport_error(exc), (time.perf_counter() - start) * 1000.0, str(exc)
        finally:
            if raw_sock is not None:
                try:
                    raw_sock.close()
                except OSError:
                    pass
    return CheckStatus.PASS, (time.perf_counter() - start) * 1000.0, None


def discover_quic_endpoints(
    host: str,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> HttpProbeResult:
    """Discover Alt-Svc HTTP/3 endpoints using either TLS 1.3 or TLS 1.2."""
    return probe_https(host, port=port, timeout=timeout, tls_version=None, num_requests=1)


def check_domain_protocols(
    domain: str,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    num_requests: int = 1,
    check_http: bool = False,
    check_tls12: bool = False,
    check_tls13: bool = True,
    check_quic: bool = False,
) -> DomainProtocolCheck:
    """Run enabled protocol probes (HTTP, TLS 1.2, TLS 1.3, Alt-Svc -> QUIC v1) for one domain."""
    clean_hostname = clean_host(domain)
    http_res: Tuple[CheckStatus, float, Optional[str]] = (CheckStatus.SKIP, 0.0, None)
    tls12_probe = HttpProbeResult(status=CheckStatus.SKIP)
    tls13_probe = HttpProbeResult(status=CheckStatus.SKIP)

    tasks: Dict[str, Any] = {}
    enabled_count = int(check_http) + int(check_tls12) + int(check_tls13)
    if enabled_count > 1:
        with ThreadPoolExecutor(max_workers=enabled_count) as pool:
            if check_http:
                tasks["http"] = pool.submit(probe_http, clean_hostname, 80, timeout, num_requests)
            if check_tls12:
                tasks["tls12"] = pool.submit(probe_https, clean_hostname, port, timeout, "TLSv1.2", num_requests)
            if check_tls13:
                tasks["tls13"] = pool.submit(probe_https, clean_hostname, port, timeout, "TLSv1.3", num_requests)
            if "http" in tasks:
                http_res = tasks["http"].result()
            if "tls12" in tasks:
                tls12_probe = tasks["tls12"].result()
            if "tls13" in tasks:
                tls13_probe = tasks["tls13"].result()
    else:
        if check_http:
            http_res = probe_http(clean_hostname, port=80, timeout=timeout, num_requests=num_requests)
        if check_tls12:
            tls12_probe = probe_https(clean_hostname, port=port, timeout=timeout, tls_version="TLSv1.2", num_requests=num_requests)
        if check_tls13:
            tls13_probe = probe_https(clean_hostname, port=port, timeout=timeout, tls_version="TLSv1.3", num_requests=num_requests)

    quic_status = CheckStatus.SKIP
    quic_latency = 0.0
    quic_err: Optional[str] = None
    if check_quic:
        probes: List[HttpProbeResult] = [tls12_probe, tls13_probe]
        if tls12_probe.quic_endpoints is None and tls13_probe.quic_endpoints is None:
            probes.append(discover_quic_endpoints(clean_hostname, port=port, timeout=timeout))
        ads = [p.quic_endpoints for p in probes if p.quic_endpoints is not None]
        if not ads:
            quic_status = CheckStatus.UNKNOWN
        else:
            merged: List[QuicEndpoint] = []
            for ep_list in ads:
                for ep in ep_list:
                    if ep not in merged:
                        merged.append(ep)
            if not merged:
                if any(p.quic_advertised for p in probes if p.quic_endpoints is not None):
                    quic_status = CheckStatus.UNKNOWN
                else:
                    quic_status = CheckStatus.NOT_ADVERTISED
            else:
                quic_status, quic_latency, quic_err = test_quic_endpoints(
                    clean_hostname, merged, attempts=num_requests, timeout=min(timeout, 2.0)
                )

    pass_latencies = []
    if http_res[0] == CheckStatus.PASS:
        pass_latencies.append(http_res[1])
    if tls12_probe.status == CheckStatus.PASS:
        pass_latencies.append(tls12_probe.latency_ms)
    if tls13_probe.status == CheckStatus.PASS:
        pass_latencies.append(tls13_probe.latency_ms)
    if quic_status == CheckStatus.PASS:
        pass_latencies.append(quic_latency)
    avg_latency = (sum(pass_latencies) / len(pass_latencies)) if pass_latencies else (
        tls13_probe.latency_ms or tls12_probe.latency_ms or http_res[1] or quic_latency
    )
    first_error = tls13_probe.error or tls12_probe.error or http_res[2] or quic_err

    return DomainProtocolCheck(
        domain=clean_hostname,
        http=http_res[0],
        tls12=tls12_probe.status,
        tls13=tls13_probe.status,
        quic=quic_status,
        latency_ms=avg_latency,
        error=first_error,
    )


def check_tls_handshake(
    host: str,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    enforce_tls13: bool = True,
) -> TLSCheckResult:
    """
    Выполняет прямой сокетный TLS 1.3 ClientHello handshake к целевому хосту (IPv4).
    Измеряет время установки соединения без сторонних curl процессов.
    """
    clean_hostname = clean_host(host)
    start_time = time.perf_counter()

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    if enforce_tls13:
        try:
            ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            ctx.maximum_version = ssl.TLSVersion.TLSv1_3
        except Exception as e:
            logger.debug(f"Could not enforce TLS 1.3 version: {e}")

    try:
        # Принудительно используем IPv4 (AF_INET), аналогично curl -4
        addr_infos = socket.getaddrinfo(clean_hostname, port, socket.AF_INET, socket.SOCK_STREAM)
        if not addr_infos:
            latency = (time.perf_counter() - start_time) * 1000.0
            return TLSCheckResult(
                host=clean_hostname,
                port=port,
                success=False,
                latency_ms=latency,
                error="No IPv4 address resolved",
            )

        sock_addr = addr_infos[0][4]

        # Установка TCP соединения с таймаутом
        raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw_sock.settimeout(timeout)
        raw_sock.connect(sock_addr)

        # Выполнение TLS ClientHello handshake
        with ctx.wrap_socket(raw_sock, server_hostname=clean_hostname) as ssock:
            tls_ver = ssock.version()
            latency = (time.perf_counter() - start_time) * 1000.0
            return TLSCheckResult(
                host=clean_hostname,
                port=port,
                success=True,
                latency_ms=latency,
                tls_version=tls_ver,
            )

    except Exception as exc:
        latency = (time.perf_counter() - start_time) * 1000.0
        return TLSCheckResult(
            host=clean_hostname,
            port=port,
            success=False,
            latency_ms=latency,
            error=str(exc),
        )


async def check_tls_handshake_async(
    host: str,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    enforce_tls13: bool = True,
) -> TLSCheckResult:
    """Асинхронная обертка для check_tls_handshake."""
    return await asyncio.to_thread(
        check_tls_handshake, host, port, timeout, enforce_tls13
    )


def _summarize_protocol_checks(domain_checks: Sequence[DomainProtocolCheck]) -> Tuple[List[str], Dict[str, str]]:
    summary = {
        "http": CheckStatus.aggregate(dc.http for dc in domain_checks).value,
        "tls12": CheckStatus.aggregate(dc.tls12 for dc in domain_checks).value,
        "tls13": CheckStatus.aggregate(dc.tls13 for dc in domain_checks).value,
        "quic": CheckStatus.aggregate(dc.quic for dc in domain_checks).value,
    }
    working = [
        label
        for key, label in (("http", "HTTP"), ("tls12", "TLS12"), ("tls13", "TLS13"), ("quic", "QUIC"))
        if summary[key] == CheckStatus.PASS.value
    ]
    return working, summary


def _probe_tls_target(
    target: str,
    port: int,
    timeout: float,
    retries: int,
    enforce_tls13: bool,
) -> Tuple[TLSCheckResult, DomainProtocolCheck]:
    best_res: Optional[TLSCheckResult] = None
    for _ in range(max(1, retries)):
        res = check_tls_handshake(target, port=port, timeout=timeout, enforce_tls13=enforce_tls13)
        best_res = res
        if res.success:
            break
    assert best_res is not None
    if best_res.success:
        status = CheckStatus.PASS
    else:
        err_l = (best_res.error or "").lower()
        status = (
            CheckStatus.UNSUPPORTED
            if any(t in err_l for t in ("protocol_version", "protocol version", "unsupported_protocol", "unsupported protocol"))
            else CheckStatus.FAIL
        )
    dc = DomainProtocolCheck(
        domain=best_res.host,
        tls13=status if enforce_tls13 else CheckStatus.SKIP,
        tls12=status if not enforce_tls13 else CheckStatus.SKIP,
        latency_ms=best_res.latency_ms,
        error=best_res.error,
    )
    return best_res, dc


def test_connectivity(
    targets: Optional[List[str]] = None,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    retries: int = 1,
    enforce_tls13: bool = True,
    check_http: bool = False,
    check_tls12: bool = False,
    check_tls13: Optional[bool] = None,
    check_quic: bool = False,
    parallel: bool = True,
) -> Dict[str, Any]:
    """
    Проверяет доступность списка хостов через TLS / HTTP / Alt-Svc / QUIC v1 пробы.
    Возвращает статистику успешности, среднюю задержку и сводку по протоколам.
    """
    if not targets:
        targets = list(DEFAULT_TARGET_HOSTS)

    effective_tls13 = enforce_tls13 if check_tls13 is None else check_tls13
    extended_mode = bool(check_http or check_tls12 or check_quic or check_tls13 is False)
    total = len(targets)

    if not extended_mode:
        if parallel and total > 1:
            with ThreadPoolExecutor(max_workers=min(8, total)) as pool:
                pairs = list(
                    pool.map(
                        lambda t: _probe_tls_target(t, port, timeout, retries, enforce_tls13),
                        targets,
                    )
                )
        else:
            pairs = [_probe_tls_target(t, port, timeout, retries, enforce_tls13) for t in targets]

        results = [pair[0] for pair in pairs]
        domain_checks = [pair[1] for pair in pairs]
        passing = [r for r in results if r.success]
        success_count = len(passing)
        avg_latency = (sum(r.latency_ms for r in passing) / success_count) if success_count > 0 else 0.0
        result_dicts = [r.to_dict() for r in results]
    else:
        def _run_domain(target: str) -> DomainProtocolCheck:
            return check_domain_protocols(
                target,
                port=port,
                timeout=timeout,
                num_requests=retries,
                check_http=check_http,
                check_tls12=check_tls12,
                check_tls13=effective_tls13,
                check_quic=check_quic,
            )

        if parallel and total > 1:
            with ThreadPoolExecutor(max_workers=min(8, total)) as pool:
                domain_checks = list(pool.map(_run_domain, targets))
        else:
            domain_checks = [_run_domain(t) for t in targets]

        passing_checks = [dc for dc in domain_checks if dc.passes()]
        success_count = len(passing_checks)
        avg_latency = (sum(dc.latency_ms for dc in passing_checks) / success_count) if success_count > 0 else 0.0
        result_dicts = [
            {
                "host": dc.domain,
                "port": port,
                "success": dc.passes(),
                "latency_ms": round(dc.latency_ms, 2),
                "error": dc.error,
                "tls_version": "TLSv1.3" if dc.tls13 == CheckStatus.PASS else ("TLSv1.2" if dc.tls12 == CheckStatus.PASS else None),
                "status": dc.status.value,
                "http": dc.http.value,
                "tls12": dc.tls12.value,
                "tls13": dc.tls13.value,
                "quic": dc.quic.value,
            }
            for dc in domain_checks
        ]

    success_rate = (success_count / total) if total > 0 else 0.0
    protocols_working, protocols_summary = _summarize_protocol_checks(domain_checks)
    overall_status = (
        CheckStatus.PASS
        if success_count > 0
        else CheckStatus.aggregate(dc.status for dc in domain_checks)
    )

    return {
        "success": success_count > 0,
        "success_rate": round(success_rate, 2),
        "success_count": success_count,
        "total": total,
        "avg_latency_ms": round(avg_latency, 2),
        "status": overall_status.value,
        "protocols_working": protocols_working,
        "protocols": protocols_summary,
        "results": result_dicts,
        "domain_checks": [dc.to_dict() for dc in domain_checks],
    }


async def test_connectivity_async(
    targets: Optional[List[str]] = None,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    retries: int = 1,
    enforce_tls13: bool = True,
    check_http: bool = False,
    check_tls12: bool = False,
    check_tls13: Optional[bool] = None,
    check_quic: bool = False,
    parallel: bool = True,
) -> Dict[str, Any]:
    """Асинхронная проверка доступности хостов."""
    return await asyncio.to_thread(
        test_connectivity,
        targets,
        port,
        timeout,
        retries,
        enforce_tls13,
        check_http,
        check_tls12,
        check_tls13,
        check_quic,
        parallel,
    )


def inject_ttl(strategy_args: str, ttl: int) -> str:
    """
    Внедряет или заменяет TTL в аргументах стратегии:
    - для v1 (nfqws): --dpi-desync-ttl=<ttl> во все блоки desync (--new)
    - для v2 (nfqws2): ip_autottl=1,<ttl>-20:ip6_autottl=1,<ttl>-20 в --lua-desync=...
    """
    clamped = max(1, min(255, int(ttl)))
    normalized_raw = replace_delayed_expansion(strategy_args)
    tokens = split_command_tokens(normalized_raw)

    if detect_generation(normalized_raw, tokens) == "v2":
        updated_tokens = inject_v2_ttl(tokens, clamped)
        return " ".join(normalize_path_token(tok) for tok in updated_tokens)

    new_tokens: List[str] = []
    has_desync_in_block = False
    has_ttl_in_block = False

    for tok in tokens:
        if tok == "--new":
            if has_desync_in_block and not has_ttl_in_block:
                new_tokens.append(f"--dpi-desync-ttl={clamped}")
            new_tokens.append(tok)
            has_desync_in_block = False
            has_ttl_in_block = False
            continue

        if tok.startswith("--dpi-desync-ttl="):
            new_tokens.append(f"--dpi-desync-ttl={clamped}")
            has_ttl_in_block = True
        elif tok.startswith("--dpi-desync="):
            new_tokens.append(tok)
            has_desync_in_block = True
        else:
            new_tokens.append(normalize_path_token(tok))

    if has_desync_in_block and not has_ttl_in_block:
        new_tokens.append(f"--dpi-desync-ttl={clamped}")

    return " ".join(new_tokens)


# Compatibility aliases
inject_ttl_into_args = inject_ttl


def probe_tls13(
    host: str,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> TLSCheckResult:
    """Perform a direct TLS 1.3 ClientHello socket check (compatibility helper)."""
    return check_tls_handshake(host, port=port, timeout=timeout, enforce_tls13=True)


def find_best_ttl(
    base_strategy_args: str,
    zapret_manager=None,
    ttl_range: Optional[Union[range, List[int]]] = None,
    targets: Optional[List[str]] = None,
    hostlist_file: Optional[str] = None,
    delay_after_start: float = 1.5,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> Dict[str, Any]:
    """Convenience wrapper around AutotuneManager.tune_ttl."""
    mgr = AutotuneManager(zapret_manager=zapret_manager, timeout=timeout)
    return mgr.tune_ttl(
        base_strategy_args,
        ttl_range=ttl_range,
        targets=targets,
        hostlist_file=hostlist_file,
        delay_after_start=delay_after_start,
    )


def reconcile_support(domain_check_sets: Sequence[List[DomainProtocolCheck]]) -> None:
    """
    Reconcile protocol support across multiple sweeps of the same domains.
    A protocol proven applicable anywhere cannot remain Unsupported/NotAdvertised
    elsewhere in the same sweep; conflicting exclusions become CheckStatus.UNKNOWN.
    """
    observed: Dict[str, List[bool]] = {}
    for checks in domain_check_sets:
        for dc in checks:
            flags = observed.setdefault(dc.domain, [False, False, False])
            flags[0] |= dc.tls12 == CheckStatus.PASS
            flags[1] |= dc.tls13 == CheckStatus.PASS
            flags[2] |= dc.quic in (CheckStatus.PASS, CheckStatus.FAIL)

    for checks in domain_check_sets:
        for dc in checks:
            flags = observed.get(dc.domain)
            if not flags:
                continue
            if flags[0] and dc.tls12 == CheckStatus.UNSUPPORTED:
                dc.tls12 = CheckStatus.UNKNOWN
            if flags[1] and dc.tls13 == CheckStatus.UNSUPPORTED:
                dc.tls13 = CheckStatus.UNKNOWN
            if flags[2] and dc.quic == CheckStatus.NOT_ADVERTISED:
                dc.quic = CheckStatus.UNKNOWN


def _reconcile_ranked_entries(ranked: List[Dict[str, Any]]) -> None:
    check_sets: List[Tuple[Dict[str, Any], List[DomainProtocolCheck]]] = []
    for entry in ranked:
        metrics = entry.get("metrics") or {}
        raw_dcs = metrics.get("domain_checks")
        if not raw_dcs:
            continue
        parsed_dcs = [
            DomainProtocolCheck(
                domain=item["domain"],
                http=CheckStatus.coerce(item.get("http", CheckStatus.SKIP)),
                tls12=CheckStatus.coerce(item.get("tls12", CheckStatus.SKIP)),
                tls13=CheckStatus.coerce(item.get("tls13", CheckStatus.SKIP)),
                quic=CheckStatus.coerce(item.get("quic", CheckStatus.SKIP)),
                latency_ms=float(item.get("latency_ms", 0.0)),
                error=item.get("error"),
            )
            for item in raw_dcs
        ]
        check_sets.append((entry, parsed_dcs))

    if not check_sets:
        return

    reconcile_support([dcs for _, dcs in check_sets])
    for entry, dcs in check_sets:
        total = len(dcs)
        passing = [dc for dc in dcs if dc.passes()]
        success_count = len(passing)
        success_rate = round((success_count / total) if total > 0 else 0.0, 2)
        avg_latency = round((sum(dc.latency_ms for dc in passing) / success_count) if success_count > 0 else 0.0, 2)
        protocols_working, protocols_summary = _summarize_protocol_checks(dcs)
        overall_status = CheckStatus.PASS if success_count > 0 else CheckStatus.aggregate(dc.status for dc in dcs)

        metrics = entry["metrics"]
        metrics["success"] = success_count > 0
        metrics["success_count"] = success_count
        metrics["success_rate"] = success_rate
        metrics["avg_latency_ms"] = avg_latency
        metrics["status"] = overall_status.value
        metrics["protocols_working"] = protocols_working
        metrics["protocols"] = protocols_summary
        metrics["domain_checks"] = [dc.to_dict() for dc in dcs]

        entry["success"] = metrics["success"]
        entry["success_rate"] = success_rate
        entry["avg_latency_ms"] = avg_latency
        entry["status"] = overall_status.value
        entry["protocols_working"] = protocols_working
        entry["protocols"] = protocols_summary


class AutotuneManager:
    """Управление тестированием, ранжированием стратегий и подбором TTL."""

    def __init__(
        self,
        zapret_manager=None,
        default_targets: Optional[List[str]] = None,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        check_http: bool = False,
        check_tls12: bool = False,
        check_tls13: bool = True,
        check_quic: bool = False,
        num_requests: int = 1,
        config: Optional[AutotuneConfig] = None,
    ):
        self.zapret_manager = zapret_manager
        self.default_targets = default_targets or list(DEFAULT_TARGET_HOSTS)
        if config is not None:
            self.timeout = config.timeout
            self.check_http = config.check_http
            self.check_tls12 = config.check_tls12
            self.check_tls13 = config.check_tls13
            self.check_quic = config.check_quic
            self.num_requests = config.num_requests
        else:
            self.timeout = timeout
            self.check_http = check_http
            self.check_tls12 = check_tls12
            self.check_tls13 = check_tls13
            self.check_quic = check_quic
            self.num_requests = num_requests

    def _connectivity_kwargs(
        self,
        check_http: Optional[bool],
        check_tls12: Optional[bool],
        check_tls13: Optional[bool],
        check_quic: Optional[bool],
        num_requests: Optional[int],
    ) -> Dict[str, Any]:
        use_http = self.check_http if check_http is None else check_http
        use_tls12 = self.check_tls12 if check_tls12 is None else check_tls12
        use_tls13 = self.check_tls13 if check_tls13 is None else check_tls13
        use_quic = self.check_quic if check_quic is None else check_quic
        use_reqs = self.num_requests if num_requests is None else num_requests

        kwargs: Dict[str, Any] = {"timeout": self.timeout}
        if use_http or use_tls12 or use_quic or not use_tls13:
            kwargs.update(
                check_http=use_http,
                check_tls12=use_tls12,
                check_tls13=use_tls13,
                check_quic=use_quic,
            )
        if use_reqs != 1:
            kwargs["retries"] = use_reqs
        return kwargs

    @staticmethod
    def _failed_rank_entry(
        strat_name: str, strat_args: str, error: str, generation: str = "v1"
    ) -> Dict[str, Any]:
        return {
            "name": strat_name,
            "args": strat_args,
            "generation": generation,
            "success": False,
            "success_rate": 0.0,
            "avg_latency_ms": 9999.0,
            "status": CheckStatus.ERROR.value,
            "protocols_working": [],
            "error": error,
        }

    @staticmethod
    def _build_rank_entry(
        strat_name: str,
        strat_args: str,
        metrics: Dict[str, Any],
        generation: str = "v1",
    ) -> Dict[str, Any]:
        status = metrics.get("status")
        if status is None:
            status = CheckStatus.PASS.value if metrics["success"] else CheckStatus.FAIL.value
        entry: Dict[str, Any] = {
            "name": strat_name,
            "args": strat_args,
            "generation": generation,
            "success": metrics["success"],
            "success_rate": metrics["success_rate"],
            "avg_latency_ms": metrics["avg_latency_ms"],
            "status": status,
            "metrics": metrics,
        }
        if "protocols" in metrics:
            entry["protocols"] = metrics["protocols"]
        if "protocols_working" in metrics:
            entry["protocols_working"] = metrics["protocols_working"]
        return entry

    @staticmethod
    def _finalize_ranked(ranked: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        _reconcile_ranked_entries(ranked)
        ranked.sort(key=lambda s: (-s["success_rate"], s["avg_latency_ms"]))
        return ranked

    @staticmethod
    def _finalize_ttl(
        base_strategy_args: str,
        best_ttl: Optional[int],
        best_success_rate: float,
        best_latency: float,
        results_by_ttl: Dict[int, Dict[str, Any]],
    ) -> Dict[str, Any]:
        best_args = inject_ttl(base_strategy_args, best_ttl) if best_ttl else base_strategy_args
        return {
            "success": best_ttl is not None and best_success_rate > 0,
            "best_ttl": best_ttl,
            "best_strategy_args": best_args,
            "best_success_rate": best_success_rate,
            "best_latency_ms": round(best_latency, 2) if best_latency != float("inf") else 0.0,
            "results_by_ttl": results_by_ttl,
        }

    def rank_strategies(
        self,
        strategies: List[Dict[str, Any]],
        targets: Optional[List[str]] = None,
        hostlist_file: Optional[str] = None,
        delay_after_start: float = 2.0,
        check_http: Optional[bool] = None,
        check_tls12: Optional[bool] = None,
        check_tls13: Optional[bool] = None,
        check_quic: Optional[bool] = None,
        num_requests: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Тестирует и ранжирует список стратегий по успешности и latency.
        Возвращает отсортированный список стратегий.
        """
        targets = targets or self.default_targets
        conn_kwargs = self._connectivity_kwargs(check_http, check_tls12, check_tls13, check_quic, num_requests)
        ranked: List[Dict[str, Any]] = []

        for strat in strategies:
            strat_name = strat.get("name", "Unknown")
            strat_args = strat.get("args", "")
            strat_gen = strat.get("generation") or detect_generation(strat_args)
            logger.info(f"Autotune testing strategy ({strat_gen}): {strat_name}")

            if self.zapret_manager:
                try:
                    self.zapret_manager.start(strat_args, hostlist_file=hostlist_file)
                    time.sleep(delay_after_start)
                except Exception as e:
                    logger.error(f"Failed to start zapret with strategy {strat_name}: {e}")
                    ranked.append(self._failed_rank_entry(strat_name, strat_args, str(e), generation=strat_gen))
                    continue

            metrics = test_connectivity(targets, **conn_kwargs)
            ranked.append(self._build_rank_entry(strat_name, strat_args, metrics, generation=strat_gen))

        return self._finalize_ranked(ranked)

    async def rank_strategies_async(
        self,
        strategies: List[Dict[str, Any]],
        targets: Optional[List[str]] = None,
        hostlist_file: Optional[str] = None,
        delay_after_start: float = 2.0,
        check_http: Optional[bool] = None,
        check_tls12: Optional[bool] = None,
        check_tls13: Optional[bool] = None,
        check_quic: Optional[bool] = None,
        num_requests: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Асинхронная версия ранжирования стратегий."""
        targets = targets or self.default_targets
        conn_kwargs = self._connectivity_kwargs(check_http, check_tls12, check_tls13, check_quic, num_requests)
        ranked: List[Dict[str, Any]] = []

        for strat in strategies:
            strat_name = strat.get("name", "Unknown")
            strat_args = strat.get("args", "")
            strat_gen = strat.get("generation") or detect_generation(strat_args)
            logger.info(f"Async autotune testing strategy ({strat_gen}): {strat_name}")

            if self.zapret_manager:
                try:
                    self.zapret_manager.start(strat_args, hostlist_file=hostlist_file)
                    await asyncio.sleep(delay_after_start)
                except Exception as e:
                    logger.error(f"Failed to start zapret with strategy {strat_name}: {e}")
                    ranked.append(self._failed_rank_entry(strat_name, strat_args, str(e), generation=strat_gen))
                    continue

            metrics = await test_connectivity_async(targets, **conn_kwargs)
            ranked.append(self._build_rank_entry(strat_name, strat_args, metrics, generation=strat_gen))

        return self._finalize_ranked(ranked)

    def tune_ttl(
        self,
        base_strategy_args: str,
        ttl_range: Optional[Union[range, List[int]]] = None,
        targets: Optional[List[str]] = None,
        hostlist_file: Optional[str] = None,
        delay_after_start: float = 1.5,
    ) -> Dict[str, Any]:
        """Перебирает TTL от MIN_TTL до MAX_TTL и подбирает оптимальное значение."""
        ttl_range = range(MIN_TTL, MAX_TTL + 1) if ttl_range is None else ttl_range
        targets = targets or self.default_targets
        conn_kwargs = self._connectivity_kwargs(None, None, None, None, None)

        results_by_ttl: Dict[int, Dict[str, Any]] = {}
        best_ttl = None
        best_success_rate = 0.0
        best_latency = float("inf")

        for ttl in ttl_range:
            injected_args = inject_ttl(base_strategy_args, ttl)
            logger.info(f"Testing TTL={ttl}...")

            if self.zapret_manager:
                try:
                    self.zapret_manager.start(injected_args, hostlist_file=hostlist_file)
                    time.sleep(delay_after_start)
                except Exception as e:
                    logger.error(f"Failed to start zapret with TTL={ttl}: {e}")
                    results_by_ttl[ttl] = {"success": False, "error": str(e)}
                    continue

            metrics = test_connectivity(targets, **conn_kwargs)
            results_by_ttl[ttl] = metrics
            s_rate = metrics["success_rate"]
            lat = metrics["avg_latency_ms"]
            if s_rate > best_success_rate or (s_rate == best_success_rate and s_rate > 0 and lat < best_latency):
                best_success_rate, best_latency, best_ttl = s_rate, lat, ttl

        return self._finalize_ttl(base_strategy_args, best_ttl, best_success_rate, best_latency, results_by_ttl)

    async def tune_ttl_async(
        self,
        base_strategy_args: str,
        ttl_range: Optional[Union[range, List[int]]] = None,
        targets: Optional[List[str]] = None,
        hostlist_file: Optional[str] = None,
        delay_after_start: float = 1.5,
    ) -> Dict[str, Any]:
        """Асинхронный подбор TTL."""
        ttl_range = range(MIN_TTL, MAX_TTL + 1) if ttl_range is None else ttl_range
        targets = targets or self.default_targets
        conn_kwargs = self._connectivity_kwargs(None, None, None, None, None)

        results_by_ttl: Dict[int, Dict[str, Any]] = {}
        best_ttl = None
        best_success_rate = 0.0
        best_latency = float("inf")

        for ttl in ttl_range:
            injected_args = inject_ttl(base_strategy_args, ttl)
            logger.info(f"Async testing TTL={ttl}...")

            if self.zapret_manager:
                try:
                    self.zapret_manager.start(injected_args, hostlist_file=hostlist_file)
                    await asyncio.sleep(delay_after_start)
                except Exception as e:
                    logger.error(f"Failed to start zapret with TTL={ttl}: {e}")
                    results_by_ttl[ttl] = {"success": False, "error": str(e)}
                    continue

            metrics = await test_connectivity_async(targets, **conn_kwargs)
            results_by_ttl[ttl] = metrics
            s_rate = metrics["success_rate"]
            lat = metrics["avg_latency_ms"]
            if s_rate > best_success_rate or (s_rate == best_success_rate and s_rate > 0 and lat < best_latency):
                best_success_rate, best_latency, best_ttl = s_rate, lat, ttl

        return self._finalize_ttl(base_strategy_args, best_ttl, best_success_rate, best_latency, results_by_ttl)
