#!/usr/bin/env python3
"""Build native OpenWrt / iStoreOS packages for luci-app-iptv-gdlt using Python 3 stdlib only:
  1. dist/luci-app-iptv-gdlt_<ver>-r1_noarch.apk   (OpenWrt 25+ / iStoreOS 25.12+ native APKv2)
  2. dist/luci-app-iptv-gdlt_<ver>-1_all.ipk       (OpenWrt 22-24 / classic iStoreOS opkg IPK)
  3. dist/luci-app-iptv-gdlt_<ver>-r1_all.run      (Universal self-extracting iStoreOS/OpenWrt installer
                                                    embedding BOTH .apk and .ipk for native package DB
                                                    registration + iStore offline-install record & uninstall)
"""

import argparse
import gzip
import hashlib
import io
import os
import tarfile
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
PKG_SRC = os.path.join(SCRIPT_DIR, "luci-app-iptv-gdlt")
DIST_DIR = os.path.join(REPO_ROOT, "dist")

PKG_NAME = "luci-app-iptv-gdlt"
DEFAULT_VERSION = "1.0.6"

DEPS_LIST = [
    "luci-base",
    "python3-light",
    "python3-urllib",
    "python3-openssl",
    "python3-xml",
    "python3-email",
    "python3-codecs",
    "python3-logging",
    "ca-bundle",
]

POSTINST_OPKG = """#!/bin/sh
[ -n "${IPKG_INSTROOT}" ] || {
\trm -f /tmp/luci-indexcache*
\trm -rf /tmp/luci-modulecache/
\t/etc/init.d/ucitrack reload >/dev/null 2>&1 || true
\t/etc/init.d/rpcd reload >/dev/null 2>&1 || true
\t/etc/init.d/iptv-gdlt enable >/dev/null 2>&1 || true
\t/etc/init.d/iptv-gdlt restart >/dev/null 2>&1 || true
}
exit 0
"""

PRERM_OPKG = """#!/bin/sh
[ -n "${IPKG_INSTROOT}" ] || {
\t/etc/init.d/iptv-gdlt stop >/dev/null 2>&1 || true
\t/etc/init.d/iptv-gdlt disable >/dev/null 2>&1 || true
}
exit 0
"""

POSTINST_APK = """#!/bin/sh
rm -f /tmp/luci-indexcache*
rm -rf /tmp/luci-modulecache/
/etc/init.d/ucitrack reload >/dev/null 2>&1 || true
/etc/init.d/rpcd reload >/dev/null 2>&1 || true
/etc/init.d/iptv-gdlt enable >/dev/null 2>&1 || true
/etc/init.d/iptv-gdlt restart >/dev/null 2>&1 || true
exit 0
"""

PRERM_APK = """#!/bin/sh
/etc/init.d/iptv-gdlt stop >/dev/null 2>&1 || true
/etc/init.d/iptv-gdlt disable >/dev/null 2>&1 || true
exit 0
"""

CONFFILES = "/etc/config/iptv-gdlt\n"

DATA_DIRS = [
    "etc",
    "etc/config",
    "etc/init.d",
    "usr",
    "usr/share",
    "usr/share/iptv-gdlt",
    "usr/share/luci",
    "usr/share/luci/menu.d",
    "usr/share/rpcd",
    "usr/share/rpcd/acl.d",
    "www",
    "www/luci-static",
    "www/luci-static/resources",
    "www/luci-static/resources/view",
    "www/luci-static/resources/view/iptv-gdlt",
]


def _collect_data_files() -> list[tuple[str, bytes, int]]:
    specs = [
        (os.path.join(PKG_SRC, "root", "etc", "config", "iptv-gdlt"), "etc/config/iptv-gdlt", 0o644, True),
        (os.path.join(PKG_SRC, "root", "etc", "init.d", "iptv-gdlt"), "etc/init.d/iptv-gdlt", 0o755, True),
        (os.path.join(REPO_ROOT, "iptv_core.py"), "usr/share/iptv-gdlt/iptv_core.py", 0o644, True),
        (os.path.join(REPO_ROOT, "server.py"), "usr/share/iptv-gdlt/server.py", 0o644, True),
        (os.path.join(REPO_ROOT, "ikuai_client.py"), "usr/share/iptv-gdlt/ikuai_client.py", 0o644, True),
        (os.path.join(REPO_ROOT, "hls.min.js"), "usr/share/iptv-gdlt/hls.min.js", 0o644, False),
        (os.path.join(REPO_ROOT, "config.example.json"), "usr/share/iptv-gdlt/config.example.json", 0o644, True),
        (os.path.join(REPO_ROOT, "fallback_sources.json"), "usr/share/iptv-gdlt/fallback_sources.json", 0o644, True),
        (os.path.join(PKG_SRC, "root", "usr", "share", "iptv-gdlt", "sync_uci_config.py"), "usr/share/iptv-gdlt/sync_uci_config.py", 0o755, True),
        (os.path.join(PKG_SRC, "root", "usr", "share", "luci", "menu.d", "luci-app-iptv-gdlt.json"), "usr/share/luci/menu.d/luci-app-iptv-gdlt.json", 0o644, True),
        (os.path.join(PKG_SRC, "root", "usr", "share", "rpcd", "acl.d", "luci-app-iptv-gdlt.json"), "usr/share/rpcd/acl.d/luci-app-iptv-gdlt.json", 0o644, True),
        (os.path.join(PKG_SRC, "htdocs", "luci-static", "resources", "view", "iptv-gdlt", "main.js"), "www/luci-static/resources/view/iptv-gdlt/main.js", 0o644, True),
    ]
    out = []
    for src, rel_dst, mode, norm_lf in specs:
        if not os.path.exists(src):
            raise FileNotFoundError(f"Missing source file: {src}")
        with open(src, "rb") as f:
            raw = f.read()
        if norm_lf:
            raw = raw.replace(b"\r\n", b"\n")
        out.append((rel_dst, raw, mode))
    return out


def _add_bytes(tf: tarfile.TarFile, arcname: str, data: bytes, mode: int, mtime: int, apk_checksum: bool = False):
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = mtime
    if apk_checksum:
        info.pax_headers = {"APK-TOOLS.checksum.SHA1": hashlib.sha1(data).hexdigest()}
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


def _make_tar_gz(builder_fn, strip_eof: bool = False, fmt: int = tarfile.USTAR_FORMAT) -> bytes:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=fmt) as tf:
        builder_fn(tf)
    raw_tar = tar_buf.getvalue()
    if strip_eof:
        while len(raw_tar) >= 512 and raw_tar[-512:] == b"\x00" * 512:
            raw_tar = raw_tar[:-512]
    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, mtime=0) as gz:
        gz.write(raw_tar)
    return gz_buf.getvalue()


def _normalize_ver(version: str) -> tuple[str, str]:
    """Return (ipk_version e.g. '1.0.4-1', apk_version e.g. '1.0.4-r1')."""
    base = version.lstrip("v")
    if "-r" in base:
        v, r = base.split("-r", 1)
        return f"{v}-{r}", f"{v}-r{r}"
    if "-" in base:
        v, r = base.split("-", 1)
        r_num = r if r.isdigit() else "1"
        return f"{v}-{r}", f"{v}-r{r_num}"
    return f"{base}-1", f"{base}-r1"


def build_ipk(ipk_ver: str, out_dir: str, prepared: list[tuple[str, bytes, int]], mtime: int) -> str:
    installed_bytes = sum(len(raw) for _, raw, _ in prepared)
    data_tar_gz = _make_tar_gz(
        lambda tf: (
            [_add_dir(tf, f"./{d}", mtime) for d in DATA_DIRS],
            [_add_bytes(tf, f"./{dst}", raw, mode, mtime) for dst, raw, mode in prepared],
        )
    )

    control_text = (
        f"Package: {PKG_NAME}\n"
        f"Version: {ipk_ver}\n"
        f"Depends: {', '.join(DEPS_LIST)}\n"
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
            _add_bytes(tf, "./postinst", POSTINST_OPKG.encode("utf-8"), 0o755, mtime),
            _add_bytes(tf, "./prerm", PRERM_OPKG.encode("utf-8"), 0o755, mtime),
        )
    )

    ipk_bytes = _make_tar_gz(
        lambda tf: (
            _add_bytes(tf, "./debian-binary", b"2.0\n", 0o644, mtime),
            _add_bytes(tf, "./control.tar.gz", control_tar_gz, 0o644, mtime),
            _add_bytes(tf, "./data.tar.gz", data_tar_gz, 0o644, mtime),
        )
    )

    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{PKG_NAME}_{ipk_ver}_all.ipk")
    with open(out_path, "wb") as f:
        f.write(ipk_bytes)
    return out_path


def build_apk(apk_ver: str, out_dir: str, prepared: list[tuple[str, bytes, int]], mtime: int) -> str:
    """Build a valid APKv2 (.apk) package accepted natively by OpenWrt 25+ / iStoreOS 25.12 apk-tools 3.x."""
    installed_bytes = sum(len(raw) for _, raw, _ in prepared)

    data_tar_gz = _make_tar_gz(
        lambda tf: (
            [_add_dir(tf, d, mtime) for d in DATA_DIRS],
            [_add_bytes(tf, dst, raw, mode, mtime, apk_checksum=True) for dst, raw, mode in prepared],
        ),
        strip_eof=False,
        fmt=tarfile.PAX_FORMAT,
    )
    data_sha256 = hashlib.sha256(data_tar_gz).hexdigest()

    pkginfo_lines = [
        f"pkgname = {PKG_NAME}",
        f"pkgver = {apk_ver}",
        "pkgdesc = LuCI app for Shenzhen Unicom IPTV & Fused XMLTV EPG",
        "url = https://github.com/romepengsz/iptv-gdlt",
        f"builddate = {mtime}",
        f"size = {installed_bytes}",
        "arch = noarch",
        "license = MIT",
        "maintainer = romepengsz <https://github.com/romepengsz/iptv-gdlt>",
    ]
    for dep in DEPS_LIST:
        pkginfo_lines.append(f"depend = {dep}")
    pkginfo_lines.append(f"datahash = {data_sha256}")
    pkginfo_bytes = ("\n".join(pkginfo_lines) + "\n").encode("utf-8")

    # APKv2 control stream MUST have trailing tar EOF zero-blocks stripped before concatenation
    ctrl_tar_gz = _make_tar_gz(
        lambda tf: (
            _add_bytes(tf, ".PKGINFO", pkginfo_bytes, 0o644, mtime),
            _add_bytes(tf, ".post-install", POSTINST_APK.encode("utf-8"), 0o755, mtime),
            _add_bytes(tf, ".post-upgrade", POSTINST_APK.encode("utf-8"), 0o755, mtime),
            _add_bytes(tf, ".pre-deinstall", PRERM_APK.encode("utf-8"), 0o755, mtime),
        ),
        strip_eof=True,
    )

    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{PKG_NAME}_{apk_ver}_noarch.apk")
    with open(out_path, "wb") as f:
        f.write(ctrl_tar_gz)
        f.write(data_tar_gz)
    return out_path


def build_run(apk_path: str, ipk_path: str, apk_ver: str, out_dir: str, mtime: int) -> str:
    """Wrap BOTH .apk and .ipk into a universal self-extracting iStoreOS / OpenWrt .run installer.
    Works in iStore -> 手动安装 (is-opkg dotrun) AND SSH on both apk (iStoreOS 25.12+) and opkg systems,
    registering luci-app-iptv-gdlt cleanly in the native package database for one-click Web UI uninstall.
    """
    apk_name = os.path.basename(apk_path)
    ipk_name = os.path.basename(ipk_path)
    apk_bytes = open(apk_path, "rb").read()
    ipk_bytes = open(ipk_path, "rb").read()

    bundle_tar_gz = _make_tar_gz(
        lambda tf: (
            _add_bytes(tf, f"./{apk_name}", apk_bytes, 0o644, mtime),
            _add_bytes(tf, f"./{ipk_name}", ipk_bytes, 0o644, mtime),
        )
    )
    bundle_sha256 = hashlib.sha256(bundle_tar_gz).hexdigest()

    header = f"""#!/bin/sh
# Self-extracting iStoreOS / OpenWrt universal installer for {PKG_NAME} ({apk_ver})
# Supports BOTH apk (iStoreOS 25.12+ / OpenWrt 25+) and opkg (OpenWrt 22-24 / classic iStoreOS)
# Usage:
#   Upload in iStore -> 手动安装 (Offline Installation), OR run via SSH:
#   sh {PKG_NAME}_{apk_ver}_all.run              # Install / Upgrade
#   sh {PKG_NAME}_{apk_ver}_all.run --noexec     # Extract embedded .apk & .ipk only
#   sh {PKG_NAME}_{apk_ver}_all.run uninstall    # Uninstall {PKG_NAME}
set -e

PKG_NAME="{PKG_NAME}"
PKG_VERSION="{apk_ver}"
APK_NAME="{apk_name}"
IPK_NAME="{ipk_name}"
BUNDLE_SHA256="{bundle_sha256}"

ACTION="install"
EXTRACT_DIR=""
while [ $# -gt 0 ]; do
\tcase "$1" in
\t\t--noexec)
\t\t\tACTION="extract"
\t\t\t;;
\t\t--target)
\t\t\tshift
\t\t\tEXTRACT_DIR="$1"
\t\t\t;;
\t\tuninstall|--uninstall|remove)
\t\t\tACTION="uninstall"
\t\t\t;;
\tesac
\tshift
done

if [ "$ACTION" = "uninstall" ]; then
\techo "Uninstalling $PKG_NAME ..."
\t/etc/init.d/iptv-gdlt stop >/dev/null 2>&1 || true
\t/etc/init.d/iptv-gdlt disable >/dev/null 2>&1 || true
\tif command -v apk >/dev/null 2>&1; then
\t\tapk del "$PKG_NAME" || true
\telif command -v opkg >/dev/null 2>&1; then
\t\topkg remove "$PKG_NAME" || true
\tfi
\trm -f /tmp/luci-indexcache*
\trm -rf /tmp/luci-modulecache/
\t/etc/init.d/rpcd reload >/dev/null 2>&1 || true
\techo "Uninstalled $PKG_NAME."
\texit 0
fi

echo "============================================================"
echo "  iStoreOS / OpenWrt Installer: $PKG_NAME ($PKG_VERSION)"
echo "============================================================"

TMP_DIR="${{EXTRACT_DIR:-/tmp/iptv-gdlt-run.$$}}"
mkdir -p "$TMP_DIR"
cleanup() {{
\tif [ "$ACTION" = "install" ]; then
\t\trm -rf "$TMP_DIR"
\tfi
}}
trap cleanup EXIT

PAYLOAD_LINE=$(awk '/^__PAYLOAD_ARCHIVE_BELOW__$/ {{print NR + 1; exit 0;}}' "$0")
if [ -z "$PAYLOAD_LINE" ]; then
\techo "[ERROR] Corrupted installer: payload marker not found." >&2
\texit 1
fi

BUNDLE_FILE="$TMP_DIR/bundle.tar.gz"
tail -n "+$PAYLOAD_LINE" "$0" > "$BUNDLE_FILE"

if command -v sha256sum >/dev/null 2>&1; then
\tGOT_SHA=$(sha256sum "$BUNDLE_FILE" | awk '{{print $1}}')
\tif [ "$GOT_SHA" != "$BUNDLE_SHA256" ]; then
\t\techo "[ERROR] Payload SHA256 mismatch!" >&2
\t\techo "  expected: $BUNDLE_SHA256" >&2
\t\techo "  actual:   $GOT_SHA" >&2
\t\texit 1
\tfi
\techo "[OK] Payload verified (SHA256: $GOT_SHA)"
fi

tar -xzf "$BUNDLE_FILE" -C "$TMP_DIR"
rm -f "$BUNDLE_FILE"

if [ "$ACTION" = "extract" ]; then
\techo "Extracted packages to: $TMP_DIR"
\tls -la "$TMP_DIR"
\texit 0
fi

if command -v apk >/dev/null 2>&1; then
\techo "[1/3] Detected apk (iStoreOS 25+ / OpenWrt 25+). Updating package index..."
\tapk update || echo "[WARN] apk update failed, continuing with cached feeds..."

\t# Clean up any legacy untracked files from earlier tar-based installs so apk owns them cleanly
\tif ! apk info -e "$PKG_NAME" >/dev/null 2>&1 && [ -f /etc/init.d/iptv-gdlt ]; then
\t\techo "[INFO] Migrating existing untracked installation to native apk package..."
\t\t/etc/init.d/iptv-gdlt stop >/dev/null 2>&1 || true
\t\tif [ -f /etc/config/iptv-gdlt ]; then
\t\t\tcp -f /etc/config/iptv-gdlt "$TMP_DIR/iptv-gdlt.uci.bak"
\t\tfi
\t\trm -rf /usr/share/iptv-gdlt \
\t\t       /etc/init.d/iptv-gdlt \
\t\t       /etc/config/iptv-gdlt \
\t\t       /usr/share/luci/menu.d/luci-app-iptv-gdlt.json \
\t\t       /usr/share/rpcd/acl.d/luci-app-iptv-gdlt.json \
\t\t       /www/luci-static/resources/view/iptv-gdlt
\tfi

\techo "[2/3] Installing native APK package $APK_NAME..."
\tapk add --allow-untrusted "$TMP_DIR/$APK_NAME"

\tif [ -f "$TMP_DIR/iptv-gdlt.uci.bak" ]; then
\t\tcp -f "$TMP_DIR/iptv-gdlt.uci.bak" /etc/config/iptv-gdlt
\tfi
elif command -v opkg >/dev/null 2>&1; then
\techo "[1/3] Detected opkg. Updating package index..."
\topkg update || echo "[WARN] opkg update failed, continuing with cached feeds..."

\techo "[2/3] Installing IPK package $IPK_NAME..."
\topkg install --force-overwrite "$TMP_DIR/$IPK_NAME"
else
\techo "[ERROR] Neither apk nor opkg found on this system." >&2
\texit 1
fi

echo "[3/3] Refreshing LuCI cache and ensuring iptv-gdlt service is running..."
rm -f /tmp/luci-indexcache*
rm -rf /tmp/luci-modulecache/
/etc/init.d/ucitrack reload >/dev/null 2>&1 || true
/etc/init.d/rpcd reload >/dev/null 2>&1 || true
/etc/init.d/iptv-gdlt enable >/dev/null 2>&1 || true
/etc/init.d/iptv-gdlt restart >/dev/null 2>&1 || true

LAN_IP=$(uci -q get network.lan.ipaddr 2>/dev/null || echo "192.168.100.1")
PORT=$(uci -q get iptv-gdlt.main.listen_port 2>/dev/null || echo "8099")
echo ""
echo "============================================================"
echo "  Installation Complete! ($PKG_NAME $PKG_VERSION)"
echo "  LuCI Menu:   Services -> 深圳联通 IPTV (refresh browser)"
echo "  Web Player:  http://${{LAN_IP}}:${{PORT}}/"
echo "  TVBox Fused: http://${{LAN_IP}}:${{PORT}}/tvbox.json"
echo "  M3U Source:  http://${{LAN_IP}}:${{PORT}}/iptv.m3u"
echo "  TXT Source:  http://${{LAN_IP}}:${{PORT}}/iptv.txt"
echo "  XMLTV EPG:   http://${{LAN_IP}}:${{PORT}}/epg.xml"
echo "============================================================"
exit 0
__PAYLOAD_ARCHIVE_BELOW__
""".replace("\r\n", "\n")

    run_path = os.path.join(out_dir, f"{PKG_NAME}_{apk_ver}_all.run")
    with open(run_path, "wb") as f:
        f.write(header.encode("utf-8"))
        f.write(bundle_tar_gz)
    try:
        os.chmod(run_path, 0o755)
    except Exception:
        pass
    return run_path


def main():
    ap = argparse.ArgumentParser(description="Build OpenWrt/iStoreOS .apk, .ipk, and .run installers for luci-app-iptv-gdlt")
    ap.add_argument("--version", default=DEFAULT_VERSION, help=f"Package version (default: {DEFAULT_VERSION})")
    ap.add_argument("--out-dir", default=DIST_DIR, help=f"Output directory (default: {DIST_DIR})")
    args = ap.parse_args()

    mtime = int(time.time())
    ipk_ver, apk_ver = _normalize_ver(args.version)
    prepared = _collect_data_files()

    apk_path = build_apk(apk_ver, args.out_dir, prepared, mtime)
    ipk_path = build_ipk(ipk_ver, args.out_dir, prepared, mtime)
    run_path = build_run(apk_path, ipk_path, apk_ver, args.out_dir, mtime)

    print(f"Built OpenWrt 25+ / iStoreOS 25.12 APK: {apk_path} ({os.path.getsize(apk_path):,} bytes)")
    print(f"Built OpenWrt 22-24 opkg IPK:           {ipk_path} ({os.path.getsize(ipk_path):,} bytes)")
    print(f"Built Universal iStoreOS RUN:           {run_path} ({os.path.getsize(run_path):,} bytes)")


if __name__ == "__main__":
    main()
