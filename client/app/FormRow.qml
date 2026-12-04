import QtQuick
import QtQuick.Layouts

// 왼쪽에 이름표, 오른쪽에 입력 부품을 놓는 한 줄.
RowLayout {
    id: root
    property string label: ""
    property int labelWidth: 120
    default property alias content: slot.data
    Layout.fillWidth: true
    spacing: 10

    Text {
        text: root.label
        color: "#cfd8dc"
        font.pixelSize: 14
        Layout.preferredWidth: root.labelWidth
        Layout.alignment: Qt.AlignVCenter
        wrapMode: Text.Wrap
    }
    RowLayout {
        id: slot
        Layout.fillWidth: true
        spacing: 8
    }
}
