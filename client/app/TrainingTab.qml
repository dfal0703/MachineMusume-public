import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// 훈련장: 이 PC 안에서만 도는 개인방. 내 모델이 봇과 달리는 모습을 경기 화면(별도 창)으로 직접 보고, 판마다 결과를 여기서 본다.
// 계산은 별도 프로세스(client.training.gui_worker)가 하므로 이 화면은 멈추지 않는다.
ScrollView {
    id: tab
    objectName: "trainingTab"
    clip: true
    contentWidth: availableWidth

    readonly property var lobby: app.lobby
    readonly property var run: app.training
    readonly property bool busy: run.active === true

    property var selModels: []                  // 고른 내 모델 번호들 (최대 3)
    property var selBots: ["stander", "lurcher"]
    property string weather: "clear"
    property int duration: 30
    property int episodes: 3
    property bool forever: false
    property int iterations: 10
    property int exDuration: 8
    property string exModel: ""                 // 이어서 학습할 모델 번호 ("" 이면 새 모델로 시작)
    property bool codeOpen: false               // 예제 학습기 코드 보기가 열려 있는가

    // 번들이 있는(달릴 수 있는) 내 모델들
    property var runnable: {
        var out = [], L = lobby.localModels || []
        for (var i = 0; i < L.length; i++) if (L[i].hasBundle) out.push(L[i])
        return out
    }
    // 예제 학습기가 학습할 모델 고르기: 새 모델, 또는 번들이 있는 내 모델(이어서 학습)
    property var exChoices: {
        var out = [{ id: "", label: "새 모델로 시작" }]
        for (var i = 0; i < runnable.length; i++)
            out.push({ id: runnable[i].id, label: runnable[i].id + "  ·  " + runnable[i].name + "  ·  세대 " + runnable[i].generation + "  (이어서 학습)" })
        return out
    }
    function has(list, id) { return list.indexOf(id) >= 0 }
    function flip(list, id, on, max) {
        var a = list.filter(function (x) { return x !== id })
        if (on && a.length < max) a.push(id)
        return a
    }
    function indexOfId(list, id) {
        for (var i = 0; i < (list || []).length; i++) if (list[i].id === id) return i
        return 0
    }
    function nameOf(id) {
        var M = run.models || []
        for (var i = 0; i < M.length; i++) if (M[i].id === id) return M[i].name
        return id
    }
    function episodeText(e) {
        var parts = [], M = run.models || []
        for (var i = 0; i < M.length; i++) {
            var d = (e.distance && i < e.distance.length) ? e.distance[i] : 0
            parts.push(M[i].id + " " + d.toFixed(1) + " m" + ((e.finished && e.finished[i]) ? " 완주" : "") + "  (세대 " + (e.generations ? e.generations[M[i].id] : "?") + ")")
        }
        var r = e.rivals || []
        if (r.length > 0) {
            var B = []
            for (var j = 0; j < r.length; j++) B.push(r[j].toFixed(1))
            parts.push("봇 " + B.join(", ") + " m")
        }
        return e.n + "판   " + parts.join("   ·   ")
    }
    function stateText() {
        var s = run.state
        if (s === "starting") return "시작하는 중입니다…"
        if (s === "running") return run.mode === "example" ? (run.resume ? "이어서 학습하는 중입니다 (세대 " + run.resume.generation + "에서 시작)" : "예제 학습기가 학습하는 중입니다") : "달리는 중입니다"
        if (s === "finished") return "할 일을 마쳤습니다. 경기 화면을 닫거나 [끝내기]를 누르면 정리됩니다"
        if (s === "stopping") return "멈추는 중입니다 (지금 판까지만 마칩니다)…"
        if (s === "ended") return run.stopped ? "멈췄습니다" : "끝났습니다"
        if (s === "failed") return "실패했습니다"
        return ""
    }

    component Head: Text { color: "white"; font.pixelSize: 17; font.bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap }
    component Body: Text { color: "#cfd8dc"; font.pixelSize: 14; wrapMode: Text.Wrap; Layout.fillWidth: true }
    component Dim: Text { color: "#90a4ae"; font.pixelSize: 12; wrapMode: Text.Wrap; Layout.fillWidth: true }

    ColumnLayout {
        width: tab.availableWidth
        spacing: 14

        Text { text: "훈련장"; color: "white"; font.pixelSize: 20; font.bold: true }
        Body {
            text: "이 PC 안에서만 도는 개인방입니다 (서버를 쓰지 않습니다). 모델이 봇과 달리는 모습은 경기 화면 창에서 직접 볼 수 있습니다. "
                  + "한 판이 끝날 때마다 모델의 세대가 1 오르고 그 판이 훈련 데이터로 저장됩니다."
        }

        // ----- 내 모델 달리기 -----
        Card {
            Head { text: "내 모델 달리기" }
            Body { text: "달릴 모델을 고르세요 (최대 3개, 모델 파일이 있는 모델만 나옵니다):" }
            Repeater {
                model: tab.runnable
                delegate: Toggle {
                    required property var modelData
                    text: modelData.id + "  ·  " + modelData.name + "  ·  세대 " + modelData.generation
                    checked: tab.has(tab.selModels, modelData.id)
                    active: !tab.busy
                    onToggled: function (v) { tab.selModels = tab.flip(tab.selModels, modelData.id, v, 3) }
                }
            }
            Body {
                visible: tab.runnable.length === 0
                color: "#ffb74d"
                text: "달릴 수 있는 모델이 아직 없습니다. '모델 만들기' 탭에서 모델 파일(.mmb)을 가져오거나, 아래 예제 학습기로 모델을 하나 만들어 보세요."
            }
            Body { text: "함께 달릴 봇:" }
            Repeater {
                model: tab.lobby.bots
                delegate: Toggle {
                    required property var modelData
                    text: modelData.name + (modelData.description ? "  —  " + modelData.description : "")
                    checked: tab.has(tab.selBots, modelData.id)
                    active: !tab.busy
                    onToggled: function (v) { tab.selBots = tab.flip(tab.selBots, modelData.id, v, 31) }
                }
            }
            FormRow {
                label: "날씨"
                Select {
                    enabled: !tab.busy
                    model: tab.lobby.weathers
                    textRole: "name"
                    currentIndex: tab.indexOfId(tab.lobby.weathers, tab.weather)
                    onActivated: function (i) { tab.weather = tab.lobby.weathers[i].id }
                }
            }
            FormRow {
                label: "한 판의 제한 시간"
                Stepper { active: !tab.busy; value: tab.duration; from: tab.lobby.limits.duration[0]; to: tab.lobby.limits.duration[1]; step: 5; unit: "초"; onMoved: function (v) { tab.duration = v } }
            }
            FormRow {
                label: "몇 판"
                Stepper { active: !tab.busy && !tab.forever; value: tab.episodes; from: 1; to: 20; step: 1; unit: "판"; onMoved: function (v) { tab.episodes = v } }
                Toggle { text: "멈출 때까지 계속"; checked: tab.forever; active: !tab.busy; onToggled: function (v) { tab.forever = v } }
            }
            Btn {
                objectName: "playButton"
                text: "달리기 시작"
                primary: true
                Layout.fillWidth: false
                Layout.preferredWidth: 180
                enabled: !tab.busy && tab.selModels.length > 0
                onClicked: app.startTraining({ mode: "play", models: tab.selModels, bots: tab.selBots, weather: tab.weather, duration: tab.duration, episodes: tab.forever ? 0 : tab.episodes })
            }
            Dim { text: "판이 끝나면 그 판의 길이만큼 기다렸다가 다음 판을 시작합니다 (경기 화면이 판을 끝까지 보여 줄 수 있게)." }
        }

        // ----- 예제 학습기 -----
        Card {
            Head { text: "예제 학습기 돌려 보기" }
            Body {
                text: "새 모델을 하나 만들어 가장 단순한 언덕 오르기로 학습시키거나, 이미 학습한 내 모델을 골라 **이어서** 더 학습시킬 수 있습니다(세대도 이어집니다). 학습하는 모습은 경기 화면으로 봅니다. 훈련장과 학습의 흐름을 눈으로 보는 용도이고 잘 달리게 만드는 학습법은 아닙니다."
            }
            FormRow {
                label: "학습할 모델"
                Select {
                    objectName: "exampleModelSelect"
                    enabled: !tab.busy
                    model: tab.exChoices
                    textRole: "label"
                    currentIndex: tab.indexOfId(tab.exChoices, tab.exModel)
                    onActivated: function (i) { tab.exModel = tab.exChoices[i].id }
                }
            }
            Dim {
                visible: tab.exModel !== ""
                text: "이어서 학습: 저장된 가중치에서 시작하고, 판마다 오르는 세대도 그 모델의 세대에서 이어집니다. 새 모델은 만들지 않습니다."
            }
            FormRow {
                label: "학습 횟수"
                Stepper { active: !tab.busy; value: tab.iterations; from: 5; to: 50; step: 5; unit: "판"; onMoved: function (v) { tab.iterations = v } }
            }
            FormRow {
                label: "한 판의 제한 시간"
                Stepper { active: !tab.busy; value: tab.exDuration; from: tab.lobby.limits.duration[0]; to: tab.lobby.limits.duration[1]; step: 5; unit: "초"; onMoved: function (v) { tab.exDuration = v } }
            }
            Btn {
                objectName: "exampleButton"
                text: tab.exModel === "" ? "학습 시작" : "이어서 학습 시작"
                Layout.fillWidth: false
                Layout.preferredWidth: 180
                enabled: !tab.busy
                onClicked: app.startTraining({ mode: "example", model: tab.exModel, iterations: tab.iterations, duration: tab.exDuration })
            }
            Btn {
                objectName: "exampleCodeButton"
                text: tab.codeOpen ? "예제 학습기 코드 닫기" : "예제 학습기 코드 보기"
                Layout.fillWidth: false
                Layout.preferredWidth: 220
                onClicked: {
                    if (!tab.codeOpen) codeText.text = app.exampleSource()
                    tab.codeOpen = !tab.codeOpen
                }
            }
            ColumnLayout {
                id: codeBox
                objectName: "exampleCodeBox"
                visible: tab.codeOpen
                Layout.fillWidth: true
                spacing: 8
                Body { text: "예제 학습기 코드의 위치 (읽기용):" }
                CommandBox { objectName: "exampleCodePath"; command: app.exampleInfo.path }
                RowLayout {
                    spacing: 8
                    Btn {
                        text: "폴더 열기"
                        Layout.fillWidth: false
                        Layout.preferredWidth: 130
                        implicitHeight: 34
                        font.pixelSize: 13
                        onClicked: app.openExampleFolder()
                    }
                    Btn {
                        text: "코드 전체 복사"
                        Layout.fillWidth: false
                        Layout.preferredWidth: 150
                        implicitHeight: 34
                        font.pixelSize: 13
                        onClicked: app.copyText(codeText.text)
                    }
                }
                Dim {
                    text: app.exampleInfo.managed
                          ? "이 파일은 런처가 서버에서 받아 설치한 것이라 고쳐도 되돌려집니다. 고치려면 복사해서 다른 폴더(예: 문서)에 저장해 쓰세요. 실행은 '모델 만들기' 탭의 안내를 따릅니다."
                          : "저장소의 파일입니다."
                }
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 380
                    radius: 6
                    color: "#1b262c"
                    ScrollView {
                        anchors.fill: parent
                        anchors.margins: 6
                        clip: true
                        TextArea {
                            id: codeText
                            objectName: "exampleCodeText"
                            readOnly: true
                            selectByMouse: true
                            wrapMode: TextEdit.NoWrap
                            color: "#cfd8dc"
                            font.family: "Consolas"
                            font.pixelSize: 12
                            background: null
                        }
                    }
                }
            }
        }

        // ----- 지금 상황 -----
        Card {
            objectName: "statusCard"
            visible: tab.run.state !== "idle"
            Head { text: "지금 상황" }
            Text {
                objectName: "stateText"
                text: tab.stateText()
                color: tab.run.state === "failed" ? "#ff8a80" : "#81d4fa"
                font.pixelSize: 15
                font.bold: true
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
            Body { visible: tab.run.message !== ""; color: "#ff8a80"; text: tab.run.message }
            Body {
                visible: tab.run.learn !== null && tab.run.learn !== undefined
                text: tab.run.learn ? ("학습 " + tab.run.learn.iteration + " / " + tab.run.learn.total + "판   ·   이번 판 " + tab.run.learn.distance.toFixed(1)
                                        + " m   ·   지금까지 가장 먼 거리 " + tab.run.learn.best.toFixed(1) + " m") : ""
            }
            Body {
                visible: tab.run.result !== null && tab.run.result !== undefined
                color: "#a5d6a7"
                text: !tab.run.result ? ""
                      : tab.run.resume
                        ? ("모델 " + tab.run.result.id + " '" + tab.run.result.name + "' 을(를) 이어서 학습했습니다 (세대 " + tab.run.resume.generation + " → " + tab.run.result.generation
                           + "). 대표 모델 칸에 둔 모델이면 [서버에 등록하기]로 새 가중치를 올릴 수 있습니다.")
                        : ("새 모델 " + tab.run.result.id + " '" + tab.run.result.name + "' (세대 " + tab.run.result.generation + ")이 '내 모델'에 생겼습니다. 대표 모델 칸에 두면 서버에 등록할 수 있습니다.")
            }
            Repeater {
                model: tab.run.episodes
                delegate: Text {
                    required property var modelData
                    text: tab.episodeText(modelData)
                    color: "#cfd8dc"
                    font.pixelSize: 13
                    font.family: "Consolas"
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
            }
            Btn {
                objectName: "stopButton"
                visible: tab.busy
                enabled: tab.run.state !== "stopping"
                text: tab.run.state === "finished" ? "끝내기 (경기 화면 닫기)" : "멈추기"
                Layout.fillWidth: false
                Layout.preferredWidth: 220
                onClicked: app.stopTraining()
            }
            Dim { visible: tab.busy; text: "경기 화면은 따로 열린 창입니다. 창이 가려져 있으면 작업 표시줄에서 찾아 주세요." }
        }
        Item { implicitHeight: 4 }
    }
}
