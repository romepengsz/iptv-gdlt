#!/usr/bin/env python3
"""Package the iptv-gdlt Docker project into a self-contained .tar.gz archive.

Modes:
  - Default (local self-use): includes local config.json & authinfo_store.json if present
    -> dist/iptv-gdlt-docker.tar.gz
  - --public (sanitized for GitHub Releases): strictly excludes config.json & authinfo_store.json
    -> dist/iptv-gdlt-docker-public_<version>.tar.gz
"""

import argparse
import io
import os
import tarfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DIST_DIR = os.path.join(BASE_DIR, "dist")

PUBLIC_FILES = [
    "Dockerfile",
    "docker-compose.yml",
    "deploy_armbian.sh",
    "ikuai_client.py",
    "iptv_core.py",
    "server.py",
    "hls.min.js",
    "config.example.json",
    "fallback_sources.json",
    "README.md",
]

PRIVATE_EXTRA_FILES = [
    "config.json",
    "authinfo_store.json",
]


def build_archive(public: bool = False, version: str = "", out_dir: str = DIST_DIR) -> str:
    os.makedirs(out_dir, exist_ok=True)
    files_to_pack = list(PUBLIC_FILES)
    if not public:
        for fn in PRIVATE_EXTRA_FILES:
            if os.path.exists(os.path.join(BASE_DIR, fn)):
                files_to_pack.append(fn)

    if public:
        suffix = f"_{version.lstrip('v')}" if version else ""
        archive_path = os.path.join(out_dir, f"iptv-gdlt-docker-public{suffix}.tar.gz")
    else:
        archive_path = os.path.join(out_dir, "iptv-gdlt-docker.tar.gz")

    with tarfile.open(archive_path, "w:gz") as tf:
        for fname in files_to_pack:
            if public and fname in PRIVATE_EXTRA_FILES:
                raise RuntimeError(f"Refusing to pack private file in public mode: {fname}")
            fpath = os.path.join(BASE_DIR, fname)
            if not os.path.exists(fpath):
                raise FileNotFoundError(f"Missing required file: {fpath}")
            arcname = f"iptv-gdlt/{fname}"
            if fname.endswith(".sh"):
                raw = open(fpath, "rb").read().replace(b"\r\n", b"\n")
                info = tarfile.TarInfo(name=arcname)
                info.size = len(raw)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(raw))
            else:
                tf.add(fpath, arcname=arcname)

    size = os.path.getsize(archive_path)
    mode_label = "PUBLIC (sanitized)" if public else "LOCAL (private)"
    print(f"Packaged {len(files_to_pack)} files [{mode_label}] -> {archive_path} ({size:,} bytes)")
    return archive_path


def main():
    ap = argparse.ArgumentParser(description="Package iptv-gdlt Docker project into tar.gz")
    ap.add_argument("--public", action="store_true", help="Build sanitized public package without config.json/authinfo_store.json")
    ap.add_argument("--version", default="", help="Optional version tag for public archive filename")
    ap.add_argument("--out-dir", default=DIST_DIR, help=f"Output directory (default: {DIST_DIR})")
    args = ap.parse_args()
    build_archive(public=args.public, version=args.version, out_dir=args.out_dir)


if __name__ == "__main__":
    main()
