"""Установщик выполняется целиком с локальными заглушками Docker и загрузки архива."""
import fcntl
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ENV = """AWGR_VERSION=2
PANEL_PASSWORD=local-test-password
PANEL_PORT=8080
PANEL_ACCESS=proxy
PANEL_PUBLIC_URL=https://panel.example.test
PANEL_HOST=127.0.0.1
TLS_MODE=off
PUBLIC_HOST=vpn.example.test
AWG_MODE=host
AWG_INIT_PORT=47823
SNI_PROXY_PORT=11443
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallerUpdateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.installed = self.root / "installation"
        self.installed.mkdir()
        (self.installed / "data").mkdir()
        (self.installed / "data" / "state.json").write_text("retained panel state")
        (self.installed / "awg-server" / "data").mkdir(parents=True)
        (self.installed / "awg-server" / "data" / "awg0.conf").write_text("retained VPN state")
        (self.installed / "docker-compose.yml").write_text("services: {}\n")
        self.env_file = self.installed / ".env"
        self.env_file.write_text(ENV)
        # Вся запись, включая создание helper-команды, остаётся в каталоге теста.
        host_conf = self.root / "awg0.conf"
        host_conf.write_text("[Interface]\nListenPort = 47823\n")
        self.script = ((ROOT / "install.sh").read_text().replace("/usr/local/bin/awg-router", str(self.root / "helper"))
                       .replace('HOSTCONF="/etc/amnezia/amneziawg/awg0.conf"', f'HOSTCONF="{host_conf}"'))
        (self.installed / "install.sh").write_text(self.script)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.stub("id", "echo 0")
        self.stub("ss", "exit 0")
        self.stub("ssh", "exit 0")
        self.stub("sshd", "exit 1")
        self.stub("nft", "exit 0")
        self.stub("modprobe", "exit 0")
        self.stub("ip", 'echo "1.1.1.1 dev test0 src 192.0.2.5"')
        self.stub("ufw", 'echo "ufw $*" >> "$INSTALLER_TEST_LOG"; exit 1')
        self.stub("apt-get", 'echo "unexpected apt-get $*" >> "$INSTALLER_TEST_LOG"; exit 1')
        self.stub("sleep", "exit 0")
        self.stub("curl", r'''
echo "curl $*" >> "$INSTALLER_TEST_LOG"
[ -n "${SOURCE_ARCHIVE:-}" ] || exit 1
while [ "$#" -gt 0 ]; do
  if [ "$1" = -o ]; then cp "$SOURCE_ARCHIVE" "$2"; exit $?; fi
  shift
done
exit 1''')
        self.stub("docker", r'''
echo "docker $*" >> "$INSTALLER_TEST_LOG"
case "$1 ${2:-}" in
  "info "|"version --format") echo 29.5.0 ;;
  "compose version") echo 2.40.0 ;;
  "buildx version") echo "github.com/docker/buildx v0.17.0 123456" ;;
  "ps --format"|"ps -a") printf '%s\n' "${TEST_AWG_NAMES:-}" ;;
  "exec custom-awg") exit "${TEST_AWG_EXEC_RC:-0}" ;;
  "inspect -f") echo sha256:old ;;
  "image inspect") echo sha256:new ;;
  "build -t") exit "${BUILD_STATUS:-0}" ;;
  "tag sha256:old"|"image rm") : ;;
  "compose up")
    grep -E '^PANEL_(ACCESS|PUBLIC_URL|PORT)=' .env >> "$INSTALLER_TEST_LOG"
    if [ "${FAIL_START:-0}" = 1 ] && [ ! -f "$RAN" ]; then touch "$RAN"; exit 1; fi
    printf '{"url":"http://127.0.0.1:8080/"}\n' > data/status.json ;;
  *) echo "unexpected docker $*" >> "$INSTALLER_TEST_LOG"; exit 1 ;;
esac''')
        self.log = self.root / "calls.log"

    def stub(self, name, code):
        p = self.bin / name
        p.write_text("#!/bin/bash\n" + code + "\n")
        p.chmod(0o755)

    def run_installer(self, *args, **overrides):
        env = {k: v for k, v in os.environ.items() if not k.startswith("AWGR_")}
        env.update(PATH=f"{self.bin}:{env['PATH']}", INSTALLER_TEST_LOG=str(self.log),
                   RAN=str(self.root / "ran"), **overrides)
        # The installer reads /dev/tty directly for interactive prompts.
        result = subprocess.run(["bash", str(self.installed / "install.sh"), *args], env=env,
                                stdin=subprocess.DEVNULL, start_new_session=True,
                                capture_output=True, text=True, timeout=25)
        return result, self.log.read_text() if self.log.exists() else ""

    def test_local_update_recreates_only_panel_even_if_awg_is_missing(self):
        (self.installed / "IMAGES").write_text("PANEL_IMAGE=ghcr.io/example/old@sha256:" + "a" * 64 + "\n")
        result, log = self.run_installer("--update", "--local", AWGR_INSTALL="host", AWGR_MODE="container")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("docker compose up -d --no-build --no-deps --force-recreate awg-router", log)
        for unwanted in ("curl ", "unexpected", "ufw ", "docker pull", "docker run", "docker start", "docker rename", "docker ps"):
            self.assertNotIn(unwanted, log)
        self.assertIn("Nginx upstream: http://127.0.0.1:8080", result.stdout)
        for setting in ("PANEL_PORT=8080", "PANEL_PUBLIC_URL=https://panel.example.test", "AWG_MODE=host",
                        "PUBLIC_HOST=vpn.example.test", "AWG_INIT_PORT=\n", "SNI_PROXY_PORT=11443",
                        "AWGR_REPO=ipanagushin/AWG-Router-extended", "PANEL_PASSWORD=local-test-password"):
            self.assertIn(setting, self.env_file.read_text())
        self.assertEqual((self.installed / "data/state.json").read_text(), "retained panel state")
        self.assertEqual((self.installed / "awg-server/data/awg0.conf").read_text(), "retained VPN state")

    def test_paused_awg_is_not_replaced_when_docker_exec_fails(self):
        self.env_file.unlink()
        self.stub("docker", '''
echo "docker $*" >> "$INSTALLER_TEST_LOG"
case "$1 ${2:-}" in
  "info "|"version --format") echo 29.5.0 ;;
  "compose version") echo 2.40.0 ;;
  "buildx version") echo "github.com/docker/buildx v0.17.0 123456" ;;
  "ps --format") echo amnezia-awg2 ;;
  "exec amnezia-awg2") echo "container is paused" >&2; exit 1 ;;
  *) exit 1 ;;
esac''')
        result, log = self.run_installer(AWGR_PORT="5831", AWGR_MODE="host",
                                         AWGR_PANEL_URL="https://panel.example.test", AWGR_ENGINE="go")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not read the AmneziaWG config in amnezia-awg2", result.stdout + result.stderr)
        self.assertEqual(log.count("docker exec amnezia-awg2"), 3)
        self.assertNotRegex(log, r"docker (rename|stop|update|run|rm) ")
        self.assertFalse(self.env_file.exists())

    def test_update_and_reconfigure_preserve_custom_awg_settings(self):
        options = "AWG_CONTAINER=custom-awg\nAWG_DIR=/srv/custom-awg\nAWG_IFACE=wg9\nEXIT_ENGINE=go\nACME_HTTP_PORT=8081\n"
        self.env_file.write_text(ENV.replace("AWG_MODE=host", "AWG_MODE=container") + options)
        names = "amnezia-awg2\ncustom-awg"
        result, log = self.run_installer("--update", "--local", TEST_AWG_NAMES=names)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotRegex(log, r"docker (ps|exec|stop|rename|run) ")
        self.log.unlink()
        result, log = self.run_installer("--reconfigure", "--local", AWGR_MODE="container", TEST_AWG_NAMES=names)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("docker exec custom-awg sh -c", log)
        self.assertIn("sh /srv/custom-awg wg9", log)
        self.assertNotRegex(log, r"docker (stop|rename|run) ")
        for line in options.splitlines():
            self.assertIn(line + "\n", self.env_file.read_text())

    def test_missing_custom_awg_config_does_not_replace_server(self):
        original = ENV.replace("AWG_MODE=host", "AWG_MODE=container") + "AWG_CONTAINER=custom-awg\nAWG_DIR=/srv/custom-awg\n"
        self.env_file.write_text(original)
        result, log = self.run_installer("--reconfigure", "--local", AWGR_MODE="container",
                                         TEST_AWG_NAMES="amnezia-awg2\ncustom-awg", TEST_AWG_EXEC_RC="3")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Container custom-awg has no AmneziaWG config matching /srv/custom-awg", result.stdout + result.stderr)
        self.assertEqual(self.env_file.read_text(), original)
        self.assertNotRegex(log, r"docker (stop|rename|run) ")

    def test_managed_container_update_requires_recovery_marker(self):
        begin = self.script.index("refresh_own_server() {")
        end = self.script.index("\n}\n", begin) + 3
        setup = """
AWG_MODE=container INSTALL_AWG= AMN=amnezia-awg2 SRV_NAME=amnezia-awg2
our_container() { return 0; }
image_ref() { echo image; }
pull_image() { return 0; }
saved_port() { echo 47823; }
step() { :; }
warn() { echo "$*"; }
mktemp() { return 1; }
docker() {
  case "$1" in
    inspect) echo old ;;
    image) echo new ;;
    *) touch "$DIR/container-changed"; return 1 ;;
  esac
}
"""
        result = subprocess.run(["bash", "-uo", "pipefail", "-c", setup + self.script[begin:end] + "\nrefresh_own_server"],
                                env={**os.environ, "DIR": str(self.installed), "SRV_DATA": str(self.installed)},
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not record the container update", result.stdout)
        self.assertFalse((self.installed / "container-changed").exists())

    def test_apt_candidate_checks_the_complete_policy_output(self):
        begin = self.script.index("apt_has() {")
        end = self.script.index("\nver_ge()", begin)
        script = self.script[begin:end] + """
set -o pipefail
apt-cache() {
  case "$2" in
    available) printf '  Candidate: 2.40.0\n' ;;
    missing) printf '  Candidate: (none)\n' ;;
    failure) printf '  Candidate: 2.40.0\n'; return 1 ;;
  esac
  printf '%0200000d\n' 0
}
apt_has available && ! apt_has missing && ! apt_has failure
"""
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_fresh_install_uses_an_existing_awg_host_behind_nginx(self):
        self.env_file.unlink()
        result, log = self.run_installer(AWGR_PORT="5831", AWGR_MODE="host",
                                         AWGR_PANEL_URL="https://panel.example.test", AWGR_ENGINE="go")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Nginx upstream: http://127.0.0.1:5831", result.stdout)
        self.assertIn("PANEL_HOST=127.0.0.1\nPANEL_BASE_PATH=\n", self.env_file.read_text())
        self.assertIn("PANEL_ACCESS=proxy\n", self.env_file.read_text())
        self.assertIn("PUBLIC_HOST=192.0.2.5\n", self.env_file.read_text())
        self.assertIn("AWG_MODE=host\nAWG_INIT_PORT=\n", self.env_file.read_text())
        self.assertRegex(self.env_file.read_text(), r"(?m)^PANEL_PASSWORD=[A-Za-z0-9]{16}$")
        self.assertEqual(self.env_file.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("docker run", log)

    def test_installer_keeps_chosen_credentials_on_update(self):
        self.env_file.unlink()
        password = "my sample $password # with 'quotes' and \\"
        result, _ = self.run_installer(AWGR_PORT="5831", AWGR_MODE="host", AWGR_ENGINE="go",
                                       AWGR_PANEL_URL="https://panel.example.test", AWGR_ADMIN_USER="edge-owner",
                                       AWGR_ADMIN_PASSWORD=password)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("edge-owner", result.stdout)
        record = next(line for line in self.env_file.read_text().splitlines() if line.startswith("PANEL_PASSWORD_HASH="))
        rounds, salt, digest = record.split("=", 1)[1].split(":")
        self.assertEqual(digest, hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds)).hex())
        self.assertIn("\nPANEL_PASSWORD=\n", self.env_file.read_text())
        self.assertNotIn(password, result.stdout + result.stderr + self.env_file.read_text())

        result, _ = self.run_installer("--update", "--local")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PANEL_USERNAME=edge-owner\n", self.env_file.read_text())
        self.assertIn(record + "\n", self.env_file.read_text())

        result, _ = self.run_installer("--update", "--local", AWGR_ADMIN_USER="renamed-owner")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PANEL_USERNAME=renamed-owner\n", self.env_file.read_text())
        self.assertIn(record + "\n", self.env_file.read_text())

    def test_proxy_reconfigure_reuses_the_running_image(self):
        self.env_file.write_text(ENV.replace("PANEL_ACCESS=proxy", "PANEL_ACCESS=ssh"))
        result, log = self.run_installer("--reconfigure-panel", AWGR_PORT="5931",
                                         AWGR_PANEL_URL="https://new.example.test")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("docker build", log.replace("docker buildx version", ""))
        self.assertIn("Nginx upstream: http://127.0.0.1:5931", result.stdout)
        self.assertIn("PANEL_BASE_PATH=\n", self.env_file.read_text())
        self.assertIn("PUBLIC_HOST=vpn.example.test", self.env_file.read_text())

    def test_explicit_awg_address_is_written_separately_and_kept_on_update(self):
        self.env_file.unlink()
        result, log = self.run_installer(AWGR_MODE="host", AWGR_ENGINE="go",
                                         AWGR_PANEL_URL="https://panel.example.test", AWGR_PUBLIC_HOST="198.51.100.23")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PANEL_PUBLIC_URL=https://panel.example.test\n", self.env_file.read_text())
        self.assertIn("PUBLIC_HOST=198.51.100.23\n", self.env_file.read_text())
        self.assertNotIn("api.ipify.org", log)
        self.assertNotIn("ifconfig.me/ip", log)

        result, _ = self.run_installer("--update", "--local")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PUBLIC_HOST=198.51.100.23\n", self.env_file.read_text())

    def test_invalid_awg_address_is_refused_before_rewriting_env(self):
        for bad in ("2001:db8::1", "192.0.2.999", "vpn.test\nPANEL_ACCESS=public"):
            with self.subTest(host=bad):
                result, log = self.run_installer("--update", "--local", AWGR_PUBLIC_HOST=bad)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Set AWGR_PUBLIC_HOST to an IPv4 address or a domain", result.stdout)
                self.assertEqual(self.env_file.read_text(), ENV)
                self.assertNotIn("docker compose up", log)

    def test_failure_restores_original_settings_before_restarting(self):
        result, log = self.run_installer("--update", "--local", FAIL_START="1", AWGR_PORT="5931")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.env_file.read_text(), ENV)
        self.assertLess(log.index("PANEL_PORT=5931"), log.index("docker tag sha256:old"))
        self.assertLess(log.index("docker tag sha256:old"), log.index("PANEL_PORT=8080"))
        self.assertFalse((self.installed / "data/installing").exists())

    def test_explicit_update_refuses_to_install_without_configuration(self):
        self.env_file.unlink()
        result, log = self.run_installer("--update", "--local")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No existing AWG Router configuration", result.stderr)
        self.assertEqual(log, "")
        self.assertFalse(self.env_file.exists())

    def test_second_update_cannot_replace_another_installation_in_progress(self):
        with (self.installed / "data/install.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result, log = self.run_installer("--update", "--local")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another AWG Router installation or update is running", result.stderr)
        self.assertEqual(log, "")
        self.assertEqual(self.env_file.read_text(), ENV)

    def test_download_uses_saved_fork_source_and_preserves_state(self):
        self.env_file.write_text(ENV + "AWGR_REPO=example/fork\nAWGR_BRANCH=staging\n")
        archive = self.root / "source.tar.gz"
        contents = {"install.sh": self.script, "docker-compose.yml": "services: {}\n", "Dockerfile": "FROM scratch\n",
                    "app/version.py": "", ".env": "invalid environment", "data/state.json": "bad data",
                    "awg-server/data/awg0.conf": "bad VPN config"}
        with tarfile.open(archive, "w:gz") as tf:
            for path, value in contents.items():
                data = value.encode()
                entry = tarfile.TarInfo("source/" + path)
                entry.size = len(data)
                tf.addfile(entry, io.BytesIO(data))
        result, log = self.run_installer("--update", SOURCE_ARCHIVE=str(archive))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(log.count("curl "), 1)
        self.assertIn("https://codeload.github.com/example/fork/tar.gz/refs/heads/staging", log)
        self.assertIn("AWGR_REPO=example/fork", self.env_file.read_text())
        self.assertEqual((self.installed / "data/state.json").read_text(), "retained panel state")
        self.assertEqual((self.installed / "awg-server/data/awg0.conf").read_text(), "retained VPN state")
