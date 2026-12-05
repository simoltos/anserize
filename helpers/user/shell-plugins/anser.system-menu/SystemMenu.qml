import QtQuick
import qs.Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "anser.system-menu"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "\uf011"
    tooltipText: strings.t("system")
    Accessible.name: tooltipText
    Accessible.role: Accessible.Button
    pressFeedbackButtons: Qt.LeftButton
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.LeftButton && root.bar) root.bar.run("omarchy menu toggle system")
    }
  }
}
