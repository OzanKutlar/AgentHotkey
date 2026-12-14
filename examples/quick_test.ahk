; AgentHotkey Quick Smoke Test (AutoHotkey v1.1)
; Press Ctrl+Alt+T to test Agent() on the currently active window.
; Press Esc to cancel an in-flight request.
; Note: After running install_lib.bat, the #Include line below is optional.

#NoEnv
#SingleInstance Force
#Include %A_ScriptDir%\..\ahk\Agent.ahk

Agent_Config({approve: "ui", on_error: "msgbox"})

^!t::
    appName := Agent("What application window is currently open? Reply with only the application name.")
    if (appName != "") {
        MsgBox, 64, AgentHotkey Quick Test, % "Agent replied:`n`n" . appName
    }
return

^!h::
    info := Agent_Health()
    if (info.ok) {
        MsgBox, 64, AgentHotkey Health, % "Daemon OK (v" . info.version . ")`nLLM: " . info.llm_base_url . "`nModel: " . info.llm_model
    } else {
        MsgBox, 48, AgentHotkey Health, % "Daemon unreachable: " . info.error
    }
return

Esc::
    Agent_Cancel()
return
