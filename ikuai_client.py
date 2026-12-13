"""iKuai OS V4 API Client (Zero external dependencies).

Supports:
- Login (/Action/login with MD5 + salt_11 Base64)
- Generic /Action/call RPC
- Built-in tcpdump capture & PCAP Authinfo/token extraction for ZTE STB
- File management (list, mkdir, multipart upload)
- Docker Compose & Container management
"""

import base64
import hashlib
import http.cookiejar
import json
import os
import re
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


class IKuaiClient:
    def __init__(self, base_url: str, username: str, password: str, timeout: int = 15):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.logged_in = False

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        self._ssl_ctx = ctx
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx),
            urllib.request.HTTPCookieProcessor(self._cj),
        )

    def login(self) -> dict:
        payload = {
            "username": self.username,
            "passwd": hashlib.md5(self.password.encode("utf-8")).hexdigest(),
            "pass": base64.b64encode(f"salt_11{self.password}".encode("utf-8")).decode("utf-8"),
            "mod-passwd": 1,
        }
        res = self._post_json("/Action/login", payload)
        if res.get("code") != 0 and res.get("Result") != 10000:
            raise RuntimeError(f"iKuai login failed: {res}")
        if res.get("code") not in (0, None):
            raise RuntimeError(f"iKuai login rejected: {res}")
        self.logged_in = True
        return res

    def _ensure_login(self):
        if not self.logged_in:
            self.login()

    def _post_json(self, path: str, data: dict) -> dict:
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json", "isAjax": "1"},
            method="POST",
        )
        with self._opener.open(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return {"code": 0, "message": "empty"}
            return json.loads(raw)

    def call(self, func_name: str, action: str = "show", param: dict | None = None) -> dict:
        self._ensure_login()
        res = self._post_json(
            "/Action/call",
            {"func_name": func_name, "action": action, "param": param or {}},
        )
        # Re-login once if session expired (code 1008)
        if res.get("code") == 1008:
            self.login()
            res = self._post_json(
                "/Action/call",
                {"func_name": func_name, "action": action, "param": param or {}},
            )
        return res

    def download_bytes(self, path: str) -> bytes:
        self._ensure_login()
        req = urllib.request.Request(self.base_url + path, headers={"User-Agent": "iptv-gdlt/1.0"})
        with self._opener.open(req, timeout=max(self.timeout, 30)) as resp:
            return resp.read()

    # ---------- File Management ----------

    def list_dir(self, path: str) -> list:
        res = self.call("file_mgmt", "show", {"TYPE": "data", "path": path})
        return res.get("results", {}).get("data", [])

    def mkdir(self, parent_path: str, dirname: str) -> dict:
        existing = [x.get("f_name") for x in self.list_dir(parent_path)]
        if dirname in existing:
            return {"code": 0, "message": "already exists"}
        return self.call("file_mgmt", "newdir", {"path": parent_path, "newname": dirname})

    def upload_file(self, remote_dir: str, filename: str, content: bytes) -> dict:
        self._ensure_login()
        boundary = f"----IPTVGdltBoundary{uuid.uuid4().hex}"
        field_name = urllib.parse.quote(filename, safe="")
        body = bytearray()
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
        )
        body.extend(b"Content-Type: application/octet-stream\r\n\r\n")
        body.extend(content)
        body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        encoded_path = urllib.parse.quote(remote_dir, safe="/")
        ts_ms = int(time.time() * 1000)
        url = f"{self.base_url}/Action/disk/upload?lastmodified={ts_ms}&path={encoded_path}"
        req = urllib.request.Request(
            url,
            data=bytes(body),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "isAjax": "1",
            },
            method="POST",
        )
        with self._opener.open(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except Exception:
                return {"code": 0, "raw": raw}

    # ---------- Docker Compose / Container ----------

    def list_compose(self) -> list:
        res = self.call("docker_compose", "show", {"TYPE": "data"})
        return res.get("results", {}).get("data", [])

    def list_containers(self) -> list:
        res = self.call("docker_container", "show", {"TYPE": "data"})
        return res.get("results", {}).get("data", [])

    def list_images(self) -> list:
        res = self.call("docker_image", "show", {"TYPE": "data"})
        return res.get("results", {}).get("data", [])

    def ensure_image(self, name: str, tag: str, timeout_sec: int = 180) -> dict:
        def _is_ready(img: dict) -> bool:
            return (
                img.get("name") == name
                and img.get("tag") == tag
                and img.get("status") in (0, 4, 5)
                and int(img.get("size") or 0) > 0
            )

        for img in self.list_images():
            if _is_ready(img):
                return {"code": 0, "message": "already installed", "image": f"{name}:{tag}"}
        res = self.call("docker_image", "install", {"name": name, "tag": tag, "image_logo": ""})
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            for img in self.list_images():
                if _is_ready(img):
                    return {"code": 0, "message": "installed", "image": f"{name}:{tag}"}
            time.sleep(3)
        raise TimeoutError(f"Timed out waiting for image {name}:{tag} to finish downloading (init={res})")

    def deploy_container(
        self,
        name: str,
        image: str,
        cmd: str,
        interface: str,
        ipaddr: str,
        ports: str,
        mounts: str,
        env: str,
        comment: str = "",
        memory_mb: int = 256,
        auto_start: int = 1,
    ) -> dict:
        # Remove existing container with the same name cleanly
        for ct in self.list_containers():
            if ct.get("name") == name:
                cid = ct.get("id")
                self.call("docker_container", "down", {"id": cid})
                time.sleep(1)
                self.call("docker_container", "del", {"id": cid})
                time.sleep(1)
        def _ik_enc(s: str) -> str:
            rep = {
                "%": "%25", " ": "%20", '"': "%22", "`": "%60", "$": "%24",
                "&": "%26", ";": "%3B", "\\": "%5C", "|": "%7C", "'": "%27",
            }
            return "".join(rep.get(ch, ch) for ch in s)

        payload = {
            "name": name,
            "image": image,
            "cmd": _ik_enc(cmd),
            "interface": interface,
            "ipaddr": ipaddr,
            "ip6addr": "",
            "mac": "",
            "ports": ports,
            "mounts": mounts,
            "env": _ik_enc(env),
            "comment": _ik_enc(comment),
            "auto_start": auto_start,
            "enabled": "yes",
            "file_size": 3 * 1024 * 1024,
            "file_num": 1,
            "cpushares": 0,
            "memory": memory_mb * 1024 * 1024,
        }
        return self.call("docker_container", "add", payload)

    def deploy_compose(self, tagname: str, yaml_text: str, enabled: str = "yes") -> dict:
        existing = self.list_compose()
        for item in existing:
            if item.get("tagname") == tagname:
                cid = item.get("id")
                self.call("docker_compose", "down", {"id": cid})
                self.call("docker_compose", "del", {"id": cid})
                time.sleep(1)
        b64 = base64.b64encode(yaml_text.encode("utf-8")).decode("ascii")
        return self.call(
            "docker_compose",
            "add",
            {"tagname": tagname, "file_64": b64, "enabled": enabled},
        )

    # ---------- Packet Capture for ZTE STB Authinfo Sync ----------

    def capture_stb_authinfo(
        self,
        stb_ip: str,
        interface: str = "lan1",
        duration_sec: int = 20,
        progress_cb=None,
    ) -> dict:
        """Temporarily capture outbound traffic of stb_ip on iKuai and extract GITV Authinfo & tokens."""
        tagname = "iptv_sync"
        # Clean stale rule with same tagname
        existing = self.call("tcpdump", "show", {"TYPE": "data,total"}).get("results", {}).get("data", [])
        for item in existing:
            if item.get("tagname") == tagname:
                self.call("tcpdump", "stop", {"id": str(item["id"])})
                self.call("tcpdump", "del", {"id": str(item["id"])})

        r_add = self.call(
            "tcpdump",
            "add",
            {
                "tagname": tagname,
                "interface": interface,
                "protocol": "tcp",
                "src_addr": stb_ip,
                "dst_addr": "",
                "src_port": "",
                "dst_port": "",
                "mac": "",
                "tcp_flags": "",
                "hit_num": 50000,
                "file_size": 10,
                "enabled": "yes",
            },
        )
        task_id = r_add.get("rowid") or (r_add.get("results") or {}).get("id")
        if task_id is None:
            lst = self.call("tcpdump", "show", {"TYPE": "data,total"}).get("results", {}).get("data", [])
            for item in lst:
                if item.get("tagname") == tagname:
                    task_id = item["id"]
                    break
        if task_id is None:
            raise RuntimeError(f"Failed to create iKuai tcpdump task: {r_add}")

        try:
            self.call("tcpdump", "start", {"id": str(task_id)})
            for i in range(duration_sec):
                if progress_cb:
                    progress_cb(i + 1, duration_sec)
                time.sleep(1)
            self.call("tcpdump", "stop", {"id": str(task_id)})
            time.sleep(0.8)

            lst = self.call("tcpdump", "show", {"TYPE": "data,total"}).get("results", {}).get("data", [])
            filename = None
            for item in lst:
                if str(item.get("id")) == str(task_id):
                    filename = item.get("filename")
                    break
            if not filename:
                raise RuntimeError("iKuai capture produced no pcap file")

            raw_pcap = self.download_bytes(f"/pcap/{filename}")
            return extract_gitv_from_pcap_bytes(raw_pcap)
        finally:
            try:
                self.call("tcpdump", "stop", {"id": str(task_id)})
                self.call("tcpdump", "del", {"id": str(task_id)})
            except Exception:
                pass


def extract_gitv_from_pcap_bytes(raw: bytes) -> dict:
    """Extract per-channel Authinfo, cdn_host, stb_token, and user_token from raw PCAP bytes."""
    found_channels = {}
    stb_token = None
    user_token = None

    if len(raw) >= 24 and raw[:4] in (b"\xd4\xc3\xb2\xa1", b"\xa1\xb2\xc3\xd4"):
        endian = "<" if raw[:4] == b"\xd4\xc3\xb2\xa1" else ">"
        off = 24
        streams = {}
        while off + 16 <= len(raw):
            ts_sec, ts_usec, incl_len, orig_len = struct.unpack(endian + "IIII", raw[off:off + 16])
            off += 16
            pkt = raw[off:off + incl_len]
            off += incl_len
            if len(pkt) < 54:
                continue
            eth_type = struct.unpack("!H", pkt[12:14])[0]
            ip_off = 14
            if eth_type == 0x8100:
                eth_type = struct.unpack("!H", pkt[16:18])[0]
                ip_off = 18
            if eth_type != 0x0800 or pkt[ip_off + 9] != 6:
                continue
            ihl = (pkt[ip_off] & 0x0F) * 4
            l4 = ip_off + ihl
            if len(pkt) < l4 + 20:
                continue
            sp, dp = struct.unpack("!HH", pkt[l4:l4 + 4])
            doff = ((pkt[l4 + 12] >> 4) & 0x0F) * 4
            payload = pkt[l4 + doff:]
            if payload:
                dip = ".".join(str(b) for b in pkt[ip_off + 16:ip_off + 20])
                streams.setdefault((sp, dip, dp), bytearray()).extend(payload)

        blobs = [bytes(b) for b in streams.values()]
    else:
        blobs = [raw]

    now_ts = int(time.time())
    for blob in blobs:
        text = blob.decode("utf-8", errors="ignore")
        # Extract GD_CUCC m3u8 requests with Authinfo
        for m in re.finditer(
            r"GET\s+/GD_CUCC/([A-Za-z0-9_\-]+)\.m3u8\?([^\s\r\n]+)\s+HTTP/1\.[01]\r\n(.*?)\r\n\r\n",
            text,
            re.S,
        ):
            chn_code, qs, hdrs = m.group(1), m.group(2), m.group(3)
            q = urllib.parse.parse_qs(qs)
            ai_list = q.get("Authinfo")
            if not ai_list:
                continue
            ai = ai_list[0]
            host_m = re.search(r"Host:\s*([^\r\n]+)", hdrs, re.I)
            host = host_m.group(1).strip() if host_m else "58.248.112.203:8006"
            # Prefer 8006 SLB host if captured; ignore edge 8112/8114 as default SLB
            if ":8114" in host or ":8112" in host:
                host = "58.248.112.203:8006"
            ts_val = now_ts
            if q.get("gTimestamp"):
                try:
                    ts_val = int(q["gTimestamp"][0]) // 1000
                except Exception:
                    pass
            found_channels[chn_code] = {
                "authinfo": ai,
                "cdn_host": host,
                "captured_at": ts_val,
                "source": "ikuai_capture",
            }

        # Extract token from dispatcher/epg calls
        tm = re.search(r"[?&]token=([0-9A-Fa-f]{64,})", text)
        if tm:
            stb_token = tm.group(1)

        # Extract userToken from playauth JSON
        um = re.search(r'"userToken"\s*:\s*"([0-9a-fA-F\-]{16,})"', text)
        if um:
            user_token = um.group(1)

    return {
        "channels": found_channels,
        "stb_token": stb_token,
        "user_token": user_token,
        "bytes_scanned": len(raw),
    }
