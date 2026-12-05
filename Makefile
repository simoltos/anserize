CC ?= cc
CFLAGS ?= -O2 -g
CPPFLAGS += -D_GNU_SOURCE $(shell pkg-config --cflags json-c libalpm)
CFLAGS += -std=c17 -Wall -Wextra -Wpedantic
LDLIBS += $(shell pkg-config --libs json-c libalpm)

objects = anser.o profile.o dictionary.o packages.o util.o
system = helpers/system
modules = $(addprefix $(system)/,firefox_assets.py firefox_profiles.py firefox_session.py firefox_theme.py manage.py defaults.py files.py agents.py agent_install.py neovim.py branding.py firefox_desktop.py)
modules += helpers/user/user_diff.py helpers/user/shell_preferences.py
modules += $(system)/desktop_icons.py $(system)/desktop_icons_backport.py $(system)/system_files.py
scripts = $(addprefix $(system)/,firefox_addons.py firefox-webapps.py install-packages.sh handle-system.py migrate-profiles.py)
scripts += helpers/user/handle-user.py $(system)/preflight.py
profiles = root.profile.asr user.profile.asr
assets = $(system)/desktop.hook $(system)/starship.toml helpers/omarchy.gpg
assets += $(system)/desktop-icons-4.5.patch
shell_widgets = $(wildcard helpers/user/shell-plugins/*/*.* helpers/user/shell-plugins/*/i18n/*.json)
units = $(system)/anser-retry.service $(system)/anser-retry.timer
archive = .local/cache/runtime.tar
local_xpis = $(wildcard $(addprefix .local/firefox-addons/,copy-url.xpi yt-dlp.xpi whatsapp-slim.xpi))
xpi_manifest = .local/cache/firefox-addons.sha256

.DELETE_ON_ERROR:
.PHONY: all install update install-runtime install-machine test test-vm FORCE
all: $(archive)

anser: $(objects)
	$(CC) $(LDFLAGS) -o $@ $^ $(LDLIBS)

test: anser
	python3 -B -m unittest discover -s test -p '*.py'

test-vm: anser
	python3 -B test/vm/run.py

%.o: %.c anser.h
	$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@

install-runtime: anser
	install -CDm755 anser "$(DESTDIR)/usr/bin/anser"
	install -d "$(DESTDIR)/usr/lib/anser" "$(DESTDIR)/usr/share/anser/branding"
	install -Cm644 $(modules) "$(DESTDIR)/usr/lib/anser/"
	install -Cm755 $(scripts) "$(DESTDIR)/usr/lib/anser/"
	install -Cm644 $(assets) $(profiles) "$(DESTDIR)/usr/share/anser/"
	@set -e; for asset in $(shell_widgets); do \
		install -CDm644 "$$asset" "$(DESTDIR)/usr/share/anser/$${asset#helpers/user/}"; \
	done
	install -Cm644 logo.png logo.txt "$(DESTDIR)/usr/share/anser/branding/"
	install -CDm644 $(system)/firefox-addons.LICENSE "$(DESTDIR)/usr/share/anser/firefox-addons/LICENSE"
	install -d "$(DESTDIR)/usr/lib/systemd/system/timers.target.wants"
	install -Cm644 $(units) "$(DESTDIR)/usr/lib/systemd/system/"
	@test "$$(readlink "$(DESTDIR)/usr/lib/systemd/system/timers.target.wants/anser-retry.timer")" = ../anser-retry.timer || \
		ln -sfn ../anser-retry.timer "$(DESTDIR)/usr/lib/systemd/system/timers.target.wants/anser-retry.timer"
	if test -n "$(local_xpis)"; then install -Cm644 $(local_xpis) "$(DESTDIR)/usr/share/anser/firefox-addons/"; fi

install update:
	@if test -z "$(DESTDIR)" && test "$$(id -u)" -ne 0; then \
		printf '%s\n' 'WARNING: system components require root privileges. Updating the personal profile template.' >&2; \
		install -CDm644 user.profile.asr "$${XDG_DATA_HOME:-$$HOME/.local/share}/anser/user.profile.asr"; \
		exit $$?; \
	fi; \
	if test "$@" = update && ! test -x "$(DESTDIR)/usr/bin/anser"; then \
		printf '%s\n' 'Anser is missing. Run make install first.' >&2; exit 1; \
	fi; \
	$(MAKE) --no-print-directory install-machine

install-machine: install-runtime
	@set -e; for parent in "$(DESTDIR)/etc" "$(DESTDIR)/var/lib"; do \
		if test -d "$$parent/anserize" && ! test -e "$$parent/anser"; then ( \
			stage=$$(mktemp -d "$$parent/.anser-XXXXXX"); \
			trap 'rm -rf -- "$$stage"' EXIT; \
			cp -aT -- "$$parent/anserize" "$$stage"; \
			mv -Tn -- "$$stage" "$$parent/anser"; \
		); fi; \
	done
	install -d "$(DESTDIR)/etc/anser" "$(DESTDIR)/var/lib/anser"
	@set -e; dir="$(DESTDIR)/etc/anser"; \
	if ! test -e "$$dir/root.profile.asr"; then \
		source=root.profile.asr; \
		if test -f "$$dir/profile.asr"; then source="$$dir/profile.asr"; fi; \
		install -m644 "$$source" "$$dir/root.profile.asr"; \
	fi
	python3 -BE "$(DESTDIR)/usr/lib/anser/migrate-profiles.py" "$(DESTDIR)/"
	@if test -z "$(DESTDIR)" && test -d /run/systemd/system; then systemctl daemon-reload && systemctl start anser-retry.timer; fi

$(xpi_manifest): FORCE
	@mkdir -p "$(@D)"
	@set -e; temp=$$(mktemp "$@.XXXXXX"); trap 'rm -f -- "$$temp"' EXIT; \
		if test -n "$(local_xpis)"; then sha256sum $(local_xpis) > "$$temp"; fi; \
		cmp -s "$$temp" "$@" || mv -- "$$temp" "$@"

$(archive): $(xpi_manifest) $(system)/firefox-addons.LICENSE anser $(modules) $(scripts) $(assets) $(shell_widgets) $(units) logo.png logo.txt $(profiles) Makefile
	@mkdir -p "$(@D)"
	+@set -e; stage=$$(mktemp -d "$(CURDIR)/$(@D)/package-XXXXXX"); \
		trap 'rm -rf -- "$$stage"' EXIT; \
		$(MAKE) --no-print-directory install-runtime DESTDIR="$$stage"; \
		tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$$stage" -cf "$$stage/runtime.tar" usr; \
		mv -- "$$stage/runtime.tar" "$@"
