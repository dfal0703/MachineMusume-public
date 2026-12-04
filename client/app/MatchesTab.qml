import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 경기 기록: 내가 참가한 최근 경기(서버는 최근 10개, 20판, 1시간까지 둔다). 리플레이를 받아서 경기 화면으로 본다.
ScrollView {
    id: tab
    clip: true
    contentWidth: availableWidth

    readonly property var lobby: app.lobby
    function when(sec) { return Qt.formatDateTime(new Date(sec * 1000), "MM-dd HH:mm") }

    onVisibleChanged: if (visible) app.listMatches()

    ColumnLayout {
        width: tab.availableWidth
        spacing: 14

        RowLayout {
            Layout.fillWidth: true
            Text { text: "경기 기록"; color: "white"; font.pixelSize: 17; font.bold: true; Layout.fillWidth: true }
            Btn { text: "새로 고침"; Layout.fillWidth: false; Layout.preferredWidth: 110; implicitHeight: 34; onClicked: app.listMatches() }
        }
        Text {
            text: "서버는 경기 기록을 최근 20판, 1시간까지만 둡니다. 그 안의 경기는 다른 PC에서 한 것이나 다시 접속한 뒤에도 받아서 볼 수 있습니다."
            color: "#90a4ae"; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true
        }

        Repeater {
            model: tab.lobby.matches ? tab.lobby.matches : []
            delegate: Card {
                id: matchCard
                required property var modelData
                readonly property var files: tab.lobby.matchFiles[matchCard.modelData.match_id]
                readonly property bool downloadingThis: tab.lobby.downloading && !!tab.lobby.replay && tab.lobby.replay.match_id === matchCard.modelData.match_id
                padding: 14
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Text {
                            text: tab.when(matchCard.modelData.ended_at) + "  ·  1등 " + matchCard.modelData.winner
                            color: "white"; font.pixelSize: 15; font.bold: true
                        }
                        Text {
                            text: "참가 " + matchCard.modelData.users.join(", ") + "  ·  방 " + matchCard.modelData.room + "  ·  리플레이 " + Math.round(matchCard.modelData.replay_bytes / 1024) + " KB"
                            color: "#90a4ae"; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true
                        }
                    }
                    Btn {
                        Layout.fillWidth: false
                        Layout.preferredWidth: 190
                        enabled: !tab.lobby.downloading && !!matchCard.files
                        primary: !!matchCard.files && matchCard.files.hasReplay
                        text: matchCard.downloadingThis ? "받는 중… " + Math.round(100 * tab.lobby.replay.received / Math.max(1, tab.lobby.replay.total)) + "%"
                              : (matchCard.files && matchCard.files.hasReplay ? "경기 화면 열기" : "리플레이 받아서 보기")
                        onClicked: app.watchReplay(matchCard.modelData.match_id)
                    }
                }
            }
        }
        Text {
            visible: !tab.lobby.matches || tab.lobby.matches.length === 0
            text: tab.lobby.matches ? "참가한 경기가 아직 없습니다." : "새로 고침을 누르면 기록을 불러옵니다."
            color: "#90a4ae"; font.pixelSize: 13
        }
        Item { Layout.preferredHeight: 12 }
    }
}
