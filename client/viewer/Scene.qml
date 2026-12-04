import QtQuick
import QtQuick.Controls
import QtQuick3D

// 경기 리플레이 장면. 값은 모두 player(Player, player.py)에서 온다.
// 좌표는 cm, Y 가 위다 (viewmath.py 참고).
Item {
    id: root
    width: 1280
    height: 720
    focus: true

    property var poses: player.positions
    property var rots: player.rotations

    Keys.onSpacePressed: player.toggle()
    Keys.onLeftPressed: player.step(-1)
    Keys.onRightPressed: player.step(1)

    View3D {
        id: view
        anchors.fill: parent

        environment: SceneEnvironment {
            clearColor: player.skyColor
            backgroundMode: SceneEnvironment.Color
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.Medium
            fog: Fog {
                enabled: true
                color: player.skyColor
                depthEnabled: true
                depthNear: player.fogNear
                depthFar: player.fogFar
            }
        }

        PerspectiveCamera {
            position: player.camPos
            eulerRotation: Qt.vector3d(player.camPitch, -90, 0)
            fieldOfView: 55
            clipNear: 20
            clipFar: 40000
        }

        DirectionalLight {
            eulerRotation: Qt.vector3d(-55, -60, 0)
            brightness: player.lightBrightness * 1.1
            ambientColor: Qt.rgba(0.35, 0.35, 0.38, 1)
            castsShadow: true
            shadowMapQuality: Light.ShadowMapQualityMedium
        }

        // 바닥
        Model {
            source: "#Rectangle"
            position: Qt.vector3d(player.groundCenterX, 0, 0)
            scale: Qt.vector3d(player.groundLength / 100, player.groundWidth / 100, 1)
            eulerRotation.x: -90
            materials: PrincipledMaterial { baseColor: player.groundColor; roughness: 0.95 }
        }

        // 라인 경계선, 출발선, 결승선, 장애물
        Repeater3D {
            model: player.statics
            Model {
                source: "#Cube"
                position: Qt.vector3d(modelData.x, modelData.y, modelData.z)
                scale: Qt.vector3d(modelData.sx, modelData.sy, modelData.sz)
                castsShadows: modelData.opacity >= 1.0      // 반투명한 벽은 그림자를 드리우지 않는다
                receivesShadows: modelData.opacity >= 1.0
                materials: PrincipledMaterial {
                    baseColor: modelData.color
                    roughness: 0.8
                    opacity: modelData.opacity
                    alphaMode: modelData.opacity < 1.0 ? PrincipledMaterial.Blend : PrincipledMaterial.Opaque
                }
            }
        }

        // 유닛: 몸체마다 노드 하나(위치와 회전은 리플레이), 그 안에 도형들
        Repeater3D {
            model: player.bodyCount
            Node {
                id: bodyNode
                property int unitIdx: Math.floor(index / player.bodiesPerUnit)
                property int bodyIdx: index % player.bodiesPerUnit
                property color base: player.unitColors[unitIdx]
                position: root.poses[index]
                rotation: root.rots[index]

                Repeater3D {
                    model: player.parts[bodyNode.bodyIdx]
                    Model {
                        source: modelData.src
                        position: Qt.vector3d(modelData.px, modelData.py, modelData.pz)
                        scale: Qt.vector3d(modelData.sx, modelData.sy, modelData.sz)
                        rotation: Qt.quaternion(modelData.rw, modelData.rx, modelData.ry, modelData.rz)
                        materials: PrincipledMaterial {
                            baseColor: modelData.role === "head" ? player.skinColor
                                     : modelData.role === "limb" ? Qt.lighter(bodyNode.base, 1.2)
                                     : modelData.role === "foot" ? Qt.darker(bodyNode.base, 2.2)
                                     : bodyNode.base
                            roughness: 0.55
                        }
                    }
                }
            }
        }
    }

    // ----- 화면 위 정보 -----

    Rectangle {
        id: infoBox
        anchors { left: parent.left; top: parent.top; margins: 14 }
        width: infoCol.implicitWidth + 24
        height: infoCol.implicitHeight + 16
        radius: 8
        color: "#99000000"
        Column {
            id: infoCol
            anchors.centerIn: parent
            spacing: 2
            Text { text: player.time.toFixed(1) + " / " + player.duration.toFixed(1) + " 초"; color: "white"; font.pixelSize: 20; font.bold: true }
            Text { text: "날씨: " + player.weatherLabel; color: "#dddddd"; font.pixelSize: 15 }
            Text { text: "트랙 " + Math.round(player.trackLength / 100) + " m"; color: "#dddddd"; font.pixelSize: 15 }
        }
    }

    Rectangle {
        anchors { right: parent.right; top: parent.top; margins: 14 }
        width: 290
        height: rankCol.implicitHeight + 16
        radius: 8
        color: "#99000000"
        Column {
            id: rankCol
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 8 }
            spacing: 3
            Repeater {
                model: player.hud
                Row {
                    spacing: 7
                    opacity: modelData.dim ? 0.5 : 1.0
                    Text { width: 18; text: modelData.rank; color: "white"; font.pixelSize: 15; horizontalAlignment: Text.AlignRight }
                    Rectangle { width: 14; height: 14; radius: 3; color: modelData.color; anchors.verticalCenter: parent.verticalCenter }
                    Text { width: 120; text: modelData.name; color: "white"; font.pixelSize: 15; elide: Text.ElideRight }
                    Text { text: modelData.text; color: "#ffe9a8"; font.pixelSize: 15 }
                }
            }
        }
    }

    Rectangle {
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom; margins: 14 }
        height: 52
        radius: 8
        color: "#99000000"
        Row {
            anchors { fill: parent; margins: 8 }
            spacing: 10
            // 버튼 크기는 스타일(Basic, Windows ...)에 맡기지 않고 고정한다 (스타일마다 기본 여백이 달라 줄이 넘칠 수 있다)
            Button {
                width: 92; height: parent.height; font.pixelSize: 13
                text: player.playing ? "일시정지" : "재생"
                onClicked: player.toggle()
            }
            Slider {
                width: parent.width - 330
                anchors.verticalCenter: parent.verticalCenter
                from: 0
                to: player.duration
                value: player.time
                onMoved: player.seek(value)
            }
            Button { width: 56; height: parent.height; font.pixelSize: 13; text: "0.5x"; highlighted: player.speed === 0.5; onClicked: player.setSpeed(0.5) }
            Button { width: 56; height: parent.height; font.pixelSize: 13; text: "1x"; highlighted: player.speed === 1.0; onClicked: player.setSpeed(1.0) }
            Button { width: 56; height: parent.height; font.pixelSize: 13; text: "2x"; highlighted: player.speed === 2.0; onClicked: player.setSpeed(2.0) }
        }
    }
}
