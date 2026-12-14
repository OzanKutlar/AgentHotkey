; AgentHotkey Workflow Example (AutoHotkey v1.1)
; Demonstrates mixing static AHK clicks/sends with vision-powered Agent() steps.
; Press Ctrl+Alt+W to run the workflow; press Esc to cancel an in-flight Agent() call.
; Note: After running install_lib.bat, the #Include line below is optional.

#NoEnv
#SingleInstance Force
#Include %A_ScriptDir%\..\ahk\Agent.ahk

Agent_Config({approve: "ui", on_error: "msgbox", timeout_s: 120})

^!w::
    Click, 246, 110
    WinActivate, ahk_exe WhatsApp.exe
    WinWaitActive, ahk_exe WhatsApp.exe, , 3

    Agent("Press the family groupchat")
    Agent("Press the typing area")
    Send, We're out of milk{Enter}

    Agent("Open the chat with 'Oğuz Bey'")
    message := Agent("Reply with the latest message that Oğuz Bey replied with")

    if (message = "") {
        MsgBox, 48, AgentHotkey, Could not read a message from Oğuz Bey.
        return
    }

    WinActivate, ahk_exe Calendar.exe
    WinWaitActive, ahk_exe Calendar.exe, , 3
    ; Static coordinate for adding a calendar item
    Click, 1000, 1000
    Sleep, 200

    Agent("Please create the meeting relevant to the following message: " . message)
return

Esc::
    Agent_Cancel()
return
