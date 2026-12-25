#!/usr/bin/env python3
"""Set up the StackChan bridge on macOS. No administrator rights and no login item.

Creates .build/venv and ".build/StackChan Bridge.app" inside this checkout, and adds the
missing keys to ~/.dsh/stackchan-status.json. The Codex and DSH plugins are installed from
their own apps; see MACOS.md.
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / '.build'
VENV = BUILD / 'venv'
PYTHON = VENV / 'bin' / 'python3'
APP = BUILD / 'StackChan Bridge.app'
EXECUTABLE = 'StackChanBridge'  # pkill -x sees at most 16 characters
IDENTIFIER = 'local.stackchan.bridge'
CONFIG = Path.home() / '.dsh' / 'stackchan-status.json'
AGY_PLUGIN = Path.home() / '.gemini' / 'config' / 'plugins' / 'stackchan-antigravity'
INFO = {
    'CFBundleIdentifier': IDENTIFIER,
    'CFBundleName': 'StackChan Bridge',
    'CFBundleDisplayName': 'StackChan Bridge',
    'CFBundleExecutable': EXECUTABLE,
    'CFBundlePackageType': 'APPL',
    'CFBundleShortVersionString': '2026.12.25',
    'CFBundleVersion': '1',
    'LSMinimumSystemVersion': '12.0',
    'LSUIElement': True,
    'NSBluetoothAlwaysUsageDescription': 'Shows AI assistant activity on your StackChan robot.',
}


def run(*command):
    subprocess.run([str(part) for part in command], check=True)


def c_string(text):
    """A C string literal that is safe for any path."""
    return '"' + ''.join(f'\\{byte:03o}' for byte in os.fsencode(text)) + '"'


def make_venv(requirements):
    if not PYTHON.exists():
        print('Creating .build/venv …')
        run(sys.executable, '-m', 'venv', VENV)
    files = [item for name in requirements for item in ('-r', ROOT / 'bridge' / name)]
    run(PYTHON, '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', *files)


def build_app():
    source = ROOT / 'tools' / 'macos_launcher.c'
    stamp = json.dumps([source.read_text(encoding='utf-8'), INFO, str(PYTHON), str(ROOT)], sort_keys=True)
    saved = APP / 'Contents' / 'Resources' / 'build.json'
    if saved.is_file() and saved.read_text(encoding='utf-8') == stamp:
        return False  # a rebuild would invalidate the permissions the user has granted
    if not shutil.which('clang'):
        raise SystemExit('Install the Xcode command line tools first: xcode-select --install')
    stop_bridge()
    shutil.rmtree(APP, ignore_errors=True)
    (APP / 'Contents' / 'MacOS').mkdir(parents=True)
    saved.parent.mkdir()
    with (APP / 'Contents' / 'Info.plist').open('wb') as f:
        plistlib.dump(INFO, f)
    saved.write_text(stamp, encoding='utf-8')
    run('clang', '-O2', '-Wall', '-Werror', '-mmacosx-version-min=12.0',
        '-DPYTHON=' + c_string(str(PYTHON)), '-DBRIDGE=' + c_string(str(ROOT / 'bridge' / 'bridge.py')),
        source, '-o', APP / 'Contents' / 'MacOS' / EXECUTABLE)
    run('/usr/bin/codesign', '--force', '--sign', '-', APP)
    return True


def stop_bridge():
    subprocess.run(['/usr/bin/pkill', '-U', str(os.getuid()), '-x', EXECUTABLE], stderr=subprocess.DEVNULL)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.new')
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def merged_config(current):
    """Point at this checkout and fill gaps. Keep every other choice the user has made."""
    config = dict(current, workspacePath=str(ROOT), pythonPath=str(PYTHON))
    if str(config.get('comPort', 'COM')).upper().startswith('COM'):
        config['comPort'] = 'auto'
    config.setdefault('transport', 'serial')
    config.setdefault('bridgePort', 47653)
    config.setdefault('autoStartBridge', True)
    return config


def write_config():
    try:
        current = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        current = {}
    except ValueError:
        current = None
    if not isinstance(current, dict):
        raise SystemExit(f'{CONFIG} is not a JSON object. Fix or move it, then run this again.')
    config = merged_config(current)
    if config != current:
        if current:
            shutil.copy2(CONFIG, CONFIG.with_name(CONFIG.name + '.bak'))
        write_json(CONFIG, config)


def antigravity_files(target):
    """The shipped hooks with their Windows commands replaced by absolute macOS ones."""
    def command(script):
        return ' '.join(shlex.quote(part) for part in (str(PYTHON), '-I', '-B', str(target / 'scripts' / script)))

    def convert(value):
        if isinstance(value, dict):
            return {key: command('status.py') if key == 'command' else convert(item) for key, item in value.items()}
        return [convert(item) for item in value] if isinstance(value, list) else value

    source = ROOT / 'plugins' / 'stackchan-antigravity'
    hooks = convert(json.loads((source / 'hooks.json').read_text(encoding='utf-8')))
    servers = {'mcpServers': {'stackchan-antigravity-launcher': {
        'command': str(PYTHON), 'args': ['-I', '-B', str(target / 'scripts' / 'launcher.py')]}}}
    return hooks, servers


def is_our_plugin(path):
    try:
        return json.loads((path / 'plugin.json').read_text(encoding='utf-8')).get('name') == 'stackchan-antigravity'
    except (OSError, ValueError, AttributeError):
        return False


def remove_antigravity():
    if AGY_PLUGIN.is_symlink():
        raise SystemExit(f'{AGY_PLUGIN} is a link. Remove it yourself first.')
    if AGY_PLUGIN.exists():
        if not is_our_plugin(AGY_PLUGIN):
            raise SystemExit(f'{AGY_PLUGIN} is not this plugin; leaving it alone.')
        shutil.rmtree(AGY_PLUGIN)


def install_antigravity():
    remove_antigravity()
    shutil.copytree(ROOT / 'plugins' / 'stackchan-antigravity', AGY_PLUGIN,
                    ignore=shutil.ignore_patterns('*.cmd', '__pycache__', '.DS_Store'))
    hooks, servers = antigravity_files(AGY_PLUGIN)
    write_json(AGY_PLUGIN / 'hooks.json', hooks)
    write_json(AGY_PLUGIN / 'mcp_config.json', servers)


def uninstall():
    stop_bridge()
    remove_antigravity()
    shutil.rmtree(APP, ignore_errors=True)
    shutil.rmtree(VENV, ignore_errors=True)
    print(f'Removed the bridge app, its Python environment and the Antigravity plugin.\n'
          f'Kept: {CONFIG}\n'
          f'Remove the Codex and DSH plugins in those apps. To drop the permissions as well:\n'
          f'  tccutil reset Accessibility {IDENTIFIER}\n  tccutil reset BluetoothAlways {IDENTIFIER}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--ble', action='store_true', help='also install the Bluetooth dependency')
    parser.add_argument('--approvals', action='store_true',
                        help='also detect approval prompts (asks for the Accessibility permission)')
    parser.add_argument('--antigravity', action='store_true', help='also install the Antigravity plugin')
    parser.add_argument('--uninstall', action='store_true')
    args = parser.parse_args()
    if sys.platform != 'darwin':
        raise SystemExit('This installer is for macOS. On Windows follow README.md.')
    if args.uninstall:
        return uninstall()
    minimum = (3, 11) if args.ble or args.approvals else (3, 9)
    if sys.version_info < minimum:
        raise SystemExit(f'Python {minimum[0]}.{minimum[1]} or newer is required; this is {sys.version.split()[0]}.')

    requirements = ['requirements.txt']
    if args.ble:
        requirements.append('requirements-ble.txt')
    if args.approvals:
        requirements.append('requirements-macos-approval.txt')
    make_venv(requirements)
    rebuilt = build_app()
    write_config()
    if args.antigravity:
        install_antigravity()
    if args.approvals:
        run('/usr/bin/open', '-n', '-g', '-W', APP, '--args', '--request-accessibility')
        print('Allow "StackChan Bridge" under System Settings > Privacy & Security > Accessibility.'
              + (' The app was rebuilt, so switch an existing entry off and on again.' if rebuilt else ''))
    print('Ready. The bridge starts with Codex, Antigravity or DSH and stops when they quit.')
    print('Next: install the Codex or DSH plugin as described in MACOS.md.')


if __name__ == '__main__':
    main()
