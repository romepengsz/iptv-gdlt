# 深圳联通 IPTV（中兴 B862AV3.1-U）爱快 iKuai 部署服务

中兴 ZXHN G7615V2-G-C 光猫中只有两条 WAN 连接：

2_INTERNET_R_VID_41（PPPoE 宽带上网）
1_TR069_R_VID_46（运营商远程管理）

光猫里并没有下发 IPTV / OTHER 专网连接，也没有组播 VLAN。 这也完全印证了为什么您的中兴 B862AV3.1-U 直接插在爱快普通 lan1（192.168.9.113）就能看电视——深圳联通给您开通的是纯宽带公网 OTT 单播（GitvCloudOTT），因此不需要光猫超密，也无需折腾单线复用或多拉网线。

本项目通过绑定深圳联通中兴机顶盒（`B862AV3.1-U` / `GitvCloudOTT-launcher` / `GD_CUCC`）的设备与账号参数，对接广东联通 GITV 频道目录、EPG 节目单及 CDN 调度鉴权链路，并直接部署到 **爱快 iKuai OS V4（Docker）** 中，为全屋局域网设备（智能电视、Apple TV、iPad、手机、电脑等）提供原画质高清/4K 直播与节目单订阅。

## 核心能力

- **参数绑定（深圳联通原画优先）**：完整绑定中兴机顶盒的 `gUserId`、`gStbId`、`gMac`、`gModel`、`gRomVersion`、`partnerCode=GD_CUCC` 等参数，优先调度 8.7 Mbps 原画质深圳联通流。
- **国内纯净无广告高清源 + 港澳台频道 + 双层定时自动保活**：内置多订阅源解析与境外插播广告源黑名单，内置 **43 路国内纯净高清央视/卫视流 + 9 路实测可用港澳台高清源**；配合 **GitHub Actions 每日 04:00 云端清洗采集（`feeds/iptv_clean.m3u`）+ 路由器本地每 6 小时自动刷新与全量 MPEG-TS 测流剔除死链**，保障全屋 7×24 小时打开即播、不留死链。
- **浏览器内置离线 HLS 播放器 & 实时节目单**：内置本地 `hls.min.js`，直接打开 `http://192.168.9.1:8099/` 即可在 Chrome / Edge / Safari 浏览器中点击频道观看，实时显示当前播放线路、**正在播出 / 即将播出** 以及全天节目表弹窗。
- **Docker 深度融合 XMLTV EPG 引擎**：容器内置后台定时同步线程与爱快 SSD 持久化缓存（`/data/iptv-gdlt/epg_cache.xml`），自动融合 **多天国内完整 XMLTV 节目单 + 广东联通 GITV 官方实时节目单**，统一输出标准 XMLTV（`/epg.xml`）、Gzip 压缩版（`/epg.xml.gz`）以及 TVBox / 影视仓 / DIYP JSON 接口（`/epg`）。
- **零依赖轻量架构**：纯 Python 3 标准库实现，无第三方依赖，在爱快 Docker（`python:3.12-slim`）中稳定运行、内存占用极低（< 35 MB）。
- **一键从爱快同步提取联通原画 `Authinfo`**：Web 控制台内置爱快 V4 `tcpdump` 联动，点击同步后在机顶盒上切台即可自动提取并持久化新频道的 `Authinfo`，抓完自动清理爱快临时规则。

## 双层定时自动更新与保活机制

本项目采用 **「云端每日清洗采集 + 路由器本地定时实测保活」** 双层架构，兼顾海外港澳台源连通性与深圳联通家庭宽带本地真实可用性：

- **云端层（GitHub Actions 每日定时采集清洗）**：
  - 工作流：`.github/workflows/update-sources.yml`（每天北京时间 **04:00** 自动触发，也可在 GitHub Actions 页面随时点击 **Run workflow** 手动执行）；
  - 脚本：`scripts/update_feeds.py` 自动拉取主流国内 + 港澳台聚合源，剔除境外插播广告中转站、去重并实测港澳台 HLS 连通性，输出并自动提交至 `feeds/iptv_clean.m3u`（已配置 `paths-ignore: ['feeds/**']`，不会误触发 Docker/IPK 重复编译）。
- **本地层（路由器内置定时巡检保活）**：
  - `iptv_core.py` 内置后台定时守护线程，默认每 **6 小时（`fallback_refresh_seconds = 21600`）** 自动拉取最新订阅源（包含云端 `feeds/iptv_clean.m3u`），并立即基于您本地真实网络执行全量 MPEG-TS 测流（`auto_prune_enabled = true`），自动剔除失效频道、重新上架恢复的频道；
  - 同步接入了 Web 控制台（`server.py` 实时显示定时保活状态并提供「检测并删除失效线路」一键按钮）与 OpenWrt / iStoreOS LuCI 界面（`服务 → 深圳联通 IPTV` 中可随时修改自动更新周期与开关）。

## 订阅地址（全平台通用）

容器 `iptv-gdlt` 运行于爱快 `doc_app_default` 网络（IP `172.18.20.10`），已映射至爱快主路由 `0.0.0.0:8099`，全屋 `192.168.9.x` 设备直接访问 `192.168.9.1:8099` 即可：

| 用途 | 地址 |
|---|---|
| Web 管理控制台 & **浏览器在线播放器**（内置实时节目单与全天节目表） | `http://192.168.9.1:8099/` |
| **TVBox / 影视仓 / OK影视 一键融合配置**（**TXT 直播源 + EPG 节目单 + 台标 三合一**） | `http://192.168.9.1:8099/tvbox.json` |
| M3U 直播源（已内置 `x-tvg-url` 融合 `/epg.xml`，适合 TCL 电视 / TiviMate / APTV / Kodi / PotPlayer / VLC） | `http://192.168.9.1:8099/iptv.m3u` |
| TXT 直播源（已绑定 `X-TVG-URL` 与 `/epg.xml` 全别名匹配，适合 DIYP / TVBox / 影视仓） | `http://192.168.9.1:8099/iptv.txt` |
| XMLTV 电子节目单（EPG · 已融合至 Docker 后台自动同步与 SSD 缓存，含多别名精确匹配 TXT 频道名） | `http://192.168.9.1:8099/epg.xml` |
| XMLTV 压缩版 EPG（体积减少 90%，推荐 TiviMate / Kodi / APTV） | `http://192.168.9.1:8099/epg.xml.gz` |
| DIYP / TVBox / 影视仓 JSON 节目单接口（支持 `?ch={name}&date={date}`） | `http://192.168.9.1:8099/epg` |

> 备用容器直连地址：`http://172.18.20.10:8099/`。
> 可选参数：`?all=1` 输出全部 110 频道目录；`?proxy=1` 开启 TS 分片经爱快中转代理。

## 快速运行与部署

### 本地调试运行
```powershell
python server.py
```

### 一键部署到爱快 iKuai OS V4 Docker
```powershell
python deploy_ikuai.py
```

脚本会自动：
1. 登录爱快 V4 管理后台（读取 `config.json`）；
2. 在爱快 SSD 创建 `/data/iptv-gdlt` 并上传运行文件；
3. 创建并启动 `iptv-gdlt` Docker 容器（`doc_app_default` 网络 `172.18.20.10`，端口映射 `8099:8099/tcp`，挂载 `/data/iptv-gdlt:/app`，开机自启）；
4. 自动执行健康检查、备用源索引、融合 EPG 同步（`/epg.xml` / `/epg.xml.gz` / `/epg`）及真实 MPEG-TS 直播流验证。

### 通用 Linux / N1 Armbian（arm64 / amd64）部署
```bash
cp config.example.json config.json   # 按需填入自己的机顶盒与爱快参数（也可直接默认启动使用纯净高清源）
bash deploy_armbian.sh
```

或直接拉取 GitHub Actions 自动构建的双架构镜像（支持 `linux/amd64` 与 `linux/arm64`）：
```bash
docker run -d --name iptv-gdlt --restart unless-stopped \
  -p 8099:8099 -e TZ=Asia/Shanghai \
  ghcr.io/romepengsz/iptv-gdlt:latest
```

### OpenWrt / iStoreOS 原生插件安装（`luci-app-iptv-gdlt`，无需 Docker）

本插件为 `all` 架构纯 Python 3 插件，同时兼容 **传统 `opkg`（OpenWrt 22.03–24.10 / iStoreOS）与新版 `apk`（OpenWrt 25.x / 新版 iStoreOS）**（支持 x86_64、ARM64 / N1 / R2S / R4S / R5S 等）：

1. 本地一键编译 `.apk`（OpenWrt 25+ / iStoreOS 25.12+）、`.ipk`（传统 `opkg`）与通用 `.run`（或直接从 GitHub Releases 下载）：
   ```powershell
   python openwrt/build_ipk.py
   # 生成：
   #   dist/luci-app-iptv-gdlt_1.0.7-r1_all.run     (推荐：内嵌 .apk + .ipk，支持 iStore 手动安装与网页一键卸载)
   #   dist/luci-app-iptv-gdlt_1.0.7-r1_noarch.apk  (OpenWrt 25+ / iStoreOS 25.12+ 原生 APK 包)
   #   dist/luci-app-iptv-gdlt_1.0.7-1_all.ipk      (传统 OpenWrt 22-24 opkg 包)
   ```
2. **安装方式（请认准入口，勿混淆）**：
   - **iStore 商店手动安装（推荐，自动生成「离线安装记录」支持网页一键卸载）**：打开左侧 **「iStore → 手动安装（离线安装）」**，上传 `luci-app-iptv-gdlt_1.0.7-r1_all.run` 或 `luci-app-iptv-gdlt_1.0.7-r1_noarch.apk`；
     > ⚠️ 注意：不要传到 **「系统 → 软件包 → 上传软件包」**，该入口执行不带 `--allow-untrusted` 的 `apk add /tmp/upload.apk`，会拒绝任何 `.run` 及未签名第三方包。
   - **SSH / TTYD 终端一行直装（`apk` 与 `opkg` 固件通用）**：
     ```sh
     curl -fsSL -o /tmp/iptv-gdlt.run https://gh-proxy.org/https://github.com/romepengsz/iptv-gdlt/releases/download/v1.0.7/luci-app-iptv-gdlt_1.0.7-r1_all.run && sh /tmp/iptv-gdlt.run
     ```
     卸载命令：`sh /tmp/iptv-gdlt.run uninstall`（或在 iStore 离线安装记录中点击「卸载」）。
4. 安装完成后刷新后台页面，进入 **「服务 → 深圳联通 IPTV」** 即可开关服务、调整端口、绑定中兴机顶盒参数或一键打开 Web 播放器（配置持久化在 `/etc/iptv-gdlt`，EPG 缓存默认在内存盘 `/tmp/iptv-gdlt` 不磨损闪存）。
5. 如需将插件集成进自编译 OpenWrt 固件，可直接将 `openwrt/luci-app-iptv-gdlt` 目录放入源码 `package/` 下勾选 `LuCI → Applications → luci-app-iptv-gdlt` 编译。
