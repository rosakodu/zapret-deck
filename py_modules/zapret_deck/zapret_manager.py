import os
import re
import subprocess
import logging
import shutil
import time

try:
    from zapret_deck.bat_parser import parse_strategy_string, ParsedStrategy
    from zapret_deck.fakes_manager import FakesManager
    from zapret_deck.gamefilter import GameFilterManager
    from zapret_deck.diagnostics import check_nfqueue_status
except ImportError:
    from .bat_parser import parse_strategy_string, ParsedStrategy
    from .fakes_manager import FakesManager
    from .gamefilter import GameFilterManager
    from .diagnostics import check_nfqueue_status

logger = logging.getLogger("zapret-deck.zapret")

TABLE_NAME = "zapretunix"
CHAIN_NAME = "output"
QUEUE_NUM = 220
FWMARK = "0x40000000"
ACTIVE_GAME_FAKE_NAME = "ACTIVE_GAME_UDP.bin"
GAME_FAKE_CANDIDATES = (
    "quic_initial_4pda_to.bin",
    "quic_initial_www_google_com.bin",
    "ACTIVE_DISCORD_UDP.bin",
)
RULE_COMMENT = "Added by zapret-deck"


class ZapretManager:
    def __init__(self, plugin_dir: str, shared_dir: str = "/var/lib/zapret-deck"):
        self.plugin_dir = plugin_dir
        self.shared_dir = shared_dir
        self.bin_path = os.path.join(plugin_dir, "bin", "nfqws")
        self.bin_path_v2 = os.path.join(plugin_dir, "bin", "nfqws2")
        self.log_file = os.path.join(plugin_dir, "zapret.log")
        self.fakes_manager = FakesManager(os.path.join(plugin_dir, "bin"), shared_dir=shared_dir)
        self.game_filter = GameFilterManager(enabled=True)
        self.process = None

    def get_bin_path(self, generation: str = "v1") -> str:
        """Возвращает путь к бинарнику nfqws (v1) или nfqws2 (v2)."""
        if generation == "v2":
            return os.path.join(self.plugin_dir, "bin", "nfqws2")
        default_v1 = os.path.join(self.plugin_dir, "bin", "nfqws")
        if os.path.isfile(default_v1) or not os.path.isfile(self.bin_path):
            return default_v1
        return self.bin_path

    def _ensure_active_game_fake(self, local_bin_dir: str, shared_bin: str):
        """Гарантирует наличие ACTIVE_GAME_UDP.bin в bin и shared/bin."""
        try:
            self.fakes_manager.ensure_active_fake(target="game")
            return
        except TypeError:
            pass

        os.makedirs(local_bin_dir, exist_ok=True)
        local_game_fake = os.path.join(local_bin_dir, ACTIVE_GAME_FAKE_NAME)
        if not os.path.isfile(local_game_fake):
            src_path = None
            for cand in GAME_FAKE_CANDIDATES:
                cand_path = os.path.join(local_bin_dir, cand)
                if os.path.isfile(cand_path):
                    src_path = cand_path
                    break
            if src_path is None:
                for fname in sorted(os.listdir(local_bin_dir)):
                    if fname.endswith(".bin") and fname not in ("ACTIVE_DISCORD_UDP.bin", ACTIVE_GAME_FAKE_NAME):
                        cand_path = os.path.join(local_bin_dir, fname)
                        if os.path.isfile(cand_path):
                            src_path = cand_path
                            break
            if src_path is not None:
                shutil.copy2(src_path, local_game_fake)
            else:
                with open(local_game_fake, "wb") as f:
                    f.write(b"\x00" * 32)

        if os.path.isdir(shared_bin) and os.path.isfile(local_game_fake):
            shutil.copy2(local_game_fake, os.path.join(shared_bin, ACTIVE_GAME_FAKE_NAME))

    @staticmethod
    def _rewrite_arg_paths(arg: str, shared_bin: str, shared_lists: str, shared_lua: str) -> str:
        """Разворачивает плейсхолдеры %BIN%, %LISTS%, %LUA% и относительные @lua/@bin/@lists."""
        out = (
            arg.replace("%BIN%/", shared_bin + "/")
            .replace("%BIN%\\", shared_bin + "/")
            .replace("%BIN%", shared_bin + "/")
            .replace("%LISTS%/", shared_lists + "/")
            .replace("%LISTS%\\", shared_lists + "/")
            .replace("%LISTS%", shared_lists + "/")
            .replace("%LUA%/", shared_lua + "/")
            .replace("%LUA%\\", shared_lua + "/")
            .replace("%LUA%", shared_lua + "/")
        )
        out = re.sub(r"(^|=)@lua/", rf"\1@{shared_lua}/", out)
        out = re.sub(r"(^|=|:)@bin/", rf"\1@{shared_bin}/", out)
        out = re.sub(r"(^|=)@lists/", rf"\1@{shared_lists}/", out)
        return out

    def is_nfqueue_busy(self, queue_num: int = QUEUE_NUM) -> bool:
        """Проверяет, занята ли очередь NFQUEUE другим процессом."""
        status = check_nfqueue_status(queue_num)
        return status.get("is_busy", False)

    def _owns_queue(self, pid: int) -> bool:
        status = check_nfqueue_status(QUEUE_NUM)
        port_id = status.get("peer_port_id")
        if port_id is None:
            return False

        # The queue reports a Netlink port ID. Match its socket inode to a
        # descriptor belonging to the child, since port IDs are not OS PIDs.
        try:
            with open(f"/proc/{pid}/net/netlink", encoding="ascii") as sockets:
                next(sockets, None)
                for line in sockets:
                    fields = line.split()
                    if len(fields) >= 10 and fields[1:3] == ["12", str(port_id)]:
                        inode = f"socket:[{fields[9]}]"
                        for fd in os.scandir(f"/proc/{pid}/fd"):
                            try:
                                if os.readlink(fd.path) == inode:
                                    return True
                            except FileNotFoundError:
                                continue
                        return False
        except OSError:
            return False
        return False

    def _wait_for_queue(self, process: subprocess.Popen, binary_name: str = "nfqws"):
        deadline = time.monotonic() + 3
        while True:
            exit_code = process.poll()
            if exit_code is not None:
                raise RuntimeError(f"{binary_name} exited with code {exit_code}. See {self.log_file}")
            if self._owns_queue(process.pid):
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{binary_name} did not bind NFQUEUE {QUEUE_NUM}. See {self.log_file}")
            time.sleep(0.05)

    def _run_cmd(self, cmd: list) -> tuple:
        """Вспомогательный метод для запуска системных команд"""
        try:
            clean_env = os.environ.copy()
            clean_env.pop("LD_LIBRARY_PATH", None)
            logger.debug(f"Running command: {' '.join(cmd)}")
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=clean_env)
            return result.returncode, result.stdout.strip(), result.stderr.strip()
        except Exception as e:
            logger.error(f"Failed to run command {' '.join(cmd)}: {e}")
            return -1, "", str(e)

    def is_running(self) -> bool:
        """Проверяет, запущен ли nfqws/nfqws2"""
        return self.process is not None and self.process.poll() is None

    def clear_nftables(self):
        """Очищает правила в цепочке nftables, созданной плагином"""
        logger.info("Cleaning up nftables rules...")
        rc, stdout, _ = self._run_cmd(["nft", "list", "tables"])
        if f"inet {TABLE_NAME}" in stdout:
            self._run_cmd(["nft", "flush", "chain", "inet", TABLE_NAME, CHAIN_NAME])

    def destroy_nftables(self):
        """Полностью удаляет таблицу nftables при выгрузке плагина"""
        logger.info("Destroying nftables table...")
        rc, stdout, _ = self._run_cmd(["nft", "list", "tables"])
        if f"inet {TABLE_NAME}" in stdout:
            self._run_cmd(["nft", "delete", "table", "inet", TABLE_NAME])

    def _format_ports_nft(self, ports_str: str) -> str:
        # Преобразует порты "80,443" в формат nftables "{ 80, 443 }"
        ports_list = [p.strip() for p in ports_str.split(",") if p.strip()]
        if len(ports_list) == 1:
            return f"{{ {ports_list[0]} }}"
        return "{ " + ", ".join(ports_list) + " }"

    def setup_nftables(
        self,
        tcp_ports: str = "80,443",
        udp_ports: str = "443",
        enable_game_filter: bool = True,
        generation: str = "v1",
    ):
        """Создает правила nftables для перенаправления HTTP/HTTPS/QUIC в nfqws/nfqws2"""
        logger.info(f"Setting up nftables rules ({generation}) for TCP: {tcp_ports}, UDP: {udp_ports}...")
        
        # 1. Создаем inet таблицу zapretunix (если её нет)
        rc, _, err = self._run_cmd(["nft", "add", "table", "inet", TABLE_NAME])
        if rc != 0:
            raise Exception(f"Failed to create nftables table: {err}")

        # 2. Создаем цепочку output (если её нет)
        rc, _, err = self._run_cmd([
            "nft", "add", "chain", "inet", TABLE_NAME, CHAIN_NAME,
            "{ type filter hook output priority 0 ; policy accept ; }"
        ])
        if rc != 0:
            raise Exception(f"Failed to create nftables chain: {err}")

        # 3. Очищаем старые правила в цепочке
        self.clear_nftables()

        loop_guard = ["meta", "skuid", "!=", "nobody", "meta", "mark", "!=", FWMARK]

        # 4. GameFilter: добавляем accept bypass правило для игровых UDP портов перед NFQUEUE
        if enable_game_filter and self.game_filter and self.game_filter.is_enabled():
            game_ports = self.game_filter.get_nftables_ports()
            if game_ports:
                rc, _, err = self._run_cmd([
                    "nft", "add", "rule", "inet", TABLE_NAME, CHAIN_NAME,
                    *loop_guard, "udp", "dport", game_ports, "counter", "accept",
                    "comment", '"zapret-deck-gamefilter-bypass"'
                ])
                if rc != 0:
                    logger.warning(f"Failed to add GameFilter bypass rule: {err}")

        # 5. Добавляем правило перенаправления TCP
        if tcp_ports and tcp_ports.strip():
            tcp_formatted = self._format_ports_nft(tcp_ports)
            rc, _, err = self._run_cmd([
                "nft", "add", "rule", "inet", TABLE_NAME, CHAIN_NAME,
                *loop_guard, "tcp", "dport", tcp_formatted, "counter", "queue", "num", str(QUEUE_NUM), "bypass",
                "comment", f'"{RULE_COMMENT}"'
            ])
            if rc != 0:
                raise Exception(f"Failed to add TCP redirect rule: {err}")

        # 6. Добавляем правило перенаправления UDP
        if udp_ports and udp_ports.strip():
            udp_formatted = self._format_ports_nft(udp_ports)
            rc, _, err = self._run_cmd([
                "nft", "add", "rule", "inet", TABLE_NAME, CHAIN_NAME,
                *loop_guard, "udp", "dport", udp_formatted, "counter", "queue", "num", str(QUEUE_NUM), "bypass",
                "comment", f'"{RULE_COMMENT}"'
            ])
            if rc != 0:
                raise Exception(f"Failed to add UDP redirect rule: {err}")

    def start(self, strategy_args: str, hostlist_file: str = None):
        """Запускает nfqws (v1) или nfqws2 (v2) с выбранной стратегией"""
        parsed = parse_strategy_string(strategy_args)
        generation = getattr(parsed, "generation", "v1")
        binary_name = "nfqws2" if generation == "v2" else "nfqws"
        bin_path = self.get_bin_path(generation)
        logger.info(f"Starting zapret ({binary_name}, {generation}) with strategy args: {strategy_args}")
        self.stop()
        if self.is_nfqueue_busy():
            raise RuntimeError(f"NFQUEUE {QUEUE_NUM} is already in use")

        shared_dir = self.shared_dir
        shared_lists = os.path.join(shared_dir, "lists")
        shared_bin = os.path.join(shared_dir, "bin")
        shared_lua = os.path.join(shared_dir, "lua")
        local_bin_dir = os.path.join(self.plugin_dir, "bin")

        try:
            # Создаем общие папки
            os.makedirs(shared_lists, exist_ok=True)
            os.makedirs(shared_bin, exist_ok=True)
            os.makedirs(shared_lua, exist_ok=True)

            # 0. Гарантируем наличие активных фейков Discord UDP и Game UDP в bin плагина
            try:
                self.fakes_manager.ensure_active_fake()
                self._ensure_active_game_fake(local_bin_dir, shared_bin)
            except Exception as fake_err:
                logger.warning(f"Failed to ensure active fake: {fake_err}")

            # 1. Копируем все файлы списков из локального плагина в общую папку
            local_lists_dir = os.path.join(self.plugin_dir, "lists")
            if os.path.exists(local_lists_dir):
                for filename in os.listdir(local_lists_dir):
                    src_file = os.path.join(local_lists_dir, filename)
                    if os.path.isfile(src_file):
                        shutil.copy2(src_file, os.path.join(shared_lists, filename))

            # 2. Копируем переданный хостлист (пользовательский или тестовый для автоподбора)
            if hostlist_file and os.path.exists(hostlist_file):
                shutil.copy2(hostlist_file, os.path.join(shared_lists, "list-general-user.txt"))
                logger.info(f"Copied hostlist {hostlist_file} to shared list-general-user.txt")

            # 3. Генерируем пустые заглушки для остальных списков пользователей
            user_lists = [
                "list-general-user.txt",
                "list-google-user.txt",
                "list-exclude-user.txt",
                "ipset-all-user.txt",
                "ipset-exclude-user.txt"
            ]
            for ul in user_lists:
                ul_path = os.path.join(shared_lists, ul)
                if not os.path.exists(ul_path):
                    with open(ul_path, "w") as f:
                        pass

            # 4. Копируем все .bin файлы (с фейковыми пакетами) из bin/ плагина в общую папку
            if os.path.exists(local_bin_dir):
                for filename in os.listdir(local_bin_dir):
                    if filename.endswith(".bin"):
                        src_file = os.path.join(local_bin_dir, filename)
                        shutil.copy2(src_file, os.path.join(shared_bin, filename))

            # 5. Копируем Lua-скрипты из lua/ плагина в общую папку для nfqws2
            local_lua_dir = os.path.join(self.plugin_dir, "lua")
            if os.path.isdir(local_lua_dir):
                for filename in os.listdir(local_lua_dir):
                    src_file = os.path.join(local_lua_dir, filename)
                    if os.path.isfile(src_file):
                        shutil.copy2(src_file, os.path.join(shared_lua, filename))

            # 6. Устанавливаем права 755 и владельца nobody, чтобы nfqws/nfqws2 мог читать файлы
            self._run_cmd(["chmod", "-R", "755", shared_dir])
            self._run_cmd(["chown", "-R", "nobody:nobody", shared_dir])
        except Exception as e:
            logger.error(f"Failed to prepare shared directory: {e}")
            raise e

        filtered_args = [
            self._rewrite_arg_paths(arg, shared_bin, shared_lists, shared_lua)
            for arg in parsed.clean_args_list
        ]

        if generation == "v2":
            args = [
                bin_path,
                f"--qnum={QUEUE_NUM}",
                "--user=nobody",
                f"--fwmark={FWMARK}",
                *filtered_args,
            ]
        else:
            args = [bin_path, f"--qnum={QUEUE_NUM}", "--user=nobody", *filtered_args]

        try:
            logger.info("Starting %s. Log file: %s", binary_name, self.log_file)
            clean_env = os.environ.copy()
            clean_env.pop("LD_LIBRARY_PATH", None)
            popen_kwargs = {}
            if generation == "v2":
                clean_env["EXEDIR"] = shared_dir
                popen_kwargs["cwd"] = shared_dir
            with open(self.log_file, "a") as log:
                self.process = subprocess.Popen(
                    args, stdout=log, stderr=log, start_new_session=True, env=clean_env, **popen_kwargs
                )
            self._wait_for_queue(self.process, binary_name=binary_name)
            if generation == "v2":
                self.setup_nftables(parsed.tcp_ports, parsed.udp_ports, generation="v2")
            else:
                self.setup_nftables(parsed.tcp_ports, parsed.udp_ports)
            if not self.is_running():
                raise RuntimeError(f"{binary_name} exited during startup. See {self.log_file}")
        except Exception:
            self.stop()
            raise
        logger.info("Zapret (%s) started successfully", binary_name)

    def stop(self):
        """Remove plugin rules and stop the child process owned by this manager."""
        if self.process is None:
            return
        self.clear_nftables()
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.process = None

    def parse_strategy(self, strategy_input: str) -> ParsedStrategy:
        """Парсит строку стратегии или .bat/.cmd файл."""
        return parse_strategy_string(strategy_input)

    def apply_bat_file(self, bat_path: str, hostlist_file: str = None):
        """Запускает nfqws/nfqws2 напрямую из файла .bat стратегии."""
        return self.start(bat_path, hostlist_file=hostlist_file)
