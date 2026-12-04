import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 내 모델: 대표 모델 3칸(이 PC의 모델과 서버의 모델을 나란히)과 서버에 등록, 이 PC의 모델 목록.
ScrollView {
    id: tab
    clip: true
    contentWidth: availableWidth

    readonly property var lobby: app.lobby
    readonly property var batch: lobby.batch
    readonly property var upload: lobby.upload
    readonly property var fetch: lobby.fetch
    readonly property bool busy: lobby.uploading || lobby.fetching

    // 칸마다 고를 수 있는 이 PC의 모델들
    property var choices: {
        var a = [{ id: "", label: "(비움)" }]
        var L = lobby.localModels || []
        for (var i = 0; i < L.length; i++)
            a.push({ id: L[i].id, label: L[i].id + "  ·  " + L[i].name + "  ·  세대 " + L[i].generation + (L[i].hasBundle ? "" : "  ·  번들 없음") })
        return a
    }
    function indexOfModel(id) {
        for (var i = 0; i < choices.length; i++) if (choices[i].id === id) return i
        return 0
    }
    function when(sec) { return Qt.formatDateTime(new Date(sec * 1000), "MM-dd HH:mm") }
    function statusColor(st) {
        if (st === "synced") return "#66bb6a"
        if (st === "to_upload") return "#4fc3f7"
        if (st === "different" || st === "generation") return "#ffb74d"
        if (st === "no_bundle") return "#ff8a80"
        return "#90a4ae"
    }

    ColumnLayout {
        width: tab.availableWidth
        spacing: 14

        Text {
            text: "대표 모델  (사설방에서 겨루는 모델, 칸 1~3)"
            color: "white"
            font.pixelSize: 17
            font.bold: true
        }

        Repeater {
            model: tab.lobby.slotsView
            delegate: Card {
                id: slotCard
                required property var modelData
                spacing: 8

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    Text {
                        text: slotCard.modelData.slot + "번 칸"
                        color: "white"
                        font.pixelSize: 16
                        font.bold: true
                        Layout.preferredWidth: 60
                    }
                    Select {
                        model: tab.choices
                        textRole: "label"
                        enabled: !tab.busy
                        currentIndex: tab.indexOfModel(slotCard.modelData.local ? slotCard.modelData.local.id : "")
                        onActivated: function (i) {
                            var id = tab.choices[i].id
                            if (id === "") app.clearSlot(slotCard.modelData.slot)
                            else app.assignSlot(slotCard.modelData.slot, id)
                        }
                    }
                }
                RowLayout {
                    spacing: 8
                    Rectangle { width: 10; height: 10; radius: 5; color: tab.statusColor(slotCard.modelData.status) }
                    Text {
                        text: slotCard.modelData.label
                        color: "#cfd8dc"
                        font.pixelSize: 13
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                }
                RowLayout {
                    visible: !!slotCard.modelData.server
                    spacing: 12
                    Text {
                        text: slotCard.modelData.server
                              ? "서버: " + slotCard.modelData.server.name + "  ·  세대 " + slotCard.modelData.server.generation
                                + "  ·  " + tab.when(slotCard.modelData.server.uploadedAt) + " 올림"
                              : ""
                        color: "#90a4ae"
                        font.pixelSize: 13
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                    Btn {
                        objectName: "fetchSlotButton"
                        text: "이 PC로 불러오기"
                        Layout.fillWidth: false
                        Layout.preferredWidth: 130
                        implicitHeight: 30
                        font.pixelSize: 12
                        enabled: !tab.busy
                        onClicked: app.fetchFromServer(slotCard.modelData.slot)
                    }
                    Btn {
                        text: "서버에서 지우기"
                        Layout.fillWidth: false
                        Layout.preferredWidth: 130
                        implicitHeight: 30
                        font.pixelSize: 12
                        enabled: !tab.busy
                        onClicked: app.deleteServerSlot(slotCard.modelData.slot)
                    }
                }
            }
        }

        RowLayout {
            spacing: 10
            Btn {
                primary: true
                text: tab.lobby.uploading ? "올리는 중…" : "서버에 등록하기"
                enabled: !tab.busy
                onClicked: app.registerAll()
            }
            Btn {
                objectName: "fetchAllButton"
                text: tab.lobby.fetching ? "불러오는 중…" : "서버의 모델 모두 불러오기"
                enabled: !tab.busy && tab.lobby.registeredSlots.length > 0
                onClicked: app.fetchAllFromServer()
            }
        }
        Text {
            text: "칸에 둔 모델 중 서버와 다른 것만 올립니다. 올리기 전에 이 PC에서 서버와 같은 검사를 하고, 하나라도 문제가 있으면 아무것도 올리지 않습니다. "
                  + "서버에 올려 둔 대표 모델은 [이 PC로 불러오기]로 이 PC의 새 모델로 받을 수 있습니다 (이 PC에 같은 모델이 있으면 새로 만들지 않습니다)."
            color: "#90a4ae"
            font.pixelSize: 12
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }

        // 올리는 중, 올린 결과
        Card {
            visible: tab.batch !== null && tab.batch !== undefined
            fill: "#2f3d44"
            Text {
                text: tab.batch ? (tab.batch.state === "running" ? "올리는 중  (" + tab.batch.done + "/" + tab.batch.total + ")" : "올린 결과") : ""
                color: "white"
                font.pixelSize: 15
                font.bold: true
            }
            Rectangle {
                visible: tab.lobby.uploading
                Layout.fillWidth: true
                height: 8
                radius: 4
                color: "#2b383e"
                Rectangle {
                    height: parent.height
                    radius: 4
                    color: "#4fc3f7"
                    width: tab.upload && tab.upload.state === "sending" && tab.upload.chunks > 0 ? parent.width * tab.upload.sent / tab.upload.chunks
                           : (tab.upload && tab.upload.state === "checking" ? parent.width : 0)
                }
            }
            Text {
                visible: tab.lobby.uploading && tab.upload !== null
                text: tab.upload ? (tab.upload.state === "checking" ? tab.upload.slot + "번 칸: 서버가 모델을 검사하는 중…"
                                   : tab.upload.slot + "번 칸: 보내는 중  (" + tab.upload.sent + "/" + tab.upload.chunks + ")") : ""
                color: "#cfd8dc"
                font.pixelSize: 13
            }
            Repeater {
                model: tab.batch ? tab.batch.results : []
                delegate: Text {
                    required property var modelData
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    font.pixelSize: 13
                    color: modelData.ok ? "#66bb6a" : "#ff8a80"
                    text: modelData.slot + "번 칸: " + (modelData.ok ? (modelData.replaced ? "올렸습니다 (이전 모델을 덮어썼습니다)" : "올렸습니다")
                                                                     : "올리지 못했습니다  —  " + modelData.message)
                }
            }
            Btn {
                visible: tab.upload !== null && tab.lobby.uploading && (tab.upload.state === "begin" || tab.upload.state === "sending")
                text: "취소"
                Layout.fillWidth: false
                Layout.preferredWidth: 100
                implicitHeight: 32
                onClicked: app.cancelUpload()
            }
        }

        // 서버에서 불러오는 중, 불러온 결과
        Card {
            objectName: "fetchCard"
            visible: tab.fetch !== null && tab.fetch !== undefined
            fill: "#2f3d44"
            Text {
                text: tab.fetch ? (tab.fetch.state === "running" ? "서버에서 불러오는 중  (" + tab.fetch.done + "/" + tab.fetch.total + ")" : "서버에서 불러온 결과") : ""
                color: "white"
                font.pixelSize: 15
                font.bold: true
            }
            Rectangle {
                visible: tab.lobby.fetching
                Layout.fillWidth: true
                height: 8
                radius: 4
                color: "#2b383e"
                Rectangle {
                    height: parent.height
                    radius: 4
                    color: "#4fc3f7"
                    width: tab.fetch && tab.fetch.size > 0 ? parent.width * tab.fetch.received / tab.fetch.size : 0
                }
            }
            Text {
                visible: tab.lobby.fetching && tab.fetch !== null && tab.fetch.slot > 0
                text: tab.fetch ? tab.fetch.slot + "번 칸: 받는 중  (" + Math.round(tab.fetch.received / 1024) + " / " + Math.round(tab.fetch.size / 1024) + " KB)" : ""
                color: "#cfd8dc"
                font.pixelSize: 13
            }
            Repeater {
                model: tab.fetch ? tab.fetch.results : []
                delegate: Text {
                    required property var modelData
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    font.pixelSize: 13
                    color: modelData.ok ? "#66bb6a" : "#ff8a80"
                    text: modelData.ok ? modelData.message : modelData.slot + "번 칸: 불러오지 못했습니다  —  " + modelData.message
                }
            }
        }

        // 이 PC의 모델
        Text {
            text: "이 PC의 모델"
            color: "white"
            font.pixelSize: 17
            font.bold: true
            Layout.topMargin: 8
        }
        Repeater {
            model: tab.lobby.localModels
            delegate: Card {
                id: localCard
                required property var modelData
                padding: 12
                Text {
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    color: "white"
                    font.pixelSize: 14
                    text: localCard.modelData.id + "  ·  " + localCard.modelData.name + "  ·  세대 " + localCard.modelData.generation
                          + "  ·  " + (localCard.modelData.hasBundle ? "번들 있음" : "번들 없음")
                          + "  ·  훈련 데이터 " + localCard.modelData.episodes + "판"
                          + (localCard.modelData.slots.length > 0 ? "  ·  대표 " + localCard.modelData.slots.join(", ") + "번 칸" : "")
                }
            }
        }
        Text {
            visible: !tab.lobby.localModels || tab.lobby.localModels.length === 0
            text: "아직 모델이 없습니다. 학습 프로그램이 ModelStore().create(...)로 만들거나, 명령줄에서 python -m client.training import 모델.mmb 로 가져오세요."
            color: "#90a4ae"
            font.pixelSize: 13
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }
        Text {
            visible: tab.lobby.storeError !== undefined
            text: "이 PC의 모델 저장소를 읽지 못했습니다: " + tab.lobby.storeError
            color: "#ff8a80"
            font.pixelSize: 13
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }
        Item { Layout.preferredHeight: 12 }
    }
}
