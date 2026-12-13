'use strict';
'require view';
'require form';
'require uci';
'require rpc';
'require poll';

var callServiceList = rpc.declare({
	object: 'service',
	method: 'list',
	params: ['name'],
	expect: { '': {} }
});

function getServiceStatus() {
	return L.resolveDefault(callServiceList('iptv-gdlt'), {}).then(function (res) {
		try {
			var instances = res['iptv-gdlt']['instances'];
			for (var k in instances) {
				if (instances[k] && instances[k].running)
					return true;
			}
		} catch (e) {}
		return false;
	});
}

function renderStatus(isRunning, port) {
	var host = window.location.hostname;
	var baseUrl = 'http://' + host + ':' + port;

	if (!isRunning) {
		return E('div', { 'style': 'padding:8px 0;' }, [
			E('span', { 'style': 'color:#dc2626;font-weight:bold;font-size:14px;' }, '● 深圳联通 IPTV 服务未运行'),
			E('div', { 'style': 'color:#64748b;margin-top:6px;font-size:12px;' },
				'请勾选下方「启用服务」并点击「保存并应用」启动服务。')
		]);
	}

	return E('div', { 'style': 'padding:8px 0;' }, [
		E('div', { 'style': 'display:flex;align-items:center;gap:12px;flex-wrap:wrap;' }, [
			E('span', { 'style': 'color:#16a34a;font-weight:bold;font-size:14px;' }, '● 深圳联通 IPTV 运行中 (端口 ' + port + ')'),
			E('a', {
				'class': 'btn cbi-button cbi-button-apply',
				'href': baseUrl + '/',
				'target': '_blank'
			}, '打开 Web 播放器与控制台'),
			E('a', {
				'class': 'btn cbi-button cbi-button-neutral',
				'href': baseUrl + '/tvbox.json',
				'target': '_blank'
			}, 'TVBox 融合配置'),
			E('a', {
				'class': 'btn cbi-button cbi-button-neutral',
				'href': baseUrl + '/iptv.m3u',
				'target': '_blank'
			}, 'M3U 订阅'),
			E('a', {
				'class': 'btn cbi-button cbi-button-neutral',
				'href': baseUrl + '/epg.xml',
				'target': '_blank'
			}, 'XMLTV EPG')
		]),
		E('div', { 'style': 'margin-top:10px;font-family:monospace;font-size:12px;line-height:1.8;color:#475569;' }, [
			E('div', {}, 'Web 控制台 / 浏览器播放：' + baseUrl + '/'),
			E('div', {}, 'TVBox / 影视仓融合配置（TXT + EPG + 台标）：' + baseUrl + '/tvbox.json'),
			E('div', {}, 'M3U 直播源（TiviMate / APTV / Kodi，已内置 EPG）：' + baseUrl + '/iptv.m3u'),
			E('div', {}, 'TXT 直播源（DIYP / TVBox）：' + baseUrl + '/iptv.txt'),
			E('div', {}, 'XMLTV 节目单 / 压缩版 / DIYP JSON：' + baseUrl + '/epg.xml  |  ' + baseUrl + '/epg.xml.gz  |  ' + baseUrl + '/epg')
		])
	]);
}

return view.extend({
	load: function () {
		return Promise.all([
			uci.load('iptv-gdlt'),
			getServiceStatus()
		]);
	},

	render: function (data) {
		var isRunning = data[1];
		var port = uci.get('iptv-gdlt', 'main', 'listen_port') || '8099';
		var m, s, o;

		m = new form.Map(
			'iptv-gdlt',
			'深圳联通 IPTV 直播与融合 EPG 服务',
			'支持深圳联通中兴机顶盒原画绑定 + 43 路国内纯净无广告高清源自动兜底 + 全天多源融合 XMLTV/DIYP 电子节目单（纯 Python 3 标准库，无需 Docker）。'
		);

		s = m.section(form.TypedSection);
		s.anonymous = true;
		s.render = function () {
			var statusBox = E('div', { 'class': 'cbi-section', 'id': 'iptv_gdlt_status' }, [
				renderStatus(isRunning, port)
			]);
			poll.add(function () {
				return getServiceStatus().then(function (running) {
					var curPort = uci.get('iptv-gdlt', 'main', 'listen_port') || '8099';
					var el = document.getElementById('iptv_gdlt_status');
					if (el) {
						el.innerHTML = '';
						el.appendChild(renderStatus(running, curPort));
					}
				});
			}, 5);
			return statusBox;
		};

		s = m.section(form.NamedSection, 'main', 'iptv_gdlt', '服务配置');
		s.addremove = false;
		s.tab('basic', '基础设置');
		s.tab('stb', '中兴机顶盒绑定（可选）');
		s.tab('ikuai', '爱快抓包联动（可选）');

		// Tab 1: Basic
		o = s.taboption('basic', form.Flag, 'enabled', '启用服务');
		o.default = '1';
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'listen_host', '监听地址');
		o.default = '0.0.0.0';
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'listen_port', '服务端口', '局域网访问端口，默认 8099。');
		o.datatype = 'port';
		o.default = '8099';
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'data_dir', '持久化配置目录', '存放 config.json、自定义备用源与 Authinfo，固件升级保留。');
		o.default = '/etc/iptv-gdlt';
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'cache_dir', '缓存目录', '存放 EPG 与频道目录缓存，推荐 /tmp/iptv-gdlt（内存盘，避免磨损路由器闪存）。');
		o.default = '/tmp/iptv-gdlt';
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'epg_cache_seconds', 'EPG 自动刷新周期（秒）');
		o.datatype = 'uinteger';
		o.default = '900';

		o = s.taboption('basic', form.Value, 'catalog_refresh_seconds', '频道目录刷新周期（秒）');
		o.datatype = 'uinteger';
		o.default = '3600';

		o = s.taboption('basic', form.Value, 'fallback_refresh_seconds', '直播源自动更新周期（秒）', '默认 21600 秒（每 6 小时自动拉取最新订阅源）；填 0 关闭定时更新。');
		o.datatype = 'uinteger';
		o.default = '21600';

		o = s.taboption('basic', form.Flag, 'auto_prune_enabled', '更新后自动测流并删除失效线路', '开启后每次自动更新订阅源都会实测 MPEG-TS 并踢出不通的频道，确保列表 100% 可播。');
		o.default = '1';

		o = s.taboption('basic', form.Flag, 'm3u_include_unverified', '输出全部 110 个目录频道', '关闭时仅输出当前可播频道（推荐）；开启后在 M3U/TXT 中包含全部 110 个频道。');
		o.default = '0';

		// Tab 2: ZTE STB
		o = s.taboption('stb', form.Value, 'stb_user_id', '业务账号 (gUserId)', '留空也可直接观看内置国内纯净高清源与融合 EPG。');
		o.placeholder = '0755XXXXXXXXXXX';

		o = s.taboption('stb', form.Value, 'stb_id', '机顶盒 STBID');
		o.placeholder = '32 位 STBID';

		o = s.taboption('stb', form.Value, 'stb_mac', '机顶盒有线 MAC');
		o.placeholder = 'aa:bb:cc:dd:ee:ff';

		o = s.taboption('stb', form.Value, 'stb_lan_ip', '机顶盒局域网 IP');
		o.datatype = 'ip4addr';
		o.placeholder = '192.168.9.113';

		o = s.taboption('stb', form.Value, 'stb_model', '终端型号');
		o.default = 'B862AV3.1-U';

		o = s.taboption('stb', form.Value, 'stb_partner_code', '运营商平台标识');
		o.default = 'GD_CUCC';

		// Tab 3: iKuai optional sync
		o = s.taboption('ikuai', form.Value, 'ikuai_url', '爱快管理后台地址', '仅在需要通过爱快 V4 自动抓包提取联通原画 Authinfo 时填写，不需要可留空。');
		o.placeholder = 'https://192.168.9.1';

		o = s.taboption('ikuai', form.Value, 'ikuai_username', '爱快用户名');
		o.default = 'admin';

		o = s.taboption('ikuai', form.Value, 'ikuai_password', '爱快密码');
		o.password = true;

		o = s.taboption('ikuai', form.Value, 'ikuai_interface', '爱快抓包接口');
		o.default = 'lan1';

		return m.render();
	}
});
