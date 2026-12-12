import QtQuick
import qs.Commons
import "native" as Stock

Stock.PasswordlessSudo {
  id: root
  revealWhenInactive: true
  inactiveText: activeText
  inactiveTooltipText: strings.t("sudoSetup")
  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // The stock indicator owns the status probe and the active click (revoke).
  Connections {
    target: root
    function onPressed() {
      if (!root.effectiveActive && root.bar)
        root.bar.run("omarchy-launch-floating-terminal-with-presentation omarchy-sudo-passwordless")
    }
  }
}
