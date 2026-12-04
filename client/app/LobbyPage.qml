import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 로그인한 뒤의 화면: 위에 계정과 연결 상태, 탭(내 모델, 사설방, 경기 기록, 훈련장, 랭킹, 모델 만들기, 코드 규칙), 알림.
Item {
    id: page
    objectName: "lobbyPage"
    property int tab: 0

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 20
        spacing: 12

        // ----- 머리: 계정, 연결 상태, 로그아웃 -----
        RowLayout {
            Layout.fillWidth: true
            spacing: 16
            Text { text: "머신무스메"; color: "white"; font.pixelSize: 26; font.bold: true }
            Image {                     // 제목 옆(오른쪽)에 머신무스메 달리기 아이콘: 제목은 원래 자리에 그대로 있다
                objectName: "lobbyLogo"
                visible: source.toString() !== ""
                source: app.logoUrl
                sourceSize.height: 120
                Layout.preferredHeight: 40
                Layout.preferredWidth: implicitHeight > 0 ? 40 * implicitWidth / implicitHeight : 0
                fillMode: Image.PreserveAspectFit
                smooth: true
                mipmap: true
            }
            Item { Layout.fillWidth: true }
            ColumnLayout {
                spacing: 2
                Text { text: app.userId; color: "white"; font.pixelSize: 16; font.bold: true; Layout.alignment: Qt.AlignRight }
                RowLayout {
                    spacing: 6
                    Layout.alignment: Qt.AlignRight
                    Rectangle { width: 9; height: 9; radius: 5; color: app.state === "online" ? "#66bb6a" : "#ffb74d" }
                    Text {
                        color: "#cfd8dc"
                        font.pixelSize: 12
                        text: app.state === "online"
                              ? (app.latencyMs >= 0 ? "연결됨  ·  지연 " + app.latencyMs + " ms" : "연결됨")
                              : (app.retryRemaining > 0 ? "연결이 끊겼습니다  ·  " + app.retryRemaining + "초 뒤 다시 접속합니다" : "다시 접속하는 중…")
                    }
                }
            }
            Btn { text: "로그아웃"; Layout.fillWidth: false; Layout.preferredWidth: 100; implicitHeight: 36; onClicked: app.logout() }
        }

        // ----- 탭 -----
        RowLayout {
            Layout.fillWidth: true
            spacing: 6
            Repeater {
                model: ["내 모델", "사설방", "경기 기록", "훈련장", "랭킹", "모델 만들기", "코드 규칙"]
                delegate: Rectangle {
                    id: tabButton
                    required property string modelData
                    required property int index
                    Layout.preferredWidth: 98                  // 탭 일곱 개가 최소 창 너비(780)에 들어가도록
                    implicitHeight: 38
                    radius: 6
                    color: page.tab === tabButton.index ? "#4fc3f7" : (hover.containsMouse ? "#546e7a" : "#37474f")
                    Text {
                        objectName: "tabLabel" + tabButton.index
                        anchors.centerIn: parent
                        text: tabButton.modelData
                        color: page.tab === tabButton.index ? "#102027" : "white"
                        font.pixelSize: 14
                        font.bold: page.tab === tabButton.index
                    }
                    MouseArea {
                        id: hover
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: page.tab = tabButton.index
                    }
                }
            }
            Item { Layout.fillWidth: true }
        }

        // ----- 알림 (연결이 끊겼을 때의 이유, 로비의 안내와 오류) -----
        Notice {
            text: app.message
            kind: app.messageKind
            dismissible: true
            onDismissed: app.clearMessage()
        }
        Notice {
            text: app.lobby.notice ? app.lobby.notice.text : ""
            kind: app.lobby.notice ? app.lobby.notice.kind : ""
            seq: app.lobby.notice ? app.lobby.notice.seq : 0
            dismissible: true
            onDismissed: app.clearNotice()
        }

        // ----- 탭 내용 -----
        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: page.tab
            ModelsTab {}
            RoomTab {}
            MatchesTab {}
            TrainingTab {}
            RankingTab {}
            GuideTab {
                onGoModels: page.tab = 0
                onGoTraining: page.tab = 3
                onGoRules: page.tab = 6
                onImported: page.tab = 0
            }
            RulesTab {}
        }
    }

    // 모델 파일(.mmb)을 창 어디에든 끌어다 놓으면 가져온다. 가져온 모델이 보이도록 '내 모델' 탭으로 옮긴다 (결과 알림은 위의 알림 상자).
    DropArea {
        id: dropZone
        objectName: "modelDropArea"
        anchors.fill: parent
        onEntered: function(drag) { drag.accepted = drag.hasUrls }
        onDropped: function(drop) {
            var a = []
            for (var i = 0; i < drop.urls.length; i++) a.push(drop.urls[i].toString())
            drop.accept()
            if (a.length > 0) {
                app.importModelFiles(a)
                page.tab = 0
            }
        }
        Rectangle {
            objectName: "dropOverlay"
            anchors.fill: parent
            visible: dropZone.containsDrag
            color: "#e6102027"
            border.width: 3
            border.color: "#4fc3f7"
            radius: 8
            Text {
                anchors.centerIn: parent
                horizontalAlignment: Text.AlignHCenter
                text: "놓으면 모델로 가져옵니다
(모델 파일 .mmb)"
                color: "white"
                font.pixelSize: 26
                font.bold: true
            }
        }
    }
}
