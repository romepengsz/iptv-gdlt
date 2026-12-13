"""Deploy iptv-gdlt directly to iKuai OS V4 Docker.

Steps:
1. Login to iKuai OS V4 using config.json credentials
2. Create /data/iptv-gdlt on iKuai SSD and upload runtime files
3. Pull python:3.12-alpine image via iKuai Docker (uses iKuai configured mirror)
4. Create & start 'iptv-gdlt' container on doc_app_default (172.18.20.10:8099, auto_start=1)
5. Wait for /health and run end-to-end verification (M3U, EPG, live MPEG-TS playback)
"""

import json
import os
import sys
import time
import urllib.request

from ikuai_client import IKuaiClient

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REMOTE_DIR = "/data/iptv-gdlt"
CONTAINER_NAME = "iptv-gdlt"
IMAGE_NAME = "python"
IMAGE_TAG = "3.12-slim"
CONTAINER_NET = "doc_app_default"
CONTAINER_IP = "172.18.20.10"
GATEWAY_IP = "172.18.20.1"

RUNTIME_FILES = [
    "ikuai_client.py",
    "iptv_core.py",
    "server.py",
    "hls.min.js",
    "config.json",
    "authinfo_store.json",
    "fallback_sources.json",
]


def main():
    cfg_path = os.path.join(BASE_DIR, "config.json")
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    ik_cfg = cfg["ikuai"]
    port = int(cfg.get("server", {}).get("listen_port", 8099))

    print(f"[1/5] Connecting to iKuai OS V4 at {ik_cfg['url']} ...")
    client = IKuaiClient(ik_cfg["url"], ik_cfg["username"], ik_cfg["password"])
    client.login()
    print("      Login OK!")

    print(f"[2/5] Creating {REMOTE_DIR} and uploading runtime files ...")
    print("      mkdir:", client.mkdir("/data", "iptv-gdlt"))
    for fname in RUNTIME_FILES:
        fpath = os.path.join(BASE_DIR, fname)
        with open(fpath, "rb") as f:
            content = f.read()
        res = client.upload_file(REMOTE_DIR, fname, content)
        print(f"      Uploaded {fname} ({len(content)} bytes) -> code={res.get('code')}")

    print(f"[3/5] Ensuring Docker image {IMAGE_NAME}:{IMAGE_TAG} is installed on iKuai ...")
    img_res = client.ensure_image(IMAGE_NAME, IMAGE_TAG, timeout_sec=180)
    print(f"      Image ready: {img_res}")

    print(f"[4/5] Deploying container '{CONTAINER_NAME}' ({CONTAINER_IP}:{port}) on iKuai ...")
    dep_res = client.deploy_container(
        name=CONTAINER_NAME,
        image=f"{IMAGE_NAME}:{IMAGE_TAG}",
        cmd="python3 /app/server.py",
        interface=CONTAINER_NET,
        ipaddr=CONTAINER_IP,
        ports=f"{port}:{port}/tcp",
        mounts=f"{REMOTE_DIR}:/app",
        env=f"TZ=Asia/Shanghai,PYTHONUNBUFFERED=1,IPTV_PORT={port}",
        comment="Shenzhen Unicom ZTE B862AV3.1-U IPTV Service",
        memory_mb=512,
        auto_start=1,
    )
    print(f"      deploy_container result: {dep_res}")
    if dep_res.get("code") not in (0, None):
        print(f"[ERROR] Container deploy failed: {dep_res}")
        sys.exit(1)

    print(f"[5/5] Waiting for http://{CONTAINER_IP}:{port}/health ...")
    service_base = None
    deadline = time.time() + 45
    while time.time() < deadline:
        for host in (CONTAINER_IP, GATEWAY_IP):
            try:
                with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=2) as r:
                    if r.status == 200:
                        service_base = f"http://{host}:{port}"
                        print(f"      Health OK on {service_base}: {r.read().decode('utf-8')}")
                        break
            except Exception:
                pass
        if service_base:
            break
        time.sleep(2)

    if not service_base:
        print("[WARN] Service not reachable yet. Inspecting containers...")
        print(json.dumps(client.list_containers(), ensure_ascii=False, indent=2))
        sys.exit(2)

    print("\n=== End-to-End Verification on iKuai ===")
    # Ensure fallback sources are freshly indexed and dead channels pruned
    try:
        req_fb = urllib.request.Request(
            f"{service_base}/api/fallbacks/refresh",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_fb, timeout=30) as r:
            print(f"POST /api/fallbacks/refresh -> {r.read().decode('utf-8')[:400]}")
        req_pr = urllib.request.Request(
            f"{service_base}/api/fallbacks/prune",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_pr, timeout=90) as r:
            print(f"POST /api/fallbacks/prune -> {r.read().decode('utf-8')[:400]}")
    except Exception as e:
        print(f"[WARN] fallback refresh/prune during deploy: {e}")

    for ep in ["/api/status", "/api/verify/G_CCTV-1-CQ", "/api/verify/G_CCTV-2-CQ", "/api/verify/G_CCTV-5-CQ", "/api/verify/G_GUANGDONG-CQ", "/api/verify/G_SHENZHEN-CQ"]:
        u = f"{service_base}{ep}"
        with urllib.request.urlopen(u, timeout=20) as r:
            body = r.read().decode("utf-8", errors="replace")
            print(f"\nGET {u} -> HTTP {r.status} (len={len(body)})")
            print(body[:500])

    # Trigger full Docker EPG fusion and verify XMLTV + GZ + DIYP endpoints
    try:
        req_epg = urllib.request.Request(
            f"{service_base}/api/epg/refresh",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_epg, timeout=45) as r:
            print(f"\nPOST /api/epg/refresh -> {r.read().decode('utf-8')}")
    except Exception as e:
        print(f"[WARN] epg refresh during deploy: {e}")

    for ep in ["/iptv.txt", "/tvbox.json", "/epg.xml", "/epg?ch=CCTV-1"]:
        u = f"{service_base}{ep}"
        with urllib.request.urlopen(u, timeout=20) as r:
            body = r.read().decode("utf-8", errors="replace")
            print(f"\nGET {u} -> HTTP {r.status} (len={len(body)}, X-TVG-URL={r.headers.get('X-TVG-URL')})")
            print(body[:500])

    with urllib.request.urlopen(f"{service_base}/epg.xml.gz", timeout=20) as r:
        gz_len = len(r.read())
        print(f"\nGET {service_base}/epg.xml.gz -> HTTP {r.status} ({gz_len} bytes)")

    print("\nDeployment succeeded!")
    print(f"  Web Console:  {service_base}/")
    print(f"  M3U Playlist: {service_base}/iptv.m3u")
    print(f"  TVBox Fused:  {service_base}/tvbox.json")
    print(f"  TXT Playlist: {service_base}/iptv.txt")
    print(f"  XMLTV EPG:    {service_base}/epg.xml")
    print(f"  XMLTV GZ:     {service_base}/epg.xml.gz")
    print(f"  DIYP EPG:     {service_base}/epg")
    print(f"  Gateway Alt:  http://{GATEWAY_IP}:{port}/iptv.m3u")


if __name__ == "__main__":
    main()
