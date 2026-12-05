import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import qs.Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "anser.workspaces"
  fixedEdge: "start"
  implicitWidth: dots.implicitWidth
  implicitHeight: dots.implicitHeight

  readonly property int slots: 10
  readonly property var monitor: {
    const window = root.QsWindow.window
    return window && window.screen ? Hyprland.monitorFor(window.screen) : Hyprland.focusedMonitor
  }
  readonly property string monitorName: monitor ? monitor.name : ""
  readonly property int activeId: monitor && monitor.activeWorkspace ? monitor.activeWorkspace.id : -1
  readonly property string stateDirectory: (Quickshell.env("XDG_STATE_HOME") || Quickshell.env("HOME") + "/.local/state") + "/omarchy"
  readonly property var monitorBlocks: parseBlocks(currentBlocks.text() || legacyBlocks.text())
  readonly property int block: monitorBlocks[monitorName] ?? (activeId > 0 ? blockOf(activeId) : 0)
  readonly property var workspaces: workspaceList()
  property real wheelRemainder: 0

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  component WorkspaceBlocks: FileView {
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
  }

  WorkspaceBlocks { id: currentBlocks; path: root.stateDirectory + "/monitors/workspaces" }
  WorkspaceBlocks { id: legacyBlocks; path: root.stateDirectory + "/monitor-workspaces" }

  function parseBlocks(text) {
    const blocks = {}
    for (const line of String(text || "").split("\n")) {
      const fields = line.split("\t")
      const number = Number(fields[0])
      if (fields.length >= 3 && fields[1] && Number.isInteger(number) && number >= 0)
        blocks[fields[1]] = number
    }
    return blocks
  }

  function blockOf(id) {
    return Math.floor((id - 1) / root.slots)
  }

  function workspaceList() {
    const visible = []
    let next = -1
    if (!root.monitor) return { visible, next }

    const reserved = new Set()
    for (const workspace of Hyprland.workspaces.values) {
      if (workspace.id <= 0) continue
      if (root.blockOf(workspace.id) === root.block) reserved.add(workspace.id)
      if (workspace.monitor && workspace.monitor.name === root.monitorName &&
          (workspace.id === root.activeId || workspace.toplevels.values.length > 0))
        visible.push(workspace.id)
    }
    if (root.activeId > 0 && !visible.includes(root.activeId)) visible.push(root.activeId)
    if (root.activeId > 0 && root.blockOf(root.activeId) === root.block) reserved.add(root.activeId)
    visible.sort((a, b) => Number(root.blockOf(a) !== root.block) -
                           Number(root.blockOf(b) !== root.block) || a - b)

    // Append within this monitor's own block, then fill a gap if the end is full.
    const first = root.block * root.slots + 1
    const last = first + root.slots - 1
    const highest = Math.max(first - 1, ...reserved)
    if (highest < last) {
      next = highest + 1
    } else {
      for (let id = first; id <= last; id++) {
        if (!reserved.has(id)) {
          next = id
          break
        }
      }
    }
    return { visible, next }
  }

  function command(expression) {
    return "hyprctl dispatch " + Util.shellQuote(expression)
  }

  function focusWorkspace(id) {
    if (!root.bar || !/^[a-zA-Z0-9._:-]+$/.test(root.monitorName)) return
    const monitor = JSON.stringify(root.monitorName)
    const expression = root.blockOf(id) === root.block
      ? "o.workspaces.focus(" + ((id - 1) % root.slots + 1) + ", " + monitor + ")"
      : 'hl.dsp.focus({ workspace = "' + id + '" })'
    root.bar.run(root.command(expression))
  }

  function cycleLayout() {
    if (!root.bar || !root.monitor || !/^[a-zA-Z0-9._:-]+$/.test(root.monitorName)) return
    const toggle = "omarchy-hyprland-workspace-layout-toggle"
    if (root.monitor.focused) {
      root.bar.run(toggle)
    } else {
      root.bar.run(root.command("hl.dsp.focus({ monitor = " + JSON.stringify(root.monitorName) + " })")
                   + " && " + toggle)
    }
  }

  function scroll(delta) {
    const wheel = Util.wheelSteps(root.wheelRemainder, delta)
    root.wheelRemainder = wheel.remainder
    if (!wheel.steps) return
    const ids = root.workspaces.visible
    const index = ids.indexOf(root.activeId)
    if (index < 0) return
    const target = ids[Util.clamp(index - wheel.steps, 0, ids.length - 1)]
    if (target !== root.activeId) root.focusWorkspace(target)
  }

  Connections {
    target: Hyprland
    function onRawEvent(event) {
      const name = event ? event.name : ""
      if ((name === "workspacev2" && root.monitor && root.monitor.focused) ||
          name === "moveworkspacev2" || name === "changeworkspaceid") {
        Hyprland.refreshMonitors()
        Hyprland.refreshWorkspaces()
      }
    }
  }

  GridLayout {
    id: dots
    anchors.fill: parent
    columns: root.vertical ? 1 : Math.max(1, repeater.count)
    columnSpacing: 0
    rowSpacing: 0

    Repeater {
      id: repeater
      model: root.workspaces.next < 0 ? root.workspaces.visible : [...root.workspaces.visible, root.workspaces.next]

      WidgetButton {
        id: button
        required property int modelData
        readonly property bool current: modelData === root.activeId
        readonly property bool newWorkspace: modelData === root.workspaces.next
        readonly property int dotSize: Style.space(7)
        readonly property int pillSize: Style.space(16)
        bar: root.bar
        hasVisualContent: true
        labelVisible: false
        fixedWidth: root.vertical ? root.barSize : Style.space(24)
        fixedHeight: root.vertical ? Style.space(24) : root.barSize
        tooltipText: newWorkspace ? strings.t("new")
                     : strings.t(current ? "active" : "workspace").arg(I18n.formatNumber(modelData))
        Accessible.name: tooltipText
        Accessible.role: Accessible.Button
        onPressed: function(mouseButton) {
          if (mouseButton !== Qt.LeftButton) return
          if (current) root.cycleLayout()
          else root.focusWorkspace(modelData)
        }
        onWheelMoved: delta => root.scroll(delta)

        Rectangle {
          anchors.centerIn: parent
          width: button.current && !root.vertical ? button.pillSize : button.dotSize
          height: button.current && root.vertical ? button.pillSize : button.dotSize
          radius: button.dotSize / 2
          color: button.newWorkspace ? "transparent" : button.foreground
          border.width: button.newWorkspace ? Math.max(1, Style.space(1)) : 0
          border.color: button.foreground
          opacity: button.current || button.tooltipHovered ? 1 : 0.6
          scale: button.pressScale
        }
      }
    }
  }
}
