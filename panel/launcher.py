"""User-session startup supervisor. Never starts a Minecraft server itself."""
import msvcrt
from pathlib import Path
import subprocess
import sys
import time

base = Path(__file__).resolve().parent
with (base / 'launcher.lock').open('a+b') as lock:
    lock.seek(0)
    if not lock.read(1):
        lock.write(b'0')
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        sys.exit(0)
    while True:
        subprocess.run([sys.executable, str(base / 'panel.py')], cwd=base, creationflags=subprocess.CREATE_NO_WINDOW)
        time.sleep(15)
