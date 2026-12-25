"""Local, advisory Codex hook. Never forward the original payload or tool names."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

PHASES = {
    'UserPromptSubmit': 'thinking', 'PreModelRequest': 'thinking',
    'PermissionRequest': 'waiting', 'PostToolUse': 'thinking',
    'PreCompact': 'thinking', 'PostCompact': 'thinking',
    'Stop': 'done', 'Interrupt': 'idle', 'SessionEnd': 'idle',
}


# Classify command positions, not arbitrary substrings in prompts or filenames.
# This is a display heuristic, not a shell parser. Never run or send the command.
COMMANDS = {
    'coding': {'apply_patch', 'set-content', 'add-content', 'out-file', 'new-item',
               'copy-item', 'move-item', 'rename-item', 'mkdir', 'touch', 'tee'},
    'searching': {'rg', 'grep', 'find', 'findstr', 'select-string', 'fd', 'sls'},
    'reading': {'cat', 'ls', 'dir', 'head', 'tail', 'type', 'get-content', 'get-childitem',
                'get-item', 'get-filehash', 'get-command', 'get-location', 'get-process',
                'get-ciminstance', 'test-path', 'resolve-path', 'gc', 'gci', 'pwd', 'tree'},
}
SHELLS = {'bash', 'shell', 'shell_command', 'exec_command', 'powershell', 'pwsh', 'terminal'}


def command_detail(args):
    if isinstance(args, dict):
        cmd = args.get('command') or args.get('cmd')
    else:
        cmd = args
    if isinstance(cmd, list):
        cmd = ' '.join(x for x in cmd if isinstance(x, str))
    if not isinstance(cmd, str):
        return 'running', ''
    cmd = cmd[:16384].casefold().strip()
    unwrapped = re.sub(r'^.*?\b(?:pwsh|powershell|bash|sh|cmd)(?:\.exe)?["\']?\s+(?:-\w+\s+)*?(?:-command|-c|-lc|/c)\s+', '', cmd)
    if cmd != unwrapped and len(unwrapped) > 1 and unwrapped[0] in (chr(34), chr(39)) and unwrapped[-1] == unwrapped[0]:
        unwrapped = unwrapped[1:-1]
    cmd = unwrapped
    # Do not match separators inside ordinary quoted strings.
    cmd = re.sub(r"\"[^\"\n]*\"|'[^'\n]*'", ' VALUE ', cmd)
    phases = set()
    detail = ''
    for part in re.split(r'[;\n|&{}]', cmd):
        part = re.sub(r'^\s*\$[\w:]+\s*=\s*', '', part).strip()
        words = part.split(None, 2)
        if not words:
            continue
        name = re.split(r'[/\\]', words[0])[-1].removesuffix('.exe')
        if re.search(r'\.(write_text|write_bytes)\s*\(', part):
            phases.add('coding')
        if name in ('pytest', 'ctest') or re.match(
                r'^(?:python[\d.]* (?:-m (?:pytest|unittest))|node --test|(?:npm|pnpm|yarn|cargo|go|dotnet) (?:run )?test)(?:\s|$)', part):
            phases.add('running')
            detail = 'TESTING'
        elif name == 'make' or re.match(r'^(?:cmake --build|(?:npm|pnpm|yarn|cargo|go|dotnet) (?:run )?build)(?:\s|$)', part):
            phases.add('running')
            detail = 'BUILDING'
        if name == 'git' and len(words) > 1:
            if words[1] in ('status', 'show', 'log', 'diff', 'ls-files', 'branch'):
                phases.add('reading')
            elif words[1] == 'grep':
                phases.add('searching')
        for phase, names in COMMANDS.items():
            if name in names:
                phases.add(phase)
        if name in ('pytest', 'ctest', 'npm', 'pnpm', 'cargo', 'node', 'dotnet', 'go', 'make', 'cmake') or name.startswith('python'):
            phases.add('running')
    phase = next((phase for phase in ('coding', 'running', 'searching', 'reading') if phase in phases), 'running')
    return phase, detail if phase == 'running' else ''


def tool_detail(name, args):
    name = name.casefold() if isinstance(name, str) else ''
    short = name.split('__')[-1].split('.')[-1]
    if short in SHELLS:
        return command_detail(args)
    if short in ('request_user_input', 'ask_user_question', 'askuserquestion'):
        return 'other', ''
    if short in ('websearch', 'web_search', 'web_search_call', 'search_web', 'web_search_preview') or (
            name in ('web.run', 'mcp__web__run') and isinstance(args, dict) and args.get('search_query')):
        return 'searching', 'WEBSEARCHING'
    if short in ('webfetch', 'web_fetch', 'open_page') or name in ('web.run', 'mcp__web__run'):
        return 'reading', ''
    if short == 'update_plan':
        return 'thinking', 'PLANNING'
    if short == 'write_stdin':
        return 'running', ''
    if re.search(r'(?:^|_)(?:search|grep|glob|find|lookup)(?:_|$)', short):
        return 'searching', ''
    if short in ('edit', 'multiedit', 'write', 'applypatch', 'apply_patch', 'patch', 'notebookedit') or re.search(
            r'(?:^|_)(?:edit|write|create|save|replace|patch|update)_(?:file|text|code|lines)(?:_|$)', short):
        return 'coding', ''
    if re.search(r'(?:^|_)(?:read|list|inspect|view|open|get_file|snapshot)(?:_|$)', short):
        return 'reading', ''
    if re.search(r'(?:^|_)(?:run|exec|test|terminal|repl)(?:_|$)', short):
        return 'running', ''
    return 'other', ''


def tool_phase(name, args):
    return tool_detail(name, args)[0]


def decode(payload):
    if not isinstance(payload, dict):
        return None
    event, session = payload.get('hook_event_name'), payload.get('session_id')
    if not isinstance(session, str) or not session or not isinstance(event, str):
        return None
    label = 'COMPACTING' if event == 'PreCompact' else ''
    if event == 'PreToolUse':
        state, label = tool_detail(payload.get('tool_name'), payload.get('tool_input'))
    elif event == 'PostModelRequest' and payload.get('status') == 'failed':
        state = 'error'
    elif event in PHASES:
        state = PHASES[event]
    else:
        return None
    result = {'source': 'codex', 'session': hashlib.sha256(session.encode()).hexdigest(), 'state': state}
    if label:
        result['label'] = label
    return result


def mac_config():
    """Shared settings. macOS apps do not see shell variables, so the port is read here too."""
    try:
        data = json.loads((Path.home() / '.dsh' / 'stackchan-status.json').read_text(encoding='utf-8-sig'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def start_bridge(config, port):
    """macOS has no app-launch event for a scheduled task, so the first hook opens the bridge."""
    app = Path(str(config.get('workspacePath') or '')) / '.build' / 'StackChan Bridge.app'
    if config.get('autoStartBridge') is False or not app.is_absolute() or not app.is_dir():
        return False
    stamp = Path(tempfile.gettempdir()) / f'stackchan-codex-launch-{port}.ts'
    try:
        if time.time() - stamp.stat().st_mtime < 3:
            return False
    except OSError:
        pass
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.6)
    try:
        stamp.touch()
        # The bridge stays only while a desktop app runs; do not open it for a CLI-only session.
        desktop = r'/(ChatGPT|Codex)\.app/Contents/MacOS/'
        # -a: by default pgrep leaves out its own ancestors, and the app is usually one of them.
        if subprocess.run(['/usr/bin/pgrep', '-a', '-U', str(os.getuid()), '-f', desktop], **quiet).returncode:
            return False
        subprocess.run(['/usr/bin/open', '-g', '-j', str(app), '--args', '--bridge-port', str(port)], **quiet)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def post(event, port):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=0.3)
    try:
        connection.request('POST', '/event', json.dumps(event), {'Content-Type': 'application/json'})
        connection.getresponse().close()
    finally:
        connection.close()


def send(event):
    if not event:
        return
    try:
        config = mac_config() if sys.platform == 'darwin' else {}
        port = int(os.environ.get('STACKCHAN_BRIDGE_PORT') or config.get('bridgePort') or 47653)
        try:
            post(event, port)
        except ConnectionRefusedError:
            if sys.platform != 'darwin' or event['state'] == 'idle' or not start_bridge(config, port):
                return
            for _ in range(3):
                time.sleep(0.2)
                try:
                    return post(event, port)
                except ConnectionRefusedError:
                    continue
    except (ValueError, TypeError, OverflowError, OSError, http.client.HTTPException, RecursionError):
        pass  # A missing bridge or malformed input must never affect a turn.


def main():
    try:
        send(decode(json.load(sys.stdin.buffer)))
    except (ValueError, OSError, RecursionError):
        pass
    print('{}')


if __name__ == '__main__':
    main()
