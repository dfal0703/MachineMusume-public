import QtQuick

// 훈련 보기에서 첫 판이 오기 전에 보이는 화면. liveStatus 는 main.py 가 정한 문구다.
Rectangle {
    color: "#263238"
    Column {
        anchors.centerIn: parent
        spacing: 12
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: liveStatus
            color: "#cfd8dc"
            font.pixelSize: 24
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: "학습 프로그램이 한 판을 마치면 여기에 나옵니다. 재생 중에 끝난 판은 건너뛰고 가장 최근 판을 봅니다."
            color: "#78909c"
            font.pixelSize: 14
        }
    }
}
