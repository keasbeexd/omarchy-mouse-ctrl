import QtQuick
import Quickshell.Io

// Before Omarchy 4.6 there is no ShellIpc, so a plain IpcHandler answers.
// Same parameterless methods as IpcShell.qml.
Item {
  id: holder
  property var panel: null

  IpcHandler {
    target: holder.panel ? holder.panel.ipcTarget : ""
    function open(): void { holder.panel.open() }
    function close(): void { holder.panel.close() }
    function show(): void { holder.panel.open() }
    function hide(): void { holder.panel.close() }
    function toggle(): void { holder.panel.toggle() }
    function setup(): void { holder.panel.openSetup() }
  }
}
