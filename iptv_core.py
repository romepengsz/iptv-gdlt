"""Shenzhen China Unicom (GD_CUCC) ZTE B862AV3.1-U GITV Live TV Engine
with Multi-Source Fallback & Automatic 401 Failover.

Zero external dependencies (Python 3 stdlib only).
"""

import base64
import concurrent.futures
import datetime
import gzip
import hashlib
import io
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import xml.sax.saxutils as saxutils

STB_UA = "okhttp/3.8.1"
PLAYER_UA = (
    "stagefright/1.2 (Linux;Android 4.0.3) Mozilla/5.0(iPad; U; CPU iPhone OS 3_2 "
    "like Mac OS X; en-us) AppleWebKit/531.21.10 (KHTML, like Gecko) Version/4.0.4 "
    "Mobile/7B314 Safari/531.21.10 QuickTime"
)
FALLBACK_UA = "VLC/3.0.20 LibVLC/3.0.20"

# Known overseas ad-injecting relay patterns/IPs that insert gambling/ad banners into CCTV/TV streams
AD_BLOCK_PATTERNS = (
    "dsdq",
    "zbdq",
    "jsbt=",
    "/applive/",
    "applive",
    "://107.150.",
    "://142.54.",
    "://208.110.",
    "://192.151.",
    "://38.75.",
    "://63.141.",
    "://74.91.",
    "://198.204.",
    "://204.12.",
    "://69.30.",
)

# Priority domestic clean CDN hosts (tried before general public pools)
TRUSTED_CLEAN_HOSTS = (
    "shangyan-livod-cdn.cmsrict.com",
    "liveplay-srs.voc.com.cn",
)

# Multi-day Chinese XMLTV EPG sources fused with Shenzhen Unicom official GITV real-time EPG
DEFAULT_EPG_SOURCES = [
    "https://gh-proxy.org/https://raw.githubusercontent.com/fanmingming/live/main/e.xml",
    "https://gh-proxy.org/https://raw.githubusercontent.com/plsy1/epg/main/e/seven-days.xml.gz",
]

_TZ_CN = datetime.timezone(datetime.timedelta(hours=8))


def _parse_xmltv_time(ts_str: str) -> int | None:
    """Parse XMLTV timestamp like '20261213123000 +0800' into UTC epoch seconds."""
    if not ts_str:
        return None
    m = re.match(r"^\s*(\d{14})(?:\s*([+-]\d{4}))?", ts_str)
    if not m:
        return None
    dt_str, tz_str = m.group(1), m.group(2)
    try:
        dt = datetime.datetime.strptime(dt_str, "%Y%m%d%H%M%S")
        if tz_str:
            sign = 1 if tz_str[0] == "+" else -1
            off_h = int(tz_str[1:3])
            off_m = int(tz_str[3:5])
            tz = datetime.timezone(datetime.timedelta(hours=sign * off_h, minutes=sign * off_m))
        else:
            tz = _TZ_CN
        return int(dt.replace(tzinfo=tz).timestamp())
    except Exception:
        return None


def _fmt_xmltv_time(ts_sec: int) -> str:
    return datetime.datetime.fromtimestamp(int(ts_sec), tz=_TZ_CN).strftime("%Y%m%d%H%M%S +0800")


def _fmt_hhmm(ts_sec: int) -> str:
    return datetime.datetime.fromtimestamp(int(ts_sec), tz=_TZ_CN).strftime("%H:%M")


def is_ad_blocked_url(url: str) -> bool:
    u = (url or "").lower()
    return any(p in u for p in AD_BLOCK_PATTERNS)


def _is_valid_media_segment_head(data: bytes) -> bool:
    if not data or len(data) < 256:
        return False
    # Standard MPEG-TS packet sync byte 0x47 every 188 bytes
    if data[0] == 0x47 and data[188] == 0x47:
        return True
    # Fragmented MP4 / CMAF segment boxes
    if len(data) >= 8 and data[4:8] in (b"ftyp", b"styp", b"moof", b"sidx"):
        return True
    return False

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE


def normalize_channel_key(name_or_code: str) -> str:
    """Normalize Chinese TV channel names/codes into a canonical matching key."""
    s = (name_or_code or "").strip().upper()
    # Strip GD_CUCC GITV prefix/suffixes
    s = re.sub(r"^G_", "", s)
    s = re.sub(r"-(CQ|HQ|HD|SD)$", "", s)
    s = re.sub(r"[\s_\-]+", "", s)

    # Special CCTV-4K / CCTV-5+ / CCTV-1..17
    if "CCTV4K" in s or "CCTV央视4K" in s or "央视4K" in s:
        return "CCTV4K"
    if "CCTV8K" in s:
        return "CCTV8K"
    m_plus = re.search(r"CCTV0?5(\+|PLUS)", s)
    if m_plus:
        return "CCTV5+"
    m_cctv = re.search(r"CCTV0?(\d{1,2})", s)
    if m_cctv:
        return f"CCTV{int(m_cctv.group(1))}"
    if "CGTN" in s:
        if "纪录" in s or "DOC" in s:
            return "CGTNDOC"
        if "俄" in s or "PYCC" in s:
            return "CGTNRU"
        if "法" in s:
            return "CGTNFR"
        if "西" in s:
            return "CGTNES"
        if "阿" in s:
            return "CGTNAR"
        return "CGTN"
    if "CETV" in s or "中国教育" in s:
        m_ce = re.search(r"(?:CETV|中国教育)0?(\d)", s)
        if m_ce:
            return f"CETV{m_ce.group(1)}"

    # Strip quality/bitrate decorators from Chinese names
    s = re.sub(r"(超高清|超清|高清|标清|蓝光|原画|测试|8M|4M|25P|50P|HD|FHD|UHD|SD|\[.*?\]|\(.*?\)|（.*?）)", "", s)
    # Remove trailing CCTV descriptions if someone wrote "CCTV1综合"
    s = s.strip()

    # Map pinyin codes from GD_CUCC chnCode if name wasn't Chinese
    pinyin_map = {
        "GUANGDONG": "广东卫视",
        "GUANGDONG4K": "广东卫视4K",
        "GUANGDONGZJ": "广东珠江",
        "SHENZHEN": "深圳卫视",
        "SHENZHEN4K": "深圳卫视4K",
        "HUNAN": "湖南卫视",
        "HUNAN4K": "湖南卫视4K",
        "ZHEJIANG": "浙江卫视",
        "ZHEJIANG4K": "浙江卫视4K",
        "JIANGSU": "江苏卫视",
        "JIANGSU4K": "江苏卫视4K",
        "DONGFANG": "东方卫视",
        "DONGFANG4K": "东方卫视4K",
        "BEIJING": "北京卫视",
        "BEIJING4K": "北京卫视4K",
        "SHANDONG": "山东卫视",
        "SHANDONG4K": "山东卫视4K",
        "SICHUAN": "四川卫视",
        "SICHUAN4K": "四川卫视4K",
        "ANHUI": "安徽卫视",
        "HENAN": "河南卫视",
        "HEBEI": "河北卫视",
        "HUBEI": "湖北卫视",
        "TIANJIN": "天津卫视",
        "CHONGQING": "重庆卫视",
        "LIAONING": "辽宁卫视",
        "JILIN": "吉林卫视",
        "HEILONGJIANG": "黑龙江卫视",
        "GUANGXI": "广西卫视",
        "GUIZHOU": "贵州卫视",
        "YUNNAN": "云南卫视",
        "HAINAN": "海南卫视",
        "SANSHA": "三沙卫视",
        "DONGNAN": "东南卫视",
        "XIAMEN": "厦门卫视",
        "SHANXI": "陕西卫视",
        "GANSU": "甘肃卫视",
        "BINGTUAN": "兵团卫视",
        "NONGLIN": "农林卫视",
    }
    if s in pinyin_map:
        return pinyin_map[s]

    # Common aliases
    alias_map = {
        "珠江台": "广东珠江",
        "广东珠江频道": "广东珠江",
        "广东珠江台": "广东珠江",
        "大湾区卫视海外": "大湾区卫视",
        "凤凰中文": "凤凰卫视中文台",
        "凤凰资讯": "凤凰卫视资讯台",
    }
    return alias_map.get(s, s)


def _base_non4k_key(canon_key: str) -> str:
    if canon_key.endswith("4K") and canon_key != "CCTV4K":
        return canon_key[:-2]
    return canon_key


def _natural_channel_sort_key(ch: dict):
    group_order = {
        "央视频道": 0,
        "4K超高清": 1,
        "广东/深圳本地": 2,
        "卫视频道": 3,
        "港澳台频道": 4,
        "专业/其他": 5,
    }
    grp = ch.get("group", "专业/其他")
    name = ch.get("name", "")
    code = ch.get("code", "")
    g_rank = group_order.get(grp, 9)

    m = re.search(r"CCTV[- ]?(\d+)(\+|PLUS)?", code.upper() + " " + name.upper())
    if m and grp == "央视频道":
        num = int(m.group(1))
        plus = 1 if m.group(2) else 0
        return (g_rank, num, plus, name)

    return (g_rank, 999, 0, name)


_HKMOTW_KEYWORDS = (
    "港澳台", "香港", "港台", "RTHK", "翡翠", "明珠", "无线", "無線", "TVB", "HOY", "VIUTV",
    "凤凰", "鳳凰", "澳视", "澳視", "澳门", "澳門", "澳亚", "莲花卫视",
    "TVBS", "东森", "東森", "台视", "台視", "民视", "民視", "中视", "中視", "华视", "華視",
    "公视", "公視", "三立", "中天", "年代", "纬来", "緯來", "八大", "人间卫视", "非凡", "镜电视",
    "BLOOMBERG", "彭博",
)


def _classify_channel(code: str, name: str, hint_group: str = "") -> str:
    u_code = code.upper()
    u_name = name.upper()
    u_hint = (hint_group or "").upper()
    if any(k in u_hint for k in ("港澳台", "香港", "澳门", "台湾", "HK", "MO", "TW")):
        return "港澳台频道"
    if any(k in u_name for k in _HKMOTW_KEYWORDS):
        return "港澳台频道"
    if "4K" in u_code or "4K" in u_name:
        return "4K超高清"
    if "CCTV" in u_code or "CCTV" in u_name or "CGTN" in u_code or "CGTN" in u_name:
        return "央视频道"
    if any(k in name for k in ("广东", "深圳", "大湾区", "珠江", "南方", "岭南", "汕头", "嘉佳")):
        return "广东/深圳本地"
    if "卫视" in name:
        return "卫视频道"
    return "专业/其他"


_EXTRA_CODE_SLUGS = {
    "港台电视31": "EXT_RTHK31",
    "港台电视32": "EXT_RTHK32",
    "香港卫视": "EXT_HKSTV",
    "翡翠台": "EXT_TVB_JADE",
    "明珠台": "EXT_TVB_PEARL",
    "凤凰卫视中文台": "EXT_PHOENIX_CN",
    "凤凰卫视资讯台": "EXT_PHOENIX_INFO",
    "凤凰卫视香港台": "EXT_PHOENIX_HK",
    "澳视澳门": "EXT_TDM_OUMUN",
    "TVBS亚洲": "EXT_TVBS_ASIA",
    "TVBS新闻": "EXT_TVBS_NEWS",
    "东森新闻": "EXT_EBC_NEWS",
    "东森超视": "EXT_EBC_SUPER",
    "民视新闻": "EXT_FTV_NEWS",
    "台视新闻": "EXT_TTV_NEWS",
    "中视新闻": "EXT_CTV_NEWS",
    "华视新闻": "EXT_CTS_NEWS",
    "人间卫视": "EXT_BLTV",
    "彭博财经亚洲": "EXT_BLOOMBERG_ASIA",
}


def _make_extra_channel_code(name: str, canon_key: str) -> str:
    for k in (canon_key, name):
        if k in _EXTRA_CODE_SLUGS:
            return _EXTRA_CODE_SLUGS[k]
    h = hashlib.md5((canon_key or name).encode("utf-8")).hexdigest()[:8].upper()
    return f"EXT_{h}"


def parse_playlist_text(text: str, source_name: str = "custom") -> list[dict]:
    """Parse both #EXTM3U and TVBox/DIYP TXT playlist text into [{name, url, group, logo, source}]."""
    entries = []
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return entries

    if any(l.startswith("#EXTM3U") or l.startswith("#EXTINF") for l in lines[:20]):
        cur_name = ""
        cur_group = ""
        cur_logo = ""
        for line in lines:
            if line.startswith("#EXTINF"):
                m_grp = re.search(r'group-title="([^"]*)"', line)
                m_logo = re.search(r'tvg-logo="([^"]*)"', line)
                cur_group = m_grp.group(1).strip() if m_grp else ""
                cur_logo = m_logo.group(1).strip() if m_logo else ""
                parts = line.split(",", 1)
                cur_name = parts[1].strip() if len(parts) > 1 else ""
            elif line.startswith("#"):
                continue
            elif line.startswith(("http://", "https://")):
                url = line.split("$", 1)[0].strip()
                if cur_name and url:
                    entries.append({
                        "name": cur_name,
                        "url": url,
                        "group": cur_group,
                        "logo": cur_logo,
                        "source": source_name,
                    })
                cur_name = ""
    else:
        cur_group = ""
        for line in lines:
            if line.startswith("#"):
                continue
            if ",#genre#" in line:
                cur_group = line.split(",#genre#", 1)[0].strip()
                continue
            if "," in line:
                name, rest = line.split(",", 1)
                name = name.strip()
                # Support multiple URLs separated by '#'
                for raw_u in rest.split("#"):
                    u = raw_u.split("$", 1)[0].strip()
                    if name and u.startswith(("http://", "https://")):
                        entries.append({
                            "name": name,
                            "url": u,
                            "group": cur_group,
                            "logo": "",
                            "source": source_name,
                        })
    return entries


class GdltIptvEngine:
    def __init__(self, base_dir: str, data_dir: str | None = None, cache_dir: str | None = None):
        self.base_dir = base_dir
        self.data_dir = (data_dir or base_dir).strip() or base_dir
        self.cache_dir = (cache_dir or self.data_dir).strip() or self.data_dir
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.cache_dir, exist_ok=True)

        self.config_path = os.path.join(self.data_dir, "config.json")
        self.auth_store_path = os.path.join(self.data_dir, "authinfo_store.json")
        self.fallback_cfg_path = os.path.join(self.data_dir, "fallback_sources.json")
        self.catalog_cache_path = os.path.join(self.cache_dir, "catalog_cache.json")
        self.fallback_cache_path = os.path.join(self.cache_dir, "fallback_cache.json")
        self.epg_xml_path = os.path.join(self.cache_dir, "epg_cache.xml")
        self.epg_gz_path = os.path.join(self.cache_dir, "epg_cache.xml.gz")
        self.epg_index_path = os.path.join(self.cache_dir, "epg_index.json")

        self._lock = threading.RLock()
        self._epg_refresh_lock = threading.Lock()
        self._fallback_op_lock = threading.Lock()
        cfg = self._load_json(self.config_path, None)
        if cfg is None:
            cfg = self._load_json(os.path.join(base_dir, "config.example.json"), {})
        self.config = cfg
        self.auth_store = self._load_json(self.auth_store_path, {"channels": {}})
        fb_cfg = self._load_json(self.fallback_cfg_path, None)
        if fb_cfg is None:
            fb_cfg = self._load_json(
                os.path.join(base_dir, "fallback_sources.json"),
                {"subscriptions": [], "custom_text": ""},
            )
        self.fallback_cfg = fb_cfg
        self.catalog: list[dict] = []
        self.catalog_by_code: dict[str, dict] = {}
        self.catalog_updated_at: float = 0.0

        # Fallback index: canonical_key -> [{"url": ..., "source": ..., "name": ...}]
        self.fallback_by_key: dict[str, list[dict]] = {}
        self.fallback_extra_channels: list[dict] = []
        self._extra_by_code: dict[str, dict] = {}
        self.fallback_stats: dict = {"updated_at": 0, "sources": [], "total_entries": 0, "unique_keys": 0}

        # Runtime caches
        self._edge_cache: dict[str, dict] = {}
        self._slb_cache: dict[str, dict] = {}
        # Negative cache for recently-401 GD_CUCC authinfo: chn_code -> retry_after_ts
        self._auth_expired_until: dict[str, float] = {}
        # Sticky winning fallback URL per chn_code: chn_code -> {"url": str, "expires_at": float, "source": str}
        self._fallback_winner: dict[str, dict] = {}
        # Dead fallback URL cooldown: url -> retry_after_ts
        self._dead_fallback_until: dict[str, float] = {}
        # Channel codes verified unreachable during health check (persisted in fallback_cache.json)
        self._verified_dead_codes: set[str] = set()

        # Fused XMLTV + GITV EPG cache (persisted on Docker volume /data/iptv-gdlt)
        self._epg_xml: str = ""
        self._epg_gz: bytes = b""
        self._epg_progs_by_code: dict[str, list[dict]] = {}
        self._epg_updated_at: float = 0.0
        self._epg_xmltv_fetched_at: float = 0.0
        self._epg_xmltv_by_key: dict[str, list[dict]] = {}
        self._epg_xmltv_source: str = ""
        self._epg_stats: dict = {
            "updated_at": 0,
            "channels_covered": 0,
            "total_programmes": 0,
            "xmltv_source": "",
            "gitv_channels": 0,
        }

        self._load_cached_catalog()
        self._load_cached_fallbacks()
        self._load_cached_epg()

        try:
            self.refresh_catalog(force=False)
        except Exception as e:
            print(f"[WARN] Initial catalog refresh failed (using cache): {e}")

        # Start built-in recurring fallback auto-refresh & auto-prune scheduler
        threading.Thread(target=self._fallback_scheduler_loop, daemon=True).start()

        # Start built-in EPG background scheduler (auto-warms & keeps /epg.xml fresh)
        threading.Thread(target=self._epg_scheduler_loop, daemon=True).start()

    def _fallback_scheduler_loop(self):
        # Short initial delay so HTTP server binds immediately
        time.sleep(4)
        while True:
            try:
                srv = self.config.get("server", {})
                interval = int(srv.get("fallback_refresh_seconds", 21600))
                auto_prune = bool(srv.get("auto_prune_enabled", True))
                now = time.time()

                # Keep GD_CUCC catalog fresh too
                try:
                    self.refresh_catalog(force=False)
                except Exception:
                    pass

                last_upd = float(self.fallback_stats.get("updated_at", 0))
                need_refresh = (not self.fallback_by_key) or (interval > 0 and (now - last_upd >= interval))
                if need_refresh:
                    stats = self.refresh_fallbacks()
                    print(
                        f"[AUTO-UPDATE] Refreshed fallback sources: "
                        f"{stats.get('total_entries', 0)} entries, {stats.get('unique_keys', 0)} keys"
                    )
                    if auto_prune:
                        pres = self.prune_dead_streams()
                        print(
                            f"[AUTO-PRUNE] Verified {pres.get('checked', 0)} channels in {pres.get('ms', 0)}ms: "
                            f"{pres.get('ok_count', 0)} ok, {pres.get('removed_count', 0)} dead removed"
                        )
                elif auto_prune and not self.fallback_stats.get("pruned_at"):
                    pres = self.prune_dead_streams()
                    print(
                        f"[AUTO-PRUNE] Initial sweep: {pres.get('ok_count', 0)} ok, "
                        f"{pres.get('removed_count', 0)} dead removed"
                    )
            except Exception as e:
                print(f"[WARN] Background fallback auto-update failed: {e}")

            sleep_sec = int(self.config.get("server", {}).get("fallback_refresh_seconds", 21600))
            time.sleep(max(300, min(1800, sleep_sec if sleep_sec > 0 else 1800)))

    def get_auto_update_status(self) -> dict:
        srv = self.config.get("server", {})
        interval = int(srv.get("fallback_refresh_seconds", 21600))
        auto_prune = bool(srv.get("auto_prune_enabled", True))
        with self._lock:
            last_upd = int(self.fallback_stats.get("updated_at", 0))
            last_pruned = int(self.fallback_stats.get("pruned_at", 0))
            ok_cnt = int(self.fallback_stats.get("verified_ok_count", 0))
            rm_cnt = int(self.fallback_stats.get("removed_dead_count", 0))
        return {
            "fallback_refresh_seconds": interval,
            "auto_prune_enabled": auto_prune,
            "last_refresh_at": last_upd,
            "last_pruned_at": last_pruned,
            "next_refresh_at": (last_upd + interval) if (interval > 0 and last_upd > 0) else 0,
            "verified_ok_count": ok_cnt,
            "removed_dead_count": rm_cnt,
        }

    def _epg_scheduler_loop(self):
        # Short initial delay so HTTP server binds immediately
        time.sleep(2)
        while True:
            try:
                ttl = int(self.config.get("server", {}).get("epg_cache_seconds", 900))
                if not self._epg_xml or (time.time() - self._epg_updated_at >= ttl):
                    stats = self.refresh_epg(force_xmltv=False)
                    print(
                        f"[EPG] Synced {stats.get('channels_covered', 0)} channels, "
                        f"{stats.get('total_programmes', 0)} programmes "
                        f"(xmltv={stats.get('xmltv_source') or 'none'}, gitv={stats.get('gitv_channels', 0)})"
                    )
            except Exception as e:
                print(f"[WARN] Background EPG sync failed: {e}")
            time.sleep(max(120, min(900, int(self.config.get("server", {}).get("epg_cache_seconds", 900)))))

    def _load_cached_epg(self):
        idx = self._load_json(self.epg_index_path, None)
        if idx and isinstance(idx.get("progs_by_code"), dict):
            self._epg_progs_by_code = idx["progs_by_code"]
            self._epg_stats = idx.get("stats", self._epg_stats)
            self._epg_updated_at = float(self._epg_stats.get("updated_at", 0))
            self._epg_xmltv_source = self._epg_stats.get("xmltv_source", "")
        if os.path.exists(self.epg_xml_path):
            try:
                with open(self.epg_xml_path, "r", encoding="utf-8") as f:
                    self._epg_xml = f.read()
            except Exception as e:
                print(f"[WARN] Failed to load {self.epg_xml_path}: {e}")
        if os.path.exists(self.epg_gz_path):
            try:
                with open(self.epg_gz_path, "rb") as f:
                    self._epg_gz = f.read()
            except Exception as e:
                print(f"[WARN] Failed to load {self.epg_gz_path}: {e}")

    def _load_json(self, path: str, default):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                print(f"[WARN] Failed to load {path}: {e}")
        return default

    def _save_json(self, path: str, data: dict):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def _load_cached_catalog(self):
        cached = self._load_json(self.catalog_cache_path, None)
        if cached and isinstance(cached.get("channels"), list):
            self.catalog = cached["channels"]
            self.catalog_by_code = {c["code"]: c for c in self.catalog}
            self.catalog_updated_at = float(cached.get("updated_at", 0))

    def _load_cached_fallbacks(self):
        cached = self._load_json(self.fallback_cache_path, None)
        if cached and isinstance(cached.get("by_key"), dict):
            self.fallback_by_key = cached["by_key"]
            self.fallback_stats = cached.get("stats", self.fallback_stats)
            extras = cached.get("extra_channels")
            if isinstance(extras, list):
                self.fallback_extra_channels = extras
                self._extra_by_code = {c["code"]: c for c in extras if c.get("code")}
            dead_codes = cached.get("verified_dead_codes")
            if isinstance(dead_codes, list):
                self._verified_dead_codes = set(dead_codes)

    # ---------- STB Parameter Binding ----------

    def build_stb_query_params(self, include_token: bool = False) -> dict:
        stb = self.config.get("stb", {})
        mac = stb.get("mac", "00:00:00:00:00:00").lower()
        params = {
            "verOldType": "0",
            "gModel": stb.get("model", "B862AV3.1-U"),
            "gGroupCode": "",
            "isIty": "1",
            "gAppChannel": "DEFAULT",
            "gCityCode": "DEFAULT",
            "gAreaId": "CHN",
            "apkVersion": stb.get("apk_version", "4.4.12"),
            "gAppVersionCode": stb.get("app_version_code", "4412"),
            "partnerCode": stb.get("partner_code", "GD_CUCC"),
            "gProductLineCode": "LIVOD",
            "gDowngrade": "EMERGENCY",
            "gRequests": "1",
            "multicast": "0",
            "gThirdPartyCDN": "0",
            "gSoftTermId": "TERMINAL",
            "gManufacturer": stb.get("manufacturer", "ZTE Corporation"),
            "gRomVersion": stb.get("rom_version", "3.18.0.5302"),
            "gTimestamp": str(int(time.time() * 1000)),
            "gApiLevel": stb.get("api_level", "28"),
            "platform": "LIVE",
            "area": stb.get("area", "GD_CUCC"),
            "version": "0.0.0.0",
            "gAppVersionName": stb.get("apk_version", "4.4.12"),
            "gOsVersion": stb.get("os_version", "9"),
            "gStbId": stb.get("stb_id", ""),
            "gOsType": "android",
            "gMac": mac,
            "gUserId": stb.get("user_id", ""),
            "mac": mac,
            "p": "GITV",
            "verType": "0",
        }
        if include_token and stb.get("stb_token"):
            params["token"] = stb["stb_token"]
        return params

    # ---------- Official GD_CUCC Channel Catalog ----------

    def refresh_catalog(self, force: bool = True) -> dict:
        refresh_sec = int(self.config.get("server", {}).get("catalog_refresh_seconds", 3600))
        if not force and self.catalog and (time.time() - self.catalog_updated_at < refresh_sec):
            return {"count": len(self.catalog), "cached": True}

        partner = self.config.get("stb", {}).get("partner_code", "GD_CUCC")
        group = self.config.get("stb", {}).get("group", "A04")
        url = f"http://epg-cucc.live.gitv.tv/chnInfos/{partner}/0.json?group={group}"

        req = urllib.request.Request(url, headers={"User-Agent": STB_UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))

        items = raw.get("data", [])
        channels = []
        for item in items:
            code = item.get("chnCode", "").strip()
            name = (item.get("chnName", "") or code).strip()
            if not code:
                continue
            sub_chns = item.get("chns") or []
            play_url = next((s.get("playUrl") for s in sub_chns if s.get("playUrl")), "")
            logo = item.get("chnIcon") or item.get("guideIcon") or item.get("bigChnIcon") or ""
            channels.append({
                "code": code,
                "name": name,
                "canon_key": normalize_channel_key(name) or normalize_channel_key(code),
                "group": _classify_channel(code, name),
                "logo": logo,
                "has_play_url": bool(play_url),
                "play_url": play_url,
                "definition": item.get("chnDefinition", ""),
                "forbid_replay": item.get("forbidReplay", 0),
            })

        channels.sort(key=_natural_channel_sort_key)

        with self._lock:
            self.catalog = channels
            self.catalog_by_code = {c["code"]: c for c in channels}
            self.catalog_updated_at = time.time()
            self._save_json(
                self.catalog_cache_path,
                {"updated_at": self.catalog_updated_at, "channels": channels},
            )
        return {"count": len(channels), "cached": False}

    # ---------- Fallback Subscription Sources ----------

    def get_fallback_config(self) -> dict:
        with self._lock:
            return {
                "subscriptions": list(self.fallback_cfg.get("subscriptions", [])),
                "custom_text": self.fallback_cfg.get("custom_text", ""),
                "stats": dict(self.fallback_stats),
            }

    def save_fallback_config(self, subscriptions: list[dict] | None = None, custom_text: str | None = None) -> dict:
        with self._lock:
            if subscriptions is not None:
                clean = []
                for idx, s in enumerate(subscriptions):
                    u = (s.get("url") or "").strip()
                    if not u:
                        continue
                    clean.append({
                        "id": (s.get("id") or f"sub_{idx+1}_{int(time.time())}").strip(),
                        "name": (s.get("name") or u).strip(),
                        "url": u,
                        "enabled": bool(s.get("enabled", True)),
                    })
                self.fallback_cfg["subscriptions"] = clean
            if custom_text is not None:
                self.fallback_cfg["custom_text"] = custom_text
            self._save_json(self.fallback_cfg_path, self.fallback_cfg)
        return self.refresh_fallbacks()

    def refresh_fallbacks(self) -> dict:
        with self._fallback_op_lock:
            return self._refresh_fallbacks_locked()

    def _refresh_fallbacks_locked(self) -> dict:
        with self._lock:
            subs = list(self.fallback_cfg.get("subscriptions", []))
            custom_text = self.fallback_cfg.get("custom_text", "")

        by_key: dict[str, list[dict]] = {}
        seen_per_key: dict[str, set[str]] = {}
        source_reports = []
        total_entries = 0

        def _add_entries(entries: list[dict]):
            nonlocal total_entries
            for e in entries:
                u = e["url"]
                # Skip IPv6-only literal URLs on IPv4-only LAN
                if "://[" in u:
                    continue
                # Skip known unreachable/private multicast raw links
                if u.startswith(("rtp://", "udp://")):
                    continue
                # Filter out known ad-injecting overseas relay streams
                if is_ad_blocked_url(u):
                    continue
                key = normalize_channel_key(e["name"])
                if not key:
                    continue
                s = seen_per_key.setdefault(key, set())
                if u in s:
                    continue
                s.add(u)
                by_key.setdefault(key, []).append({
                    "url": u,
                    "source": e["source"],
                    "name": e["name"],
                })
                total_entries += 1

        # 1. Custom pasted M3U/TXT takes highest fallback priority, and any channel
        #    outside the 110 GD_CUCC catalog (e.g. 港澳台频道) is automatically surfaced in /iptv.m3u!
        extra_channels: list[dict] = []
        if custom_text.strip():
            cust_entries = parse_playlist_text(custom_text, source_name="自定义粘贴源")
            _add_entries(cust_entries)
            source_reports.append({"id": "custom", "name": "自定义粘贴源", "ok": True, "count": len(cust_entries)})

            with self._lock:
                cat_keys = {
                    (c.get("canon_key") or normalize_channel_key(c["name"]))
                    for c in self.catalog
                }
            seen_extra_keys: set[str] = set()
            for e in cust_entries:
                u = e["url"]
                if "://[" in u or u.startswith(("rtp://", "udp://")) or is_ad_blocked_url(u):
                    continue
                key = normalize_channel_key(e["name"])
                if not key or key in cat_keys or key in seen_extra_keys:
                    continue
                seen_extra_keys.add(key)
                code = _make_extra_channel_code(e["name"], key)
                extra_channels.append({
                    "code": code,
                    "name": e["name"],
                    "canon_key": key,
                    "group": _classify_channel(code, e["name"], hint_group=e.get("group", "")),
                    "logo": e.get("logo", ""),
                    "has_play_url": True,
                })
            extra_channels.sort(key=_natural_channel_sort_key)

        # 2. Remote subscriptions
        for sub in subs:
            if not sub.get("enabled", True):
                source_reports.append({"id": sub["id"], "name": sub["name"], "ok": True, "count": 0, "disabled": True})
                continue
            url = sub["url"]
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 iptv-gdlt/1.0"})
                with urllib.request.urlopen(req, context=_SSL_CTX, timeout=15) as r:
                    body = r.read().decode("utf-8", errors="replace")
                entries = parse_playlist_text(body, source_name=sub["name"])
                _add_entries(entries)
                source_reports.append({"id": sub["id"], "name": sub["name"], "ok": True, "count": len(entries)})
            except Exception as e:
                source_reports.append({"id": sub["id"], "name": sub["name"], "ok": False, "count": 0, "error": str(e)})

        stats = {
            "updated_at": int(time.time()),
            "sources": source_reports,
            "total_entries": total_entries,
            "unique_keys": len(by_key),
            "extra_channels_count": len(extra_channels),
        }
        with self._lock:
            self.fallback_by_key = by_key
            self.fallback_extra_channels = extra_channels
            self._extra_by_code = {c["code"]: c for c in extra_channels}
            self.fallback_stats = stats
            self._fallback_winner.clear()
            self._dead_fallback_until.clear()
            self._verified_dead_codes.clear()
            self._save_json(
                self.fallback_cache_path,
                {
                    "by_key": by_key,
                    "extra_channels": extra_channels,
                    "verified_dead_codes": [],
                    "stats": stats,
                },
            )
        return stats

    def prune_dead_streams(self) -> dict:
        """Live-verify every currently playable channel and permanently remove unreachable ones
        from /iptv.m3u, /iptv.txt, and the active fallback index until next source refresh."""
        with self._fallback_op_lock:
            return self._prune_dead_streams_locked()

    def _prune_dead_streams_locked(self) -> dict:
        t0 = time.time()
        candidates = [c for c in self.list_channels_with_status() if c["ready"]]
        if not candidates:
            return {"checked": 0, "ok_count": 0, "removed_count": 0, "removed": [], "ms": 0}

        def _check_one(ch: dict):
            res = self.verify_channel(ch["code"], prefer="auto")
            return ch, res

        ok_channels = []
        dead_channels = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            for ch, res in ex.map(_check_one, candidates):
                if res.get("ok"):
                    ok_channels.append(ch)
                else:
                    dead_channels.append(ch)

        dead_codes = {ch["code"] for ch in dead_channels}
        dead_keys = set()
        for ch in dead_channels:
            k = ch.get("canon_key") or normalize_channel_key(ch["name"])
            if k:
                dead_keys.add(k)

        with self._lock:
            self._verified_dead_codes.update(dead_codes)
            for ch in ok_channels:
                self._verified_dead_codes.discard(ch["code"])
            # Prune dead channel keys from fallback index & extra channels
            for k in dead_keys:
                self.fallback_by_key.pop(k, None)
            if dead_codes:
                self.fallback_extra_channels = [
                    c for c in self.fallback_extra_channels if c["code"] not in dead_codes
                ]
                self._extra_by_code = {c["code"]: c for c in self.fallback_extra_channels}
            self.fallback_stats["pruned_at"] = int(time.time())
            self.fallback_stats["verified_ok_count"] = len(ok_channels)
            self.fallback_stats["removed_dead_count"] = len(dead_channels)
            self._save_json(
                self.fallback_cache_path,
                {
                    "by_key": self.fallback_by_key,
                    "extra_channels": self.fallback_extra_channels,
                    "verified_dead_codes": sorted(self._verified_dead_codes),
                    "stats": self.fallback_stats,
                },
            )

        return {
            "checked": len(candidates),
            "ok_count": len(ok_channels),
            "removed_count": len(dead_channels),
            "removed": [{"code": c["code"], "name": c["name"], "group": c["group"]} for c in dead_channels],
            "ms": int((time.time() - t0) * 1000),
        }

    def get_fallback_candidates(self, chn_code: str) -> list[dict]:
        with self._lock:
            ch = self.catalog_by_code.get(chn_code) or self._extra_by_code.get(chn_code)
            name = ch["name"] if ch else chn_code
            keys_to_try = []
            for raw in (name, chn_code):
                k = normalize_channel_key(raw)
                if k and k not in keys_to_try:
                    keys_to_try.append(k)
                b = _base_non4k_key(k)
                if b and b not in keys_to_try:
                    keys_to_try.append(b)

            cands = []
            seen = set()
            for k in keys_to_try:
                for item in self.fallback_by_key.get(k, []):
                    if item["url"] not in seen:
                        seen.add(item["url"])
                        cands.append(item)
            return cands

    # ---------- Authinfo Store ----------

    def get_auth_entry(self, chn_code: str) -> dict | None:
        with self._lock:
            return self.auth_store.get("channels", {}).get(chn_code)

    def update_auth_entries(self, entries: dict, stb_token: str | None = None, user_token: str | None = None) -> int:
        count = 0
        with self._lock:
            store_ch = self.auth_store.setdefault("channels", {})
            for code, info in entries.items():
                if not code or not info.get("authinfo"):
                    continue
                store_ch[code] = {
                    "authinfo": info["authinfo"],
                    "cdn_host": info.get("cdn_host") or self.config.get("server", {}).get("default_cdn_host", "58.248.112.203:8006"),
                    "captured_at": int(info.get("captured_at") or time.time()),
                    "source": info.get("source", "manual"),
                }
                self._edge_cache.pop(code, None)
                self._auth_expired_until.pop(code, None)
                self._verified_dead_codes.discard(code)
                count += 1
            if count > 0:
                self._save_json(self.auth_store_path, self.auth_store)

            cfg_changed = False
            if stb_token and stb_token != self.config.get("stb", {}).get("stb_token"):
                self.config.setdefault("stb", {})["stb_token"] = stb_token
                cfg_changed = True
            if user_token and user_token != self.config.get("stb", {}).get("user_token"):
                self.config.setdefault("stb", {})["user_token"] = user_token
                cfg_changed = True
            if cfg_changed:
                self._save_json(self.config_path, self.config)
        return count

    def import_from_text(self, text: str) -> dict:
        found = {}
        now_ts = int(time.time())
        for m in re.finditer(r"https?://([^/\s]+)/GD_CUCC/([A-Za-z0-9_\-]+)\.m3u8\?([^\s\"']+)", text):
            host, code, qs = m.group(1), m.group(2), m.group(3)
            q = urllib.parse.parse_qs(qs)
            ai = (q.get("Authinfo") or q.get("authinfo") or [""])[0]
            if ai:
                if ":8114" in host or ":8112" in host:
                    host = self.config.get("server", {}).get("default_cdn_host", "58.248.112.203:8006")
                found[code] = {"authinfo": ai, "cdn_host": host, "captured_at": now_ts, "source": "import"}

        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "http://" in line or "https://" in line:
                continue
            m = re.match(r"^([A-Za-z0-9_\-]+)\s*[=,\s]\s*([A-Za-z0-9+/=%\-_]{24,})$", line)
            if m:
                code, ai = m.group(1), urllib.parse.unquote(m.group(2))
                found[code] = {
                    "authinfo": ai,
                    "cdn_host": self.config.get("server", {}).get("default_cdn_host", "58.248.112.203:8006"),
                    "captured_at": now_ts,
                    "source": "import",
                }

        added = self.update_auth_entries(found)
        return {"imported": added, "channels": sorted(found.keys())}

    # ---------- Stream Resolution: Tier 1 (GD_CUCC STB) -> Tier 2 (Fallback) ----------

    def _resolve_slb_host(self, chn_code: str) -> str:
        default_host = self.config.get("server", {}).get("default_cdn_host", "58.248.112.203:8006")
        with self._lock:
            cached = self._slb_cache.get(chn_code)
            if cached and cached["expires_at"] > time.time():
                return cached["cdn_host"]

        try:
            params = self.build_stb_query_params(include_token=True)
            url = f"http://gdcucc-livod.dispatcher.gitv.tv/gitv_live/{chn_code}/{chn_code}.m3u8?" + urllib.parse.urlencode(params)
            req = urllib.request.Request(url, headers={"User-Agent": STB_UA})
            with urllib.request.urlopen(req, timeout=4) as r:
                j = json.loads(r.read().decode("utf-8", errors="replace"))
            d = j.get("data") or []
            if d and d[0].get("url"):
                host = urllib.parse.urlparse(d[0]["url"]).netloc
                if host:
                    with self._lock:
                        self._slb_cache[chn_code] = {"cdn_host": host, "expires_at": time.time() + 1800}
                    return host
        except Exception:
            pass

        entry = self.get_auth_entry(chn_code)
        if entry and entry.get("cdn_host"):
            return entry["cdn_host"]
        return default_host

    def _rewrite_m3u8(self, m3u8_text: str, final_url: str, proxy_ts: bool, base_url: str) -> tuple[str, int]:
        out_lines = []
        ts_count = 0
        for line in m3u8_text.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("#EXT-X-KEY") and 'URI="' in s:
                def _rep_key(m):
                    abs_k = urllib.parse.urljoin(final_url, m.group(1))
                    if proxy_ts and base_url:
                        enc = base64.urlsafe_b64encode(abs_k.encode("utf-8")).decode("ascii")
                        return f'URI="{base_url.rstrip("/")}/ts?u={enc}"'
                    return f'URI="{abs_k}"'
                out_lines.append(re.sub(r'URI="([^"]+)"', _rep_key, s))
            elif s.startswith("#"):
                out_lines.append(s)
            else:
                abs_ts = urllib.parse.urljoin(final_url, s)
                ts_count += 1
                if proxy_ts and base_url:
                    enc = base64.urlsafe_b64encode(abs_ts.encode("utf-8")).decode("ascii")
                    out_lines.append(f"{base_url.rstrip('/')}/ts?u={enc}")
                else:
                    out_lines.append(abs_ts)
        return "\n".join(out_lines) + "\n", ts_count

    def _try_gdcucc_primary(self, chn_code: str, proxy_ts: bool, base_url: str, ignore_neg_cache: bool = False):
        """Try fetching live M3U8 from Shenzhen Unicom ZTE STB channel. Returns (status, text, meta) or None."""
        entry = self.get_auth_entry(chn_code)
        if not entry or not entry.get("authinfo"):
            return None

        now = time.time()
        with self._lock:
            if not ignore_neg_cache and self._auth_expired_until.get(chn_code, 0) > now:
                return None
            c = self._edge_cache.get(chn_code)
            edge_cached = c["edge_url"] if (c and c["expires_at"] > now) else None

        m3u8_text = None
        final_url = None

        if edge_cached:
            try:
                req = urllib.request.Request(edge_cached, headers={"User-Agent": PLAYER_UA})
                with urllib.request.urlopen(req, timeout=5) as r:
                    body = r.read().decode("utf-8", errors="replace")
                    if "#EXTM3U" in body:
                        m3u8_text = body
                        final_url = r.geturl()
            except Exception:
                with self._lock:
                    self._edge_cache.pop(chn_code, None)

        if m3u8_text is None:
            slb_host = self._resolve_slb_host(chn_code)
            params = self.build_stb_query_params(include_token=False)
            qs = "Authinfo=" + urllib.parse.quote(entry["authinfo"], safe="") + "&" + urllib.parse.urlencode(params)
            partner = self.config.get("stb", {}).get("partner_code", "GD_CUCC")
            slb_url = f"http://{slb_host}/{partner}/{chn_code}.m3u8?{qs}"

            try:
                req = urllib.request.Request(slb_url, headers={"User-Agent": STB_UA})
                with urllib.request.urlopen(req, timeout=6) as r:
                    m3u8_text = r.read().decode("utf-8", errors="replace")
                    final_url = r.geturl()
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    with self._lock:
                        # Mark expired for 90s so players switch instantaneously to fallback
                        self._auth_expired_until[chn_code] = time.time() + 90
                return None
            except Exception:
                return None

            if "#EXTM3U" not in m3u8_text:
                return None

            with self._lock:
                self._edge_cache[chn_code] = {"edge_url": final_url, "expires_at": time.time() + 45}
                self._auth_expired_until.pop(chn_code, None)

        rewritten, ts_count = self._rewrite_m3u8(m3u8_text, final_url, proxy_ts, base_url)
        return 200, rewritten, {
            "source_type": "gdcucc_stb",
            "source_label": "深圳联通原画 (ZTE机顶盒)",
            "edge_host": urllib.parse.urlparse(final_url).netloc,
            "ts_count": ts_count,
        }

    def _fetch_hls_from_fallback_url(self, url: str, depth: int = 0) -> tuple[str, str] | None:
        """Fetch an HLS playlist from a fallback URL, recursively resolving master playlists."""
        if depth > 2 or is_ad_blocked_url(url):
            return None
        try:
            req = urllib.request.Request(url, headers={"User-Agent": FALLBACK_UA})
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=5) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                # If upstream is a raw MPEG-TS stream instead of HLS, skip for HLS-only browser playback
                if "video/mp2t" in ctype or "video/x-flv" in ctype:
                    return None
                final_url = r.geturl()
                if is_ad_blocked_url(final_url):
                    return None
                body = r.read(131072).decode("utf-8", errors="replace")
            if "#EXTM3U" not in body:
                return None
            # Handle master playlist (#EXT-X-STREAM-INF -> pick highest/first variant)
            if "#EXT-X-STREAM-INF" in body:
                sub_urls = [l.strip() for l in body.splitlines() if l.strip() and not l.startswith("#")]
                if sub_urls:
                    child_url = urllib.parse.urljoin(final_url, sub_urls[0])
                    return self._fetch_hls_from_fallback_url(child_url, depth + 1)
                return None
            # Ensure at least one media segment exists
            segs = [l.strip() for l in body.splitlines() if l.strip() and not l.startswith("#")]
            if not segs:
                return None
            return body, final_url
        except Exception:
            return None

    def _probe_single_fallback(self, cand: dict, verify_segment: bool = True):
        res = self._fetch_hls_from_fallback_url(cand["url"])
        if not res:
            return None
        m3u8_text, final_url = res
        if verify_segment:
            seg = next((l.strip() for l in m3u8_text.splitlines() if l.strip() and not l.startswith("#")), "")
            if not seg:
                return None
            seg_u = urllib.parse.urljoin(final_url, seg)
            if is_ad_blocked_url(seg_u):
                return None
            try:
                req = urllib.request.Request(seg_u, headers={"User-Agent": FALLBACK_UA})
                with urllib.request.urlopen(req, context=_SSL_CTX, timeout=5) as rs:
                    if is_ad_blocked_url(rs.geturl()):
                        return None
                    b = rs.read(512)
                    if not _is_valid_media_segment_head(b):
                        return None
            except Exception:
                return None
        return (cand, m3u8_text, final_url)

    def _try_fallback_pool(self, chn_code: str, proxy_ts: bool, base_url: str):
        cands = self.get_fallback_candidates(chn_code)
        if not cands:
            return None

        now = time.time()
        winner = None
        fresh_cands = []
        with self._lock:
            w = self._fallback_winner.get(chn_code)
            if w and w["expires_at"] > now and not is_ad_blocked_url(w["url"]):
                winner = {"url": w["url"], "source": w["source"], "is_winner": True}
            for c in cands:
                if is_ad_blocked_url(c["url"]):
                    continue
                if winner and c["url"] == winner["url"]:
                    continue
                if self._dead_fallback_until.get(c["url"], 0) > now:
                    continue
                fresh_cands.append(c)

        # Fast path: try sticky winner first (no extra segment probe needed)
        if winner:
            wres = self._probe_single_fallback(winner, verify_segment=False)
            if wres:
                cand, m3u8_text, final_url = wres
                rewritten, ts_count = self._rewrite_m3u8(m3u8_text, final_url, proxy_ts, base_url)
                return 200, rewritten, {
                    "source_type": "fallback",
                    "source_label": f"备用源兜底 ({cand.get('source', '备用源')})",
                    "edge_host": urllib.parse.urlparse(final_url).netloc,
                    "ts_count": ts_count,
                }
            else:
                with self._lock:
                    self._fallback_winner.pop(chn_code, None)
                    self._dead_fallback_until[winner["url"]] = time.time() + 180

        def _is_priority_cand(c: dict) -> bool:
            if c.get("source") == "自定义粘贴源":
                return True
            u_low = (c.get("url") or "").lower()
            return any(h in u_low for h in TRUSTED_CLEAN_HOSTS)

        priority_cands = [c for c in fresh_cands if _is_priority_cand(c)]
        general_cands = [c for c in fresh_cands if not _is_priority_cand(c)]

        chosen = None
        failed_urls = []

        # Tier A: Try verified clean priority sources in strict order first
        for cand in priority_cands[:4]:
            res = self._probe_single_fallback(cand, verify_segment=True)
            if res:
                chosen = res
                break
            failed_urls.append(cand["url"])

        # Tier B: Concurrent race across up to 16 general candidates if Tier A missed
        if not chosen:
            batch = general_cands[:16]
            if not batch and not priority_cands:
                # If all candidates were on cooldown, allow a retry of top 6 non-blocked
                batch = [c for c in cands if not is_ad_blocked_url(c["url"])][:6]
            if batch:
                ex = concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(batch)))
                try:
                    futs = {ex.submit(self._probe_single_fallback, c, True): c for c in batch}
                    for fut in concurrent.futures.as_completed(futs, timeout=10):
                        cand = futs[fut]
                        try:
                            res = fut.result()
                        except Exception:
                            res = None
                        if res:
                            chosen = res
                            break
                        else:
                            failed_urls.append(cand["url"])
                except concurrent.futures.TimeoutError:
                    pass
                finally:
                    ex.shutdown(wait=False, cancel_futures=True)

        if failed_urls:
            with self._lock:
                for u in failed_urls:
                    self._dead_fallback_until[u] = time.time() + 180

        if chosen:
            cand, m3u8_text, final_url = chosen
            with self._lock:
                self._fallback_winner[chn_code] = {
                    "url": cand["url"],
                    "source": cand.get("source", "备用源"),
                    "expires_at": time.time() + 600,
                }
            rewritten, ts_count = self._rewrite_m3u8(m3u8_text, final_url, proxy_ts, base_url)
            return 200, rewritten, {
                "source_type": "fallback",
                "source_label": f"备用源兜底 ({cand.get('source', '备用源')})",
                "edge_host": urllib.parse.urlparse(final_url).netloc,
                "ts_count": ts_count,
            }

        return None

    def fetch_live_m3u8(
        self,
        chn_code: str,
        proxy_ts: bool = False,
        base_url: str = "",
        prefer: str = "auto",
    ) -> tuple[int, str, dict]:
        """Resolve live HLS playlist:
        prefer='auto': Shenzhen Unicom ZTE STB primary -> automatic fallback on 401/missing!
        prefer='primary': Shenzhen Unicom only
        prefer='fallback': Fallback pool only
        """
        if prefer in ("auto", "primary"):
            res = self._try_gdcucc_primary(chn_code, proxy_ts=proxy_ts, base_url=base_url, ignore_neg_cache=(prefer == "primary"))
            if res:
                return res

        if prefer in ("auto", "fallback"):
            res = self._try_fallback_pool(chn_code, proxy_ts=proxy_ts, base_url=base_url)
            if res:
                return res

        return 404, f"# No available stream for {chn_code} (GD_CUCC expired/missing and no reachable fallback)\n", {
            "source_type": "none",
            "source_label": "无可用源",
        }

    def verify_channel(self, chn_code: str, prefer: str = "auto") -> dict:
        t0 = time.time()
        status, m3u8, meta = self.fetch_live_m3u8(chn_code, proxy_ts=False, prefer=prefer)
        if status != 200:
            return {
                "ok": False,
                "code": chn_code,
                "http_status": status,
                "source_type": meta.get("source_type", "none"),
                "source_label": meta.get("source_label", ""),
                "error": m3u8.strip(),
                "ms": int((time.time() - t0) * 1000),
            }
        ts_lines = [l.strip() for l in m3u8.splitlines() if l.strip() and not l.startswith("#")]
        valid_ts = False
        ts_status = None
        if ts_lines:
            try:
                ua = PLAYER_UA if meta.get("source_type") == "gdcucc_stb" else FALLBACK_UA
                req = urllib.request.Request(ts_lines[0], headers={"User-Agent": ua})
                with urllib.request.urlopen(req, context=_SSL_CTX, timeout=6) as rt:
                    ts_status = rt.status
                    b = rt.read(1024)
                    valid_ts = _is_valid_media_segment_head(b)
            except Exception as e:
                return {
                    "ok": False,
                    "code": chn_code,
                    "http_status": 200,
                    "source_type": meta.get("source_type"),
                    "source_label": meta.get("source_label"),
                    "ts_error": str(e),
                    "ms": int((time.time() - t0) * 1000),
                }
        return {
            "ok": valid_ts,
            "code": chn_code,
            "http_status": status,
            "ts_status": ts_status,
            "valid_mpeg_ts": valid_ts,
            "ts_segments": len(ts_lines),
            "source_type": meta.get("source_type", ""),
            "source_label": meta.get("source_label", ""),
            "edge_host": meta.get("edge_host", ""),
            "ms": int((time.time() - t0) * 1000),
        }

    # ---------- Unified Channel Listing, Playlists & XMLTV EPG ----------

    def list_channels_with_status(self) -> list[dict]:
        with self._lock:
            auth_map = self.auth_store.get("channels", {})
            cat = list(self.catalog)
            extras = list(self.fallback_extra_channels)
            expired_map = dict(self._auth_expired_until)
            dead_codes = set(self._verified_dead_codes)
        now = time.time()
        result = []
        seen = set()
        for c in cat:
            code = c["code"]
            seen.add(code)
            ae = auth_map.get(code)
            has_auth = bool(ae and ae.get("authinfo"))
            cap_at = ae.get("captured_at", 0) if ae else 0
            auth_fresh = has_auth and (expired_map.get(code, 0) <= now) and ((now - cap_at) < 3500)
            fb_cands = self.get_fallback_candidates(code)
            fb_count = len(fb_cands)
            playable = (auth_fresh or (fb_count > 0)) and (code not in dead_codes)
            result.append({
                "code": code,
                "name": c["name"],
                "canon_key": c.get("canon_key") or normalize_channel_key(c["name"]),
                "group": c["group"],
                "logo": c.get("logo", ""),
                "has_play_url": c.get("has_play_url", False),
                "has_auth": has_auth,
                "auth_fresh": auth_fresh,
                "fallback_count": fb_count,
                "ready": playable,
                "captured_at": cap_at,
                "cdn_host": ae.get("cdn_host", "") if ae else "",
            })
        for c in extras:
            code = c["code"]
            if code in seen or code in dead_codes:
                continue
            seen.add(code)
            fb_count = len(self.get_fallback_candidates(code))
            if fb_count <= 0:
                continue
            result.append({
                "code": code,
                "name": c["name"],
                "canon_key": c.get("canon_key") or normalize_channel_key(c["name"]),
                "group": c.get("group", "港澳台频道"),
                "logo": c.get("logo", ""),
                "has_play_url": True,
                "has_auth": False,
                "auth_fresh": False,
                "fallback_count": fb_count,
                "ready": True,
                "captured_at": 0,
                "cdn_host": "",
            })
        for code, ae in auth_map.items():
            if code not in seen:
                cap_at = ae.get("captured_at", 0)
                fb_count = len(self.get_fallback_candidates(code))
                result.append({
                    "code": code,
                    "name": code,
                    "canon_key": normalize_channel_key(code),
                    "group": _classify_channel(code, code),
                    "logo": "",
                    "has_play_url": True,
                    "has_auth": True,
                    "auth_fresh": (expired_map.get(code, 0) <= now) and ((now - cap_at) < 3500),
                    "fallback_count": fb_count,
                    "ready": True,
                    "captured_at": cap_at,
                    "cdn_host": ae.get("cdn_host", ""),
                })
        result.sort(key=_natural_channel_sort_key)
        return result

    def generate_m3u(self, base_url: str, include_all: bool = False, proxy_ts: bool = False) -> str:
        base = base_url.rstrip("/")
        epg_url = f"{base}/epg.xml"
        lines = [f'#EXTM3U x-tvg-url="{epg_url}" url-tvg="{epg_url}"']
        channels = self.list_channels_with_status()
        for ch in channels:
            if not include_all and not ch["ready"]:
                continue
            code = ch["code"]
            name = ch["name"]
            grp = ch["group"]
            logo = ch["logo"]
            suffix = "?proxy=1" if proxy_ts else ""
            stream_url = f"{base}/live/{urllib.parse.quote(code)}.m3u8{suffix}"
            extinf = f'#EXTINF:-1 tvg-id="{code}" tvg-name="{name}" tvg-logo="{logo}" group-title="{grp}",{name}'
            lines.append(extinf)
            lines.append(stream_url)
        return "\n".join(lines) + "\n"

    def generate_txt(self, base_url: str, include_all: bool = False, proxy_ts: bool = False) -> str:
        base = base_url.rstrip("/")
        epg_xml_url = f"{base}/epg.xml"
        channels = self.list_channels_with_status()
        grouped: dict[str, list[dict]] = {}
        for ch in channels:
            if not include_all and not ch["ready"]:
                continue
            grouped.setdefault(ch["group"], []).append(ch)
        lines = [
            f'# x-tvg-url="{epg_xml_url}" url-tvg="{epg_xml_url}"',
        ]
        suffix = "?proxy=1" if proxy_ts else ""
        for grp, items in grouped.items():
            lines.append(f"{grp},#genre#")
            for ch in items:
                stream_url = f"{base}/live/{urllib.parse.quote(ch['code'])}.m3u8{suffix}"
                lines.append(f"{ch['name']},{stream_url}")
            lines.append("")
        return "\n".join(lines)

    def generate_tvbox_json(self, base_url: str, include_all: bool = False, proxy_ts: bool = False) -> dict:
        """Generate TVBox / 影视仓 / OK影视 unified config fusing TXT/M3U + EPG + channel logos."""
        base = base_url.rstrip("/")
        q_parts = []
        if include_all:
            q_parts.append("all=1")
        if proxy_ts:
            q_parts.append("proxy=1")
        qs = ("?" + "&".join(q_parts)) if q_parts else ""
        return {
            "lives": [
                {
                    "name": "深圳联通 IPTV (TXT + EPG 融合)",
                    "type": 0,
                    "url": f"{base}/iptv.txt{qs}",
                    "playerType": 1,
                    "ua": "okhttp/3.15",
                    "epg": f"{base}/epg?ch={{name}}&date={{date}}",
                    "logo": f"{base}/logo/{{name}}.png",
                },
                {
                    "name": "深圳联通 IPTV (M3U + XMLTV 融合)",
                    "type": 0,
                    "url": f"{base}/iptv.m3u{qs}",
                    "playerType": 1,
                    "ua": "okhttp/3.15",
                    "epg": f"{base}/epg.xml",
                    "logo": f"{base}/logo/{{name}}.png",
                },
            ]
        }

    def resolve_channel_logo(self, name_or_code: str) -> str:
        raw = re.sub(r"\.(png|jpg|jpeg|webp)$", "", (name_or_code or "").strip(), flags=re.IGNORECASE)
        if not raw:
            return ""
        with self._lock:
            by_code = dict(self.catalog_by_code)
            cat = list(self.catalog)
        if raw in by_code and by_code[raw].get("logo"):
            return by_code[raw]["logo"]
        qkey = normalize_channel_key(raw)
        for c in cat:
            if c.get("logo") and (c["name"] == raw or c.get("canon_key") == qkey or normalize_channel_key(c["name"]) == qkey):
                return c["logo"]
        return ""

    def _fetch_channel_epg(self, chn_code: str) -> list[dict]:
        partner = self.config.get("stb", {}).get("partner_code", "GD_CUCC")
        b64 = base64.b64encode(chn_code.encode("utf-8")).decode("ascii")
        url = f"http://epg-cucc.live.gitv.tv/chnPlayNextEpg/{partner}/{b64}.json"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": STB_UA})
            with urllib.request.urlopen(req, timeout=4) as r:
                j = json.loads(r.read().decode("utf-8", errors="replace"))
            return j.get("data") or []
        except Exception:
            return []

    def _fetch_remote_xmltv(self, target_keys: set[str]) -> tuple[dict[str, list[dict]], str]:
        """Stream-parse remote multi-day Chinese XMLTV feed (low RAM) for target canonical keys."""
        sources = self.config.get("server", {}).get("epg_sources") or DEFAULT_EPG_SOURCES
        now_sec = int(time.time())
        win_start = now_sec - 24 * 3600
        win_end = now_sec + 72 * 3600

        for url in sources:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 iptv-gdlt/1.0"})
                with urllib.request.urlopen(req, context=_SSL_CTX, timeout=20) as r:
                    raw = r.read()
                if raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)

                id_to_keys: dict[str, set[str]] = {}
                by_key: dict[str, list[dict]] = {}

                for _ev, elem in ET.iterparse(io.BytesIO(raw), events=("end",)):
                    tag = elem.tag
                    if tag == "channel":
                        cid = (elem.attrib.get("id") or "").strip()
                        matched_keys = set()
                        if cid:
                            k0 = normalize_channel_key(cid)
                            if k0 in target_keys:
                                matched_keys.add(k0)
                        for dn in elem.findall("display-name"):
                            if dn.text:
                                k = normalize_channel_key(dn.text)
                                if k in target_keys:
                                    matched_keys.add(k)
                        if cid and matched_keys:
                            id_to_keys[cid] = matched_keys
                        elem.clear()
                    elif tag == "programme":
                        cid = (elem.attrib.get("channel") or "").strip()
                        mkeys = id_to_keys.get(cid)
                        if mkeys:
                            st = _parse_xmltv_time(elem.attrib.get("start", ""))
                            et = _parse_xmltv_time(elem.attrib.get("stop", ""))
                            title_el = elem.find("title")
                            title = (title_el.text or "").strip() if title_el is not None else ""
                            if st and et and title and et >= win_start and st <= win_end:
                                cat_el = elem.find("category")
                                cat = (cat_el.text or "").strip() if cat_el is not None else ""
                                item = {"start": st, "end": et, "title": title, "tag": cat}
                                for k in mkeys:
                                    by_key.setdefault(k, []).append(item)
                        elem.clear()

                if by_key:
                    return by_key, url
            except Exception as e:
                print(f"[WARN] Remote XMLTV fetch failed ({url}): {e}")
        return {}, ""

    def refresh_epg(self, force_xmltv: bool = False) -> dict:
        """Fuse multi-day Chinese XMLTV + official Shenzhen Unicom GITV real-time EPG,
        build /epg.xml + /epg.xml.gz + DIYP index, and persist to Docker SSD volume."""
        with self._epg_refresh_lock:
            channels = self.list_channels_with_status()
            target_keys: set[str] = set()
            code_to_keys: dict[str, list[str]] = {}
            for c in channels:
                keys = []
                for raw in (c["name"], c["code"]):
                    k = normalize_channel_key(raw)
                    if k and k not in keys:
                        keys.append(k)
                    b = _base_non4k_key(k)
                    if b and b not in keys:
                        keys.append(b)
                code_to_keys[c["code"]] = keys
                target_keys.update(keys)

            # 1. Refresh full multi-day XMLTV at most every 2 hours (unless forced)
            xmltv_ttl = int(self.config.get("server", {}).get("epg_xmltv_refresh_seconds", 7200))
            if force_xmltv or not self._epg_xmltv_by_key or (time.time() - self._epg_xmltv_fetched_at >= xmltv_ttl):
                by_key, src_url = self._fetch_remote_xmltv(target_keys)
                if by_key:
                    self._epg_xmltv_by_key = by_key
                    self._epg_xmltv_source = src_url
                    self._epg_xmltv_fetched_at = time.time()

            # 2. Fetch real-time official Shenzhen Unicom GITV EPG across GD_CUCC channels
            gitv_raw: dict[str, list[dict]] = {}
            gitv_targets = [c["code"] for c in channels if not c["code"].startswith("EXT_")]
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
                futs = {ex.submit(self._fetch_channel_epg, code): code for code in gitv_targets}
                for fut in concurrent.futures.as_completed(futs):
                    code = futs[fut]
                    try:
                        gitv_raw[code] = fut.result()
                    except Exception:
                        gitv_raw[code] = []

            # 3. Fuse XMLTV full schedule + GITV real-time entries per channel code
            progs_by_code: dict[str, list[dict]] = {}
            gitv_covered = 0
            total_progs = 0

            for c in channels:
                code = c["code"]
                merged: list[dict] = []
                # Pick first matching XMLTV key (exact key before non-4K fallback key)
                for k in code_to_keys.get(code, []):
                    if k in self._epg_xmltv_by_key:
                        merged.extend(self._epg_xmltv_by_key[k])
                        break

                g_items = gitv_raw.get(code) or []
                if g_items:
                    gitv_covered += 1
                    for p in g_items:
                        st_ms = p.get("startTime")
                        et_ms = p.get("endTime")
                        title = (p.get("title") or p.get("packageName") or "").strip()
                        if not st_ms or not et_ms or not title:
                            continue
                        st = int(int(st_ms) / 1000)
                        et = int(int(et_ms) / 1000)
                        # Only add GITV slot if not overlapping an existing XMLTV slot within 5 min
                        overlap = any(abs(m["start"] - st) < 300 for m in merged)
                        if not overlap:
                            merged.append({
                                "start": st,
                                "end": et,
                                "title": title,
                                "tag": (p.get("tag") or "").strip(),
                            })

                # Deduplicate by start timestamp and sort chronologically
                if merged:
                    dedup: dict[int, dict] = {}
                    for m in merged:
                        dedup[m["start"]] = m
                    ordered = [dedup[k] for k in sorted(dedup.keys())]
                    progs_by_code[code] = ordered
                    total_progs += len(ordered)

            # 4. Render standard XMLTV (include exact TXT display name + normalized aliases for 100% TXT/EPG matching)
            lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<tv generator-info-name="iptv-gdlt-docker">']
            for c in channels:
                cid = saxutils.escape(c["code"])
                cname = c["name"]
                aliases = [cname]
                ck = c.get("canon_key") or normalize_channel_key(cname)
                if ck and ck not in aliases:
                    aliases.append(ck)
                m_c = re.match(r"^CCTV(\d+\+?)$", ck or "")
                if m_c:
                    dash_name = f"CCTV-{m_c.group(1)}"
                    if dash_name not in aliases:
                        aliases.append(dash_name)
                lines.append(f'  <channel id="{cid}">')
                for dn in aliases:
                    lines.append(f'    <display-name lang="zh">{saxutils.escape(dn)}</display-name>')
                if c.get("logo"):
                    lines.append(f'    <icon src="{saxutils.escape(c["logo"])}" />')
                lines.append("  </channel>")

            for code, progs in progs_by_code.items():
                cid = saxutils.escape(code)
                for p in progs:
                    lines.append(
                        f'  <programme start="{_fmt_xmltv_time(p["start"])}" '
                        f'stop="{_fmt_xmltv_time(p["end"])}" channel="{cid}">'
                    )
                    lines.append(f'    <title lang="zh">{saxutils.escape(p["title"])}</title>')
                    if p.get("tag"):
                        lines.append(f'    <category lang="zh">{saxutils.escape(p["tag"])}</category>')
                    lines.append("  </programme>")

            lines.append("</tv>\n")
            xml_str = "\n".join(lines)
            gz_bytes = gzip.compress(xml_str.encode("utf-8"), compresslevel=6)
            now_ts = int(time.time())
            stats = {
                "updated_at": now_ts,
                "channels_covered": len(progs_by_code),
                "total_channels": len(channels),
                "total_programmes": total_progs,
                "xmltv_source": self._epg_xmltv_source,
                "gitv_channels": gitv_covered,
                "xml_bytes": len(xml_str.encode("utf-8")),
                "gz_bytes": len(gz_bytes),
            }

            with self._lock:
                self._epg_xml = xml_str
                self._epg_gz = gz_bytes
                self._epg_progs_by_code = progs_by_code
                self._epg_updated_at = float(now_ts)
                self._epg_stats = stats

            # Persist atomically onto Docker volume (/data/iptv-gdlt)
            try:
                tmp_x = self.epg_xml_path + ".tmp"
                with open(tmp_x, "w", encoding="utf-8") as f:
                    f.write(xml_str)
                os.replace(tmp_x, self.epg_xml_path)

                tmp_g = self.epg_gz_path + ".tmp"
                with open(tmp_g, "wb") as f:
                    f.write(gz_bytes)
                os.replace(tmp_g, self.epg_gz_path)

                self._save_json(self.epg_index_path, {"stats": stats, "progs_by_code": progs_by_code})
            except Exception as e:
                print(f"[WARN] Failed to persist EPG cache to disk: {e}")

            return stats

    def generate_epg_xml(self, force: bool = False) -> str:
        ttl = int(self.config.get("server", {}).get("epg_cache_seconds", 900))
        with self._lock:
            if not force and self._epg_xml and (time.time() - self._epg_updated_at < ttl):
                return self._epg_xml
        self.refresh_epg(force_xmltv=force)
        with self._lock:
            return self._epg_xml

    def generate_epg_xml_gz(self, force: bool = False) -> bytes:
        ttl = int(self.config.get("server", {}).get("epg_cache_seconds", 900))
        with self._lock:
            if not force and self._epg_gz and (time.time() - self._epg_updated_at < ttl):
                return self._epg_gz
        self.refresh_epg(force_xmltv=force)
        with self._lock:
            return self._epg_gz

    def get_epg_now_all(self) -> dict:
        now = int(time.time())
        with self._lock:
            stats = dict(self._epg_stats)
            progs_map = dict(self._epg_progs_by_code)
        now_by_code = {}
        for code, progs in progs_map.items():
            cur = None
            nxt = None
            for i, p in enumerate(progs):
                if p["start"] <= now < p["end"]:
                    cur = {
                        "title": p["title"],
                        "start": _fmt_hhmm(p["start"]),
                        "end": _fmt_hhmm(p["end"]),
                        "tag": p.get("tag", ""),
                    }
                    if i + 1 < len(progs):
                        np = progs[i + 1]
                        nxt = {
                            "title": np["title"],
                            "start": _fmt_hhmm(np["start"]),
                            "end": _fmt_hhmm(np["end"]),
                            "tag": np.get("tag", ""),
                        }
                    break
                elif p["start"] > now and nxt is None:
                    nxt = {
                        "title": p["title"],
                        "start": _fmt_hhmm(p["start"]),
                        "end": _fmt_hhmm(p["end"]),
                        "tag": p.get("tag", ""),
                    }
            if cur or nxt:
                now_by_code[code] = {"now": cur, "next": nxt}
        return {"stats": stats, "now_by_code": now_by_code}

    def get_epg_diyp(self, ch: str, date_str: str = "") -> dict:
        """Return DIYP / TVBox / Web-UI JSON schedule for a channel name or code on a given date."""
        if not date_str:
            date_str = datetime.datetime.now(tz=_TZ_CN).strftime("%Y-%m-%d")
        norm_date = date_str.replace("/", "-")
        with self._lock:
            progs_map = self._epg_progs_by_code
            cat = list(self.catalog)
            by_code = dict(self.catalog_by_code)

        # Resolve target code by exact code first, then canonical name match
        target_code = None
        channel_name = ch
        if ch in by_code:
            target_code = ch
            channel_name = by_code[ch]["name"]
        else:
            qkey = normalize_channel_key(ch)
            for c in cat:
                if c.get("canon_key") == qkey or normalize_channel_key(c["name"]) == qkey:
                    target_code = c["code"]
                    channel_name = c["name"]
                    break

        epg_data = []
        if target_code and target_code in progs_map:
            for p in progs_map[target_code]:
                dt_s = datetime.datetime.fromtimestamp(p["start"], tz=_TZ_CN)
                if dt_s.strftime("%Y-%m-%d") == norm_date:
                    epg_data.append({
                        "start": _fmt_hhmm(p["start"]),
                        "end": _fmt_hhmm(p["end"]),
                        "title": p["title"],
                        "desc": p.get("tag", ""),
                    })

        return {
            "code": 200,
            "message": "请求成功" if epg_data else "暂无当日节目单",
            "channel_code": target_code or ch,
            "channel_name": channel_name,
            "date": norm_date,
            "epg_data": epg_data,
        }
