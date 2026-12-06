import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

BarIndicator {
  id: root
  property string deadline: ""

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  FileView {
    path: Quickshell.env("XDG_RUNTIME_DIR") + "/anser-stay-awake.active"
    watchChanges: true
    preload: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.deadline = text().trim()
    onLoadFailed: root.deadline = ""
  }

  active: deadline !== ""
  activeText: ""
  inactiveText: activeText
  activeTooltipText: Number(deadline) > 0
    ? strings.t("timed").arg(new Date(Number(deadline) * 1000).toLocaleString(Qt.locale(I18n.formatLocale), Locale.ShortFormat))
    : strings.t("stop")
  inactiveTooltipText: strings.t("start")
  onPressed: function() { if (root.bar) root.bar.run("anser stay-awake toggle") }
}
