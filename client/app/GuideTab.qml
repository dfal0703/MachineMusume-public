import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

// 모델 만들기: 학습 -> 포장 -> 가져오기 -> 등록. 이 PC의 실제 경로와 명령어를 보여 주고, 만든 모델 파일(.mmb)을 가져온다.
// 모델 파일은 창 어디에든 끌어다 놓아도 가져온다(LobbyPage 의 DropArea). 여기서는 [파일 고르기]도 된다.
ScrollView {
    id: tab
    objectName: "guideTab"
    clip: true
    contentWidth: availableWidth

    readonly property var guide: app.guide
    signal goModels()           // [내 모델 탭으로]
    signal goTraining()         // [훈련장 탭으로]
    signal imported()           // 파일 고르기로 가져왔을 때 (내 모델 탭으로 옮겨서 새 모델을 보여 준다)
    signal goRules()            // [코드 규칙 탭으로]

    component Head: Text { color: "white"; font.pixelSize: 17; font.bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap }
    component Body: Text { color: "#cfd8dc"; font.pixelSize: 14; wrapMode: Text.Wrap; Layout.fillWidth: true }
    component Dim: Text { color: "#90a4ae"; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true }

    FileDialog {
        id: picker
        title: "모델 파일(.mmb) 고르기"
        nameFilters: ["모델 번들 (*.mmb)", "모든 파일 (*)"]
        fileMode: FileDialog.OpenFiles
        onAccepted: {
            var a = []
            for (var i = 0; i < selectedFiles.length; i++) a.push(selectedFiles[i].toString())
            app.importModelFiles(a)
            tab.imported()
        }
    }

    ColumnLayout {
        width: tab.availableWidth
        spacing: 14

        Text { text: "모델 만들기"; color: "white"; font.pixelSize: 20; font.bold: true }
        Body {
            text: "내 모델은 신경망 가중치를 모델 파일(.mmb)로 포장한 것입니다. 학습 프로그램은 직접 만들고(Python), 만든 모델은 이 창에 끌어다 놓으면 가져옵니다. 아래 순서로 하면 됩니다."
        }

        // ----- 모델 파이썬 코드 작성 규칙 -----
        Card {
            objectName: "rulesCard"
            Head { text: "모델 파이썬 코드 작성 규칙" }
            Body {
                text: "모델은 관측 38개를 받아 행동 10개(관절 토크)를 내는 신경망입니다. 서버에 올라가는 것은 파이썬 코드가 아니라, 학습한 가중치를 포장한 모델 파일(.mmb)입니다. 꼭 지킬 것:"
            }
            Body {
                objectName: "rulesSummary"
                text: "•  관측 (38,) 를 받아 행동 (10,) 을 냅니다. 행동은 -1~1 이고, 마지막 층은 tanh 를 권합니다.\n"
                      + "•  신경망은 전연결층만 됩니다: 활성화 identity, tanh, relu, sigmoid. 층 16개, 한 층 1024개까지. 순환망과 합성곱은 안 됩니다.\n"
                      + "•  가중치 W 는 (출력, 입력) 모양, 첫 층의 입력은 38, 마지막 층의 출력은 10 입니다. NaN 이나 무한대가 있으면 안 됩니다.\n"
                      + "•  스텝당 연산량 1,000,000 이하만 대표 모델로 등록됩니다 (38→256→256→10 은 약 86만으로 통과, 38→300→300→10 은 약 115만으로 거부).\n"
                      + "•  환경은 보상을 주지 않습니다. 무엇을 좋게 볼지는 학습 프로그램이 정합니다.\n"
                      + "•  관측은 크기가 제각각이니 관측 정규화(obs_mean, obs_std)를 권합니다. 올리기 전에 번들 그대로 달려 보세요 (훈련장 탭 또는 python -m sdk check)."
            }
            Btn {
                objectName: "goRulesButton"
                text: "코드 규칙 탭에서 전문 읽기 (관측·행동 표, 한도, 오류, 완성된 예)"
                primary: true
                Layout.fillWidth: false
                Layout.preferredWidth: 430
                implicitHeight: 36
                font.pixelSize: 14
                onClicked: tab.goRules()
            }
        }

        // ----- 1 -----
        Card {
            Head { text: "1.  학습 (훈련장)" }
            Body {
                text: "훈련장은 이 PC 안에서만 도는 개인방입니다 (서버를 쓰지 않습니다). 학습 프로그램이 훈련장에서 관측 38개를 받아 행동 10개(관절 토크, -1~1)를 내면서 학습합니다. "
                      + "환경은 보상을 주지 않으므로 무엇을 좋게 볼지는 학습 프로그램이 정합니다."
            }
            Body {
                text: "'훈련장' 탭에서 내 모델을 봇과 달리게 하고 경기 화면으로 직접 볼 수 있습니다. 처음이라면 거기서 [예제 학습기 돌려 보기]로 흐름을 먼저 보세요. 같은 일을 명령줄로 하려면 (모델이 하나 만들어져 '내 모델'에 나타납니다):" }
            Btn {
                objectName: "goTrainingButton"
                text: "훈련장 탭으로"
                Layout.fillWidth: false
                Layout.preferredWidth: 160
                implicitHeight: 36
                font.pixelSize: 14
                onClicked: tab.goTraining()
            }
            CommandBox { objectName: "exampleCommand"; command: tab.guide.commands.example }
            Body { text: "명령은 프로그램 폴더에서 실행합니다:" }
            Text { text: tab.guide.appFolder; color: "#b2ebf2"; font.family: "Consolas"; font.pixelSize: 13; wrapMode: Text.WrapAnywhere; Layout.fillWidth: true }
            Btn {
                objectName: "commandWindowButton1"
                text: "이 폴더에서 명령 창 열기"
                Layout.fillWidth: false
                Layout.preferredWidth: 220
                implicitHeight: 36
                font.pixelSize: 14
                onClicked: app.openCommandWindow()
            }
            Body { text: "예제 학습기의 코드(읽기용)는 이 파일입니다. '훈련장' 탭에서 코드를 화면으로 볼 수도 있습니다:" }
            CommandBox { objectName: "exampleFilePath"; command: app.exampleInfo.path }
            Body {
                text: "학습 프로그램은 client.training 의 TrainingGround 를 씁니다 (자세한 규칙과 완성된 예: 위의 ‘모델 파이썬 코드 작성 규칙’). 학습하는 동안 판을 보려면 학습 프로그램에서 ground.show() 를 부르세요."
            }
            Dim {
                text: "모델 구조: 전연결층(활성화 tanh, relu, sigmoid, identity)만 됩니다. 순환망은 안 됩니다. 차원 1024, 층 16개까지, 대표 모델로 등록하려면 스텝당 연산량 1,000,000 이하."
            }
        }

        // ----- 2 -----
        Card {
            Head { text: "2.  포장 (모델 파일 만들기)" }
            Body {
                text: "학습한 가중치를 weights.npz 로 저장합니다. 이름은 W0, b0, W1, b1, ... 와 activations 입니다 (자세히: 위의 ‘모델 파이썬 코드 작성 규칙’). 그다음 모델 파일로 포장하고 서버와 같은 샌드박스에서 시험합니다:"
            }
            CommandBox { objectName: "packCommand"; command: tab.guide.commands.pack }
            CommandBox { objectName: "checkCommand"; command: tab.guide.commands.check }
            Body { text: "명령은 프로그램 폴더에서 실행합니다:" }
            Text { text: tab.guide.appFolder; color: "#b2ebf2"; font.family: "Consolas"; font.pixelSize: 13; wrapMode: Text.WrapAnywhere; Layout.fillWidth: true }
            Btn {
                objectName: "commandWindowButton"
                text: "이 폴더에서 명령 창 열기"
                Layout.fillWidth: false
                Layout.preferredWidth: 220
                implicitHeight: 36
                font.pixelSize: 14
                onClicked: app.openCommandWindow()
            }
        }

        // ----- 3 -----
        Card {
            Head { text: "3.  가져오기" }
            Body { text: "만든 모델 파일(.mmb)을 이 창에 끌어다 놓으세요. 창 어디에 놓아도 됩니다. 여러 개를 한꺼번에 놓아도 됩니다." }
            Rectangle {
                objectName: "dropHint"
                Layout.fillWidth: true
                implicitHeight: 84
                radius: 8
                color: "#263238"
                border.width: 2
                border.color: hintArea.containsMouse ? "#4fc3f7" : "#546e7a"
                Text {
                    anchors.centerIn: parent
                    horizontalAlignment: Text.AlignHCenter
                    text: "여기로 모델 파일(.mmb)을 끌어다 놓으세요\n또는 눌러서 파일 고르기"
                    color: "#cfd8dc"
                    font.pixelSize: 15
                }
                MouseArea {
                    id: hintArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: picker.open()
                }
            }
            RowLayout {
                spacing: 8
                Btn {
                    objectName: "pickButton"
                    text: "파일 고르기…"
                    primary: true
                    Layout.fillWidth: false
                    Layout.preferredWidth: 140
                    implicitHeight: 36
                    font.pixelSize: 14
                    onClicked: picker.open()
                }
                Btn {
                    objectName: "modelsFolderButton"
                    text: "모델 폴더 열기"
                    Layout.fillWidth: false
                    Layout.preferredWidth: 140
                    implicitHeight: 36
                    font.pixelSize: 14
                    onClicked: app.openModelsFolder()
                }
            }
            Dim { text: "모델은 이 PC의 모델 폴더에 저장됩니다: " + tab.guide.modelsFolder }
            Body { text: "명령줄로 가져오려면:" }
            CommandBox { objectName: "importCommand"; command: tab.guide.commands.import }
        }

        // ----- 4 -----
        Card {
            Head { text: "4.  등록하고 겨루기" }
            Body {
                text: "'내 모델' 탭에서 대표 모델 칸 1~3에 모델을 고르고 [서버에 등록하기]를 누릅니다. 그다음 '사설방'에서 그 모델로 겨룹니다. 서버에 올리기 전에 이 PC에서 서버와 같은 검사를 합니다."
            }
            Btn {
                objectName: "goModelsButton"
                text: "내 모델 탭으로"
                primary: true
                Layout.fillWidth: false
                Layout.preferredWidth: 160
                implicitHeight: 36
                font.pixelSize: 14
                onClicked: tab.goModels()
            }
        }
        Item { implicitHeight: 4 }
    }
}
