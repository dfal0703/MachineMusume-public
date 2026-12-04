import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 랭킹: 훈련장에서 세운 내 모델의 최고 기록과 서버의 전체 랭킹. 날씨마다 따로 겨룬다.
// 기록은 이 PC에서 달린 판을 본인이 올리는 것이고, 서버가 다시 달려 확인하지는 않는다(그래서 화면에도 그렇게 적는다).
ScrollView {
    id: tab
    objectName: "rankingTab"
    clip: true
    contentWidth: availableWidth

    readonly property var lobby: app.lobby
    property string weather: "clear"
    readonly property bool isOnline: app.online
    readonly property var board: (lobby.ranking && lobby.ranking[weather]) ? lobby.ranking[weather] : null
    readonly property var mine: (lobby.records && lobby.records[weather]) ? lobby.records[weather] : []
    readonly property var rules: lobby.recordRules ? lobby.recordRules : ({})
    readonly property bool hasRecords: lobby.records ? Object.keys(lobby.records).length > 0 : false
    readonly property string weatherName: nameOf(weather)

    function nameOf(id) {
        var W = lobby.weathers || []
        for (var i = 0; i < W.length; i++) if (W[i].id === id) return W[i].name
        return id
    }
    function indexOfWeather() {
        var W = lobby.weathers || []
        for (var i = 0; i < W.length; i++) if (W[i].id === weather) return i
        return 0
    }
    function result(e) { return e.finished ? "완주 " + e.time.toFixed(1) + "초" : "미완주 " + e.distance.toFixed(1) + "m" }
    function when(sec) { return sec > 0 ? Qt.formatDateTime(new Date(sec * 1000), "MM-dd HH:mm") : "" }
    function ensure() { if (visible && isOnline) app.loadRanking(weather) }

    onVisibleChanged: ensure()
    onWeatherChanged: ensure()
    onIsOnlineChanged: ensure()
    Component.onCompleted: ensure()

    ColumnLayout {
        width: tab.availableWidth
        spacing: 14

        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Text { textFormat: Text.PlainText; text: "훈련 랭킹"; color: "white"; font.pixelSize: 17; font.bold: true }
            Item { Layout.fillWidth: true }
            Text { textFormat: Text.PlainText; text: "날씨"; color: "#cfd8dc"; font.pixelSize: 14 }
            Select {
                objectName: "rankingWeather"
                Layout.fillWidth: false
                Layout.preferredWidth: 140
                model: tab.lobby.weathers
                textRole: "name"
                currentIndex: tab.indexOfWeather()
                onActivated: function (i) { tab.weather = tab.lobby.weathers[i].id }
            }
        }

        Text {
            textFormat: Text.PlainText
            objectName: "rankingHelp"
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: "#b0bec5"
            font.pixelSize: 13
            text: "훈련장에서 모델을 달리게 해서 세운 최고 기록으로 겨룹니다. 트랙 " + (tab.rules.trackLength || 0) + "m, 제한 시간 " + (tab.rules.duration || 0)
                  + "초인 판만 기록되고, 날씨마다 따로 겨룹니다. 결승선을 넘은 기록이 먼저이고 더 빨리 넘을수록, 못 넘었으면 멀리 갈수록 높은 순위입니다. "
                  + "기록은 이 PC에서 달린 판을 직접 올리는 것이고 서버가 다시 달려 확인하지는 않습니다."
        }

        // ----- 내 기록 -----
        Card {
            spacing: 8
            Text { textFormat: Text.PlainText; text: "내 모델의 최고 기록  (" + tab.weatherName + ")"; color: "white"; font.pixelSize: 16; font.bold: true }
            Text {
                textFormat: Text.PlainText
                objectName: "rankingMineEmpty"
                visible: tab.mine.length === 0
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: "#90a4ae"
                font.pixelSize: 14
                text: "아직 이 날씨의 기록이 없습니다. 훈련장 탭에서 이 날씨로 모델을 달리게 하면 기록이 쌓입니다."
            }
            Repeater {
                objectName: "rankingMine"
                model: tab.mine
                delegate: Rectangle {
                    id: mineRow
                    required property var modelData
                    Layout.fillWidth: true
                    implicitHeight: 36
                    radius: 5
                    color: modelData.best ? "#2e4a57" : "#2b3a42"
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 10
                        spacing: 10
                        Text { textFormat: Text.PlainText; text: mineRow.modelData.modelId + "  ·  " + mineRow.modelData.modelName; color: "white"; font.pixelSize: 14; elide: Text.ElideRight; Layout.fillWidth: true }
                        Text { textFormat: Text.PlainText; text: "세대 " + mineRow.modelData.generation; color: "#90a4ae"; font.pixelSize: 13 }
                        Text { textFormat: Text.PlainText; text: tab.result(mineRow.modelData); color: mineRow.modelData.finished ? "#a5d6a7" : "#ffcc80"; font.pixelSize: 14; font.bold: true; Layout.preferredWidth: 112 }
                        Text { textFormat: Text.PlainText; text: tab.when(mineRow.modelData.recordedAt); color: "#78909c"; font.pixelSize: 12; Layout.preferredWidth: 78 }
                        Text { textFormat: Text.PlainText; text: mineRow.modelData.best ? "이 PC 최고" : ""; color: "#4fc3f7"; font.pixelSize: 12; Layout.preferredWidth: 58 }
                    }
                }
            }
            Btn {
                objectName: "submitRecordsButton"
                primary: true
                text: tab.lobby.submitting ? "올리는 중…" : "내 최고 기록 올리기"
                enabled: tab.isOnline && tab.hasRecords && !tab.lobby.submitting
                onClicked: app.submitRecords()
            }
            Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: "#90a4ae"
                font.pixelSize: 12
                text: "날씨마다 내 모델 중 가장 좋은 기록 하나씩을 서버에 올립니다. 서버에 이미 더 좋은 기록이 있으면 그대로 둡니다."
            }
        }

        // ----- 전체 랭킹 -----
        Card {
            spacing: 8
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Text { textFormat: Text.PlainText; text: "전체 랭킹  (" + tab.weatherName + ")"; color: "white"; font.pixelSize: 16; font.bold: true }
                Item { Layout.fillWidth: true }
                Text {
                    textFormat: Text.PlainText
                    visible: tab.board !== null && tab.board.state === "ready"
                    text: "전체 " + (tab.board ? tab.board.total : 0) + "명"
                    color: "#90a4ae"
                    font.pixelSize: 13
                }
                Btn {
                    objectName: "refreshRankingButton"
                    text: "새로고침"
                    Layout.fillWidth: false
                    Layout.preferredWidth: 96
                    implicitHeight: 32
                    font.pixelSize: 14
                    enabled: tab.isOnline && !(tab.board !== null && tab.board.state === "loading")
                    onClicked: app.refreshRanking(tab.weather)
                }
            }

            Text {
                textFormat: Text.PlainText
                objectName: "rankingState"
                visible: text !== ""
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                font.pixelSize: 14
                color: tab.board !== null && (tab.board.state === "failed" || tab.board.state === "unsupported") ? "#ff8a80" : "#90a4ae"
                text: {
                    if (!tab.isOnline) return "서버에 연결되어 있지 않습니다"
                    if (tab.board === null || tab.board.state === "idle") return "불러오는 중…"
                    if (tab.board.state === "loading" && tab.board.entries.length === 0) return "불러오는 중…"
                    if (tab.board.state === "failed" || tab.board.state === "unsupported") return tab.board.message
                    if (tab.board.state === "ready" && tab.board.entries.length === 0) return "아직 이 날씨의 기록이 올라오지 않았습니다. 첫 기록을 올려 보세요."
                    return ""
                }
            }

            Repeater {
                objectName: "rankingEntries"
                model: tab.board !== null ? tab.board.entries : []
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    readonly property bool isMe: modelData.user === app.userId
                    Layout.fillWidth: true
                    implicitHeight: 36
                    radius: 5
                    color: isMe ? "#2e4a57" : "#2b3a42"
                    border.width: isMe ? 1 : 0
                    border.color: "#4fc3f7"
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 10
                        spacing: 10
                        Text { textFormat: Text.PlainText; text: row.modelData.rank; color: row.modelData.rank <= 3 ? "#ffd54f" : "#cfd8dc"; font.pixelSize: 15; font.bold: true; Layout.preferredWidth: 36 }
                        Text { textFormat: Text.PlainText; text: row.modelData.user + (row.isMe ? "  (나)" : ""); color: "white"; font.pixelSize: 14; font.bold: row.isMe; elide: Text.ElideRight; Layout.preferredWidth: 150 }
                        Text { textFormat: Text.PlainText; text: row.modelData.model_name + (row.modelData.generation > 0 ? "  ·  세대 " + row.modelData.generation : ""); color: "#90a4ae"; font.pixelSize: 13; elide: Text.ElideRight; Layout.fillWidth: true }
                        Text { textFormat: Text.PlainText; text: tab.result(row.modelData); color: row.modelData.finished ? "#a5d6a7" : "#ffcc80"; font.pixelSize: 14; font.bold: true; Layout.preferredWidth: 112 }
                    }
                }
            }

            // 내가 상위 목록 밖에 있으면 내 순위를 따로 보여 준다
            Rectangle {
                objectName: "rankingMe"
                readonly property bool outside: {
                    if (tab.board === null || !tab.board.me) return false
                    for (var i = 0; i < tab.board.entries.length; i++) if (tab.board.entries[i].rank === tab.board.me.rank) return false
                    return true
                }
                visible: outside
                Layout.fillWidth: true
                implicitHeight: 36
                radius: 5
                color: "#2e4a57"
                border.width: 1
                border.color: "#4fc3f7"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 10
                    anchors.rightMargin: 10
                    spacing: 10
                    Text { textFormat: Text.PlainText; text: tab.board && tab.board.me ? tab.board.me.rank : ""; color: "#cfd8dc"; font.pixelSize: 15; font.bold: true; Layout.preferredWidth: 36 }
                    Text { textFormat: Text.PlainText; text: "내 기록  (나)"; color: "white"; font.pixelSize: 14; font.bold: true; Layout.preferredWidth: 150 }
                    Text { textFormat: Text.PlainText; text: tab.board && tab.board.me ? tab.board.me.model_name : ""; color: "#90a4ae"; font.pixelSize: 13; elide: Text.ElideRight; Layout.fillWidth: true }
                    Text { textFormat: Text.PlainText; text: tab.board && tab.board.me ? tab.result(tab.board.me) : ""; color: "#a5d6a7"; font.pixelSize: 14; font.bold: true; Layout.preferredWidth: 112 }
                }
            }
        }
    }
}
