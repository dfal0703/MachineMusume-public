import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 코드 규칙: 모델 파이썬 코드 작성 규칙(client/training/model_code_rules.txt)을 절별로 읽는다.
// 왼쪽에서 절을 고르면 오른쪽에 그 절이 마크다운으로 그려진다. 글은 끌어서 고르고 복사할 수 있다. 완성된 예는 한 번에 복사한다.
Item {
    id: tab
    objectName: "rulesTab"

    readonly property var sections: app.rulesSections
    property int current: 0
    property bool copied: false

    Timer { id: copiedTimer; interval: 1800; onTriggered: tab.copied = false }

    RowLayout {
        anchors.fill: parent
        spacing: 14

        // ----- 왼쪽: 절 목록 -----
        ColumnLayout {
            Layout.preferredWidth: 250
            Layout.maximumWidth: 250
            Layout.fillHeight: true
            spacing: 8

            Text {
                text: "모델 파이썬 코드 작성 규칙"
                color: "white"
                font.pixelSize: 16
                font.bold: true
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
            ListView {
                id: list
                objectName: "rulesList"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 4
                model: tab.sections
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    required property int index
                    width: ListView.view.width
                    height: label.implicitHeight + 16
                    radius: 6
                    color: tab.current === row.index ? "#4fc3f7" : (hover.containsMouse ? "#546e7a" : "#37474f")
                    Text {
                        id: label
                        x: 8
                        y: 8
                        width: row.width - 16
                        text: row.modelData.title
                        wrapMode: Text.Wrap
                        color: tab.current === row.index ? "#102027" : "white"
                        font.pixelSize: 14
                        font.bold: tab.current === row.index
                    }
                    MouseArea {
                        id: hover
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: { tab.current = row.index; reader.contentY = 0 }
                    }
                }
            }
            Btn {
                objectName: "copyExampleButton"
                text: tab.copied ? "복사했습니다" : "완성된 예 코드 복사"
                primary: true
                implicitHeight: 38
                font.pixelSize: 14
                onClicked: {
                    app.copyText(app.rulesExample())
                    tab.copied = true
                    copiedTimer.restart()
                }
            }
            Btn {
                objectName: "rulesOpenFile"
                text: "파일로 열기"
                implicitHeight: 34
                font.pixelSize: 13
                onClicked: app.openRulesFile()
            }
        }

        // ----- 오른쪽: 선택한 절 -----
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: 8
            color: "#2b383e"

            Flickable {
                id: reader
                objectName: "rulesReader"
                anchors.fill: parent
                anchors.margins: 16
                clip: true
                contentWidth: width
                contentHeight: body.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar { }

                TextEdit {
                    id: body
                    objectName: "rulesBody"
                    width: reader.width - 14
                    readOnly: true
                    selectByMouse: true
                    textFormat: TextEdit.MarkdownText
                    wrapMode: TextEdit.Wrap
                    color: "#cfd8dc"
                    selectionColor: "#4fc3f7"
                    selectedTextColor: "#102027"
                    font.pixelSize: 14
                    text: tab.sections.length > tab.current ? tab.sections[tab.current].body : ""
                }
            }
        }
    }
}
