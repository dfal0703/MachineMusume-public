import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 버튼. primary 이면 강조색으로 채운다.
Button {
    id: btn
    property bool primary: false
    Layout.fillWidth: true
    implicitHeight: 44
    font.pixelSize: 16
    font.bold: primary
    contentItem: Text {
        text: btn.text
        font: btn.font
        color: !btn.enabled ? "#78909c" : (btn.primary ? "#102027" : "white")
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    background: Rectangle {
        radius: 6
        color: !btn.enabled ? "#37474f"
             : btn.primary ? (btn.down ? "#29b6f6" : (btn.hovered ? "#81d4fa" : "#4fc3f7"))
             : (btn.down ? "#455a64" : (btn.hovered ? "#546e7a" : "#455a64"))
        border.width: btn.visualFocus ? 2 : 0
        border.color: "white"
    }
}
