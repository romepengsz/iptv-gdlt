include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-iptv-gdlt
PKG_VERSION:=1.0.0
PKG_RELEASE:=1
PKG_ARCH:=all

LUCI_TITLE:=LuCI support for Shenzhen Unicom IPTV & Fused XMLTV EPG
LUCI_DEPENDS:=+luci-base +python3-light +python3-urllib +python3-openssl +python3-xml +python3-email +python3-codecs +python3-logging +ca-bundle
LUCI_PKGARCH:=all

include $(TOPDIR)/feeds/luci/luci.mk

define Package/luci-app-iptv-gdlt/conffiles
/etc/config/iptv-gdlt
endef

define Package/luci-app-iptv-gdlt/install
	$(INSTALL_DIR) $(1)/etc/config
	$(INSTALL_CONF) ./root/etc/config/iptv-gdlt $(1)/etc/config/iptv-gdlt

	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) ./root/etc/init.d/iptv-gdlt $(1)/etc/init.d/iptv-gdlt

	$(INSTALL_DIR) $(1)/usr/share/iptv-gdlt
	$(INSTALL_DATA) ../../iptv_core.py $(1)/usr/share/iptv-gdlt/
	$(INSTALL_DATA) ../../server.py $(1)/usr/share/iptv-gdlt/
	$(INSTALL_DATA) ../../ikuai_client.py $(1)/usr/share/iptv-gdlt/
	$(INSTALL_DATA) ../../hls.min.js $(1)/usr/share/iptv-gdlt/
	$(INSTALL_DATA) ../../config.example.json $(1)/usr/share/iptv-gdlt/
	$(INSTALL_DATA) ../../fallback_sources.json $(1)/usr/share/iptv-gdlt/
	$(INSTALL_BIN) ./root/usr/share/iptv-gdlt/sync_uci_config.py $(1)/usr/share/iptv-gdlt/

	$(INSTALL_DIR) $(1)/usr/share/luci/menu.d
	$(INSTALL_DATA) ./root/usr/share/luci/menu.d/luci-app-iptv-gdlt.json $(1)/usr/share/luci/menu.d/

	$(INSTALL_DIR) $(1)/usr/share/rpcd/acl.d
	$(INSTALL_DATA) ./root/usr/share/rpcd/acl.d/luci-app-iptv-gdlt.json $(1)/usr/share/rpcd/acl.d/

	$(INSTALL_DIR) $(1)/www/luci-static/resources/view/iptv-gdlt
	$(INSTALL_DATA) ./htdocs/luci-static/resources/view/iptv-gdlt/main.js $(1)/www/luci-static/resources/view/iptv-gdlt/
endef

define Package/luci-app-iptv-gdlt/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	rm -f /tmp/luci-indexcache*
	rm -rf /tmp/luci-modulecache/
	/etc/init.d/rpcd reload >/dev/null 2>&1 || true
	/etc/init.d/iptv-gdlt enable >/dev/null 2>&1 || true
	/etc/init.d/iptv-gdlt restart >/dev/null 2>&1 || true
}
exit 0
endef

define Package/luci-app-iptv-gdlt/prerm
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	/etc/init.d/iptv-gdlt stop >/dev/null 2>&1 || true
	/etc/init.d/iptv-gdlt disable >/dev/null 2>&1 || true
}
exit 0
endef

# call BuildPackage - OpenWrt buildroot signature
