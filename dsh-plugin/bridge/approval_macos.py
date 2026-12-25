"""Detect a visible approval prompt in Codex or Antigravity through the macOS Accessibility API.

The counterpart of tools/codex_approval.cpp: it reads the names of visible controls, never
presses one, and never requests the text of a conversation (AXValue). Requires the user to
allow "StackChan Bridge" under System Settings > Privacy & Security > Accessibility.
"""
import time

BUTTONS = {'AXButton', 'AXRadioButton'}
GROUPS = {'AXGroup'}  # Chromium exposes list items as groups
OPAQUE = {'AXStaticText', 'AXImage', 'AXTextArea', 'AXTextField', 'AXScrollBar'}
MAX_ELEMENTS = 6000
BUDGET = 0.25

ALLOW = ('批准', '核准', '允许', '允許', '始终允许', '始終允許', '一律允許', '继续运行', '繼續執行',
         'approve', 'allow ', 'always allow', 'accept', 'run ')
DENY = ('拒绝', '拒絕', '不允许', '不允許', 'deny', 'reject', 'decline')
REMEMBER = ('不再询问', '不再詢問', '不再提示', "don't ask again", 'don’t ask again')
NEEDS_INPUT = {'需要输入', '需要輸入', '等待输入', '等待輸入', 'needs input', 'input needed',
               'waiting for input', 'waiting for approval'}


class Choices:
    def __init__(self):
        self.allow = self.deny = self.yes = self.no = self.remember = self.needs_input = False

    def add(self, name, button=True):
        # Options may be numbered, e.g. "1. Yes".
        name = name.casefold().lstrip(' \r\n\t0123456789.)、')
        self.needs_input |= name.strip() in NEEDS_INPUT
        if not name or not button:
            return
        self.allow |= name.startswith(ALLOW) or name in ('allow', 'run')
        self.deny |= name.startswith(DENY)
        self.yes |= name in ('是', 'yes') or name.startswith(('是，', 'yes,'))
        self.no |= name in ('否', 'no') or name.startswith(('否，', '不，', 'no,'))
        self.remember |= any(text in name for text in REMEMBER)

    def approval(self, accept_needs_input=False):
        return (self.allow and self.deny) or (self.yes and self.no and self.remember) or (
            accept_needs_input and self.needs_input)


def _items(value):
    try:
        return list(value)
    except TypeError:
        return []  # missing attributes arrive as an AXValue error object


def prompt_in(app, read, accept_needs_input, clock=time.monotonic):
    """Walk the visible windows, last child first: prompts sit at the end of a conversation."""
    deadline = clock() + BUDGET
    for window in _items(read(app, 'AXWindows')[0]):
        if read(window, 'AXMinimized')[0] is True:
            continue
        choices, stack, seen = Choices(), [window], 0
        while stack and seen < MAX_ELEMENTS and clock() < deadline:
            element = stack.pop()
            seen += 1
            role, enabled, title, label, children = read(
                element, 'AXRole', 'AXEnabled', 'AXTitle', 'AXDescription', 'AXChildren')
            if role in OPAQUE:
                continue
            if (role in BUTTONS and enabled is not False) or role in GROUPS:
                for name in (title, label):
                    if isinstance(name, str) and 0 < len(name) <= 512:
                        choices.add(name, role in BUTTONS)
                if choices.approval(accept_needs_input):
                    return True
            stack.extend(_items(children))
    return False


_enabled = set()


def visible(source):
    import ApplicationServices as ax
    import objc
    from macos import running
    if not ax.AXIsProcessTrusted():
        return False

    def read(element, *names):
        error, values = ax.AXUIElementCopyMultipleAttributeValues(element, names, 0, None)
        values = _items(values) if error == 0 else []
        return values if len(values) == len(names) else [None] * len(names)

    with objc.autorelease_pool():
        ax.AXUIElementSetMessagingTimeout(ax.AXUIElementCreateSystemWide(), 0.2)
        for pid in running().get(source, ()):
            app = ax.AXUIElementCreateApplication(pid)
            if pid not in _enabled:
                # Electron builds its accessibility tree only on request.
                ax.AXUIElementSetAttributeValue(app, 'AXManualAccessibility', True)
                _enabled.add(pid)
            if prompt_in(app, read, source == 'antigravity'):
                return True
    return False


def request_permission():
    """Show the system prompt once. The bridge itself only checks, so it never nags."""
    import ApplicationServices as ax
    return bool(ax.AXIsProcessTrustedWithOptions({ax.kAXTrustedCheckOptionPrompt: True}))
