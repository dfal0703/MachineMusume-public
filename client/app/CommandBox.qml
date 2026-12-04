import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 명령어 한 줄을 보여 주는 상자: 글자를 마우스로 고를 수 있고, [복사]로 클립보드에 넣는다.
Rectangle {
    id: box
    property string command: ""
    property bool copied: false

    Layout.fillWidth: true
    implicitHeight: row.implicitHeight + 16
    radius: 6
    color: "#263238"

    RowLayout {
        id: row
        anchors.fill: parent
        anchors.margins: 8
        spacing: 8
        TextEdit {
            objectName: "commandText"
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            text: box.command
            readOnly: true
            selectByMouse: true
            wrapMode: TextEdit.WrapAnywhere
            color: "#b2ebf2"
            font.family: "Consolas"
            font.pixelSize: 13
        }
        Btn {
            objectName: "copyButton"
            text: box.copied ? "복사됨" : "복사"
            Layout.fillWidth: false
            Layout.preferredWidth: 72
            Layout.alignment: Qt.AlignVCenter
            implicitHeight: 32
            font.pixelSize: 13
            onClicked: {
                app.copyText(box.command)
                box.copied = true
                reset.restart()
            }
        }
    }
    Timer {
        id: reset
        interval: 1500
        onTriggered: box.copied = false
    }
}
