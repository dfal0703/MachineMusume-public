import QtQuick
import QtQuick.Layouts

// 알림 상자: 오류는 붉게, 안내는 노랗게. dismissible 이면 닫기 단추가 있고, 안내(info)는 새 알림(seq 가 바뀜)이 오면 9초 뒤에 저절로 닫힌다.
Rectangle {
    id: root
    property string text: ""
    property string kind: ""
    property int seq: 0
    property bool dismissible: false
    signal dismissed()

    visible: text !== ""
    Layout.fillWidth: true
    implicitHeight: noticeText.implicitHeight + 24
    radius: 6
    color: kind === "error" ? "#3e2a2a" : "#3b3a2a"
    border.width: 1
    border.color: kind === "error" ? "#ff8a80" : "#ffe9a8"

    Text {
        id: noticeText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 12
        anchors.rightMargin: root.dismissible ? 34 : 12
        text: root.text
        color: root.kind === "error" ? "#ff8a80" : "#ffe9a8"
        font.pixelSize: 14
        wrapMode: Text.Wrap
    }
    Text {
        visible: root.dismissible
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 10
        text: "✕"
        color: "#90a4ae"
        font.pixelSize: 14
        MouseArea {
            anchors.fill: parent
            anchors.margins: -8
            cursorShape: Qt.PointingHandCursor
            onClicked: root.dismissed()
        }
    }
    Timer {
        id: auto
        interval: 9000
        onTriggered: root.dismissed()
    }
    onSeqChanged: if (kind === "info" && dismissible) auto.restart()
}
