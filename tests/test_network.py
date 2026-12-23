#!/usr/bin/env python3
"""Offline regression tests; no public speed-test traffic or root access needed."""
import http.server
import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / 'bin/speed-audit-ru'
INSTALLER = ROOT / 'install.sh'


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/servers':
            content = json.dumps([{'id': 1, 'name': 'Fixture', 'server': self.server.base,
                                   'pingURL': 'empty', 'dlURL': 'large', 'ulURL': 'empty'}]).encode()
            status, mime = 200, 'application/json'
        elif self.path == '/empty':
            content, status, mime = b'', 200, 'application/octet-stream'
        else:
            content = b'x' * (1024 if self.path == '/small' else 6 * 1024 * 1024)
            status = 404 if self.path == '/missing' else 200
            mime = 'text/html' if self.path == '/html' else 'application/octet-stream'
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass


class NetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.base = cls.server.base = f'http://127.0.0.1:{cls.server.server_port}'
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('SPEED_AUDIT_')}
        self.env['PATH'] = str(self.path) + os.pathsep + self.env['PATH']
        self.env['SPEED_AUDIT_QUIET'] = '1'
        for name, body in {
            'librespeed-cli': '#!/bin/sh\nif [ "$1" = --version ]; then echo "librespeed-cli v1.0.13"; else echo null; echo "fixture timeout" >&2; fi\n',
            'ping': '#!/bin/sh\nexit 2\n',
            'speedtest': '#!/bin/sh\necho OOKLA_MUST_NOT_RUN >&2\nexit 99\n',
        }.items():
            f = self.path / name
            f.write_text(body)
            f.chmod(0o755)

    def bash(self, body, source=AUDIT, expected=0, bounded_stub=False):
        stub = 'run_network_command() { shift; "$@"; };' if bounded_stub else ''
        result = subprocess.run(['bash', '-c', f'source {shlex.quote(str(source))}; {stub}\n{body}'],
                                cwd=self.path, env=self.env, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.assertNotIn('OOKLA_MUST_NOT_RUN', result.stdout + result.stderr)
        return result.stdout

    def fixture(self, name, value):
        p = self.path / name
        p.write_text(json.dumps(value))
        return shlex.quote(str(p))

    def test_reject_failed_measurements(self):
        invalid = [None, [], {}, {'download': 0, 'upload': 0},
                   {'download': -1, 'upload': 10}, {'download': '100', 'upload': 20},
                   {'download': 100}, {'download': 100, 'upload': 20, 'error': 'failed'},
                   [{'download': 1, 'upload': 1}, {'download': 2, 'upload': 2}]]
        for i, value in enumerate(invalid):
            with self.subTest(value=value):
                path = self.fixture(f'invalid-{i}.json', value)
                self.bash(f'reset_network_result; if parse_librespeed_result {path} Test; then exit 9; fi; [[ "$NETWORK_TEST_OK" == 0 ]]')
        p = self.path / 'broken.json'
        p.write_text('{invalid')
        self.bash(f'if parse_librespeed_result {shlex.quote(str(p))} Test; then exit 9; fi')

    def test_peak_download_and_upload_keep_their_origins(self):
        paths = [self.fixture(f'{i}.json', {'download': d, 'upload': u, 'ping': ping, 'jitter': 1})
                 for i, (d, u, ping) in enumerate([(100, 200, 10), (300, 50, 20), (200, 400, 30)])]
        calls = '; '.join(f'parse_librespeed_result {p} Server{i}' for i, p in enumerate(paths))
        result = self.bash('reset_network_result; ' + calls + '; printf "%s|%s|%s|%s|%s|%s" "$NETWORK_TEST_DOWNLOAD" "$NETWORK_TEST_UPLOAD" "$NETWORK_TEST_SERVER" "$NETWORK_TEST_UPLOAD_SERVER" "$NETWORK_TEST_PING" "${#NETWORK_SAMPLES[@]}"')
        self.assertEqual(result, '300|400|Server1|Server2|20|3')

    def test_json_mbps_are_not_guessed_or_rescaled(self):
        path = self.fixture('valid.json', [{'download': 2000000, 'upload': 123.45}])
        result = self.bash(f'parse_librespeed_result {path} Test; printf "%s|%s|%s" "$NETWORK_TEST_DOWNLOAD" "$NETWORK_TEST_PING" "$NETWORK_TEST_JITTER"')
        self.assertEqual(result, '2000000||')

    def test_null_exit_zero_falls_back_to_three_real_http_downloads(self):
        # Use the actual GNU timeout when present (Ubuntu); otherwise stub only that wrapper.
        body = f'''
CONFIG_FILE=/nonexistent
SPEED_AUDIT_LIBRESPEED_SERVERS_URL={shlex.quote(self.base + '/servers')}
SPEED_AUDIT_HTTP_PROBE_URLS={shlex.quote(self.base + '/large')}
load_runtime_config
command_exists() {{ if [[ "$1" == timeout ]]; then return 0; fi; command -v "$1" >/dev/null; }}
run_best_network_test
[[ "$NETWORK_TEST_LIMITED" == 1 && -z "$NETWORK_TEST_UPLOAD" && -z "$NETWORK_TEST_PING" ]]
[[ "${{#NETWORK_SAMPLES[@]}}" == 3 ]]
[[ "${{NETWORK_ATTEMPTS[0]}}" == *"fixture timeout"* ]]
print_network_result
print_overall_assessment 1
'''
        out = self.bash(body, bounded_stub=shutil.which("timeout") is None)
        self.assertIn('Отдача: нет данных', out)
        self.assertIn('Проверка сети частичная', out)
        self.assertNotIn('Все в порядке, сервер можно использовать', out)

    def test_three_full_measurements_repeat_a_reachable_server(self):
        counter = self.path / 'counter'
        cli = self.path / 'librespeed-cli'
        cli.write_text('#!/usr/bin/env python3\nimport json\nfrom pathlib import Path\np=Path(' + repr(str(counter)) + ')\ni=int(p.read_text()) if p.exists() else 0\np.write_text(str(i+1))\nd,u,ping=[(100,200,10),(300,50,20),(200,400,30)][i]\nprint(json.dumps([{"download":d,"upload":u,"ping":ping,"jitter":1}]))\n')
        cli.chmod(0o755)
        body = f'''CONFIG_FILE=/nonexistent
SPEED_AUDIT_LIBRESPEED_SERVERS_URL={shlex.quote(self.base + '/servers')}
SPEED_AUDIT_HTTP_PROBE_URLS={shlex.quote(self.base + '/missing')}
load_runtime_config
command_exists() {{ if [[ "$1" == timeout ]]; then return 0; fi; command -v "$1" >/dev/null; }}
run_best_network_test
[[ "${{#NETWORK_SAMPLES[@]}}" == 3 && "$NETWORK_TEST_DOWNLOAD" == 300 && "$NETWORK_TEST_UPLOAD" == 400 ]]
[[ "$NETWORK_TEST_LIMITED" == 0 && "$NETWORK_TEST_PING" == 20 && "${{#NETWORK_ATTEMPTS[@]}}" == 0 ]]
print_overall_assessment 0
'''
        out = self.bash(body, bounded_stub=shutil.which('timeout') is None)
        self.assertIn('Большой разброс скоростей', out)
        self.assertNotIn('Все в порядке', out)
        self.assertEqual(counter.read_text(), '3')

    def test_http_errors_small_files_and_html_are_not_speed_results(self):
        for route in ['/missing', '/small', '/html']:
            with self.subTest(route=route):
                body = f'NETWORK_DEADLINE=$((SECONDS + 20)); HTTP_PROBE_URLS={shlex.quote(self.base + route)}; reset_network_result; if run_http_probe_test {shlex.quote(self.temp.name)}; then exit 9; fi; [[ "$NETWORK_TEST_OK" == 0 ]]'
                self.bash(body, bounded_stub=True)

    def test_partial_timed_http_transfer_can_be_a_valid_sample(self):
        body = r'''NETWORK_DEADLINE=$((SECONDS + 20)); HTTP_PROBE_URLS=http://fixture/large
curl() { printf '206|10485760|10000000|9.001|application/octet-stream'; return 28; }
reset_network_result
run_http_probe_test .
[[ "${#NETWORK_SAMPLES[@]}" == 3 && "$NETWORK_TEST_DOWNLOAD" == 80.000000000 ]]
'''
        self.bash(body, bounded_stub=True)

    @unittest.skipUnless(shutil.which('timeout'), 'GNU timeout is required for this Linux check')
    def test_gnu_timeout_interrupts_a_stalled_command(self):
        self.bash('NETWORK_DEADLINE=$((SECONDS + 1)); if run_network_command 10 bash -c "sleep 5"; then exit 9; fi; (( SECONDS < 4 ))')

    def test_total_failure_does_not_report_zero_or_healthy(self):
        out = self.bash('reset_network_result; print_overall_assessment 2')
        self.assertIn('скорость сети измерить не удалось', out)
        self.assertNotIn('Все в порядке', out)

    def test_incomplete_sample_count_is_disclosed(self):
        out = self.bash('reset_network_result; record_network_sample LibreSpeed Test 100 100 10 1 ""; print_overall_assessment 0')
        self.assertIn('успешных замеров 1 из 3', out)
        self.assertNotIn('Все в порядке', out)

    def test_invalid_config_limits_use_bounded_defaults(self):
        out = self.bash('CONFIG_FILE=/nonexistent; SPEED_AUDIT_NET_SAMPLES=999999; SPEED_AUDIT_NET_TIMEOUT=0; SPEED_AUDIT_NET_DURATION=bad; load_runtime_config; printf "%s|%s|%s" "$NETWORK_SAMPLE_TARGET" "$NETWORK_BUDGET" "$NETWORK_DURATION"')
        self.assertEqual(out, '3|180|8')

    def test_removed_ids_are_filtered_and_live_ids_discovered(self):
        servers = self.fixture('servers.json', [{'id': 79, 'name': 'Prague'}, {'id': 101, 'name': 'Helsinki'}])
        out = self.bash(f'LIBRESPEED_SERVER_IDS=102,79; librespeed_candidate_ids {servers} | awk \'!seen[$0]++\'')
        self.assertEqual(out.splitlines(), ['79', '101'])

    def test_old_default_http_config_gets_new_ru_endpoints(self):
        old = 'https://mirror.yandex.ru/ubuntu/ls-lR.gz https://proof.ovh.net/files/100Mb.dat https://cachefly.cachefly.net/100mb.test https://download.docker.com/linux/ubuntu/dists/jammy/Release'
        out = self.bash(f'CONFIG_FILE=/nonexistent; SPEED_AUDIT_HTTP_PROBE_URLS={shlex.quote(old)}; load_runtime_config; printf "%s" "$HTTP_PROBE_URLS"')
        self.assertIn('https://speedtest.selectel.ru/100MB', out)
        self.assertNotIn('download.docker.com', out)

    def test_budget_prevents_new_network_calls(self):
        # This returns before reaching timeout, so it works on macOS too.
        out = self.bash('NETWORK_DEADLINE=$SECONDS; if run_network_command 5 echo SHOULD_NOT_RUN; then exit 9; fi')
        self.assertNotIn('SHOULD_NOT_RUN', out)

    def test_installer_detects_and_replaces_old_version(self):
        target = self.path / 'audit'
        target.write_text('#!/bin/bash\nAPP_VERSION="1.3.0"\n')
        target.chmod(0o755)
        body = f'''
AUDIT_TARGET={shlex.quote(str(target))}; BIN_TARGET="$AUDIT_TARGET"
command_exists() {{ return 0; }}
if runtime_ready; then exit 9; fi
SPEED_AUDIT_LOCAL_SCRIPT_SOURCE={shlex.quote(str(AUDIT))}
download_audit_script "$AUDIT_TARGET"
runtime_ready
'''
        self.bash(body, source=INSTALLER)
        self.assertIn('APP_VERSION="1.5.0"', target.read_text())

    def test_interrupted_or_invalid_update_keeps_existing_script(self):
        target = self.path / 'audit'
        original = '#!/bin/bash\nAPP_VERSION="1.3.0"\n'
        for mode in ['timeout', 'invalid']:
            with self.subTest(mode=mode):
                target.write_text(original)
                if mode == 'timeout':
                    fake_curl = 'curl() { while (($#)); do if [[ "$1" == -o ]]; then shift; printf partial > "$1"; break; fi; shift; done; return 28; }'
                else:
                    fake_curl = 'curl() { while (($#)); do if [[ "$1" == -o ]]; then shift; printf "not a valid release" > "$1"; break; fi; shift; done; }'
                self.bash(f'resolve_local_script_source() {{ return 1; }}; {fake_curl}; if download_audit_script {shlex.quote(str(target))}; then exit 9; fi', source=INSTALLER)
                self.assertEqual(target.read_text(), original)
                self.assertFalse(list(self.path.glob('.speed-audit-ru.*')))

    def test_existing_config_is_preserved(self):
        config = self.path / 'existing.conf'
        config.write_text('CUSTOM_SETTING=keep\n')
        self.bash(f'CONFIG_FILE={shlex.quote(str(config))}; CONFIG_UPDATE=0; write_runtime_config', source=INSTALLER)
        self.assertEqual(config.read_text(), 'CUSTOM_SETTING=keep\n')

    def test_actual_piped_installer_entrypoint(self):
        result = subprocess.run(['bash', '-s', '--', '--help'], input=INSTALLER.read_text(),
                                env=self.env, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Использование:', result.stdout)
        self.assertIn('--samples=1..5', result.stdout)

    def test_piped_installer_without_tty_skips_menu(self):
        target = self.path / 'run-audit'
        target.write_text('#!/bin/bash\nprintf "skip=%s" "$SPEED_AUDIT_SKIP_MENU"\n')
        target.chmod(0o755)
        out = self.bash(f'BIN_TARGET={shlex.quote(str(target))}; run_check', source=INSTALLER)
        self.assertEqual(out, 'skip=1')

    def test_incompatible_peaks_do_not_produce_green_verdict(self):
        out = self.bash('''reset_network_result
record_network_sample LibreSpeed One 950 2 4 1 ""
record_network_sample LibreSpeed Two 5 930 100 1 ""
record_network_sample LibreSpeed Three 8 3 120 1 ""
print_network_result
print_overall_assessment 0
''')
        self.assertIn('медиана 8, минимум 5, максимум 950', out)
        self.assertIn('медиана 3, минимум 2, максимум 930', out)
        self.assertIn('медиана 100, максимум 120', out)
        self.assertIn('одновременно: 0 из 3', out)
        self.assertIn('Ни один замер', out)
        self.assertNotIn('Все в порядке', out)

    def test_even_sample_stats(self):
        out = self.bash('''reset_network_result
record_network_sample LibreSpeed One 80 20 10 5 ""
record_network_sample LibreSpeed Two 100 40 14 2 ""
network_summary''')
        result = json.loads(out)
        self.assertEqual(result['down']['median'], 90)
        self.assertEqual(result['up']['stability'], 50)
        self.assertEqual(result['good'], 2)

    def test_ping_loss_and_jumps(self):
        out = self.bash('''ping() {
  printf '64 bytes from test: icmp_seq=1 ttl=60 time=4.2 ms\\n'
  printf '64 bytes from test: icmp_seq=3 ttl=60 time=72.6 ms\\n'
  printf '64 bytes from test: icmp_seq=4 ttl=60 time=19.2 ms\\n'
  printf '4 packets transmitted, 3 received, 25%% packet loss, time 633ms\\n'
}
NETWORK_DEADLINE=$((SECONDS+10))
PING_COUNT=4
check_icmp example.invalid
[[ "$ICMP_WARN" == 1 && "$NETWORK_TEST_PACKET_LOSS" == 25.00 ]]
print_path_checks''', bounded_stub=True)
        self.assertIn('скачок 68.40 мс', out)
        self.assertIn('потери 25.00%', out)

    def test_no_replies_does_not_invent_packet_loss(self):
        out = self.bash('''ping() { echo '15 packets transmitted, 0 received, 100% packet loss'; return 1; }
NETWORK_DEADLINE=$((SECONDS+10))
check_icmp example.invalid
[[ "$ICMP_MISSING" == 1 && -z "$NETWORK_TEST_PACKET_LOSS" ]]
print_path_checks''', bounded_stub=True)
        self.assertIn('фильтрация ICMP', out)

    def test_verdict_requires_all_metrics(self):
        out = self.bash('''for i in 1 2 3; do record_network_sample LibreSpeed same 100 30 20 3 ""; done
print_overall_assessment 0
ICMP_LINES=(test)
print_overall_assessment 0
ICMP_WARN=1
print_overall_assessment 0
ICMP_WARN=0
NODE_WARN=1
print_overall_assessment 0
reset_network_result
NODE_WARN=0
for i in 1 2 3; do record_network_sample LibreSpeed same 100 30 "" "" ""; done
ICMP_LINES=(test)
print_overall_assessment 0''')
        self.assertEqual(out.count('Все в порядке'), 1)
        self.assertIn('потери ICMP', out)
        self.assertIn('Недостаточно данных', out)
        self.assertNotIn('\x1b', out)

    def test_regional_downloads_are_not_bidirectional_samples(self):
        out = self.bash(f'''CONFIG_FILE=/nonexistent
SPEED_AUDIT_LIBRESPEED_SERVERS_URL={self.base}/servers
SPEED_AUDIT_HTTP_PROBE_URLS={self.base}/large
SPEED_AUDIT_RU_URL={self.base}/large
SPEED_AUDIT_EU_URL={self.base}/missing
load_runtime_config
[[ "$REGION_ENABLED" == 0 ]]
SPEED_AUDIT_REGIONS=1
load_runtime_config
command_exists() {{ if [[ "$1" == timeout ]]; then return 0; fi; command -v "$1" >/dev/null; }}
run_best_network_test
[[ "$REGION_WARN" == 1 && "$NETWORK_TEST_LIMITED" == 1 && -z "$NETWORK_TEST_UPLOAD" && "${{#NETWORK_SAMPLES[@]}}" == 3 ]]
print_path_checks''', bounded_stub=True)
        self.assertIn('Россия (', out)
        self.assertIn('Европа: нет данных', out)

    def test_quick_mode_and_separate_network_budget(self):
        self.bash('''CONFIG_FILE=/nonexistent
parse_options --quick
load_runtime_config
[[ "$NETWORK_SAMPLE_TARGET" == 1 && "$NETWORK_BUDGET" == 45 && "$NETWORK_DURATION" == 3 ]]
parse_options --extended --net-timeout=60
load_runtime_config
[[ "$NETWORK_SAMPLE_TARGET" == 3 && "$NETWORK_BUDGET" == 60 && "$NETWORK_DURATION" == 8 ]]
if parse_options --net-timeout=xyz; then exit 9; fi''')

    def test_history_is_local_bounded_and_comparable(self):
        out = self.bash('''flock() { :; }
SPEED_AUDIT_HISTORY_DIR="$PWD/data"
for rate in 100 100 100 100 100 100 100 100 100 100 70; do
  reset_network_result
  record_network_sample LibreSpeed private.invalid "$rate" 80 10 1 ""
  record_history >/dev/null
done
reset_network_result
record_network_sample LibreSpeed different.invalid 30 20 95 5 ""
record_history >/dev/null
cat data/history.json''')
        rows = json.loads(out)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[-2]['decline'], ['загрузка'])
        self.assertEqual(rows[-1]['decline'], [])
        self.assertNotIn('.invalid', out)
        self.assertEqual((self.path / 'data/history.json').stat().st_mode & 0o077, 0)

    def test_node_checks_are_read_only_and_panel_is_opt_in(self):
        out = self.bash('''timeout() { shift 3; "$@"; }
docker() { case "$1" in info) echo 1;; inspect) echo 'running healthy';; *) return 9;; esac; }
curl() { echo x >> calls; printf 200; }
check_node
[[ "$NODE_WARN" == 0 && ! -f calls ]]
SPEED_AUDIT_PANEL_URL=https://example.invalid/health
check_node
[[ -f calls && "$NODE_WARN" == 0 ]]
echo "$PANEL_STATUS"
curl() { printf 503; }
check_node
[[ "$NODE_WARN" == 1 ]]
echo "$PANEL_STATUS"''')
        self.assertNotIn('example.invalid', out)
        self.assertIn('200', out)
        self.assertIn('503', out)

    def test_partial_config_update_preserves_every_other_setting(self):
        config = self.path / 'config'
        data = "# comment\nCUSTOM_SETTING=keep\nSPEED_AUDIT_LIBRESPEED_SERVER_IDS=3,7\nSPEED_AUDIT_LIBRESPEED_IP_VERSION=6\nSPEED_AUDIT_HTTP_PROBE_URLS='http://one.invalid http://two.invalid'\n"
        config.write_text(data + 'SPEED_AUDIT_NET_SAMPLES=3\n')
        self.bash('CONFIG_FILE=$PWD/config; parse_args --samples=4; write_runtime_config', source=INSTALLER)
        self.assertEqual(config.read_text(), data + 'SPEED_AUDIT_NET_SAMPLES=4\n')

    def test_sha_mismatch_stops_before_extraction(self):
        self.bash('''stage="$PWD"
cli_ready() { return 1; }
librespeed_asset_name() { echo linux_arm64; }
curl() { printf corrupt > "${!#}"; }
tar() { touch extracted; }
if prepare_librespeed; then exit 9; fi
[[ ! -f extracted ]]
for arch in linux_amd64 linux_386 linux_armv7 linux_arm64; do
  [[ "$(librespeed_sha256 "$arch")" =~ ^[0-9a-f]{64}$ ]]
done''', source=INSTALLER)

    def test_installer_rollback_and_success(self):
        for failure in ('packages', 'health', 'none'):
            with self.subTest(failure=failure):
                target = self.path / 'audit'
                config = self.path / 'config'
                cli = self.path / 'cli'
                link = self.path / 'link'
                if link.is_symlink():
                    link.unlink()
                link.symlink_to('audit')
                target.write_text('old audit')
                cli.write_text('old cli')
                config.write_text('KEEP=42\nSPEED_AUDIT_NET_SAMPLES=2\n')
                body = f'''INSTALL_DIR="$PWD"
CONFIG_DIR="$PWD"
AUDIT_TARGET="$PWD/audit"
CONFIG_FILE="$PWD/config"
BIN_TARGET="$PWD/link"
CLI_TARGET="$PWD/cli"
SPEED_AUDIT_LOCAL_SCRIPT_SOURCE={shlex.quote(str(AUDIT))}
parse_args --force-install --samples=4
flock() {{ :; }}
ensure_runtime_packages() {{ [[ {failure} != packages ]]; }}
prepare_librespeed() {{ printf new > "$stage/librespeed-cli"; }}
runtime_ready() {{ [[ {failure} != health && -x "$BIN_TARGET" ]]; }}
install_transaction'''
                self.bash(body, source=INSTALLER, expected=0 if failure == 'none' else 1)
                if failure == 'none':
                    self.assertEqual(target.read_bytes(), AUDIT.read_bytes())
                    self.assertEqual(config.read_text(), 'KEEP=42\nSPEED_AUDIT_NET_SAMPLES=4\n')
                    self.assertEqual(cli.read_text(), 'new')
                else:
                    self.assertEqual(target.read_text(), 'old audit')
                    self.assertEqual(cli.read_text(), 'old cli')
                    self.assertEqual(config.read_text(), 'KEEP=42\nSPEED_AUDIT_NET_SAMPLES=2\n')
                    self.assertEqual(os.readlink(link), 'audit')
                self.assertFalse(list(self.path.glob('.speed-audit.*')))

    def test_end_to_end_linux_fixture(self):
        # Real report and installer options. Redirect Linux paths to disposable
        # files and replace only OS probes and external commands.
        proc = self.path / 'proc'
        (proc / 'net').mkdir(parents=True)
        for name, value in {
            'cpuinfo': 'model name: fixture',
            'loadavg': '0.1 0.1 0.1 1/100 1',
            'stat': 'cpu 10 0 0 80 0 0 0 10 0 0',
            'uptime': '100.0 0',
            'net/dev': 'test0: 100 0 0 0 0 0 0 0 200 0 0 0 0 0 0 0',
        }.items():
            (proc / name).write_text(value + '\n')
        (self.path / 'os-release').write_text('NAME=Fixture\nVERSION_ID=1\n')
        script = self.path / 'test-audit'
        script.write_text(AUDIT.read_text().replace('/proc/', './proc/').replace('/etc/os-release', './os-release'))
        body = r'''CONFIG_FILE=/nonexistent
SPEED_AUDIT_INTERFACE=test0
SPEED_AUDIT_SKIP_MENU=1
SPEED_AUDIT_HISTORY=0
SPEED_AUDIT_REGIONS=0
hostname() { echo fixture; }
uptime() { echo 'up 2 days'; }
du() { echo 1; }
nproc() { echo 4; }
free() { echo 'Mem: 4096 512 3584 0 0 3584'; }
df() { printf 'header\nroot 9000 900 8100 10%% /\n'; }
sleep() {
  echo 'cpu 30 0 0 150 0 0 0 20 0 0' > proc/stat
  echo '101.0 0' > proc/uptime
  echo 'test0: 1000100 0 0 0 0 0 0 0 500200 0 0 0 0 0 0 0' > proc/net/dev
}
check_node() { DOCKER_STATUS=ok; NODE_STATUS=running; PANEL_STATUS=off; }
run_best_network_test() {
  reset_network_result
  for i in 1 2 3; do record_network_sample LibreSpeed Fixture 200 100 35 1 ""; done
  ICMP_LINES=(test)
}
disk_probe() { echo 'disk fixture'; }
main --extended
'''
        out = self.bash(body, source=script)
        self.assertIn('CPU Steal: 10.0%', out)
        self.assertIn('приём 8.00 Мбит/с, передача 4.00 Мбит/с', out)
        self.assertIn('Скорость диска: disk fixture', out)
        self.assertNotIn('VPN: Все в порядке', out)
        self.assertIn('VPN: требуется проверка', out)

    def test_disk_rate_and_skip_when_low_space(self):
        self.bash('''[[ "$(disk_rate 1000000000 1500000000)" == 64.0 ]]
stat() { echo ext4; }
df() { printf 'header\\na 100 90 10\\n'; }
dd() { touch unexpected; }
if disk_probe; then exit 9; fi
[[ ! -e unexpected ]]''')

    def test_network_budget_expires_before_region_request(self):
        self.bash('''NETWORK_DEADLINE=$SECONDS
http_download() { touch unexpected; }
regional_probe EU https://example.invalid/large
[[ "$REGION_WARN" == 1 && ! -f unexpected ]]''')

    def test_no_accidental_public_endpoints(self):
        self.bash('''CONFIG_FILE=/nonexistent
SPEED_AUDIT_LIBRESPEED_SERVERS_URL=https://example.invalid/servers
load_runtime_config
[[ "$REGION_ENABLED" == 0 ]]
[[ "$(host_from_url 'https://[::1]:8000/test')" == ::1 ]]
[[ "$(host_from_url 'https://example.invalid:8000/test')" == example.invalid ]]''')

    def test_installer_passes_temporary_flags_to_runtime(self):
        target = self.path / 'test-audit'
        target.write_text('#!/bin/sh\nprintf "%s" "$*"\n')
        target.chmod(0o755)
        out = self.bash('''BIN_TARGET="$PWD/test-audit"
parse_args --quick --net-timeout=60
[[ "$CONFIG_UPDATE" == 0 ]]
run_check''', source=INSTALLER)
        self.assertEqual(out, '--quick --net-timeout=60')

    def test_blank_enter_exits_menu(self):
        master, slave = pty.openpty()
        process = subprocess.Popen(['bash', '-c', f'source {shlex.quote(str(AUDIT))}; show_action_menu 2 0.02 18 45 435'],
                                   stdin=slave, stdout=slave, stderr=slave, env=self.env)
        os.close(slave)
        data = b''
        try:
            deadline = time.monotonic() + 5
            while 'Введите номер действия:'.encode() not in data and time.monotonic() < deadline:
                if select.select([master], [], [], .2)[0]:
                    data += os.read(master, 65536)
            self.assertIn('Введите номер действия:'.encode(), data)
            os.write(master, b'\n')
            self.assertEqual(process.wait(timeout=3), 0)
            self.assertNotIn('Нужно ввести'.encode(), data)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)


if __name__ == '__main__':
    unittest.main(verbosity=2)
