#!/usr/bin/env python3
"""Cloud feed aggregator & cleaner for GitHub Actions (Python 3 stdlib only).

Fetches public mainland China + HK/MO/TW IPTV playlists, strips overseas ad-injecting
relay servers, live-verifies reachable HK/MO/TW HLS MPEG-TS streams, preserves verified
domestic China HD channels (which may be geo-restricted from GitHub's US runners),
and outputs a clean deduplicated M3U file at feeds/iptv_clean.m3u.
"""

import concurrent.futures
import datetime
import json
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, REPO_ROOT)

from iptv_core import (
    AD_BLOCK_PATTERNS,
    FALLBACK_UA,
    _is_valid_media_segment_head,
    is_ad_blocked_url,
    normalize_channel_key,
    parse_playlist_text,
)

OUT_PATH = os.path.join(REPO_ROOT, "feeds", "iptv_clean.m3u")
FALLBACK_CFG_PATH = os.path.join(REPO_ROOT, "fallback_sources.json")

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE

UPSTREAM_FEEDS = [
    ("bestfan_cn_cctv", "https://raw.githubusercontent.com/best-fan/iptv-sources/main/cn_cctv.m3u8"),
    ("peterhchina_cntv", "https://peterhchina.github.io/iptv/CNTV-V4.m3u"),
    ("vbskycn_v4", "https://raw.githubusercontent.com/vbskycn/iptv/refs/heads/master/tv/iptv4.m3u"),
    ("suxuang_v4", "https://raw.githubusercontent.com/suxuang/myIPTV/main/ipv4.m3u"),
    ("guovin_v4", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/ipv4/result.m3u"),
]

HKMOTW_FEEDS = [
    ("iptv_org_hk", "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/hk.m3u"),
    ("iptv_org_mo", "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/mo.m3u"),
    ("iptv_org_tw", "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/tw.m3u"),
]

# Keep domestic Chinese hosts that are verified from China broadband without dropping on US runners
DOMESTIC_KEEP_HOSTS = (
    "shangyan-livod-cdn.cmsrict.com",
    "liveplay-srs.voc.com.cn",
    "cgtn.com",
    "nmtv.cn",
    "cztv.com",
    "mgtv.com",
    "bestv.cn",
)


def _fetch_text(url: str, timeout: int = 15) -> str:
    urls = [url]
    if url.startswith("https://raw.githubusercontent.com/"):
        urls.append("https://gh-proxy.org/" + url)
    last_err = None
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 iptv-gdlt-updater/1.0"})
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            last_err = e
    raise last_err


def _probe_hls(url: str) -> bool:
    if is_ad_blocked_url(url) or "://[" in url:
        return False
    try:
        req = urllib.request.Request(url, headers={"User-Agent": FALLBACK_UA})
        with urllib.request.urlopen(req, context=_SSL_CTX, timeout=6) as r:
            final_url = r.geturl()
            if is_ad_blocked_url(final_url):
                return False
            txt = r.read(65536).decode("utf-8", errors="ignore")
        if "#EXTM3U" not in txt:
            return False
        if "#EXT-X-STREAM-INF" in txt:
            subs = [l.strip() for l in txt.splitlines() if l.strip() and not l.startswith("#")]
            if not subs:
                return False
            sub_u = urllib.parse.urljoin(final_url, subs[-1])
            with urllib.request.urlopen(urllib.request.Request(sub_u, headers={"User-Agent": FALLBACK_UA}), context=_SSL_CTX, timeout=6) as r2:
                final_url = r2.geturl()
                txt = r2.read(65536).decode("utf-8", errors="ignore")
            if "#EXTM3U" not in txt:
                return False
        segs = [l.strip() for l in txt.splitlines() if l.strip() and not l.startswith("#")]
        if not segs:
            return False
        seg_u = urllib.parse.urljoin(final_url, segs[0])
        with urllib.request.urlopen(urllib.request.Request(seg_u, headers={"User-Agent": FALLBACK_UA}), context=_SSL_CTX, timeout=6) as rs:
            head = rs.read(512)
        return _is_valid_media_segment_head(head)
    except Exception:
        return False


def main():
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    tz = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(tz=tz).strftime("%Y-%m-%d %H:%M:%S +0800")

    entries: list[dict] = []
    seen_urls: set[str] = set()

    def _add(name: str, url: str, group: str, logo: str = ""):
        if not name or not url or url in seen_urls:
            return
        if "://[" in url or url.startswith(("rtp://", "udp://")) or is_ad_blocked_url(url):
            return
        seen_urls.add(url)
        entries.append({"name": name.strip(), "url": url.strip(), "group": group or "其他频道", "logo": logo})

    # 1. Seed verified curated channels from fallback_sources.json custom_text
    if os.path.exists(FALLBACK_CFG_PATH):
        cfg = json.load(open(FALLBACK_CFG_PATH, "r", encoding="utf-8"))
        cust = parse_playlist_text(cfg.get("custom_text", ""), source_name="curated")
        for e in cust:
            _add(e["name"], e["url"], e.get("group") or "精选高清", e.get("logo", ""))

    # 2. Fetch upstream mainland feeds (filter out ad-relays, keep up to 4 clean URLs per canonical key)
    per_key_count: dict[str, int] = {}
    for e in entries:
        k = normalize_channel_key(e["name"])
        if k:
            per_key_count[k] = per_key_count.get(k, 0) + 1

    for src_name, feed_url in UPSTREAM_FEEDS:
        try:
            body = _fetch_text(feed_url)
            parsed = parse_playlist_text(body, source_name=src_name)
            added = 0
            for e in parsed:
                u = e["url"]
                if "://[" in u or u.startswith(("rtp://", "udp://")) or is_ad_blocked_url(u):
                    continue
                k = normalize_channel_key(e["name"])
                if not k:
                    continue
                # Focus on Chinese national/provincial/HK/MO/TW channels and cap per-key bloat
                if per_key_count.get(k, 0) >= 6:
                    continue
                if u in seen_urls:
                    continue
                per_key_count[k] = per_key_count.get(k, 0) + 1
                _add(e["name"], u, e.get("group") or "聚合备用源", e.get("logo", ""))
                added += 1
            print(f"[OK] {src_name}: +{added} clean entries")
        except Exception as ex:
            print(f"[WARN] {src_name} failed: {ex}")

    # 3. Fetch & live-verify HK/MO/TW streams from iptv-org
    hkmotw_cands = []
    for src_name, feed_url in HKMOTW_FEEDS:
        try:
            body = _fetch_text(feed_url)
            parsed = parse_playlist_text(body, source_name=src_name)
            for e in parsed:
                if e["url"] not in seen_urls and not is_ad_blocked_url(e["url"]) and "://[" not in e["url"]:
                    hkmotw_cands.append(e)
        except Exception as ex:
            print(f"[WARN] {src_name} failed: {ex}")

    if hkmotw_cands:
        print(f"[INFO] Live-probing {len(hkmotw_cands)} HK/MO/TW candidates...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
            ok_flags = list(ex.map(lambda item: _probe_hls(item["url"]), hkmotw_cands))
        live_hk = 0
        for item, ok in zip(hkmotw_cands, ok_flags):
            if ok:
                _add(item["name"], item["url"], "港澳台频道", item.get("logo", ""))
                live_hk += 1
        print(f"[OK] Verified {live_hk} live HK/MO/TW streams")

    # 4. Write clean M3U output
    lines = [
        "#EXTM3U",
        f"# Generated by iptv-gdlt GitHub Actions updater at {now_str}",
        f"# Total clean entries: {len(entries)} (ad-injecting relays stripped)",
    ]
    for e in entries:
        grp = e["group"].replace('"', "")
        logo = e["logo"].replace('"', "")
        name = e["name"].replace("\n", " ").strip()
        lines.append(f'#EXTINF:-1 tvg-name="{name}" tvg-logo="{logo}" group-title="{grp}",{name}')
        lines.append(e["url"])

    with open(OUT_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print(f"[DONE] Wrote {len(entries)} clean entries to {OUT_PATH}")


if __name__ == "__main__":
    main()
