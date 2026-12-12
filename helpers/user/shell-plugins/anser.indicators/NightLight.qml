import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Ui

BarIndicator {
  id: root
  activeText: "󰔎"
  activeTooltipText: I18n.t("bar.dayLight")
  inactiveTooltipText: I18n.t("bar.nightLight")

  Process {
    id: query
    command: ["omarchy-shell", "nightlight", "status"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.active = root.extractData(text)?.enabled === true
    }
  }

  // The keyboard and menu also change the temperature. Only the copy
  // that reports the indicator state needs to check for external changes.
  Timer {
    interval: 5000
    repeat: true
    running: root.indicatorBlock !== "active"
    onTriggered: query.running = true
  }
  Connections {
    target: root.indicatorHost
    ignoreUnknownSignals: true
    function onRefreshRequested() { query.running = true }
  }
  Component.onCompleted: query.running = true
  onPressed: function() {
    if (root.bar) root.bar.run("omarchy-shell nightlight toggle && omarchy-shell -q omarchy.indicators refresh")
  }
}
