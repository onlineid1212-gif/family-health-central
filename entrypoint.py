"""Container entrypoint: fix data-volume ownership, drop to non-root.

ZimaOS bind-mounts ./data, which may be root-owned from older images
that ran as root. Starting briefly as root lets us chown the data dir
once, then we permanently drop to the unprivileged `fhc` user before
exec'ing gunicorn. If the container is started already non-root
(--user), we skip chown/drop and just exec; the data dir must then be
writable by that user.
"""
import os
import pwd
import sys

DATA_DIR = os.environ.get("DATA_DIR", "/app/data")
APP_USER = "fhc"


def main():
    cmd = sys.argv[1:]
    if not cmd:
        cmd = ["gunicorn", "--workers", "1", "--threads", "8",
               "--timeout", "120", "--bind", "0.0.0.0:8090", "app:app"]
    if os.geteuid() == 0:
        try:
            pw = pwd.getpwnam(APP_USER)
        except KeyError:
            pw = None
        if pw is not None:
            os.makedirs(DATA_DIR, exist_ok=True)
            # Chown only what is not already owned by fhc (fast on
            # restart, complete on first upgrade from root-run image).
            for root, dirs, files in os.walk(DATA_DIR):
                for name in dirs + files:
                    path = os.path.join(root, name)
                    try:
                        if os.lstat(path).st_uid != pw.pw_uid:
                            os.chown(path, pw.pw_uid, pw.pw_gid)
                    except OSError:
                        pass
            try:
                if os.stat(DATA_DIR).st_uid != pw.pw_uid:
                    os.chown(DATA_DIR, pw.pw_uid, pw.pw_gid)
            except OSError:
                pass
            os.setgroups([])
            os.setgid(pw.pw_gid)
            os.setuid(pw.pw_uid)
            os.environ["HOME"] = pw.pw_dir
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
