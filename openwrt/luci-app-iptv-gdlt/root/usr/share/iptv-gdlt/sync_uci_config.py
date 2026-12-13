#!/usr/bin/env python3
"""Sync OpenWrt UCI parameters into persistent config.json without losing tokens."""

import json
import os
import shutil


def main():
    app_dir = os.environ.get("IPTV_APP_DIR", "/usr/share/iptv-gdlt")
    data_dir = os.environ.get("IPTV_DATA_DIR", "/etc/iptv-gdlt")
    os.makedirs(data_dir, exist_ok=True)

    cfg_path = os.path.join(data_dir, "config.json")
    tpl_path = os.path.join(app_dir, "config.example.json")
    fb_dst = os.path.join(data_dir, "fallback_sources.json")
    fb_src = os.path.join(app_dir, "fallback_sources.json")

    if not os.path.exists(fb_dst) and os.path.exists(fb_src):
        shutil.copyfile(fb_src, fb_dst)

    cfg = {}
    for p in (cfg_path, tpl_path):
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                break
            except Exception:
                pass

    stb = cfg.setdefault("stb", {})
    ikuai = cfg.setdefault("ikuai", {})
    srv = cfg.setdefault("server", {})

    def _set_if_nonempty(target: dict, key: str, env_name: str):
        val = os.environ.get(env_name, "").strip()
        if val:
            target[key] = val

    _set_if_nonempty(stb, "user_id", "IPTV_STB_USER_ID")
    _set_if_nonempty(stb, "stb_id", "IPTV_STB_ID")
    _set_if_nonempty(stb, "mac", "IPTV_STB_MAC")
    _set_if_nonempty(stb, "lan_ip", "IPTV_STB_LAN_IP")
    _set_if_nonempty(stb, "model", "IPTV_STB_MODEL")
    _set_if_nonempty(stb, "partner_code", "IPTV_STB_PARTNER_CODE")

    _set_if_nonempty(ikuai, "url", "IPTV_IKUAI_URL")
    _set_if_nonempty(ikuai, "username", "IPTV_IKUAI_USERNAME")
    _set_if_nonempty(ikuai, "password", "IPTV_IKUAI_PASSWORD")
    _set_if_nonempty(ikuai, "capture_interface", "IPTV_IKUAI_INTERFACE")

    srv["listen_host"] = os.environ.get("IPTV_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0"
    try:
        srv["listen_port"] = int(os.environ.get("IPTV_LISTEN_PORT", "8099"))
    except ValueError:
        srv["listen_port"] = 8099
    try:
        srv["epg_cache_seconds"] = int(os.environ.get("IPTV_EPG_CACHE_SECONDS", "900"))
    except ValueError:
        srv["epg_cache_seconds"] = 900
    try:
        srv["catalog_refresh_seconds"] = int(os.environ.get("IPTV_CATALOG_REFRESH_SECONDS", "3600"))
    except ValueError:
        srv["catalog_refresh_seconds"] = 3600
    try:
        srv["fallback_refresh_seconds"] = int(os.environ.get("IPTV_FALLBACK_REFRESH_SECONDS", "21600"))
    except ValueError:
        srv["fallback_refresh_seconds"] = 21600
    srv["auto_prune_enabled"] = os.environ.get("IPTV_AUTO_PRUNE_ENABLED", "1") == "1"
    srv["m3u_include_unverified"] = os.environ.get("IPTV_M3U_INCLUDE_UNVERIFIED", "0") == "1"

    tmp = cfg_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, cfg_path)


if __name__ == "__main__":
    main()
