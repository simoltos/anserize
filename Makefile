CC ?= cc
CFLAGS ?= -O2 -g
CPPFLAGS += -D_GNU_SOURCE $(shell pkg-config --cflags json-c)
CFLAGS += -std=c17 -Wall -Wextra -Wpedantic
LDLIBS += $(shell pkg-config --libs json-c)

objects = anser.o profile.o dictionary.o util.o
system = helpers/system
modules = $(addprefix $(system)/,firefox_assets.py firefox_profiles.py firefox_session.py firefox_theme.py manage.py defaults.py files.py agents.py agent_install.py neovim.py branding.py firefox_desktop.py)
modules += $(system)/desktop_icons.py $(system)/desktop_icons_backport.py
scripts = $(addprefix $(system)/,firefox_addons.py firefox-webapps.py apply-profile.sh install-packages.sh handle-system.py)
assets = $(system)/desktop.hook $(system)/starship.toml helpers/omarchy.gpg
assets += $(system)/desktop-icons-4.5.patch
archive = .local/cache/runtime.tar
local_xpis = $(wildcard $(addprefix .local/firefox-addons/,copy-url.xpi yt-dlp.xpi whatsapp-slim.xpi))
xpi_manifest = .local/cache/firefox-addons.sha256

.DELETE_ON_ERROR:
.PHONY: all install install-runtime FORCE
all: $(archive)

anser: $(objects)
	$(CC) $(LDFLAGS) -o $@ $^ $(LDLIBS)

%.o: %.c anser.h
	$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@

install-runtime: anser
	install -Dm755 anser "$(DESTDIR)/usr/bin/anser"
	install -d "$(DESTDIR)/usr/lib/anser" "$(DESTDIR)/usr/share/anser/branding"
	install -m644 $(modules) "$(DESTDIR)/usr/lib/anser/"
	install -m755 $(scripts) "$(DESTDIR)/usr/lib/anser/"
	install -m644 $(assets) "$(DESTDIR)/usr/share/anser/"
	install -m644 logo.png logo.txt "$(DESTDIR)/usr/share/anser/branding/"
	install -Dm644 $(system)/firefox-addons.LICENSE "$(DESTDIR)/usr/share/anser/firefox-addons/LICENSE"
	if test -n "$(local_xpis)"; then install -m644 $(local_xpis) "$(DESTDIR)/usr/share/anser/firefox-addons/"; fi

install: install-runtime
	@set -e; for parent in "$(DESTDIR)/etc" "$(DESTDIR)/var/lib"; do \
		if test -d "$$parent/anserize" && ! test -e "$$parent/anser"; then ( \
			stage=$$(mktemp -d "$$parent/.anser-XXXXXX"); \
			trap 'rm -rf -- "$$stage"' EXIT; \
			cp -aT -- "$$parent/anserize" "$$stage"; \
			mv -Tn -- "$$stage" "$$parent/anser"; \
		); fi; \
	done
	install -d "$(DESTDIR)/etc/anser" "$(DESTDIR)/var/lib/anser"
	@test -e "$(DESTDIR)/etc/anser/profile.asr" || install -m644 profile.asr "$(DESTDIR)/etc/anser/"

$(xpi_manifest): FORCE
	@mkdir -p "$(@D)"
	@set -e; temp=$$(mktemp "$@.XXXXXX"); trap 'rm -f -- "$$temp"' EXIT; \
		if test -n "$(local_xpis)"; then sha256sum $(local_xpis) > "$$temp"; fi; \
		cmp -s "$$temp" "$@" || mv -- "$$temp" "$@"

$(archive): $(xpi_manifest) $(system)/firefox-addons.LICENSE anser $(modules) $(scripts) $(assets) logo.png logo.txt Makefile
	@mkdir -p "$(@D)"
	+@set -e; stage=$$(mktemp -d "$(CURDIR)/$(@D)/package-XXXXXX"); \
		trap 'rm -rf -- "$$stage"' EXIT; \
		$(MAKE) --no-print-directory install-runtime DESTDIR="$$stage"; \
		tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$$stage" -cf "$$stage/runtime.tar" usr; \
		mv -- "$$stage/runtime.tar" "$@"
