"""Shenzhen Unicom (GD_CUCC) ZTE STB IPTV HTTP Server & Web Console.

Features:
- Bound Shenzhen Unicom ZTE B862AV3.1-U original HD/4K stream (priority 1)
- Automatic 401 failover to multi-source fallback M3U/TXT subscriptions (priority 2)
- Built-in offline hls.js browser player + Web management console
- Zero external dependencies (Python 3 stdlib only)
"""

import base64
import json
import os
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Alpine Linux (musl libc) defaults pthread stack to 128 KB, which can SIGSEGV (139)
# when threads run OpenSSL + libexpat XMLTV parsing. Set 2 MB stack before spawning any thread.
try:
    threading.stack_size(2 * 1024 * 1024)
except Exception:
    pass

from ikuai_client import IKuaiClient
from iptv_core import GdltIptvEngine, PLAYER_UA, FALLBACK_UA

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("IPTV_DATA_DIR", "").strip() or BASE_DIR
CACHE_DIR = os.environ.get("IPTV_CACHE_DIR", "").strip() or DATA_DIR
engine = GdltIptvEngine(BASE_DIR, data_dir=DATA_DIR, cache_dir=CACHE_DIR)

_TS_SSL_CTX = ssl.create_default_context()
_TS_SSL_CTX.check_hostname = False
_TS_SSL_CTX.verify_mode = ssl.CERT_NONE

sync_state_lock = threading.Lock()
sync_state = {
    "running": False,
    "progress": 0,
    "total": 0,
    "message": "空闲",
    "last_result": None,
}

HTML_CONSOLE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>深圳联通 IPTV (ZTE B862AV3.1-U) · iKuai 控制台</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --muted:#94a3b8; --text:#f1f5f9; --accent:#38bdf8; --ok:#22c55e; --warn:#f59e0b; --err:#ef4444; --border:#334155; }
  * { box-sizing: border-box; }
  body { margin:0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }
  .wrap { max-width: 1160px; margin: 0 auto; padding: 20px 16px 48px; }
  h1 { font-size: 22px; margin: 0 0 6px; display:flex; align-items:center; flex-wrap:wrap; gap:10px; }
  .sub { color:var(--muted); font-size:13px; margin-bottom:20px; }
  .grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap:14px; margin-bottom:18px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:18px; }
  .grid .card { margin-bottom:0; }
  .card h2 { font-size:15px; margin:0 0 12px; color:#e2e8f0; border-bottom:1px solid var(--border); padding-bottom:8px; display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px; }
  .kv { display:grid; grid-template-columns: 100px 1fr; gap:6px 10px; font-size:13px; }
  .kv .k { color:var(--muted); }
  .kv .v { font-family: ui-monospace, Consolas, monospace; word-break:break-all; }
  .url-row { display:flex; gap:8px; align-items:center; margin-bottom:8px; }
  .url-row input, input.txt { flex:1; background:#0f172a; color:var(--accent); border:1px solid var(--border); border-radius:6px; padding:7px 10px; font-family:monospace; font-size:12px; }
  input.txt { color:var(--text); font-family:inherit; font-size:13px; }
  button { background:#0284c7; color:#fff; border:none; border-radius:6px; padding:7px 12px; font-size:13px; cursor:pointer; font-weight:500; }
  button:hover { background:#0369a1; }
  button.sec { background:#334155; }
  button.sec:hover { background:#475569; }
  button.ok { background:#16a34a; }
  button.ok:hover { background:#15803d; }
  button.danger { background:#b91c1c; }
  button.danger:hover { background:#991b1b; }
  button:disabled { opacity:0.5; cursor:not-allowed; }
  .toolbar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:12px; }
  .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; white-space:nowrap; }
  .b-ok { background:rgba(34,197,94,.18); color:#4ade80; }
  .b-fb { background:rgba(56,189,248,.18); color:#38bdf8; }
  .b-exp { background:rgba(245,158,11,.18); color:#fbbf24; }
  .b-wait { background:rgba(148,163,184,.18); color:#94a3b8; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:9px 10px; border-bottom:1px solid var(--border); }
  th { color:var(--muted); font-weight:600; position:sticky; top:0; background:var(--card); }
  .logo { width:26px; height:26px; object-fit:contain; vertical-align:middle; margin-right:6px; border-radius:4px; background:#0f172a; }
  .sync-box { background:#0f172a; border:1px solid var(--border); border-radius:8px; padding:12px; font-size:13px; margin-top:10px; }
  textarea { width:100%; min-height:80px; background:#0f172a; color:var(--text); border:1px solid var(--border); border-radius:6px; padding:8px; font-family:monospace; font-size:12px; }
  select, input[type=search] { background:#0f172a; color:var(--text); border:1px solid var(--border); border-radius:6px; padding:6px 10px; font-size:13px; }
  .player-wrap { background:#000; border-radius:10px; overflow:hidden; position:relative; aspect-ratio:16/9; max-height:460px; width:100%; margin:0 auto; }
  .player-wrap video { width:100%; height:100%; background:#000; display:block; }
  .player-bar { display:flex; flex-direction:column; gap:8px; margin-top:10px; font-size:13px; }
  .quick-btns { display:flex; flex-wrap:wrap; gap:6px; max-height:92px; overflow:auto; }
  .sub-item { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:8px 10px; background:#0f172a; border:1px solid var(--border); border-radius:8px; margin-bottom:8px; font-size:13px; flex-wrap:wrap; }
  .sub-meta { flex:1; min-width:220px; }
  .sub-url { color:var(--muted); font-family:monospace; font-size:11px; word-break:break-all; }
  .epg-now { font-size:12px; color:#cbd5e1; max-width:240px; }
  .epg-now .t { color:var(--accent); font-family:monospace; margin-right:4px; }
  .epg-next { font-size:11px; color:var(--muted); margin-top:2px; }
  .modal-bg { display:none; position:fixed; inset:0; background:rgba(0,0,0,.72); z-index:99; align-items:center; justify-content:center; padding:16px; }
  .modal-bg.open { display:flex; }
  .modal-box { background:var(--card); border:1px solid var(--border); border-radius:12px; max-width:560px; width:100%; max-height:80vh; display:flex; flex-direction:column; overflow:hidden; }
  .modal-hd { padding:14px 16px; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; font-weight:600; }
  .modal-bd { padding:12px 16px; overflow:auto; font-size:13px; }
  .epg-row { display:flex; gap:12px; padding:7px 8px; border-bottom:1px solid rgba(51,65,85,.6); border-radius:6px; }
  .epg-row.cur { background:rgba(56,189,248,.16); border-left:3px solid var(--accent); font-weight:600; }
  .epg-tm { font-family:monospace; color:var(--accent); min-width:96px; }
</style>
<script src="/hls.min.js"></script>
</head>
<body>
<div class="wrap">
  <h1>📺 深圳联通 IPTV 直播服务 <span class="badge b-ok" id="readyBadge">加载中...</span></h1>
  <div class="sub">深圳联通中兴 B862AV3.1-U 原画优先 + 长期源自动兜底（告别 401） · 运行于爱快 iKuai Docker</div>

  <div class="card">
    <h2>
      <span>🎬 浏览器在线直播播放器 <span id="nowPlaying" style="font-weight:400;color:var(--accent);font-size:13px;margin-left:8px;">点击下方频道立即播放</span></span>
      <span id="streamSourceBadge" class="badge b-wait">待播放</span>
    </h2>
    <div class="player-wrap">
      <video id="videoEl" controls playsinline autoplay muted></video>
    </div>
    <div class="player-bar">
      <div id="playerEpgBar" style="font-size:13px;color:#e2e8f0;display:none;"></div>
      <div id="playerMsg" style="color:var(--muted);">默认策略：<b>深圳联通原画优先</b>，如原画未同步或 1 小时过期自动无缝切换至<b>备用源</b>（浏览器默认静音自动播，点视频右下角喇叭取消静音）。</div>
      <div class="quick-btns" id="quickChBtns"></div>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>已绑定中兴机顶盒参数</h2>
      <div class="kv" id="stbKv">加载中...</div>
    </div>

    <div class="card">
      <h2>
        <span>全屋播放器 24h 订阅 &amp; 内置 Docker EPG</span>
        <button class="sec" id="btnRefreshEpg" onclick="refreshEpg()">刷新 EPG</button>
      </h2>
      <div class="url-row"><input id="uM3u" readonly><button onclick="copyEl('uM3u')">复制 M3U</button></div>
      <div class="url-row"><input id="uTvbox" readonly><button onclick="copyEl('uTvbox')">复制 TVBox融合</button></div>
      <div class="url-row"><input id="uTxt" readonly><button onclick="copyEl('uTxt')">复制 TXT</button></div>
      <div class="url-row"><input id="uEpg" readonly><button onclick="copyEl('uEpg')">复制 XMLTV</button></div>
      <div class="url-row"><input id="uEpgGz" readonly><button onclick="copyEl('uEpgGz')">复制 XML.GZ</button></div>
      <div class="url-row"><input id="uEpgDiyp" readonly><button onclick="copyEl('uEpgDiyp')">复制 DIYP</button></div>
      <div id="epgStatsLine" style="font-size:12px;color:var(--accent);margin-top:6px;">EPG 加载中...</div>
      <div style="font-size:12px;color:var(--muted);margin-top:4px;">
        ✅ <b>TVBox / 影视仓 / OK影视</b> 直接填 <code>/tvbox.json</code> 即可一键融合 <b>TXT 直播源 + EPG 节目单 + 台标</b>；<b>TiviMate / APTV / Kodi</b> 直接填 <code>/iptv.m3u</code>（已自动绑定 <code>/epg.xml</code>）；<b>DIYP</b> 填 <code>/iptv.txt</code> + EPG 填 <code>/epg</code> 或 <code>/epg.xml</code>。
      </div>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>
        <span>🌐 长期备用源管理（自动兜底）</span>
        <span style="display:flex;gap:6px;flex-wrap:wrap;">
          <button class="sec" id="btnPruneFb" onclick="pruneDeadStreams()">检测并删除失效线路</button>
          <button class="sec" id="btnRefreshFb" onclick="refreshFallbacks()">刷新全部备用源</button>
        </span>
      </h2>
      <div id="autoUpdateLine" style="font-size:12px;color:var(--ok);margin-bottom:8px;">🔄 定时自动保活加载中...</div>
      <div id="fbList">加载中...</div>
      <div class="toolbar" style="margin-top:10px;">
        <input class="txt" id="newFbName" placeholder="源名称（可选）" style="max-width:160px;">
        <input class="txt" id="newFbUrl" placeholder="https://... (支持 M3U / TXT 订阅地址)">
        <button onclick="addFallbackSub()">添加订阅</button>
      </div>
      <details style="margin-top:8px;">
        <summary style="cursor:pointer;font-size:13px;color:var(--accent);">自定义粘贴本地 M3U / TXT 备用源（优先级最高）</summary>
        <div style="margin-top:8px;">
          <textarea id="customFbText" placeholder="粘贴 M3U 或 TXT 内容，例如：&#10;CCTV-1,http://...&#10;广东卫视,http://..."></textarea>
          <div style="margin-top:8px;"><button onclick="saveCustomFb()">保存自定义备用源</button></div>
        </div>
      </details>
    </div>

    <div class="card">
      <h2>📡 深圳联通原画同步（爱快抓包）</h2>
      <div class="toolbar">
        <label style="font-size:13px;color:var(--muted);">窗口：
          <select id="syncSec">
            <option value="20">20 秒</option>
            <option value="40" selected>40 秒</option>
            <option value="60">60 秒</option>
          </select>
        </label>
        <button class="ok" id="btnSync" onclick="startSync()">从爱快抓包同步原画</button>
        <button class="sec" onclick="refreshCatalog()">刷新联通目录</button>
      </div>
      <div class="sync-box" id="syncStatus">如需观看 8.7 Mbps 深圳联通原画流，可点击「从爱快抓包同步原画」并用机顶盒切台；过期后无需担心，服务会自动无缝切回备用源继续播。</div>
      <details style="margin-top:10px;">
        <summary style="cursor:pointer;font-size:13px;color:var(--accent);">手动导入联通抓包 URL / Authinfo</summary>
        <div style="margin-top:8px;">
          <textarea id="importText" placeholder="粘贴带 Authinfo 的链接或 G_CCTV-1-CQ=ZNAp..."></textarea>
          <div style="margin-top:8px;"><button onclick="importAuth()">导入 Authinfo</button></div>
        </div>
      </details>
    </div>
  </div>

  <div class="card">
    <h2>深圳联通融合频道列表</h2>
    <div class="toolbar">
      <input type="search" id="searchBox" placeholder="搜索频道名或代码..." oninput="renderTable()">
      <select id="filterMode" onchange="renderTable()">
        <option value="ready" selected>仅看当前可播频道</option>
        <option value="all">全部 110 频道目录</option>
      </select>
      <select id="groupFilter" onchange="renderTable()">
        <option value="">全部分组</option>
      </select>
    </div>
    <div style="max-height:520px;overflow:auto;">
      <table>
        <thead><tr><th>频道名称</th><th>频道代码</th><th>分组</th><th>正在播出 (EPG)</th><th>线路状态</th><th>操作</th></tr></thead>
        <tbody id="chBody"></tbody>
      </table>
    </div>
  </div>
</div>

<div class="modal-bg" id="epgModal" onclick="if(event.target===this)closeEpgModal()">
  <div class="modal-box">
    <div class="modal-hd">
      <span id="epgModalTitle">节目单</span>
      <button class="sec" onclick="closeEpgModal()">关闭</button>
    </div>
    <div class="modal-bd" id="epgModalBody">加载中...</div>
  </div>
</div>

<script>
let allChannels = [];
let epgNowMap = {};
let fbConfig = { subscriptions: [], custom_text: '', stats: {} };
const origin = window.location.origin;
document.getElementById('uM3u').value = origin + '/iptv.m3u';
document.getElementById('uTvbox').value = origin + '/tvbox.json';
document.getElementById('uTxt').value = origin + '/iptv.txt';
document.getElementById('uEpg').value = origin + '/epg.xml';
document.getElementById('uEpgGz').value = origin + '/epg.xml.gz';
document.getElementById('uEpgDiyp').value = origin + '/epg';

function copyEl(id){
  const el = document.getElementById(id);
  el.select();
  navigator.clipboard ? navigator.clipboard.writeText(el.value) : document.execCommand('copy');
  alert('已复制: ' + el.value);
}

async function loadStatus(){
  const r = await fetch('/api/status');
  const d = await r.json();
  const s = d.stb;
  document.getElementById('stbKv').innerHTML = `
    <div class="k">业务账号</div><div class="v">${s.user_id}</div>
    <div class="k">终端型号</div><div class="v">${s.model} (Android ${s.os_version} / ROM ${s.rom_version})</div>
    <div class="k">有线 MAC</div><div class="v">${s.mac}</div>
    <div class="k">STBID</div><div class="v">${s.stb_id}</div>
    <div class="k">局域网 IP</div><div class="v">${s.lan_ip} (爱快接口 ${d.ikuai_interface})</div>
    <div class="k">平台标识</div><div class="v">${s.partner_code} / ${s.launcher} (区域 ${s.area_code})</div>
  `;
  document.getElementById('readyBadge').textContent = `当前可播 ${d.ready_count} / 总目录 ${d.total_count}（联通原画 ${d.fresh_auth_count} · 备用源覆盖 ${d.fallback_covered_count}）`;
  const au = d.auto_update || {};
  const auEl = document.getElementById('autoUpdateLine');
  if (auEl) {
    const hrs = au.fallback_refresh_seconds ? (au.fallback_refresh_seconds / 3600).toFixed(1).replace(/\.0$/, '') : '0';
    const lastP = au.last_pruned_at ? new Date(au.last_pruned_at * 1000).toLocaleTimeString('zh-CN', {hour12:false}) : '待首次检测';
    auEl.textContent = au.fallback_refresh_seconds > 0
      ? `🔄 定时自动保活：每 ${hrs} 小时自动刷新订阅源${au.auto_prune_enabled ? '并全量测流剔除死链' : ''} · 上次测流 ${lastP}（有效 ${au.verified_ok_count || 0} / 剔除 ${au.removed_dead_count || 0}）`
      : '⏸️ 定时自动更新已关闭（可手动点击右侧按钮刷新或测流）';
  }
  updateSyncUi(d.sync);
}

async function loadFallbacks(){
  const r = await fetch('/api/fallbacks');
  fbConfig = await r.json();
  document.getElementById('customFbText').value = fbConfig.custom_text || '';
  const repMap = {};
  (fbConfig.stats?.sources || []).forEach(s => { repMap[s.id] = s; });
  const list = fbConfig.subscriptions || [];
  if (!list.length){
    document.getElementById('fbList').innerHTML = '<div style="color:var(--muted);font-size:13px;">暂未配置远程备用订阅源，可在下方添加。</div>';
    return;
  }
  document.getElementById('fbList').innerHTML = list.map((s, idx) => {
    const rep = repMap[s.id];
    let stBadge = '<span class="badge b-wait">待刷新</span>';
    if (!s.enabled) stBadge = '<span class="badge b-wait">已停用</span>';
    else if (rep) stBadge = rep.ok ? `<span class="badge b-ok">正常 · ${rep.count} 条流</span>` : `<span class="badge b-exp">拉取失败</span>`;
    return `<div class="sub-item">
      <div class="sub-meta">
        <div><b>${s.name}</b> ${stBadge}</div>
        <div class="sub-url">${s.url}</div>
      </div>
      <div style="display:flex;gap:6px;">
        <button class="sec" onclick="toggleFb(${idx})">${s.enabled ? '停用' : '启用'}</button>
        <button class="danger" onclick="delFb(${idx})">删除</button>
      </div>
    </div>`;
  }).join('');
}

async function addFallbackSub(){
  const url = document.getElementById('newFbUrl').value.trim();
  const name = document.getElementById('newFbName').value.trim() || url;
  if (!url) return alert('请输入 M3U/TXT 订阅地址');
  const subs = [...(fbConfig.subscriptions || []), { id: 'sub_' + Date.now(), name, url, enabled: true }];
  await saveFallbacksPayload({ subscriptions: subs });
  document.getElementById('newFbUrl').value = '';
  document.getElementById('newFbName').value = '';
}

async function toggleFb(idx){
  const subs = [...(fbConfig.subscriptions || [])];
  subs[idx].enabled = !subs[idx].enabled;
  await saveFallbacksPayload({ subscriptions: subs });
}

async function delFb(idx){
  const subs = [...(fbConfig.subscriptions || [])];
  subs.splice(idx, 1);
  await saveFallbacksPayload({ subscriptions: subs });
}

async function saveCustomFb(){
  const text = document.getElementById('customFbText').value;
  await saveFallbacksPayload({ custom_text: text });
  alert('已保存自定义备用源并重新匹配频道！');
}

async function saveFallbacksPayload(payload){
  const btn = document.getElementById('btnRefreshFb');
  btn.disabled = true; btn.textContent = '同步中...';
  try {
    await fetch('/api/fallbacks', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload) });
    await Promise.all([loadFallbacks(), loadStatus(), loadChannels()]);
  } finally {
    btn.disabled = false; btn.textContent = '刷新全部备用源';
  }
}

async function refreshFallbacks(){
  const btn = document.getElementById('btnRefreshFb');
  btn.disabled = true; btn.textContent = '刷新中...';
  try {
    const r = await fetch('/api/fallbacks/refresh', { method:'POST' });
    const d = await r.json();
    await Promise.all([loadFallbacks(), loadStatus(), loadChannels()]);
    alert(`备用源刷新完成：共索引 ${d.total_entries} 条流，覆盖 ${d.unique_keys} 个标准频道名`);
  } finally {
    btn.disabled = false; btn.textContent = '刷新全部备用源';
  }
}

async function pruneDeadStreams(){
  const btn = document.getElementById('btnPruneFb');
  btn.disabled = true; btn.textContent = '全量测流中(约20秒)...';
  try {
    const r = await fetch('/api/fallbacks/prune', { method:'POST' });
    const d = await r.json();
    await Promise.all([loadFallbacks(), loadStatus(), loadChannels()]);
    const names = (d.removed || []).map(x => x.name).join('、');
    alert(`全量检测完成（耗时 ${(d.ms/1000).toFixed(1)}s）：\n✅ 可播保留：${d.ok_count} 个频道\n🗑️ 已剔除失效线路：${d.removed_count} 个` + (names ? `\n剔除清单：${names}` : ''));
  } finally {
    btn.disabled = false; btn.textContent = '检测并删除失效线路';
  }
}

async function loadChannels(){
  const r = await fetch('/api/channels');
  allChannels = await r.json();
  const groups = [...new Set(allChannels.map(c => c.group))];
  const gf = document.getElementById('groupFilter');
  const cur = gf.value;
  gf.innerHTML = '<option value="">全部分组</option>' + groups.map(g => `<option value="${g}">${g}</option>`).join('');
  gf.value = cur;
  renderTable();
}

function renderTable(){
  const q = document.getElementById('searchBox').value.trim().toLowerCase();
  const mode = document.getElementById('filterMode').value;
  const grp = document.getElementById('groupFilter').value;

  const readyList = allChannels.filter(c => c.ready);
  // Highlight popular channels first in quick bar
  const priorityOrder = ['G_CCTV-1-CQ','G_CCTV-2-CQ','G_CCTV-5-CQ','G_CCTV-5PLUS-CQ','G_CCTV-6-CQ','G_CCTV-13-CQ','G_GUANGDONG-CQ','G_SHENZHEN-CQ','G_HUNAN-CQ','G_ZHEJIANG-CQ','G_DONGFANG-CQ','G_JIANGSU-CQ'];
  const quick = [...readyList].sort((a,b) => {
    const ia = priorityOrder.indexOf(a.code), ib = priorityOrder.indexOf(b.code);
    if (ia !== -1 || ib !== -1) return (ia === -1 ? 999 : ia) - (ib === -1 ? 999 : ib);
    return (b.auth_fresh - a.auth_fresh);
  }).slice(0, 24);
  document.getElementById('quickChBtns').innerHTML = quick.map(c =>
    `<button class="${c.auth_fresh ? 'ok' : 'sec'}" onclick="playCh('${c.code}','${c.name.replace(/'/g,"")}')">▶ ${c.name}</button>`
  ).join('');

  const rows = allChannels.filter(c => {
    if (mode === 'ready' && !c.ready) return false;
    if (grp && c.group !== grp) return false;
    if (q && !(c.name.toLowerCase().includes(q) || c.code.toLowerCase().includes(q))) return false;
    return true;
  });
  document.getElementById('chBody').innerHTML = rows.map(c => {
    const logo = c.logo ? `<img class="logo" src="${c.logo}" onerror="this.style.display='none'">` : '';
    let badge = '<span class="badge b-wait">暂无可用源</span>';
    if (c.auth_fresh) {
      badge = `<span class="badge b-ok">深圳联通原画</span>` + (c.fallback_count ? ` <span class="badge b-fb">+${c.fallback_count}备用</span>` : '');
    } else if (c.has_auth && c.fallback_count > 0) {
      badge = `<span class="badge b-fb">自动兜底 (${c.fallback_count}条)</span> <span class="badge b-exp">联通已过期</span>`;
    } else if (c.fallback_count > 0) {
      badge = `<span class="badge b-fb">长期备用源 (${c.fallback_count}条)</span>`;
    } else if (c.has_auth) {
      badge = `<span class="badge b-exp">联通已过期 · 无备用</span>`;
    }
    const liveUrl = `${origin}/live/${encodeURIComponent(c.code)}.m3u8`;
    const epgInfo = epgNowMap[c.code];
    let epgHtml = '<span style="color:var(--muted);font-size:12px;">-</span>';
    if (epgInfo && (epgInfo.now || epgInfo.next)) {
      const nowPart = epgInfo.now ? `<div><span class="t">${epgInfo.now.start}</span>${epgInfo.now.title}</div>` : '';
      const nextPart = epgInfo.next ? `<div class="epg-next">下档 ${epgInfo.next.start} ${epgInfo.next.title}</div>` : '';
      epgHtml = `<div class="epg-now">${nowPart}${nextPart}</div>`;
    }
    const epgBtn = `<button class="sec" onclick="showEpgModal('${c.code}','${c.name.replace(/'/g,"")}')">节目单</button>`;
    const acts = c.ready
      ? `<button class="ok" onclick="playCh('${c.code}','${c.name.replace(/'/g,"")}')">▶ 播放</button> ${epgBtn} <button class="sec" onclick="verifyCh('${c.code}', this)">测流</button> <button class="sec" onclick="navigator.clipboard?.writeText('${liveUrl}');alert('已复制直播链接')">复制</button>`
      : `${epgBtn} <span style="color:var(--muted);font-size:12px;">待同步/添加备用源</span>`;
    return `<tr><td>${logo}${c.name}</td><td style="font-family:monospace">${c.code}</td><td>${c.group}</td><td>${epgHtml}</td><td>${badge}</td><td>${acts}</td></tr>`;
  }).join('');
}

async function loadEpgNow(){
  try {
    const r = await fetch('/api/epg/now');
    const d = await r.json();
    epgNowMap = d.now_by_code || {};
    const st = d.stats || {};
    const upd = st.updated_at ? new Date(st.updated_at * 1000).toLocaleTimeString('zh-CN', {hour12:false}) : '同步中';
    document.getElementById('epgStatsLine').textContent =
      `📅 Docker 内置 EPG：已覆盖 ${st.channels_covered || 0}/${st.total_channels || 0} 频道 · 共 ${st.total_programmes || 0} 条节目 · 压缩体积 ${Math.round((st.gz_bytes||0)/1024)} KB · 更新于 ${upd}`;
    if (allChannels.length) renderTable();
  } catch (e) {}
}

async function refreshEpg(){
  const btn = document.getElementById('btnRefreshEpg');
  btn.disabled = true; btn.textContent = '同步中...';
  try {
    const r = await fetch('/api/epg/refresh', { method:'POST' });
    const st = await r.json();
    await loadEpgNow();
    alert(`EPG 同步完成：覆盖 ${st.channels_covered} 个频道，共 ${st.total_programmes} 条节目！`);
  } finally {
    btn.disabled = false; btn.textContent = '刷新 EPG';
  }
}

async function showEpgModal(code, name){
  document.getElementById('epgModalTitle').textContent = `📅 ${name} 今日节目单`;
  document.getElementById('epgModalBody').innerHTML = '加载中...';
  document.getElementById('epgModal').classList.add('open');
  try {
    const r = await fetch('/api/epg?ch=' + encodeURIComponent(code));
    const d = await r.json();
    const list = d.epg_data || [];
    if (!list.length) {
      document.getElementById('epgModalBody').innerHTML = '<div style="color:var(--muted);">暂无今日节目单，可点击上方「刷新 EPG」重新同步。</div>';
      return;
    }
    const nowHm = new Date().toTimeString().slice(0, 5);
    document.getElementById('epgModalBody').innerHTML = list.map(it => {
      const isCur = it.start <= nowHm && nowHm < it.end;
      return `<div class="epg-row ${isCur ? 'cur' : ''}">
        <span class="epg-tm">${it.start} - ${it.end}</span>
        <span>${it.title}${isCur ? ' <span class="badge b-ok" style="margin-left:6px;">正在播出</span>' : ''}</span>
      </div>`;
    }).join('');
  } catch (e) {
    document.getElementById('epgModalBody').textContent = '加载失败: ' + e;
  }
}

function closeEpgModal(){
  document.getElementById('epgModal').classList.remove('open');
}

let hlsInst = null;
async function playCh(code, name){
  const video = document.getElementById('videoEl');
  const url = `${origin}/live/${encodeURIComponent(code)}.m3u8?proxy=1`;
  const badge = document.getElementById('streamSourceBadge');
  document.getElementById('nowPlaying').textContent = `正在切换：${name} (${code})...`;
  const epgBar = document.getElementById('playerEpgBar');
  const epgInfo = epgNowMap[code];
  if (epgInfo && (epgInfo.now || epgInfo.next)) {
    const parts = [];
    if (epgInfo.now) parts.push(`📺 <b>正在播出</b>：${epgInfo.now.start}-${epgInfo.now.end} ${epgInfo.now.title}`);
    if (epgInfo.next) parts.push(`⏭️ <b>即将播出</b>：${epgInfo.next.start} ${epgInfo.next.title}`);
    epgBar.innerHTML = parts.join(' &nbsp;|&nbsp; ');
    epgBar.style.display = 'block';
  } else {
    epgBar.style.display = 'none';
  }
  badge.className = 'badge b-wait'; badge.textContent = '解析线路中...';
  document.getElementById('playerMsg').textContent = `正在优先探测深圳联通原画，失效则自动切换备用源...`;
  window.scrollTo({ top: 0, behavior: 'smooth' });

  // Pre-probe header to display exact active line (GD_CUCC vs Fallback)
  try {
    const pr = await fetch(url, { method: 'HEAD' });
    const srcType = pr.headers.get('X-Stream-Source') || '';
    const srcLabel = decodeURIComponent(pr.headers.get('X-Stream-Label') || '');
    if (pr.ok) {
      badge.className = srcType === 'gdcucc_stb' ? 'badge b-ok' : 'badge b-fb';
      badge.textContent = srcLabel || (srcType === 'gdcucc_stb' ? '深圳联通原画' : '备用源兜底');
      document.getElementById('playerMsg').textContent = `当前线路：${badge.textContent} · 播放地址：${url}`;
    } else {
      badge.className = 'badge b-exp'; badge.textContent = '线路不可用 (' + pr.status + ')';
      document.getElementById('nowPlaying').textContent = `播放失败：${name}`;
      document.getElementById('playerMsg').innerHTML = `<span style="color:#f87171;">❌ ${name} 的联通原画与所有备用候选源当前均不可达，请在上方刷新或添加新的备用源。</span>`;
      return;
    }
  } catch (e) {}

  if (hlsInst) { hlsInst.destroy(); hlsInst = null; }
  if (window.Hls && Hls.isSupported()) {
    hlsInst = new Hls({ lowLatencyMode: false, enableWorker: true });
    hlsInst.loadSource(url);
    hlsInst.attachMedia(video);
    hlsInst.on(Hls.Events.MANIFEST_PARSED, () => {
      document.getElementById('nowPlaying').textContent = `正在直播：${name} (${code})`;
      video.play().catch(()=>{});
    });
    hlsInst.on(Hls.Events.ERROR, (ev, data) => {
      if (data.fatal) {
        document.getElementById('nowPlaying').textContent = `播放中断：${name} (${data.details})`;
        document.getElementById('playerMsg').innerHTML = `<span style="color:#f87171;">❌ 播放异常：${data.details}，请重新点击播放以触发自动换源。</span>`;
      }
    });
  } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
    video.src = url;
    video.play().catch(()=>{});
  } else {
    alert('当前浏览器不支持 HLS，请将 /iptv.m3u 导入 VLC 或 PotPlayer 播放。');
  }
}

async function verifyCh(code, btn){
  btn.disabled = true; btn.textContent = '检测中...';
  try {
    const r = await fetch('/api/verify/' + encodeURIComponent(code));
    const d = await r.json();
    alert(d.ok
      ? `✅ ${code} 播放正常！\n生效线路: ${d.source_label}\n边缘节点: ${d.edge_host}\n分片数: ${d.ts_segments}\n耗时: ${d.ms}ms`
      : `❌ ${code} 检测失败: ${d.error || d.ts_error || ('HTTP ' + d.http_status)}`);
    loadStatus(); loadChannels();
  } finally {
    btn.disabled = false; btn.textContent = '测流';
  }
}

let pollTimer = null;
function updateSyncUi(s){
  if (!s) return;
  const box = document.getElementById('syncStatus');
  const btn = document.getElementById('btnSync');
  btn.disabled = !!s.running;
  if (s.running){
    box.innerHTML = `⏳ <b>正在爱快上抓包监听中 (${s.progress}/${s.total} 秒)...</b> 请用中兴机顶盒遥控器切换目标频道！`;
    if (!pollTimer) pollTimer = setInterval(pollSync, 1500);
  } else {
    if (pollTimer){ clearInterval(pollTimer); pollTimer = null; }
    if (s.last_result){
      const r = s.last_result;
      box.innerHTML = r.ok
        ? `✅ 上次同步完成：新提取/更新 <b>${r.updated}</b> 个原画频道 (${(r.channels||[]).join(', ') || '无新频道'})，已清理爱快临时抓包任务。`
        : `❌ 上次同步失败：${r.error}`;
    }
  }
}

async function pollSync(){
  const r = await fetch('/api/sync-status');
  const s = await r.json();
  updateSyncUi(s);
  if (!s.running){ loadStatus(); loadChannels(); }
}

async function startSync(){
  const sec = parseInt(document.getElementById('syncSec').value, 10) || 40;
  const r = await fetch('/api/sync-ikuai', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({duration: sec})});
  const d = await r.json();
  if (d.error) alert(d.error);
  pollSync();
}

async function refreshCatalog(){
  const r = await fetch('/api/refresh-catalog', {method:'POST'});
  const d = await r.json();
  alert('已刷新官方频道目录，共 ' + d.count + ' 个频道');
  loadStatus(); loadChannels();
}

async function importAuth(){
  const text = document.getElementById('importText').value;
  if (!text.trim()) return;
  const r = await fetch('/api/import-authinfo', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({text})});
  const d = await r.json();
  alert(`已导入 ${d.imported} 个频道的 Authinfo: ${(d.channels||[]).join(', ')}`);
  document.getElementById('importText').value = '';
  loadStatus(); loadChannels();
}

loadStatus();
loadFallbacks();
loadChannels();
loadEpgNow();
setInterval(loadEpgNow, 60000);
</script>
</body>
</html>
"""


def _run_ikuai_sync_worker(duration: int):
    try:
        ik_cfg = engine.config.get("ikuai", {})
        stb_cfg = engine.config.get("stb", {})
        client = IKuaiClient(
            ik_cfg.get("url", "https://192.168.9.1"),
            ik_cfg.get("username", "admin"),
            ik_cfg.get("password", ""),
        )
        client.login()

        def on_prog(cur, tot):
            with sync_state_lock:
                sync_state["progress"] = cur
                sync_state["total"] = tot

        res = client.capture_stb_authinfo(
            stb_ip=stb_cfg.get("lan_ip", "192.168.9.113"),
            interface=ik_cfg.get("capture_interface", "lan1"),
            duration_sec=duration,
            progress_cb=on_prog,
        )
        updated = engine.update_auth_entries(
            res.get("channels", {}),
            stb_token=res.get("stb_token"),
            user_token=res.get("user_token"),
        )
        with sync_state_lock:
            sync_state["running"] = False
            sync_state["message"] = f"完成，更新 {updated} 个频道"
            sync_state["last_result"] = {
                "ok": True,
                "updated": updated,
                "channels": sorted(res.get("channels", {}).keys()),
                "bytes_scanned": res.get("bytes_scanned", 0),
            }
    except Exception as e:
        with sync_state_lock:
            sync_state["running"] = False
            sync_state["message"] = f"失败: {e}"
            sync_state["last_result"] = {"ok": False, "error": str(e)}


class IptvHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write(f"[{time.strftime('%H:%M:%S')}] {self.client_address[0]} {fmt % args}\n")
        sys.stdout.flush()

    def _base_url(self) -> str:
        pub = engine.config.get("server", {}).get("public_base_url", "").strip()
        if pub:
            return pub.rstrip("/")
        host = self.headers.get("Host")
        if host:
            return f"http://{host}"
        port = engine.config.get("server", {}).get("listen_port", 8099)
        return f"http://192.168.9.1:{port}"

    def _send(self, code: int, body: bytes | str, content_type: str = "text/plain; charset=utf-8", extra_headers: dict | None = None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "X-Stream-Source, X-Stream-Label")
        self.send_header("Cache-Control", "no-cache")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Expose-Headers", "X-Stream-Source, X-Stream-Label")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html", "/play"):
            self._send(200, HTML_CONSOLE, "text/html; charset=utf-8")
            return

        if path == "/hls.min.js":
            js_path = os.path.join(BASE_DIR, "hls.min.js")
            if os.path.exists(js_path):
                with open(js_path, "rb") as f:
                    data = f.read()
                self._send(200, data, "application/javascript; charset=utf-8", {"Cache-Control": "public, max-age=86400"})
            else:
                self._send(404, "hls.min.js not found")
            return

        if path == "/health":
            self._send_json(200, {"status": "ok", "ts": int(time.time())})
            return

        if path in ("/iptv.m3u", "/iptv.m3u8"):
            inc_all = qs.get("all", ["0"])[0] in ("1", "true", "yes") or engine.config.get("server", {}).get("m3u_include_unverified", False)
            proxy_ts = qs.get("proxy", ["0"])[0] in ("1", "true", "yes")
            m3u = engine.generate_m3u(self._base_url(), include_all=inc_all, proxy_ts=proxy_ts)
            self._send(200, m3u, "audio/x-mpegurl; charset=utf-8", {"Content-Disposition": 'inline; filename="iptv-sz-unicom.m3u"'})
            return

        if path == "/iptv.txt":
            inc_all = qs.get("all", ["0"])[0] in ("1", "true", "yes")
            proxy_ts = qs.get("proxy", ["0"])[0] in ("1", "true", "yes")
            base = self._base_url()
            txt = engine.generate_txt(base, include_all=inc_all, proxy_ts=proxy_ts)
            self._send(
                200,
                txt,
                "text/plain; charset=utf-8",
                {"X-TVG-URL": f"{base}/epg.xml"},
            )
            return

        if path in ("/tvbox.json", "/tvbox"):
            inc_all = qs.get("all", ["0"])[0] in ("1", "true", "yes")
            proxy_ts = qs.get("proxy", ["0"])[0] in ("1", "true", "yes")
            self._send_json(200, engine.generate_tvbox_json(self._base_url(), include_all=inc_all, proxy_ts=proxy_ts))
            return

        if path.startswith("/logo/"):
            cname = urllib.parse.unquote(path[len("/logo/"):])
            logo_url = engine.resolve_channel_logo(cname)
            if logo_url:
                self.send_response(302)
                self.send_header("Location", logo_url)
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._send(404, "logo not found")
            return

        if path == "/epg.xml":
            force = qs.get("force", ["0"])[0] in ("1", "true")
            xml_str = engine.generate_epg_xml(force=force)
            self._send(200, xml_str, "application/xml; charset=utf-8")
            return

        if path == "/epg.xml.gz":
            force = qs.get("force", ["0"])[0] in ("1", "true")
            gz_data = engine.generate_epg_xml_gz(force=force)
            self._send(
                200,
                gz_data,
                "application/gzip",
                {"Content-Disposition": 'attachment; filename="epg.xml.gz"'},
            )
            return

        if path in ("/epg", "/api/epg"):
            ch = (qs.get("ch") or qs.get("channel") or [""])[0].strip()
            date_str = (qs.get("date") or [""])[0].strip()
            if ch:
                self._send_json(200, engine.get_epg_diyp(ch, date_str=date_str))
            else:
                self._send_json(200, engine.get_epg_now_all().get("stats", {}))
            return

        if path == "/api/epg/now":
            self._send_json(200, engine.get_epg_now_all())
            return

        if path.startswith("/live/"):
            chn_code = urllib.parse.unquote(path[len("/live/"):])
            if chn_code.endswith(".m3u8"):
                chn_code = chn_code[:-5]
            proxy_ts = qs.get("proxy", ["0"])[0] in ("1", "true", "yes")
            prefer = qs.get("prefer", ["auto"])[0]
            status, body, meta = engine.fetch_live_m3u8(chn_code, proxy_ts=proxy_ts, base_url=self._base_url(), prefer=prefer)
            hdrs = {
                "X-Stream-Source": meta.get("source_type", "none"),
                "X-Stream-Label": urllib.parse.quote(meta.get("source_label", "")),
            }
            self._send(status, body, "application/vnd.apple.mpegurl; charset=utf-8", hdrs)
            return

        if path == "/ts":
            enc = (qs.get("u") or [""])[0]
            if not enc:
                self._send(400, "missing u")
                return
            try:
                ts_url = base64.urlsafe_b64decode(enc.encode("ascii")).decode("utf-8")
                if not ts_url.startswith(("http://", "https://")):
                    self._send(400, "invalid url")
                    return
                ua = PLAYER_UA if ("gitv_live" in ts_url or "GD_CUCC" in ts_url) else FALLBACK_UA
                req_hdrs = {"User-Agent": ua}
                if self.headers.get("Range"):
                    req_hdrs["Range"] = self.headers["Range"]
                req = urllib.request.Request(ts_url, headers=req_hdrs)
                with urllib.request.urlopen(req, context=_TS_SSL_CTX, timeout=12) as r:
                    self.send_response(r.status)
                    self.send_header("Content-Type", r.headers.get("Content-Type", "video/mp2t"))
                    if r.headers.get("Content-Length"):
                        self.send_header("Content-Length", r.headers["Content-Length"])
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    if self.command != "HEAD":
                        while True:
                            chunk = r.read(65536)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
            except Exception as e:
                self._send(502, f"ts proxy error: {e}")
            return

        if path == "/api/status":
            chns = engine.list_channels_with_status()
            with sync_state_lock:
                ss = dict(sync_state)
            self._send_json(200, {
                "stb": {
                    k: engine.config.get("stb", {}).get(k, "")
                    for k in ("user_id", "stb_id", "mac", "lan_ip", "model", "rom_version", "os_version", "partner_code", "area_code", "launcher")
                },
                "ikuai_interface": engine.config.get("ikuai", {}).get("capture_interface", "lan1"),
                "ready_count": sum(1 for c in chns if c["ready"]),
                "fresh_auth_count": sum(1 for c in chns if c["auth_fresh"]),
                "fallback_covered_count": sum(1 for c in chns if c["fallback_count"] > 0),
                "total_count": len(chns),
                "auto_update": engine.get_auto_update_status(),
                "sync": ss,
            })
            return

        if path == "/api/channels":
            self._send_json(200, engine.list_channels_with_status())
            return

        if path == "/api/fallbacks":
            self._send_json(200, engine.get_fallback_config())
            return

        if path == "/api/sync-status":
            with sync_state_lock:
                self._send_json(200, dict(sync_state))
            return

        if path.startswith("/api/verify/"):
            code = urllib.parse.unquote(path[len("/api/verify/"):])
            prefer = qs.get("prefer", ["auto"])[0]
            self._send_json(200, engine.verify_channel(code, prefer=prefer))
            return

        self._send(404, "Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except Exception:
            body = {}

        if path == "/api/refresh-catalog":
            res = engine.refresh_catalog(force=True)
            self._send_json(200, res)
            return

        if path == "/api/fallbacks":
            res = engine.save_fallback_config(
                subscriptions=body.get("subscriptions"),
                custom_text=body.get("custom_text"),
            )
            self._send_json(200, res)
            return

        if path == "/api/fallbacks/refresh":
            res = engine.refresh_fallbacks()
            self._send_json(200, res)
            return

        if path == "/api/fallbacks/prune":
            res = engine.prune_dead_streams()
            self._send_json(200, res)
            return

        if path == "/api/epg/refresh":
            res = engine.refresh_epg(force_xmltv=True)
            self._send_json(200, res)
            return

        if path == "/api/import-authinfo":
            res = engine.import_from_text(body.get("text", ""))
            self._send_json(200, res)
            return

        if path == "/api/sync-ikuai":
            duration = max(10, min(120, int(body.get("duration", 40))))
            with sync_state_lock:
                if sync_state["running"]:
                    self._send_json(409, {"error": "同步抓包正在进行中"})
                    return
                sync_state["running"] = True
                sync_state["progress"] = 0
                sync_state["total"] = duration
                sync_state["message"] = "抓包中..."
            t = threading.Thread(target=_run_ikuai_sync_worker, args=(duration,), daemon=True)
            t.start()
            self._send_json(200, {"started": True, "duration": duration})
            return

        self._send(404, "Not Found")


def main():
    srv_cfg = engine.config.get("server", {})
    host = os.environ.get("IPTV_HOST", srv_cfg.get("listen_host", "0.0.0.0"))
    port = int(os.environ.get("IPTV_PORT", srv_cfg.get("listen_port", 8099)))
    httpd = ThreadingHTTPServer((host, port), IptvHandler)
    print(f"[iptv-gdlt] Shenzhen Unicom ZTE STB + Auto-Failover IPTV server listening on http://{host}:{port}")
    sys.stdout.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
