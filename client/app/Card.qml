import QtQuick
import QtQuick.Layouts

// 둥근 상자. 안에 넣은 것은 세로로 쌓인다.
Rectangle {
    id: root
    default property alias content: inner.data
    property int padding: 16
    property alias spacing: inner.spacing
    property color fill: "#37474f"
    Layout.fillWidth: true
    implicitHeight: inner.implicitHeight + 2 * padding
    radius: 8
    color: fill

    ColumnLayout {
        id: inner
        anchors.fill: parent
        anchors.margins: root.padding
        spacing: 8
    }
}
