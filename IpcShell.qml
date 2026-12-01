import QtQuick
import qs.Commons

// Omarchy 4.6 and later: ShellIpc enables only the first live copy of the
// widget for a target, so the other bars' copies stay quiet. Parameterless
// only: opening the panel or its setup changes nothing. The panel is held
// here rather than on the handler, since a property of its own would add a
// change signal, which Quickshell warns about on an IPC handler.
Item {
  id: holder
  property var panel: null

  ShellIpc {
    target: holder.panel ? holder.panel.ipcTarget : ""
    function open(): void { holder.panel.open() }
    function close(): void { holder.panel.close() }
    function show(): void { holder.panel.open() }
    function hide(): void { holder.panel.close() }
    function toggle(): void { holder.panel.toggle() }
    function setup(): void { holder.panel.openSetup() }
  }
}
