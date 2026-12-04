import QtQuick
import QtQuick.Layouts

// 켜고 끄는 상자 (체크 표시 + 글자). 누르면 toggled(새 값)가 온다. checked 는 바깥에서 정한다(눌러도 스스로 바뀌지 않는다).
Item {
    id: root
    property bool checked: false
    property string text: ""
    property bool active: true
    signal toggled(bool value)
    implicitHeight: 32
    implicitWidth: row.implicitWidth
    Layout.fillWidth: true

    RowLayout {
        id: row
        anchors.verticalCenter: parent.verticalCenter
        spacing: 10
        Rectangle {
            width: 22
            height: 22
            radius: 5
            color: root.checked ? "#4fc3f7" : "#2b383e"
            border.width: 1
            border.color: root.checked ? "#4fc3f7" : "#546e7a"
            opacity: root.active ? 1.0 : 0.5
            Text {
                anchors.centerIn: parent
                visible: root.checked
                text: "✓"
                color: "#102027"
                font.pixelSize: 15
                font.bold: true
            }
        }
        Text {
            text: root.text
            color: root.active ? "white" : "#78909c"
            font.pixelSize: 14
        }
    }
    MouseArea {
        anchors.fill: parent
        enabled: root.active
        cursorShape: Qt.PointingHandCursor
        onClicked: root.toggled(!root.checked)
    }
}
