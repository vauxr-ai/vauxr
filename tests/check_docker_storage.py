"""Verify the storage-init target against disposable volumes on the selected daemon."""

import argparse
import subprocess
from uuid import uuid4


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="image built with docker build --target storage-init")
    parser.add_argument("--context", help="Docker context (defaults to the current context)")
    args = parser.parse_args()
    docker = ["docker", "--context", args.context] if args.context else ["docker"]
    prefix = f"vauxr-storage-test-{uuid4().hex[:12]}"
    volumes = {path: f"{prefix}-{path.rsplit('/', 1)[1]}" for path in (
        "/config", "/data", "/data/recordings", "/data/firmware",
    )}

    def container(*command: str, user: str = "0:0", read_only: str | None = None) -> None:
        mounts = [
            flag for path, volume in volumes.items()
            for flag in ("-v", f"{volume}:{path}" + (":ro" if read_only == path else ""))
        ]
        subprocess.run([
            *docker, "run", "--rm", "--network", "none", "--user", user,
            *mounts, args.image, *command,
        ], check=True, text=True, stderr=subprocess.PIPE if read_only else None)

    created = []
    try:
        for volume in volumes.values():
            subprocess.run([*docker, "volume", "create", volume], check=True, stdout=subprocess.DEVNULL)
            created.append(volume)

        container()
        container("python", "-c", """
from pathlib import Path
for root in ('/config', '/data', '/data/recordings', '/data/firmware'):
    path = Path(root) / 'probe'
    path.write_text('persistent')
    assert path.read_text() == 'persistent'
""", user="100:101")
        print("PASS initialized storage roots are writable as UID 100:GID 101")

        container("python", "-c", """
from pathlib import Path
for name in ('existing', 'piper/model', 'whisper/model'):
    path = Path('/data') / name
    path.write_text('keep')
    path.chmod(0o640)
""")
        container()
        container("python", "-c", """
from pathlib import Path
for name in ('existing', 'piper/model', 'whisper/model'):
    path = Path('/data') / name
    assert path.read_text() == 'keep'
    stat = path.stat()
    assert (stat.st_uid, stat.st_gid, stat.st_mode & 0o777) == (0, 0, 0o640)
""")
        print("PASS repeated initialization preserves files, ownership, modes and speech caches")

        container("python", "-c", """
from pathlib import Path
path = Path('/config/config.json')
path.write_text('{}')
path.chmod(0o444)
""")
        container(read_only="/config")
        container("python", "-c", """
from pathlib import Path
path = Path('/config/config.json')
assert path.read_text() == '{}'
assert path.stat().st_mode & 0o777 == 0o444
""", user="100:101", read_only="/config")
        print("PASS provisioned read-only config is not modified")

        try:
            container(read_only="/data")
        except subprocess.CalledProcessError as exc:
            assert exc.returncode == 1 and "Read-only file system" in exc.stderr, exc.stderr
        else:
            raise AssertionError("storage initialization succeeded on read-only volumes")
        print("PASS read-only storage fails initialization")
    finally:
        if created:
            subprocess.run([*docker, "volume", "rm", *created], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
