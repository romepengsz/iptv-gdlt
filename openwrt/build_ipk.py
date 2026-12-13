#!/usr/bin/env python3
"""Build a standards-compliant OpenWrt / iStoreOS .ipk package (luci-app-iptv-gdlt)
using Python 3 stdlib only (no OpenWrt SDK required).

Output: dist/luci-app-iptv-gdlt_<version>_all.ipk
"""

import argparse
import gzip
import io
import os
import tarfile
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
PKG_SRC = os.path.join(SCRIPT_DIR, "luci-app-iptv-gdlt")
DIST_DIR = os.path.join(REPO_ROOT, "dist")

PKG_NAME = "luci-app-iptv-gdlt"
DEFAULT_VERSION = "1.0.0-1"

DEPENDS = (
    "luci-base, python3-light, python3-urllib, python3-openssl, "
    "python3-xml, python3-email, python3-codecs, python3-logging, ca-bundle"
)

POSTINST = """#!/bin/sh
[ -n "${IPKG_INSTROOT}" ] || {
\trm -f /tmp/luci-indexcache*
\trm -rf /tmp/luci-modulecache/
\t/etc/init.d/rpcd reload >/dev/null 2>&1 || true
\t/etc/init.d/iptv-gdlt enable >/dev/null 2>&1 || true
\t/etc/init.d/iptv-gdlt restart >/dev/null 2>&1 || true
}
exit 0
"""

PRERM = """#!/bin/sh
[ -n "${IPKG_INSTROOT}" ] || {
\t/etc/init.d/iptv-gdlt stop >/dev/null 2>&1 || true
\t/etc/init.d/iptv-gdlt disable >/dev/null 2>&1 || true
}
exit 0
"""

CONFFILES = "/etc/config/iptv-gdlt\n"


def _add_bytes(tf: tarfile.TarFile, arcname: str, data: bytes, mode: int, mtime: int):
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = mtime
    tf.addfile(info, io.BytesIO(data))


def _add_dir(tf: tarfile.TarFile, arcname: str, mtime: int):
    info = tarfile.TarInfo(name=arcname)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = mtime
    tf.addfile(info)


def _read_lf(path: str, normalize_lf: bool = True) -> bytes:
    with open(path, "rb") as f:
        raw = f.read()
    return raw.replace(b"\r\n", b"\n") if normalize_lf else raw


def _make_tar_gz(builder_fn) -> bytes:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        builder_fn(tf)
    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, mtime=0) as gz:
        gz.write(tar_buf.getvalue())
    return gz_buf.getvalue()


def build_ipk(version: str, out_dir: str) -> str:
    mtime = int(time.time())

    # (src_path, dst_path_inside_root, mode, normalize_lf)
    data_files = [
        (os.path.join(PKG_SRC, "root", "etc", "config", "iptv-gdlt"), "./etc/config/iptv-gdlt", 0o644, True),
        (os.path.join(PKG_SRC, "root", "etc", "init.d", "iptv-gdlt"), "./etc/init.d/iptv-gdlt", 0o755, True),
        (os.path.join(REPO_ROOT, "iptv_core.py"), "./usr/share/iptv-gdlt/iptv_core.py", 0o644, True),
        (os.path.join(REPO_ROOT, "server.py"), "./usr/share/iptv-gdlt/server.py", 0o644, True),
        (os.path.join(REPO_ROOT, "ikuai_client.py"), "./usr/share/iptv-gdlt/ikuai_client.py", 0o644, True),
        (os.path.join(REPO_ROOT, "hls.min.js"), "./usr/share/iptv-gdlt/hls.min.js", 0o644, False),
        (os.path.join(REPO_ROOT, "config.example.json"), "./usr/share/iptv-gdlt/config.example.json", 0o644, True),
        (os.path.join(REPO_ROOT, "fallback_sources.json"), "./usr/share/iptv-gdlt/fallback_sources.json", 0o644, True),
        (os.path.join(PKG_SRC, "root", "usr", "share", "iptv-gdlt", "sync_uci_config.py"), "./usr/share/iptv-gdlt/sync_uci_config.py", 0o755, True),
        (os.path.join(PKG_SRC, "root", "usr", "share", "luci", "menu.d", "luci-app-iptv-gdlt.json"), "./usr/share/luci/menu.d/luci-app-iptv-gdlt.json", 0o644, True),
        (os.path.join(PKG_SRC, "root", "usr", "share", "rpcd", "acl.d", "luci-app-iptv-gdlt.json"), "./usr/share/rpcd/acl.d/luci-app-iptv-gdlt.json", 0o644, True),
        (os.path.join(PKG_SRC, "htdocs", "luci-static", "resources", "view", "iptv-gdlt", "main.js"), "./www/luci-static/resources/view/iptv-gdlt/main.js", 0o644, True),
    ]

    data_dirs = [
        "./etc",
        "./etc/config",
        "./etc/init.d",
        "./usr",
        "./usr/share",
        "./usr/share/iptv-gdlt",
        "./usr/share/luci",
        "./usr/share/luci/menu.d",
        "./usr/share/rpcd",
        "./usr/share/rpcd/acl.d",
        "./www",
        "./www/luci-static",
        "./www/luci-static/resources",
        "./www/luci-static/resources/view",
        "./www/luci-static/resources/view/iptv-gdlt",
    ]

    installed_bytes = 0
    prepared = []
    for src, dst, mode, norm_lf in data_files:
        if not os.path.exists(src):
            raise FileNotFoundError(f"Missing source file: {src}")
        raw = _read_lf(src, normalize_lf=norm_lf)
        installed_bytes += len(raw)
        prepared.append((dst, raw, mode))

    data_tar_gz = _make_tar_gz(
        lambda tf: (
            [_add_dir(tf, d, mtime) for d in data_dirs],
            [_add_bytes(tf, dst, raw, mode, mtime) for dst, raw, mode in prepared],
        )
    )

    control_text = (
        f"Package: {PKG_NAME}\n"
        f"Version: {version}\n"
        f"Depends: {DEPENDS}\n"
        f"Section: luci\n"
        f"Architecture: all\n"
        f"Installed-Size: {installed_bytes}\n"
        f"Maintainer: romepengsz <https://github.com/romepengsz/iptv-gdlt>\n"
        f"Description: LuCI app for Shenzhen Unicom IPTV (ZTE B862AV3.1-U) with\n"
        f" ad-free HD fallback pool, built-in offline HLS web player, and fused\n"
        f" multi-day XMLTV/DIYP EPG server.\n"
    )

    control_tar_gz = _make_tar_gz(
        lambda tf: (
            _add_bytes(tf, "./control", control_text.encode("utf-8"), 0o644, mtime),
            _add_bytes(tf, "./conffiles", CONFFILES.encode("utf-8"), 0o644, mtime),
            _add_bytes(tf, "./postinst", POSTINST.encode("utf-8"), 0o755, mtime),
            _add_bytes(tf, "./prerm", PRERM.encode("utf-8"), 0o755, mtime),
        )
    )

    debian_binary = b"2.0\n"

    ipk_bytes = _make_tar_gz(
        lambda tf: (
            _add_bytes(tf, "./debian-binary", debian_binary, 0o644, mtime),
            _add_bytes(tf, "./control.tar.gz", control_tar_gz, 0o644, mtime),
            _add_bytes(tf, "./data.tar.gz", data_tar_gz, 0o644, mtime),
        )
    )

    os.makedirs(out_dir, exist_ok=True)
    ipk_name = f"{PKG_NAME}_{version}_all.ipk"
    out_path = os.path.join(out_dir, ipk_name)
    with open(out_path, "wb") as f:
        f.write(ipk_bytes)
    return out_path


def main():
    ap = argparse.ArgumentParser(description="Build OpenWrt/iStoreOS .ipk for luci-app-iptv-gdlt")
    ap.add_argument("--version", default=DEFAULT_VERSION, help=f"Package version (default: {DEFAULT_VERSION})")
    ap.add_argument("--out-dir", default=DIST_DIR, help=f"Output directory (default: {DIST_DIR})")
    args = ap.parse_args()
    out_path = build_ipk(args.version, args.out_dir)
    print(f"Built OpenWrt/iStoreOS IPK: {out_path} ({os.path.getsize(out_path):,} bytes)")


if __name__ == "__main__":
    main()
