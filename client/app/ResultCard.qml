import QtQuick
import QtQuick.Layouts

// 경기 결과(서버의 match_result)를 순위표로 보여 준다. 버튼은 넣지 않는다 (쓰는 곳에서 아래에 붙인다).
Card {
    id: root
    property var result: null
    spacing: 6

    function weatherName(id) {
        var W = app.lobby.weathers || []
        for (var i = 0; i < W.length; i++) if (W[i].id === id) return W[i].name
        return id
    }
    function dist(d) { return (Math.abs(d) < 0.05 ? 0 : d).toFixed(1) }          // -0.0 으로 보이지 않게
    function status(u) {
        if (u.dq !== "") return "실격: " + u.dq_message
        if (u.finished) return "완주 " + u.finish_time.toFixed(2) + "초"
        return "시간 종료"
    }

    Text {
        text: "경기 결과"
        color: "white"
        font.pixelSize: 16
        font.bold: true
    }
    Text {
        visible: root.result !== null
        text: root.result ? "날씨 " + root.weatherName(root.result.config.weather) + "  ·  " + root.result.config.duration + "초  ·  트랙 "
                            + Math.round(root.result.config.track_length) + " m  ·  참가 " + root.result.users.join(", ") : ""
        color: "#90a4ae"
        font.pixelSize: 12
        wrapMode: Text.Wrap
        Layout.fillWidth: true
    }
    Repeater {
        model: root.result ? root.result.ranking : []
        delegate: RowLayout {
            id: rankRow
            required property var modelData
            required property int index
            readonly property var unit: root.result.units[modelData]
            Layout.fillWidth: true
            spacing: 10
            Text {
                text: rankRow.index + 1
                color: rankRow.index === 0 ? "#ffe9a8" : "white"
                font.pixelSize: 16
                font.bold: true
                horizontalAlignment: Text.AlignRight
                Layout.preferredWidth: 24
            }
            Text {
                text: rankRow.unit.name + (rankRow.unit.bot_id !== "" ? "  (봇)" : "")
                color: rankRow.unit.dq !== "" ? "#ff8a80" : "white"
                font.pixelSize: 14
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Text {
                text: root.dist(rankRow.unit.distance) + " m"
                color: "#cfd8dc"
                font.pixelSize: 14
                horizontalAlignment: Text.AlignRight
                Layout.preferredWidth: 70
            }
            Text {
                text: root.status(rankRow.unit)
                color: rankRow.unit.dq !== "" ? "#ff8a80" : (rankRow.unit.finished ? "#66bb6a" : "#90a4ae")
                font.pixelSize: 13
                Layout.preferredWidth: 150
                elide: Text.ElideRight
            }
        }
    }
}
