CC ?= cc
CFLAGS ?= -O2 -g
CPPFLAGS += -D_GNU_SOURCE $(shell pkg-config --cflags json-c)
CFLAGS += -std=c17 -Wall -Wextra -Wpedantic
LDLIBS += $(shell pkg-config --libs json-c)

objects = anser.o profile.o dictionary.o util.o
system = helpers/system
modules = $(addprefix $(system)/,manage.py defaults.py files.py agents.py neovim.py branding.py firefox_desktop.py)
scripts = $(addprefix $(system)/,firefox-webapps.py apply-profile.sh install-packages.sh handle-system.py)
assets = $(system)/desktop.hook $(system)/starship.toml helpers/omarchy.gpg
archive = .local/cache/runtime.tar

.DELETE_ON_ERROR:
.PHONY: all install install-runtime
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

$(archive): anser $(modules) $(scripts) $(assets) logo.png logo.txt Makefile
	@mkdir -p "$(@D)"
	+@set -e; stage=$$(mktemp -d "$(CURDIR)/$(@D)/package-XXXXXX"); \
		trap 'rm -rf -- "$$stage"' EXIT; \
		$(MAKE) --no-print-directory install-runtime DESTDIR="$$stage"; \
		tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$$stage" -cf "$$stage/runtime.tar" usr; \
		mv -- "$$stage/runtime.tar" "$@"
