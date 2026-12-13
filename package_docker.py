"""Package the iptv-gdlt Docker project into a clean, self-contained .tar.gz archive."""

import os
import tarfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DIST_DIR = os.path.join(BASE_DIR, "dist")
ARCHIVE_PATH = os.path.join(DIST_DIR, "iptv-gdlt-docker.tar.gz")

FILES_TO_PACK = [
    "Dockerfile",
    "docker-compose.yml",
    "deploy_armbian.sh",
    "ikuai_client.py",
    "iptv_core.py",
    "server.py",
    "hls.min.js",
    "config.example.json",
    "config.json",
    "authinfo_store.json",
    "fallback_sources.json",
    "README.md",
]


def main():
    os.makedirs(DIST_DIR, exist_ok=True)
    with tarfile.open(ARCHIVE_PATH, "w:gz") as tf:
        for fname in FILES_TO_PACK:
            fpath = os.path.join(BASE_DIR, fname)
            if not os.path.exists(fpath):
                raise FileNotFoundError(f"Missing required file: {fpath}")
            arcname = f"iptv-gdlt/{fname}"
            if fname.endswith(".sh"):
                # Normalize line endings to LF and set executable bit for Linux/Armbian
                raw = open(fpath, "rb").read().replace(b"\r\n", b"\n")
                import io
                info = tarfile.TarInfo(name=arcname)
                info.size = len(raw)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(raw))
            else:
                tf.add(fpath, arcname=arcname)
    size = os.path.getsize(ARCHIVE_PATH)
    print(f"Packaged {len(FILES_TO_PACK)} files -> {ARCHIVE_PATH} ({size:,} bytes)")


if __name__ == "__main__":
    main()
