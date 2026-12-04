import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 로그인 화면과 로그인 후 화면. 값은 모두 app(AppController, controller.py)에서 온다.
ApplicationWindow {
    id: win
    visible: true
    width: 520
    height: 720
    minimumWidth: 420
    minimumHeight: 560
    title: "머신무스메"
    color: "#263238"

    property bool advancedOpen: false
    property bool initialFocusDone: false
    // 저장된(또는 런처가 넘긴) 서버 주소는 화면에 보이지 않는다(app.serverHidden). 다른 서버에 접속하려고 할 때만 입력란을 연다.
    property bool serverEditing: false
    readonly property bool serverShown: !app.serverHidden || serverEditing

    onClosing: app.shutdown()

    Component.onCompleted: {
        addressField.text = app.serverAddress
        idField.text = app.lastId
        fingerprintField.text = app.fingerprint
        fingerprintField.cursorPosition = 0         // 긴 지문이 끝부분이 아니라 처음부터 보이게
    }

    // 창이 처음 활성화될 때 입력란에 커서를 둔다 (만들어지는 순간에는 창이 아직 활성이 아니라 포커스가 남지 않는다).
    // 아이디가 저장돼 있으면 바로 비밀번호부터, 주소가 비어 있으면 주소부터.
    onActiveChanged: {
        if (active && !initialFocusDone) {
            initialFocusDone = true
            if (win.serverShown && addressField.text === "") addressField.forceActiveFocus()
            else if (idField.text === "") idField.forceActiveFocus()
            else passwordField.forceActiveFocus()
        }
    }

    function doLogin() {
        if (app.busy) return
        // 비밀번호 입력란은 접속을 시작하면 비운다 (화면에 남겨 두지 않는다). 검사에서 막히면 그대로 둔다.
        if (app.login(addressField.text, idField.text, passwordField.text, fingerprintField.text))
            passwordField.text = ""
    }

    // 로그인하면 창을 키우고, 로그아웃하면 원래 크기로 돌린다
    property bool wasOnline: false
    Connections {
        target: app
        function onChanged() {
            if (app.online === win.wasOnline) return
            win.wasOnline = app.online
            if (app.online) {
                win.serverEditing = false                       // 로그인했으면 입력한 주소는 저장됐고(가려서) 입력란은 비운다
                addressField.text = app.serverAddress
                win.width = 1020
                win.height = 800
                win.minimumWidth = 780
                win.minimumHeight = 600
            } else {
                win.minimumWidth = 420
                win.minimumHeight = 560
                win.width = 520
                win.height = 720
            }
        }
    }

    // ------------------------------------------------------------ 로그인 후
    LobbyPage {
        anchors.fill: parent
        visible: app.online
    }

    Flickable {
        anchors.fill: parent
        visible: !app.online
        contentWidth: width
        contentHeight: Math.max(height, page.implicitHeight + 80)
        interactive: contentHeight > height
        clip: true

        // ------------------------------------------------------------ 로그인 전
        ColumnLayout {
            id: page
            visible: !app.online
            width: Math.min(parent.width - 48, 440)
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.top: parent.top
            anchors.topMargin: 40
            spacing: 14

            Text {
                text: "머신무스메"
                color: "white"
                font.pixelSize: 34
                font.bold: true
                Layout.alignment: Qt.AlignHCenter
                Image {                         // 게임의 달리기 아이콘: 제목의 서식과 자리는 그대로이고, 아이콘은 제목 왼쪽에 얹는다(배치에 끼어들지 않는다)
                    objectName: "loginLogo"
                    visible: source.toString() !== ""
                    source: app.logoUrl
                    sourceSize.height: 192
                    height: 56
                    width: implicitHeight > 0 ? 56 * implicitWidth / implicitHeight : 0
                    anchors.right: parent.left
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                    mipmap: true
                }
            }
            Text {
                text: "서버에 로그인합니다"
                color: "#b0bec5"
                font.pixelSize: 15
                Layout.alignment: Qt.AlignHCenter
                Layout.bottomMargin: 10
            }

            Text { visible: win.serverShown; text: "서버 주소"; color: "#cfd8dc"; font.pixelSize: 14 }
            Field {
                id: addressField
                objectName: "addressField"
                visible: win.serverShown
                placeholderText: app.serverHidden ? "비워 두면 저장된 서버로 접속합니다" : "예: 203.0.113.5 또는 203.0.113.5:7979"
                enabled: !app.busy
                onAccepted: idField.forceActiveFocus()
            }
            ColumnLayout {                      // 서버 주소가 저장돼 있을 때: 주소는 보여 주지 않는다
                objectName: "serverHiddenBox"
                visible: !win.serverShown
                Layout.fillWidth: true
                spacing: 4
                Text { text: "서버"; color: "#cfd8dc"; font.pixelSize: 14 }
                Text { text: "저장된 서버로 접속합니다"; color: "#a5d6a7"; font.pixelSize: 15 }
                Text {
                    text: "▸ 다른 서버 주소 입력"
                    objectName: "serverChange"
                    color: "#78909c"
                    font.pixelSize: 13
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: { win.serverEditing = true; addressField.forceActiveFocus() }
                    }
                }
            }

            Text { text: "아이디"; color: "#cfd8dc"; font.pixelSize: 14 }
            Field {
                id: idField
                objectName: "idField"
                placeholderText: "영문 소문자, 숫자, _  (3~16자)"
                enabled: !app.busy
                onAccepted: passwordField.forceActiveFocus()
            }

            Text { text: "비밀번호"; color: "#cfd8dc"; font.pixelSize: 14 }
            Field {
                id: passwordField
                objectName: "passwordField"
                placeholderText: "8~64자"
                echoMode: TextInput.Password
                passwordCharacter: "•"
                enabled: !app.busy
                onAccepted: win.doLogin()
            }

            Btn {
                id: loginButton
                primary: true
                text: app.busy ? "접속 중…" : "로그인"
                enabled: !app.busy
                Layout.topMargin: 6
                onClicked: win.doLogin()
            }

            Text {
                text: "없는 아이디로 로그인하면 새 계정이 만들어집니다.\n비밀번호를 잊으면 복구할 방법이 없습니다."
                color: "#90a4ae"
                font.pixelSize: 13
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }

            Notice {
                text: app.message
                kind: app.messageKind
            }

            Text {
                text: (win.advancedOpen ? "▾ " : "▸ ") + "고급 (서버 인증서 지문)"
                color: "#78909c"
                font.pixelSize: 13
                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: win.advancedOpen = !win.advancedOpen }
            }
            ColumnLayout {
                visible: win.advancedOpen
                Layout.fillWidth: true
                spacing: 8
                Text {
                    text: (app.fingerprintHidden
                           ? "접속할 때마다 서버 인증서의 지문(SHA-256)이 저장된 값(화면에 보이지 않습니다)과 같은지 확인하고, 다르면 비밀번호를 보내지 않고 끊습니다. 비워 두면 저장된 지문을 씁니다. "
                           : "접속할 때마다 서버 인증서의 지문(SHA-256)이 여기 적힌 값과 같은지 확인하고, 다르면 비밀번호를 보내지 않고 끊습니다. ")
                          + "서버 관리자가 인증서를 새로 만들었을 때만, 믿을 수 있는 경로로 받은 새 지문으로 바꾸세요."
                    color: "#90a4ae"
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
                Field {
                    id: fingerprintField
                    font.family: "Consolas"
                    font.pixelSize: 12
                    enabled: !app.busy
                    placeholderText: app.fingerprintHidden ? "비워 두면 저장된 지문을 씁니다" : ""
                }
                Btn {
                    text: "기본 지문으로 되돌리기"
                    implicitHeight: 32
                    font.pixelSize: 13
                    enabled: !app.busy && fingerprintField.text !== app.defaultFingerprint
                    onClicked: fingerprintField.text = app.defaultFingerprint
                }
            }

            Text {
                visible: app.problems !== ""
                text: app.problems
                color: "#ffcc80"
                font.pixelSize: 12
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
        }

    }
}
