"""Integration-only guards; no mutation of the standalone HM-SMR app."""
import os
from pathlib import Path


def legacy_worker_pid(proc_root='/proc'):
    try:
        entries = list(Path(proc_root).iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            args = (entry/'cmdline').read_bytes().split(b'\0')
        except OSError:
            continue
        for arg in args:
            path = arg.decode(errors='replace')
            if path.endswith('/server/server.py') and ('/zonemonitor/' in path or '/zone-monitor/' in path):
                return int(entry.name)
    return None
