import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 어두운 바탕용 선택 상자. model 은 JS 객체 배열이고 textRole 이 보여 줄 필드다.
ComboBox {
    id: box
    Layout.fillWidth: true
    implicitHeight: 40
    font.pixelSize: 14

    delegate: ItemDelegate {
        id: item
        width: box.width
        height: 36
        highlighted: box.highlightedIndex === index
        contentItem: Text {
            text: box.textRole ? modelData[box.textRole] : modelData
            color: "white"
            font: box.font
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        background: Rectangle { color: item.highlighted ? "#546e7a" : "#37474f" }
    }
    indicator: Text {
        x: box.width - width - 12
        y: (box.height - height) / 2
        text: "▾"
        color: "#90a4ae"
        font.pixelSize: 14
    }
    contentItem: Text {
        leftPadding: 12
        rightPadding: 32
        text: box.displayText
        color: box.enabled ? "white" : "#78909c"
        font: box.font
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    background: Rectangle {
        radius: 6
        color: "#2b383e"
        border.width: 1
        border.color: box.activeFocus ? "#4fc3f7" : "#546e7a"
    }
    popup: Popup {
        y: box.height + 2
        width: box.width
        implicitHeight: Math.min(contentItem.implicitHeight + 2, 260)
        padding: 1
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: box.popup.visible ? box.delegateModel : null
            currentIndex: box.highlightedIndex
        }
        background: Rectangle {
            radius: 6
            color: "#37474f"
            border.width: 1
            border.color: "#546e7a"
        }
    }
}
