import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 로그인 화면의 입력란 (어두운 바탕용).
TextField {
    Layout.fillWidth: true
    color: "white"
    placeholderTextColor: "#78909c"
    selectionColor: "#4fc3f7"
    selectedTextColor: "#102027"
    selectByMouse: true
    font.pixelSize: 16
    leftPadding: 12
    rightPadding: 12
    topPadding: 10
    bottomPadding: 10
    background: Rectangle {
        radius: 6
        color: "#2b383e"
        border.width: parent.activeFocus ? 2 : 1
        border.color: parent.activeFocus ? "#4fc3f7" : "#546e7a"
    }
}
