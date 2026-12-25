"""macOS support. Everything runs on any system except the classes marked darwin."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bridge'))
import approval_macos
import ble_transport
import desktop
import macos


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


installer = load('install_macos', 'tools/install-macos.py')
codex = load('codex_status', 'plugins/stackchan-codex/hooks/status.py')
antigravity = load('agy_status', 'plugins/stackchan-antigravity/scripts/status.py')


class ProcessTests(unittest.TestCase):
    BUNDLES = {
        '/Applications/ChatGPT.app': ('com.openai.codex', 'ChatGPT'),
        '/Applications/Codex.app': ('com.openai.codex', 'ChatGPT'),
        '/Users/me/ChatGPT.app': ('com.openai.chat', 'ChatGPT'),  # the older chat-only app
        '/Applications/Antigravity.app': ('com.google.antigravity', 'Antigravity'),
        '/Applications/Antigravity IDE.app': ('com.google.antigravity-ide', 'Electron'),
        '/Applications/DeepSeek Harness.app': ('org.example.desktop', 'DeepSeek Harness'),
    }

    def setUp(self):
        macos._source.cache_clear()

    def test_only_main_executables_of_known_apps(self):
        cases = {
            '/Applications/ChatGPT.app/Contents/MacOS/ChatGPT': 'codex',
            '/Applications/Codex.app/Contents/MacOS/ChatGPT': 'codex',
            '/Applications/Antigravity.app/Contents/MacOS/Antigravity': 'antigravity',
            '/Applications/Antigravity IDE.app/Contents/MacOS/Electron': 'antigravity',
            '/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness': 'dsh',
            '/Users/me/ChatGPT.app/Contents/MacOS/ChatGPT': None,
            '/Applications/ChatGPT.app/Contents/Resources/codex': None,
            '/Applications/ChatGPT.app/Contents/MacOS/helper': None,
            '/Applications/ChatGPT.app/Contents/Frameworks/ChatGPT Helper.app/Contents/MacOS/ChatGPT Helper': None,
            '/opt/homebrew/bin/codex': None,
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(macos.source_for(path, self.BUNDLES.__getitem__), expected)

    def test_running_groups_pids_and_survives_an_app_update(self):
        broken = []

        def read(app):
            if not broken:
                broken.append(app)
                raise FileNotFoundError(app)
            return self.BUNDLES[app]

        listing = lambda: [(7, '/Applications/ChatGPT.app/Contents/MacOS/ChatGPT'), (8, '/bin/zsh')]
        self.assertEqual(macos.running(listing, read), {})
        self.assertEqual(macos.running(listing, read), {'codex': [7]})

    @unittest.skipIf(os.name == 'nt', 'POSIX signals')
    def test_dsh_host_process_keeps_the_bridge(self):
        with subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE) as host:
            sources = desktop.with_owner(host.pid, lambda: {'codex'})
            self.assertEqual(sources(), {'codex', 'dsh'})
        self.assertEqual(sources(), {'codex'})


class SettingsTests(unittest.TestCase):
    def test_windows_port_becomes_auto(self):
        with patch('desktop.sys.platform', 'darwin'), patch.dict(os.environ, clear=True):
            for stored, expected in [({}, 'auto'), ({'comPort': 'COM3'}, 'auto'),
                                     ({'comPort': '/dev/cu.usbmodem101'}, '/dev/cu.usbmodem101')]:
                with patch('desktop._config', return_value=stored):
                    self.assertEqual(desktop.settings()[0], expected)
        with patch('desktop.sys.platform', 'win32'), patch.dict(os.environ, clear=True), \
                patch('desktop._config', return_value={}):
            self.assertEqual(desktop.settings(), ('COM3', 'serial', 47653))


class SerialTests(unittest.TestCase):
    def port(self, device, vid=0x303A):
        return SimpleNamespace(device=device, vid=vid)

    def test_port_is_never_guessed(self):
        robot, other = self.port('/dev/cu.usbmodem101'), self.port('/dev/cu.Bluetooth-Incoming-Port', None)
        self.assertEqual(macos.find_port(lambda: [other, robot]), robot.device)
        with self.assertRaisesRegex(OSError, 'not found'):
            macos.find_port(lambda: [other])
        with self.assertRaisesRegex(OSError, 'usbmodem101, /dev/cu.usbmodem2'):
            macos.find_port(lambda: [self.port('/dev/cu.usbmodem2'), robot])

    def test_opening_never_asserts_reset(self):
        lines = []

        class Serial:
            """The order used by pyserial's POSIX backend."""
            is_open = False
            _dtr = _rts = True

            def __init__(self, **_):
                pass

            def _line(self, name, value):
                setattr(self, name, value)
                if self.is_open:
                    lines.append((self._dtr if name == '_rts' else value, wire['rts'] if name == '_dtr' else value))
                    wire['dtr' if name == '_dtr' else 'rts'] = value

            dtr = property(lambda self: self._dtr, lambda self, value: self._line('_dtr', value))
            rts = property(lambda self: self._rts, lambda self, value: self._line('_rts', value))

            def open(self):
                self.is_open = True
                lines.append((True, True))  # the tty driver raises both
                self.dtr = self._dtr
                self.rts = self._rts

        wire = {'dtr': True, 'rts': True}
        usb = macos.open_serial(SimpleNamespace(Serial=Serial), '/dev/cu.usbmodem101')
        self.assertEqual(usb.port, '/dev/cu.usbmodem101')
        self.assertNotIn((False, True), lines)  # RTS alone resets the ESP32-S3
        self.assertEqual(lines[-1], (False, False))


class BluetoothTests(unittest.TestCase):
    IDENTIFIER = '0f1e2d3c-1111-2222-3333-444455556666'

    def test_macos_identifier(self):
        self.assertEqual(ble_transport.check_address(self.IDENTIFIER), self.IDENTIFIER.upper())
        with self.assertRaises(ValueError):
            ble_transport.check_address(self.IDENTIFIER + '0')

    @unittest.skipIf(sys.version_info < (3, 11), 'Bluetooth needs Python 3.11')
    def test_connects_only_to_the_configured_robot(self):
        writes = []
        rx = SimpleNamespace(properties=['write'])

        class Client:
            services = SimpleNamespace(get_service=lambda uuid: SimpleNamespace(get_characteristic=lambda _: rx))

            def __init__(self, device, timeout):
                self.device = device

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            async def write_gatt_char(self, target, frame, response):
                writes.append((self.device, target is rx, frame, response))

        class Scanner:
            @staticmethod
            async def find_device_by_address(address, timeout, service_uuids):
                assert service_uuids == [ble_transport.SERVICE]
                return 'robot' if address == self.IDENTIFIER else None

        async def talk(address):
            async with ble_transport.connect_macos(address) as send:
                await send(b'SC 2\n')

        with patch.dict(sys.modules, bleak=SimpleNamespace(BleakClient=Client, BleakScanner=Scanner)):
            asyncio.run(talk(self.IDENTIFIER))
            with self.assertRaises(OSError):
                asyncio.run(talk('another'))
        self.assertEqual(writes, [('robot', True, b'SC 2\n', True)])


class ApprovalTests(unittest.TestCase):
    def decide(self, *names, needs_input=False):
        choices = approval_macos.Choices()
        for name in names:
            choices.add(name)
        return choices.approval(needs_input)

    def test_same_decisions_as_the_windows_helper(self):
        self.assertFalse(self.decide('自动审批', '批准'))
        self.assertTrue(self.decide('自动审批', '批准', '拒绝'))
        self.assertFalse(self.decide('1. Yes', '3. No'))
        self.assertTrue(self.decide('1. Yes', '3. No', "2. Yes, and don't ask again"))
        self.assertFalse(self.decide('正在运行', '等待批准'))
        self.assertFalse(self.decide('运行中', needs_input=True))
        self.assertFalse(self.decide('运行中', '需要输入'))
        self.assertTrue(self.decide('运行中', '需要输入', needs_input=True))

    def test_traditional_chinese(self):
        self.assertTrue(self.decide('允許', '拒絕'))
        self.assertTrue(self.decide('一律允許', '不允許'))
        self.assertTrue(self.decide('1. 是', '2. 是，不再詢問', '3. 否，請告訴 Codex'))
        self.assertTrue(self.decide('需要輸入', needs_input=True))
        self.assertFalse(self.decide('不允許'))

    def tree(self, *children, role='AXGroup', title=None, enabled=True, **extra):
        return dict(AXRole=role, AXTitle=title, AXEnabled=enabled, AXChildren=list(children), **extra)

    def look(self, *windows, source='codex'):
        asked = set()

        def read(element, *names):
            asked.update(names)
            return [element.get(name) for name in names]

        app = {'AXWindows': list(windows)}
        found = approval_macos.prompt_in(app, read, source == 'antigravity', clock=lambda: 0)
        self.assertNotIn('AXValue', asked)  # conversation text
        return found

    def test_only_visible_enabled_controls_count(self):
        button = lambda title, **kw: self.tree(role='AXButton', title=title, **kw)
        window = self.tree(self.tree(button('Allow'), button('Deny')), role='AXWindow')
        self.assertTrue(self.look(window))
        self.assertFalse(self.look(dict(window, AXMinimized=True)))
        self.assertFalse(self.look(self.tree(button('Allow', enabled=False), button('Deny'))))
        # Words in a message are not controls, and two windows are not one prompt.
        self.assertFalse(self.look(self.tree(self.tree(role='AXStaticText', title='Allow'), button('Deny'))))
        self.assertFalse(self.look(self.tree(self.tree(title='Allow'), self.tree(title='Deny'))))
        self.assertFalse(self.look(self.tree(button('Allow')), self.tree(button('Deny'))))

    def test_needs_input_badge_is_antigravity_only(self):
        window = self.tree(self.tree(title='Needs input'))
        self.assertTrue(self.look(window, source='antigravity'))
        self.assertFalse(self.look(window))

    def test_walk_is_bounded(self):
        endless = self.tree()
        endless['AXChildren'].append(endless)
        self.assertFalse(self.look(endless))


class HookTests(unittest.TestCase):
    """Both hooks open the bridge app, but only for a running desktop app and an installed bridge."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.app = self.root / '.build' / 'StackChan Bridge.app'
        self.app.mkdir(parents=True)

    def launch(self, module, config, desktop_running=True):
        calls = []

        def run(command, **_):
            calls.append(command)
            return SimpleNamespace(returncode=0 if desktop_running or 'pgrep' not in command[0] else 1)

        with patch.object(module.subprocess, 'run', run), \
                patch.object(module.tempfile, 'gettempdir', return_value=str(self.root)):
            if module is codex:
                result = module.start_bridge(config, 47653)
            else:
                with patch.object(module, '_mac_config', return_value=config):
                    result = module._launch_mac_bridge(47653)
        for stamp in self.root.glob('*.ts'):
            stamp.unlink()
        return result, [command for command in calls if 'pgrep' not in command[0]]

    @unittest.skipIf(os.name == 'nt', 'POSIX only')
    def test_launch_conditions(self):
        good = {'workspacePath': str(self.root)}
        for module in (codex, antigravity):
            with self.subTest(module=module.__name__):
                result, opened = self.launch(module, good)
                self.assertTrue(result)
                self.assertEqual(opened, [['/usr/bin/open', '-g', '-j', str(self.app), '--args',
                                           '--bridge-port', '47653']])
                for config, running in [({}, True), ({'workspacePath': '.'}, True), (good, False),
                                        ({**good, 'autoStartBridge': False}, True)]:
                    self.assertEqual(self.launch(module, config, running), (False, []))


class InstallerTests(unittest.TestCase):
    def test_config_keeps_user_choices(self):
        before = {'transport': 'ble', 'bleAddress': 'x', 'comPort': 'COM7', 'autoStartBridge': False, 'other': 1}
        after = installer.merged_config(before)
        self.assertEqual({key: after[key] for key in ('transport', 'bleAddress', 'autoStartBridge', 'other')},
                         {'transport': 'ble', 'bleAddress': 'x', 'autoStartBridge': False, 'other': 1})
        self.assertEqual((after['comPort'], after['workspacePath']), ('auto', str(ROOT)))
        self.assertEqual(installer.merged_config({'comPort': '/dev/cu.usbmodem1'})['comPort'], '/dev/cu.usbmodem1')
        self.assertEqual(installer.merged_config(after), after)

    def test_antigravity_commands_are_absolute(self):
        target = Path('/Users/me/a b/stackchan-antigravity')
        hooks, servers = installer.antigravity_files(target)
        shipped = json.loads((ROOT / 'plugins/stackchan-antigravity/hooks.json').read_text(encoding='utf-8'))
        self.assertEqual(hooks['stackchan-status'].keys(), shipped['stackchan-status'].keys())
        commands = re.findall(r'"command": ("(?:[^"\\]|\\.)*")', json.dumps(hooks))
        self.assertEqual(len(commands), json.dumps(shipped).count('"command": "cmd.exe'))
        expected = [str(installer.PYTHON), '-I', '-B', str(target / 'scripts' / 'status.py')]
        self.assertTrue(all(shlex.split(json.loads(command)) == expected for command in commands))
        self.assertNotIn('cmd', json.dumps([hooks, servers]).replace('command', ''))

    def test_never_replaces_another_plugin(self):
        with tempfile.TemporaryDirectory() as name:
            target = Path(name) / 'plugin'
            target.mkdir()
            (target / 'plugin.json').write_text('{"name": "something-else"}', encoding='utf-8')
            with patch.object(installer, 'AGY_PLUGIN', target), self.assertRaises(SystemExit):
                installer.install_antigravity()
            self.assertTrue((target / 'plugin.json').is_file())
            (target / 'plugin.json').write_text('{"name": "stackchan-antigravity"}', encoding='utf-8')
            with patch.object(installer, 'AGY_PLUGIN', target):
                installer.install_antigravity()
            self.assertTrue((target / 'scripts' / 'launcher.py').is_file())
            self.assertFalse(list(target.rglob('*.cmd')))

    def test_dsh_copy_of_the_bridge_is_identical(self):
        for path in (ROOT / 'bridge').iterdir():
            if path.is_file():
                self.assertEqual(path.read_bytes(), (ROOT / 'dsh-plugin/bridge' / path.name).read_bytes(), path.name)

    @unittest.skipIf(os.name == 'nt' or not installer.shutil.which('clang'), 'needs clang')
    def test_launcher_passes_arguments_status_and_signals(self):
        with tempfile.TemporaryDirectory() as name:
            home = Path(name) / 'h "o" me é'
            (home / 'Library' / 'Logs').mkdir(parents=True)
            script = home / 'bridge.py'
            script.write_text('import sys, time\nprint(sys.argv[1:], flush=True)\n'
                              'time.sleep(20) if "wait" in sys.argv else sys.exit(7)\n', encoding='utf-8')
            launcher = home / 'launcher'
            subprocess.run(['clang', '-Wall', '-Werror', '-DPYTHON=' + installer.c_string(sys.executable),
                            '-DBRIDGE=' + installer.c_string(str(script)),
                            str(ROOT / 'tools/macos_launcher.c'), '-o', str(launcher)], check=True)
            env = dict(os.environ, HOME=str(home))
            log = home / 'Library' / 'Logs' / 'StackChanBridge.log'
            self.assertEqual(subprocess.run([launcher, '--owner-pid', '5'], env=env).returncode, 7)
            self.assertEqual(log.read_text(encoding='utf-8').strip(), "['--desktop', '--owner-pid', '5']")
            process = subprocess.Popen([launcher, 'wait'], env=env)
            for _ in range(200):
                if 'wait' in log.read_text(encoding='utf-8'):
                    break
                __import__('time').sleep(0.02)
            process.terminate()
            self.assertEqual(process.wait(5), 128 + 15)


@unittest.skipUnless(sys.platform == 'darwin', 'macOS only')
class DarwinTests(unittest.TestCase):
    def test_process_list(self):
        found = dict(macos.processes())
        self.assertIn(os.getpid(), found)
        self.assertTrue(all(path.startswith('/') for path in found.values()))
        self.assertIsInstance(macos.running_sources(), set)

    def test_reads_a_real_bundle(self):
        self.assertEqual(macos.bundle_info('/System/Applications/Calculator.app'),
                         ('com.apple.calculator', 'Calculator'))

    def test_accessibility_query_is_safe_without_permission(self):
        try:
            import ApplicationServices  # noqa: F401
        except ImportError:
            self.skipTest('optional dependency not installed')
        self.assertIn(approval_macos.visible('codex'), (True, False))

    def test_serial_enumeration(self):
        try:
            self.assertTrue(macos.find_port().startswith('/dev/cu.'))
        except OSError as error:
            self.assertIn('found', str(error))


if __name__ == '__main__':
    unittest.main()
