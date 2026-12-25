"""macOS counterparts of the Windows-only pieces: running desktop apps and the USB port."""
import ctypes
from functools import lru_cache
import os
import plistlib
import re

# The main executable of a candidate app. Nested helpers have their own bundle
# (…/Frameworks/ChatGPT Helper.app/…) and never match the names below.
BUNDLE = re.compile(r'(/.*/|/)((?:ChatGPT|Codex|Antigravity|Antigravity IDE|DeepSeek Harness)\.app)'
                    r'/Contents/MacOS/([^/]+)')
IDENTIFIERS = {
    'com.openai.codex': 'codex',             # ChatGPT.app since July 2026, formerly Codex.app
    'com.google.antigravity': 'antigravity',
    'com.google.antigravity-ide': 'antigravity',
    'com.deepseek.harness': 'dsh',
}
ESPRESSIF = 0x303A  # USB vendor ID of the ESP32-S3 built-in serial port


def bundle_info(app):
    with open(app + '/Contents/Info.plist', 'rb') as f:
        info = plistlib.load(f)
    return info.get('CFBundleIdentifier'), info.get('CFBundleExecutable')


@lru_cache(maxsize=64)
def _source(path, read):
    match = BUNDLE.fullmatch(path)
    if not match:
        return None
    parent, name, executable = match.groups()
    identifier, main = read(parent + name)
    if main and main != executable:
        return None  # a CLI helper inside the bundle does not own the bridge
    # Community desktop builds of DSH each use their own identifier.
    return IDENTIFIERS.get(identifier) or ('dsh' if name == 'DeepSeek Harness.app' else None)


def source_for(path, read=bundle_info):
    try:
        return _source(path, read)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None  # e.g. the app is being updated; not cached, so retried on the next poll


def processes():
    """(pid, executable path) for this user's processes, via libproc. Command lines are not read."""
    lib = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
    lib.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    uid_only, uid = 4, os.getuid()  # PROC_UID_ONLY
    size = lib.proc_listpids(uid_only, uid, None, 0)
    if size <= 0:
        raise OSError(ctypes.get_errno(), 'proc_listpids failed')
    pids = (ctypes.c_int * (size // ctypes.sizeof(ctypes.c_int) + 64))()
    size = lib.proc_listpids(uid_only, uid, pids, ctypes.sizeof(pids))
    if size <= 0:
        raise OSError(ctypes.get_errno(), 'proc_listpids failed')
    path = ctypes.create_string_buffer(4096)
    for pid in pids[:size // ctypes.sizeof(ctypes.c_int)]:
        if pid > 0 and lib.proc_pidpath(pid, path, ctypes.sizeof(path)) > 0:
            yield pid, os.fsdecode(path.value)


def running(listing=processes, read=bundle_info):
    apps = {}
    for pid, path in listing():
        source = source_for(path, read)
        if source:
            apps.setdefault(source, []).append(pid)
    return apps


def running_sources():
    return set(running())


def find_port(comports=None):
    """The one attached ESP32-S3. Its /dev name changes with the USB socket, so look it up each time."""
    if comports is None:
        from serial.tools.list_ports import comports
    ports = sorted(p.device for p in comports() if p.vid == ESPRESSIF and p.device.startswith('/dev/cu.'))
    if not ports:
        raise OSError('StackChan not found on USB')
    if len(ports) > 1:
        # Never write to someone's other ESP32 board by guessing.
        raise OSError('Several ESP32 devices found; set comPort to one of: ' + ', '.join(ports))
    return ports[0]


def open_serial(serial, port):
    usb = serial.Serial(baudrate=115200, timeout=0.2, write_timeout=0.5)
    usb.port = find_port() if port == 'auto' else port
    # Opening a POSIX tty raises both DTR and RTS, and pyserial then applies DTR before
    # RTS. Asking for both low would pass through RTS-only, which resets the ESP32-S3.
    # Keep DTR up until RTS is down.
    usb.dtr, usb.rts = True, False
    usb.open()
    usb.dtr = False
    return usb
