import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 사설방: 방 만들기, 코드로 들어가기, 열린 방 찾기 / 방 안(참가자, 출전 고르기, 경기 설정, 시작) / 경기 결과와 리플레이.
ScrollView {
    id: tab
    clip: true
    contentWidth: availableWidth

    readonly property var lobby: app.lobby
    readonly property var room: lobby.room
    readonly property var match: lobby.match
    readonly property bool inRoom: !!room
    readonly property bool isHost: !!room && room.host === lobby.me
    readonly property bool running: !!room && room.state === "running"
    readonly property bool matchDone: !!match && match.state === "done"

    // 방 만들기 입력값
    property int fPerPlayer: 1
    property int fLanes: 8
    property bool fOpen: true
    property string fWeather: "clear"
    property int fDuration: 30
    property int fTrack: 100
    property var fBots: ({})
    property string joinCode: ""

    function botTotal() { var n = 0; for (var k in fBots) n += fBots[k]; return n }
    function botCount(id) { return fBots[id] === undefined ? 0 : fBots[id] }
    function setBot(id, n) { var b = {}; for (var k in fBots) b[k] = fBots[k]; b[id] = n; fBots = b }
    function botList() {
        var out = []
        var B = lobby.bots || []
        for (var i = 0; i < B.length; i++) for (var j = 0; j < botCount(B[i].id); j++) out.push(B[i].id)
        return out
    }
    function botNames(ids) {
        var B = lobby.bots || []
        var counts = {}
        var order = []
        for (var i = 0; i < ids.length; i++) { if (counts[ids[i]] === undefined) { counts[ids[i]] = 0; order.push(ids[i]) } counts[ids[i]]++ }
        var parts = []
        for (var k = 0; k < order.length; k++) {
            var name = order[k]
            for (var b = 0; b < B.length; b++) if (B[b].id === order[k]) name = B[b].name
            parts.push(name + (counts[order[k]] > 1 ? " ×" + counts[order[k]] : ""))
        }
        return parts.length ? parts.join(", ") : "없음"
    }
    function optionsText(o) {
        return "개인당 " + o.models_per_player + "개  ·  라인 " + o.lanes + "  ·  봇 " + botNames(o.bots) + "  ·  " + (o.open ? "열린 방" : "닫힌 방")
    }
    function weatherName(id) {
        var W = lobby.weathers || []
        for (var i = 0; i < W.length; i++) if (W[i].id === id) return W[i].name
        return id
    }
    function weatherIndex(id) {
        var W = lobby.weathers || []
        for (var i = 0; i < W.length; i++) if (W[i].id === id) return i
        return 0
    }
    function configText(c) {
        var d = c && c.duration !== undefined ? c.duration : lobby.defaults.duration
        var t = c && c.track_length !== undefined ? c.track_length : lobby.defaults.trackLength
        var w = c && c.weather !== undefined ? c.weather : lobby.defaults.weather
        return "날씨 " + weatherName(w) + "  ·  " + d + "초  ·  트랙 " + t + " m"
    }
    function myEntries() {
        if (!room) return []
        for (var i = 0; i < room.members.length; i++) if (room.members[i].id === lobby.me) return room.members[i].entries
        return []
    }
    function slotName(slot) {
        var M = lobby.models || []
        for (var i = 0; i < M.length; i++) if (M[i].slot === slot) return M[i].name
        return ""
    }
    function toggleEntry(slot) {
        var cur = myEntries()
        var out = []
        var found = false
        for (var i = 0; i < cur.length; i++) { if (cur[i] === slot) found = true; else out.push(cur[i]) }
        if (!found) out.push(slot)
        out.sort()
        app.setEntry(out)
    }
    function createRoom() {
        app.createRoom({ models_per_player: fPerPlayer, lanes: fLanes, bots: botList(), open: fOpen },
                       { weather: fWeather, duration: fDuration, track_length: fTrack })
    }

    onVisibleChanged: if (visible && !inRoom) app.listRooms()

    ColumnLayout {
        width: tab.availableWidth
        spacing: 14

        // ------------------------------------------------------------ 방 밖
        RowLayout {
            visible: !tab.inRoom
            Layout.fillWidth: true
            spacing: 14

            Card {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.alignment: Qt.AlignTop
                spacing: 10
                Text { text: "방 만들기"; color: "white"; font.pixelSize: 17; font.bold: true }
                FormRow {
                    label: "개인당 출전 모델"
                    Stepper {
                        value: tab.fPerPlayer; from: tab.lobby.limits.modelsPerPlayer[0]; to: tab.lobby.limits.modelsPerPlayer[1]; unit: "개"
                        onMoved: function (v) { tab.fPerPlayer = v }
                    }
                }
                FormRow {
                    label: "라인 수"
                    Stepper {
                        value: tab.fLanes; from: tab.lobby.limits.lanes[0]; to: tab.lobby.limits.lanes[1]
                        onMoved: function (v) { tab.fLanes = v; if (tab.botTotal() > v) tab.fBots = ({}) }
                    }
                }
                Text { text: "봇 (라인 수를 넘길 수 없습니다)"; color: "#cfd8dc"; font.pixelSize: 14 }
                Repeater {
                    model: tab.lobby.bots
                    delegate: FormRow {
                        id: botRow
                        required property var modelData
                        label: botRow.modelData.name
                        Stepper {
                            value: tab.botCount(botRow.modelData.id); from: 0
                            to: tab.botCount(botRow.modelData.id) + (tab.fLanes - tab.botTotal())
                            onMoved: function (v) { tab.setBot(botRow.modelData.id, v) }
                        }
                    }
                }
                Toggle { text: "열린 방 (다른 사람이 코드로 들어올 수 있습니다)"; checked: tab.fOpen; onToggled: function (v) { tab.fOpen = v } }
                FormRow {
                    label: "날씨"
                    Select {
                        model: tab.lobby.weathers
                        textRole: "name"
                        currentIndex: tab.weatherIndex(tab.fWeather)
                        onActivated: function (i) { tab.fWeather = tab.lobby.weathers[i].id }
                    }
                }
                FormRow {
                    label: "제한 시간"
                    Stepper {
                        value: tab.fDuration; from: tab.lobby.limits.duration[0]; to: tab.lobby.limits.duration[1]; step: 5; unit: "초"
                        onMoved: function (v) { tab.fDuration = v }
                    }
                }
                FormRow {
                    label: "트랙 길이"
                    Stepper {
                        value: tab.fTrack; from: tab.lobby.limits.trackLength[0]; to: tab.lobby.limits.trackLength[1]; step: 10; unit: " m"
                        onMoved: function (v) { tab.fTrack = v }
                    }
                }
                Btn { primary: true; text: "방 만들기"; onClicked: tab.createRoom() }
                Text {
                    text: "방 옵션은 만든 뒤에 바꿀 수 없습니다. 다르게 하려면 새 방을 만드세요."
                    color: "#90a4ae"; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.alignment: Qt.AlignTop
                spacing: 14

                Card {
                    spacing: 10
                    Text { text: "코드로 들어가기"; color: "white"; font.pixelSize: 17; font.bold: true }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Field {
                            id: codeField
                            placeholderText: "방 코드 6자리"
                            maximumLength: 6
                            font.capitalization: Font.AllUppercase
                            onTextChanged: tab.joinCode = text
                            onAccepted: app.joinRoom(text)
                        }
                        Btn { text: "들어가기"; Layout.fillWidth: false; Layout.preferredWidth: 100; onClicked: app.joinRoom(codeField.text) }
                    }
                }

                Card {
                    spacing: 10
                    RowLayout {
                        Layout.fillWidth: true
                        Text { text: "열린 방"; color: "white"; font.pixelSize: 17; font.bold: true; Layout.fillWidth: true }
                        Btn { text: "새로 고침"; Layout.fillWidth: false; Layout.preferredWidth: 100; implicitHeight: 32; onClicked: app.listRooms() }
                    }
                    Repeater {
                        model: tab.lobby.rooms ? tab.lobby.rooms : []
                        delegate: Rectangle {
                            id: roomRow
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: rowCol.implicitHeight + 20
                            radius: 6
                            color: "#2f3d44"
                            RowLayout {
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 10
                                ColumnLayout {
                                    id: rowCol
                                    Layout.fillWidth: true
                                    spacing: 2
                                    Text {
                                        text: roomRow.modelData.code + "  ·  방장 " + roomRow.modelData.host + "  ·  " + roomRow.modelData.members + "/" + roomRow.modelData.max_members + "명"
                                        color: "white"; font.pixelSize: 14; font.bold: true
                                    }
                                    Text { text: tab.optionsText(roomRow.modelData.options) + "  ·  " + tab.configText(roomRow.modelData.config); color: "#90a4ae"; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true }
                                }
                                Btn { text: "입장"; Layout.fillWidth: false; Layout.preferredWidth: 70; implicitHeight: 32; onClicked: app.joinRoom(roomRow.modelData.code) }
                            }
                        }
                    }
                    Text {
                        visible: !tab.lobby.rooms || tab.lobby.rooms.length === 0
                        text: tab.lobby.rooms ? "지금 들어갈 수 있는 열린 방이 없습니다." : "새로 고침을 누르면 지금 들어갈 수 있는 방이 보입니다."
                        color: "#90a4ae"; font.pixelSize: 13; wrapMode: Text.Wrap; Layout.fillWidth: true
                    }
                }
            }
        }

        // ------------------------------------------------------------ 방 안
        Card {
            visible: tab.inRoom
            spacing: 6
            RowLayout {
                Layout.fillWidth: true
                spacing: 14
                ColumnLayout {
                    spacing: 0
                    Text { text: "방 코드 (친구에게 알려 주세요)"; color: "#90a4ae"; font.pixelSize: 12 }
                    TextEdit {
                        text: tab.room ? tab.room.code : ""
                        readOnly: true
                        selectByMouse: true
                        color: "#ffe9a8"
                        font.pixelSize: 30
                        font.bold: true
                        font.family: "Consolas"
                    }
                }
                Item { Layout.fillWidth: true }
                Btn { text: "방 나가기"; Layout.fillWidth: false; Layout.preferredWidth: 120; onClicked: app.leaveRoom() }
            }
            Text {
                text: tab.room ? "방장 " + tab.room.host + "  ·  " + (tab.running ? "경기 계산 중" : "대기 중") : ""
                color: "#cfd8dc"; font.pixelSize: 14
            }
            Text { text: tab.room ? tab.optionsText(tab.room.options) : ""; color: "#90a4ae"; font.pixelSize: 13; wrapMode: Text.Wrap; Layout.fillWidth: true }
            Text { text: tab.room ? tab.configText(tab.room.config) : ""; color: "#90a4ae"; font.pixelSize: 13 }
        }

        Card {
            visible: tab.inRoom
            Text { text: "참가자"; color: "white"; font.pixelSize: 16; font.bold: true }
            Repeater {
                model: tab.room ? tab.room.members : []
                delegate: Text {
                    id: memberText
                    required property var modelData
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    font.pixelSize: 14
                    color: memberText.modelData.id === tab.lobby.me ? "#ffe9a8" : "white"
                    text: memberText.modelData.id + (tab.room && memberText.modelData.id === tab.room.host ? "  (방장)" : "")
                          + "  ·  대표 모델 " + (memberText.modelData.models.length ? memberText.modelData.models.join(", ") + "번 칸" : "없음")
                          + "  ·  " + (memberText.modelData.entries.length ? "출전 " + memberText.modelData.entries.join(", ") + "번 칸" : "구경")
                }
            }
        }

        Card {
            visible: tab.inRoom && !tab.running
            Text { text: "이 방에 낼 모델"; color: "white"; font.pixelSize: 16; font.bold: true }
            Text {
                text: tab.room ? "개인당 " + tab.room.options.models_per_player + "개까지. 서버에 올려 둔 대표 모델만 낼 수 있습니다. 같은 모델도 다른 칸에 두면 여러 번 낼 수 있습니다." : ""
                color: "#90a4ae"; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true
            }
            Repeater {
                model: tab.lobby.registeredSlots
                delegate: Toggle {
                    id: entryToggle
                    required property var modelData
                    text: entryToggle.modelData + "번 칸  ·  " + tab.slotName(entryToggle.modelData)
                    checked: tab.myEntries().indexOf(entryToggle.modelData) >= 0
                    onToggled: tab.toggleEntry(entryToggle.modelData)
                }
            }
            Text {
                visible: !tab.lobby.registeredSlots || tab.lobby.registeredSlots.length === 0
                text: "서버에 올린 대표 모델이 없어서 구경만 할 수 있습니다. '내 모델' 탭에서 올려 주세요."
                color: "#ffb74d"; font.pixelSize: 13; wrapMode: Text.Wrap; Layout.fillWidth: true
            }
        }

        // 방장: 경기 설정
        Loader {
            Layout.fillWidth: true
            active: tab.inRoom && tab.isHost && !tab.running
            sourceComponent: Card {
                id: cfgCard
                property int dur: tab.room.config.duration !== undefined ? tab.room.config.duration : tab.lobby.defaults.duration
                property int trk: tab.room.config.track_length !== undefined ? Math.round(tab.room.config.track_length) : tab.lobby.defaults.trackLength
                property string wth: tab.room.config.weather !== undefined ? tab.room.config.weather : tab.lobby.defaults.weather
                spacing: 8
                Text { text: "경기 설정 (방장)"; color: "white"; font.pixelSize: 16; font.bold: true }
                FormRow {
                    label: "날씨"
                    Select {
                        model: tab.lobby.weathers
                        textRole: "name"
                        currentIndex: tab.weatherIndex(cfgCard.wth)
                        onActivated: function (i) { cfgCard.wth = tab.lobby.weathers[i].id }
                    }
                }
                FormRow {
                    label: "제한 시간"
                    Stepper { value: cfgCard.dur; from: tab.lobby.limits.duration[0]; to: tab.lobby.limits.duration[1]; step: 5; unit: "초"; onMoved: function (v) { cfgCard.dur = v } }
                }
                FormRow {
                    label: "트랙 길이"
                    Stepper { value: cfgCard.trk; from: tab.lobby.limits.trackLength[0]; to: tab.lobby.limits.trackLength[1]; step: 10; unit: " m"; onMoved: function (v) { cfgCard.trk = v } }
                }
                Btn {
                    text: "설정 저장"
                    Layout.fillWidth: false
                    Layout.preferredWidth: 130
                    implicitHeight: 34
                    onClicked: app.setRoomConfig({ weather: cfgCard.wth, duration: cfgCard.dur, track_length: cfgCard.trk })
                }
            }
        }

        Btn {
            visible: tab.inRoom && tab.isHost
            primary: true
            text: tab.running ? "경기를 계산하는 중…" : "경기 시작"
            enabled: !tab.running
            onClicked: app.startMatch()
        }
        Text {
            visible: tab.inRoom && !tab.isHost && !tab.running
            text: "방장이 경기를 시작하기를 기다리고 있습니다."
            color: "#90a4ae"; font.pixelSize: 13
        }
        Text {
            visible: tab.running
            text: "경기를 계산하는 중입니다. 보통 5~15초 걸립니다."
            color: "#ffe9a8"; font.pixelSize: 14
        }

        // ------------------------------------------------------------ 경기 결과
        ResultCard {
            visible: tab.matchDone
            result: tab.matchDone ? tab.match.result : null
        }
        RowLayout {
            visible: tab.matchDone
            Layout.fillWidth: true
            spacing: 12
            Btn {
                primary: true
                Layout.fillWidth: false
                Layout.preferredWidth: 220
                enabled: !tab.lobby.downloading
                text: tab.lobby.downloading ? "리플레이 받는 중…"
                      : (tab.lobby.currentFiles && tab.lobby.currentFiles.hasReplay ? "경기 화면 열기" : "리플레이 받아서 보기")
                onClicked: app.watchReplay(tab.match.match_id)
            }
            Text {
                visible: tab.lobby.downloading && !!tab.lobby.replay
                text: tab.lobby.replay ? Math.round(tab.lobby.replay.received / 1024) + " / " + Math.round(tab.lobby.replay.total / 1024) + " KB" : ""
                color: "#cfd8dc"; font.pixelSize: 13
            }
        }
        Item { Layout.preferredHeight: 12 }
    }
}
