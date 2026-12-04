import QtQuick
import QtQuick.Layouts

// 숫자 조절: [-] 값 [+]. 값은 from~to 안에서 step 씩 바뀐다. 바꾸면 moved(새 값)가 온다.
RowLayout {
    id: root
    property int value: 0
    property int from: 0
    property int to: 100
    property int step: 1
    property string unit: ""
    property bool active: true
    signal moved(int v)
    spacing: 6

    function set(v) {
        var nv = Math.max(from, Math.min(to, v))
        if (nv !== value) { value = nv; moved(nv) }
    }

    Btn {
        text: "−"
        Layout.fillWidth: false
        Layout.preferredWidth: 36
        implicitHeight: 34
        enabled: root.active && root.value > root.from
        onClicked: root.set(root.value - root.step)
    }
    Text {
        text: root.value + root.unit
        color: root.active ? "white" : "#78909c"
        font.pixelSize: 15
        horizontalAlignment: Text.AlignHCenter
        Layout.preferredWidth: 64
    }
    Btn {
        text: "+"
        Layout.fillWidth: false
        Layout.preferredWidth: 36
        implicitHeight: 34
        enabled: root.active && root.value < root.to
        onClicked: root.set(root.value + root.step)
    }
}
