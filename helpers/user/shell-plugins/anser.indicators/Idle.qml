import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

BarIndicator {
  id: root
  activeText: ""
  activeTooltipText: I18n.t("bar.allowIdleLock")
  inactiveTooltipText: I18n.t("bar.stayAwake")
  FileView {
    path: Quickshell.env("HOME") + "/.local/state/omarchy/indicators/stay-awake"
    preload: true
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.active = true
    onLoadFailed: root.active = false
  }
  onPressed: function() { if (root.bar) root.bar.run("omarchy-toggle-idle") }
}
