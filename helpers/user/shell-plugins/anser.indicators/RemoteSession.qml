import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import qs.Commons as Commons
import "native" as Stock
import "native/RemoteSessionModel.js" as Model

Stock.RemoteSession {
  id: root
  property var observed: ({ active: false, peers: [] })
  readonly property var addresses: observed.peers.filter(peer => /^[0-9a-fA-F:.]+(?:%[a-zA-Z0-9_.-]+)?$/.test(peer))
  active: observed.active
  activeTooltipText: addresses.length
    ? Commons.I18n.t("bar.remoteSessionFrom").arg(addresses.join(", "))
    : Commons.I18n.t("bar.remoteSession")

  Process {
    id: query
    command: ["bash", Quickshell.env("OMARCHY_PATH") + "/shell/plugins/services/remote-session/probe.sh"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.observed = Model.stateFromOutput(text)
    }
  }
  Connections {
    target: Hyprland
    function onRawEvent(event) {
      if (event && (Model.isCaptureEvent(event.name) || event.name === "configreloaded"))
        debounce.restart()
    }
  }
  Timer { id: debounce; interval: 150; onTriggered: query.running = true }
  Timer { running: root.active; repeat: true; interval: 2000; onTriggered: query.running = true }
  Component.onCompleted: query.running = true
}
