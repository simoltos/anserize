CC ?= cc
CFLAGS ?= -O2 -g
CPPFLAGS += -D_GNU_SOURCE $(shell pkg-config --cflags json-c libalpm)
CFLAGS += -std=c17 -Wall -Wextra -Wpedantic
LDLIBS += $(shell pkg-config --libs json-c libalpm)

objects = anser.o profile.o dictionary.o packages.o util.o
system = helpers/system
modules = $(addprefix $(system)/,firefox_assets.py firefox_profiles.py firefox_session.py firefox_theme.py manage.py defaults.py files.py agents.py agent_install.py neovim.py branding.py firefox_desktop.py)
modules += helpers/user/personal_policy.py helpers/user/webapp_probe.py helpers/user/user_diff.py helpers/user/shell_preferences.py
modules += $(system)/desktop_icons.py $(system)/desktop_icons_backport.py $(system)/desktop_session.py $(system)/system_files.py $(system)/transcript.py
scripts = $(addprefix $(system)/,firefox_addons.py firefox-webapps.py install-packages.sh handle-system.py migrate-profiles.py)
scripts += helpers/user/handle-user.py helpers/user/stay-awake.py helpers/user/dictation.py
scripts += $(system)/preflight.py $(system)/update.py $(system)/release_packages.py
profiles = root.profile.asr user.profile.asr
assets = $(system)/desktop.hook $(system)/starship.toml helpers/omarchy.gpg
assets += $(system)/desktop-icons-4.5.patch $(system)/desktop-icons-4.6.patch
shell_widgets = $(wildcard helpers/user/classic-icons/* helpers/user/shell-plugins/*/*.* helpers/user/shell-plugins/*/i18n/*.json)
units = $(system)/anser-retry.service $(system)/anser-retry.timer
user_unit = helpers/user/anser-stay-awake.service
archive = .local/cache/runtime.tar
local_xpis = $(wildcard $(addprefix .local/firefox-addons/,copy-url.xpi yt-dlp.xpi whatsapp-slim.xpi))
xpi_manifest = .local/cache/firefox-addons.sha256

.DELETE_ON_ERROR:
.PHONY: all install install-runtime apply-user test test-vm FORCE
all: $(archive)

anser: $(objects)
	@$(CC) $(LDFLAGS) -o $@ $^ $(LDLIBS)

test: anser
	python3 -B -m unittest discover -s test -p '*.py'

test-vm: anser
	python3 -B test/vm/run.py

%.o: %.c anser.h
	@$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@

install-runtime: anser
	install -CDm755 anser "$(DESTDIR)/usr/bin/anser"
	install -CDm440 $(system)/sudoers-update "$(DESTDIR)/etc/sudoers.d/50-anser-update"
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
	install -CDm644 $(user_unit) "$(DESTDIR)/usr/lib/systemd/user/anser-stay-awake.service"
	@test "$$(readlink "$(DESTDIR)/usr/lib/systemd/system/timers.target.wants/anser-retry.timer")" = ../anser-retry.timer || \
		ln -sfn ../anser-retry.timer "$(DESTDIR)/usr/lib/systemd/system/timers.target.wants/anser-retry.timer"
	if test -n "$(local_xpis)"; then install -Cm644 $(local_xpis) "$(DESTDIR)/usr/share/anser/firefox-addons/"; fi

install: $(archive)
	@python3 -BE helpers/install.py "$(archive)" "$(DESTDIR)"

apply-user: export USER_PROFILE ?= $(CURDIR)/user.profile.asr
apply-user: $(archive)
	@set -eu; stage=$$(mktemp -d); trap 'rm -rf -- "$$stage"' EXIT; \
		tar -xf "$<" -C "$$stage" usr/bin/anser usr/lib/anser usr/share/anser; \
		bwrap --dev-bind / / --overlay-src /usr --overlay-src "$$stage/usr" --ro-overlay /usr \
			-- /usr/bin/anser apply --user "$$USER_PROFILE"

$(xpi_manifest): FORCE
	@mkdir -p "$(@D)"
	@set -e; temp=$$(mktemp "$@.XXXXXX"); trap 'rm -f -- "$$temp"' EXIT; \
		if test -n "$(local_xpis)"; then sha256sum $(local_xpis) > "$$temp"; fi; \
		cmp -s "$$temp" "$@" || mv -- "$$temp" "$@"

$(archive): $(system)/sudoers-update $(xpi_manifest) $(system)/firefox-addons.LICENSE anser $(modules) $(scripts) $(assets) $(shell_widgets) $(units) $(user_unit) logo.png logo.txt $(profiles) Makefile
	@mkdir -p "$(@D)"
	+@set -e; stage=$$(mktemp -d "$(CURDIR)/$(@D)/package-XXXXXX"); \
		trap 'rm -rf -- "$$stage"' EXIT; \
		$(MAKE) -s --no-print-directory install-runtime DESTDIR="$$stage"; \
		tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$$stage" -cf "$$stage/runtime.tar" usr etc/sudoers.d/50-anser-update; \
		mv -- "$$stage/runtime.tar" "$@"
