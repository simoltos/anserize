import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "anser.dictation"
  implicitWidth: microphone.implicitWidth
  implicitHeight: microphone.implicitHeight

  property bool popupOpen: false
  property bool recording: false
  property string language: "auto"
  readonly property var languages: ["ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"]
  function close() { popupOpen = false }
  function choose(code) {
    if (languageCommand.running) return
    languageCommand.command = ["/usr/lib/anser/dictation.py", "language", code]
    languageCommand.running = true
  }

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }
  Process { id: languageCommand }

  FileView {
    path: Quickshell.env("HOME") + "/.local/state/anser/dictation.json"
    preload: true
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      const code = Util.parseModuleJson(text())?.language
      root.language = root.languages.includes(code) ? code : "auto"
    }
  }

  FileView {
    path: Quickshell.env("XDG_RUNTIME_DIR") + "/anser-dictation.active"
    preload: true
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.recording = true
    onLoadFailed: root.recording = false
  }

  BarIconButton {
    id: microphone
    anchors.fill: parent
    bar: root.bar
    text: root.recording ? "󰓛" : "󰍬"
    active: root.recording
    activeColor: Commons.Color.urgent
    useActiveColor: true
    tooltipText: strings.t(root.recording ? "recording" : "ready") + " · " + strings.t(root.language)
    Accessible.name: tooltipText
    Accessible.role: Accessible.Button
    onPressed: function(button) {
      if (button === Qt.LeftButton || button === Qt.RightButton) root.popupOpen = !root.popupOpen
    }
  }

  PopupCard {
    id: popup
    anchorItem: microphone
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(292))
    contentHeight: popup.fittedContentHeight(content.implicitHeight)

    Flickable {
      anchors.fill: parent
      clip: true
      contentHeight: content.implicitHeight
      boundsBehavior: Flickable.StopAtBounds

      Column {
        id: content
        width: parent.width
        spacing: Style.space(6)

        Text {
          textFormat: Text.PlainText
          text: strings.t(root.recording ? "recording" : "ready")
          color: root.recording ? Commons.Color.urgent : Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.subtitle
          font.bold: true
        }
        Button {
          width: parent.width
          bordered: true
          iconText: root.recording ? "󰓛" : "󰍬"
          text: strings.t(root.recording ? "stop" : "start")
          onClicked: {
            root.close()
            if (root.bar) root.bar.run(root.recording ? "omarchy-dictation stop" : "omarchy-dictation start")
          }
        }
        Text {
          textFormat: Text.PlainText
          topPadding: Style.space(6)
          text: strings.t(root.recording ? "nextLanguage" : "language")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          font.bold: true
        }
        Button {
          width: parent.width
          text: strings.t("auto")
          selected: root.language === "auto"
          onClicked: root.choose("auto")
        }
        Grid {
          id: grid
          columns: 2
          width: parent.width
          spacing: Style.space(4)
          Repeater {
            model: root.languages
            delegate: Button {
              required property string modelData
              width: Math.floor((grid.width - grid.spacing) / 2)
              text: strings.t(modelData)
              selected: modelData === root.language
              onClicked: root.choose(modelData)
            }
          }
        }
      }
    }
  }
}
