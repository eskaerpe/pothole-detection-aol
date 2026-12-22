import getpass
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

def isolate():
    for name in list(os.environ):
        if name.startswith("POTHOLE_"):
            del os.environ[name]


def main():
    isolate()
    from run_p07_browser_qa import _new_listener, _serve, hash_password
    os.umask(0o077)
    root = Path(tempfile.mkdtemp(prefix="pothole-demo-", dir="/tmp"))
    storage = root / "private"
    storage.mkdir(mode=0o700)
    clip = root / "sample.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "testsrc=size=32x24:rate=1:duration=10", "-c:v", "libx264",
        "-threads", "1", "-pix_fmt", "yuv420p", str(clip)
    ], check=True, timeout=20)
    if os.isatty(0):
        password = getpass.getpass("Password admin lokal (minimal 12 karakter): ")
        if len(password.strip()) < 12:
            raise SystemExit("Password terlalu pendek")
    else:
        password = secrets.token_urlsafe(32)
    hashed = hash_password(password)
    with _new_listener() as sock:
        print(f"Simulasi P07 http://127.0.0.1:{sock.getsockname()[1]}  {clip}", flush=True)
        try:
            _serve(sock.detach(), str(root / "db.sqlite"), str(storage), hashed)
        except KeyboardInterrupt:
            print("Demo berhenti.")


if __name__ == "__main__":
    main()
