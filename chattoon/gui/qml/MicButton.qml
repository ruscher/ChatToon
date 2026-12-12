import QtQuick
import "."

// Microphone dictation button for a text field: click, speak, click again and
// the words land in the field (backend.dictation). ``target`` identifies the
// field; the page listens to textReady and fills it.
AppButton {
    id: control
    property string target
    readonly property bool mine: backend.dictation.state.target === target
    readonly property bool recording: mine && backend.dictation.state.state === "recording"
    readonly property bool transcribing: mine && backend.dictation.state.state === "transcribing"

    iconName: "mic"
    variant: recording ? "danger" : "secondary"
    enabled: backend.dictation.state.state === "idle" || mine
    opacity: transcribing ? 0.55 : 1
    tip: recording ? qsTr("Listening… click to stop and write it in the field")
         : transcribing ? qsTr("Transcribing…")
         : qsTr("Dictate by voice: click, speak, click again")
    Accessible.name: qsTr("Dictate by voice")
    onClicked: backend.dictation.toggle(target)

    // pulsing ring while recording, so it is obvious the microphone is open
    Rectangle {
        anchors.centerIn: parent
        width: parent.width + 6; height: parent.height + 6
        radius: Theme.radiusSmall + 3
        color: "transparent"
        border.width: 2
        border.color: Theme.danger
        visible: control.recording
        SequentialAnimation on opacity {
            running: control.recording
            loops: Animation.Infinite
            NumberAnimation { from: 1; to: 0.25; duration: 550 }
            NumberAnimation { from: 0.25; to: 1; duration: 550 }
        }
    }
}
