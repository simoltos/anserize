"""Apply the Firefox defaults used by Omarchy's desktop commands."""

import re
from pathlib import Path

PORTAL_DESKTOP = """[Desktop Entry]
Type=Application
Name=Network sign-in
Exec=omarchy-launch-webapp http://ping.omacom.io/nm-check.txt
StartupWMClass=anser-captive-portal
Icon=network-wireless
Terminal=false
StartupNotify=true
NoDisplay=true
"""


def set_browser_routes(upstream, menu, write):
    commands = Path("/usr/bin")
    launcher = commands / "omarchy-launch-browser"
    stock = '  omarchy-hyprland-focus-app "^$(basename "$browser_exec" -stable).*$" || true'
    focus = '''  pattern="^$(basename "$browser_exec" -stable).*$"
  [[ $default_browser != firefox.desktop ]] || pattern='^firefox$'
  omarchy-hyprland-focus-app "$pattern" || true'''
    changed = write(launcher, launcher.read_text().replace(stock, focus))

    installer = commands / "omarchy-webapp-install"
    stock = '''if [[ -n $APP_URL ]]; then
  printf 'StartupWMClass=%s\\n' "$(desktop_string_escape "$(omarchy-webapp-window-class "$APP_URL")")"'''
    native = '''if [[ -n $APP_URL ]] && window_class=$(omarchy-webapp-window-class "$APP_URL") && [[ -n $window_class ]]; then
  printf 'StartupWMClass=%s\\n' "$(desktop_string_escape "$window_class")"'''
    changed |= write(installer, installer.read_text().replace(stock, native))

    portal = commands / "omarchy-network-captive-portal"
    source = portal.read_text()
    anchor = '  local class="^chrome-${host//./[.]}__.*$"\n'
    lookup = '''  if [[ $(omarchy-cmd-default-browser) == firefox.desktop ]]; then
    [[ $(omarchy-webapp-window-class "$url") == anser-captive-portal ]] || return 0
    class='^anser-captive-portal$'
  fi
'''
    if lookup not in source:
        changed |= write(portal, source.replace(anchor, anchor + lookup, 1))
    changed |= write(upstream / "applications/anser-captive-portal.desktop", PORTAL_DESKTOP)
    rules = upstream / "default/hypr/apps/captive-portal.lua"
    rule = 'o.window("^anser-captive-portal$", { float = true, center = true, size = { 900, 760 } })\n'
    source = rules.read_text()
    if rule not in source:
        changed |= write(rules, source.rstrip("\n") + "\n" + rule)

    sunshine = commands / "omarchy-install-service-sunshine"
    if sunshine.is_file():
        changed |= write(
            sunshine,
            sunshine.read_text().replace(
                '$SUNSHINE_ADMIN_URL --ignore-certificate-errors"', '$SUNSHINE_ADMIN_URL"'
            ),
        )

    removal = commands / "omarchy-remove-browser"
    source = removal.read_text().replace("omarchy-cmd-present chromium", "omarchy-cmd-present firefox")
    source = source.replace("set default-web-browser chromium.desktop", "set default-web-browser firefox.desktop")
    if menu.get("browsers") == ["firefox"]:
        source = re.sub(r'(?m)^firefox\)\n[^\n]*\n[^\n]*\n[^\n]*\n  ;;\n', "", source)
        source = source.replace("|firefox|", "|")
        source = source.replace("omarchy remove browser firefox | ", "")
    changed |= write(removal, source)
    return changed
