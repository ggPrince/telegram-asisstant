#!/usr/bin/env python3
"""
Lightweight background monitor for Ubuntu login, screen unlock, and failed password attempts.
Watches /var/log/auth.log (via adm group) and invokes telegram-security-alert.py asynchronously.
"""
import datetime
import os
import re
import subprocess
import sys
import threading
import time

AUTH_LOG = "/var/log/auth.log"
ALERT_SCRIPT = os.path.expanduser("~/.local/bin/telegram-security-alert.py")
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
LOGIN_STAMP = os.path.join(RUNTIME_DIR, "tg_security_login_sent")

FAILED_PATTERNS = [
    (re.compile(r"pam_unix\(gdm-password:auth\): authentication failure"), "GDM / Ekran qulfi (noto‘g‘ri parol)"),
    (re.compile(r"pam_unix\(sudo:auth\): authentication failure"), "Terminal sudo (noto‘g‘ri parol)"),
    (re.compile(r"sudo:.*incorrect password attempt"), "Terminal sudo (noto‘g‘ri parol)"),
    (re.compile(r"pam_unix\(polkit-1:auth\): authentication failure"), "Tizim ruxsati / Polkit (noto‘g‘ri parol)"),
    (re.compile(r"pam_unix\(su:auth\): authentication failure"), "Terminal su (noto‘g‘ri parol)"),
    (re.compile(r"Failed password for "), "SSH / Tizim kirish (noto‘g‘ri parol)"),
]

LOGIN_PATTERN = re.compile(r"pam_unix\(gdm-password:session\): session opened for user \b" + re.escape(os.environ.get("USER", "saranbet")) + r"\b")
UNLOCK_PATTERN = re.compile(r"gdm-password\]: gkr-pam: unlocked login keyring")

COOLDOWN_SECONDS = {
    "login": 20.0,
    "failed_password": 8.0,
    "unlock": 15.0,
}

_last_sent: dict[str, float] = {}
_last_login_mono: float = 0.0
_lock = threading.Lock()


def trigger_alert(event: str, detail: str = "", note: str = "") -> None:
    global _last_login_mono
    now = time.monotonic()
    with _lock:
        cd = COOLDOWN_SECONDS.get(event, 0.0)
        if cd > 0 and (now - _last_sent.get(event, 0.0)) < cd:
            return
        _last_sent[event] = now
        if event == "login":
            _last_login_mono = now

    def _run() -> None:
        cmd = [sys.executable, ALERT_SCRIPT, "--event", event]
        if detail:
            cmd.extend(["--detail", detail])
        if note:
            cmd.extend(["--note", note])
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=65)
            out = (res.stdout or res.stderr).strip()
            print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {out}", flush=True)
        except Exception as e:
            print(f"Alert error ({event}): {e}", file=sys.stderr, flush=True)

    threading.Thread(target=_run, daemon=True).start()


def count_recent_prelogin_failures(window_seconds: int = 180) -> int:
    """Count GDM password failures in the last few minutes right before login."""
    if not os.path.isfile(AUTH_LOG):
        return 0
    now = datetime.datetime.now().astimezone()
    count = 0
    try:
        with open(AUTH_LOG, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()[-120:]
        for line in lines:
            if "pam_unix(gdm-password:auth): authentication failure" in line:
                ts_str = line.split(" ", 1)[0]
                try:
                    ts = datetime.datetime.fromisoformat(ts_str)
                    if 0 <= (now - ts).total_seconds() <= window_seconds:
                        count += 1
                except ValueError:
                    pass
    except OSError:
        pass
    return count


def had_recent_login(window_seconds: int = 120) -> bool:
    if not os.path.isfile(AUTH_LOG):
        return False
    now = datetime.datetime.now().astimezone()
    try:
        with open(AUTH_LOG, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()[-120:]
        for line in reversed(lines):
            if LOGIN_PATTERN.search(line):
                ts_str = line.split(" ", 1)[0]
                try:
                    ts = datetime.datetime.fromisoformat(ts_str)
                    return 0 <= (now - ts).total_seconds() <= window_seconds
                except ValueError:
                    pass
    except OSError:
        pass
    return False


def maybe_send_login_alert() -> None:
    if os.path.exists(LOGIN_STAMP):
        return
    if not had_recent_login():
        return
    try:
        with open(LOGIN_STAMP, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
    except OSError:
        pass
    pre_fails = count_recent_prelogin_failures()
    note = f"Kirishdan oldin {pre_fails} marta noto‘g‘ri parol terilgan!" if pre_fails > 0 else ""
    trigger_alert("login", detail="GNOME / GDM sessiya boshlandi", note=note)


def process_line(line: str) -> None:
    for pattern, source in FAILED_PATTERNS:
        if pattern.search(line):
            trigger_alert("failed_password", detail=source)
            return

    if LOGIN_PATTERN.search(line):
        pre_fails = count_recent_prelogin_failures()
        note = f"Kirishdan oldin {pre_fails} marta noto‘g‘ri parol terilgan!" if pre_fails > 0 else ""
        trigger_alert("login", detail="GNOME / GDM sessiya boshlandi", note=note)
        return

    if UNLOCK_PATTERN.search(line):
        # Ignore unlock keyring line immediately emitted right after desktop login
        if (time.monotonic() - _last_login_mono) > 15.0:
            trigger_alert("unlock", detail="GNOME ekran qulfi ochildi")


def follow_auth_log() -> None:
    maybe_send_login_alert()

    while not os.path.isfile(AUTH_LOG):
        time.sleep(2)

    fp = open(AUTH_LOG, "r", encoding="utf-8", errors="ignore")
    fp.seek(0, os.SEEK_END)
    cur_inode = os.fstat(fp.fileno()).st_ino
    print("Monitoring /var/log/auth.log for login/unlock/failed-password events...", flush=True)

    try:
        while True:
            line = fp.readline()
            if line:
                process_line(line)
                continue

            time.sleep(0.5)
            try:
                st = os.stat(AUTH_LOG)
                if st.st_ino != cur_inode or st.st_size < fp.tell():
                    fp.close()
                    fp = open(AUTH_LOG, "r", encoding="utf-8", errors="ignore")
                    cur_inode = st.st_ino
            except OSError:
                time.sleep(1)
    finally:
        fp.close()


if __name__ == "__main__":
    follow_auth_log()
