; Automated unit tests for ahk/Agent.ahk (AutoHotkey v1.1 Unicode)
; Run: AutoHotkeyU64.exe tests\test_agent_lib.ahk
; Exit code 0 = all assertions passed, 1 = failure

#NoEnv
#SingleInstance Force
#NoTrayIcon
#Include %A_ScriptDir%\..\ahk\Agent.ahk

failures := []

AssertEq(actual, expected, label) {
    global failures
    if (actual != expected) {
        failures.Push(label . ": expected [" . expected . "] got [" . actual . "]")
    }
}

; 1. JSON encode/decode round-trip with Turkish UTF-8 characters, quotes, and newlines
payload := {prompt: "Open chat with 'Oğuz Bey'" . "`n" . "Say ""Merhaba Şırnak İĞÜÖÇ""", approved: Agent__Bool(true), count: 3, tags: ["a", "b"]}
encoded := Agent__JsonEncode(payload)
AssertEq(InStr(encoded, """approved"":true") > 0, true, "json bool literal true")
AssertEq(InStr(encoded, """count"":3") > 0, true, "json number literal")
decoded := Agent__JsonDecode(encoded)
AssertEq(decoded.prompt, payload.prompt, "json utf8 turkish roundtrip")
AssertEq(decoded.approved, 1, "json decode true")
AssertEq(decoded.count, 3, "json decode number")
AssertEq(decoded.tags[2], "b", "json decode array item")

; 2. Decode escaped \uXXXX unicode directly
sampleJson := "{""reply"":""O\u011fuz Bey: Yar\u0131n 15:00"",""ok"":true,""empty"":null}"
parsed := Agent__JsonDecode(sampleJson)
AssertEq(parsed.reply, "Oğuz Bey: Yarın 15:00", "json decode \uXXXX")
AssertEq(parsed.ok, 1, "json decode ok")
AssertEq(parsed.empty, "", "json decode null")

; 3. URL normalization & port extraction
AssertEq(Agent__NormalizeHttpUrl("ws://127.0.0.1:18765/"), "http://127.0.0.1:18765", "ws to http")
AssertEq(Agent__NormalizeHttpUrl("127.0.0.1:8765///"), "http://127.0.0.1:8765", "add scheme and strip slash")
AssertEq(Agent__ExtractPort("http://127.0.0.1:19999", 18765), 19999, "extract port")
AssertEq(Agent__ExtractPort("http://localhost", 18765), 18765, "default port")

; 4. Approve normalization
AssertEq(Agent__NormalizeApprove("ask"), "none", "ask -> none")
AssertEq(Agent__NormalizeApprove("ALL"), "all", "ALL -> all")
AssertEq(Agent__NormalizeApprove("ui"), "ui", "ui -> ui")

; 5. Config update and copy isolation
cfg := Agent_Config({approve: "all", timeout_s: 45})
AssertEq(cfg.approve, "all", "config update approve")
AssertEq(cfg.timeout_s, 45, "config update timeout")

for _, invalid in ["{", "[]junk", "{""ok"":", "[1,"] {
    rejected := false
    try {
        Agent__JsonDecode(invalid)
    } catch {
        rejected := true
    }
    AssertEq(rejected, true, "Reject incomplete or trailing JSON")
}

if (failures.Length() > 0) {
    msg := "AgentHotkey AHK tests FAILED (" . failures.Length() . "):`n"
    for _, f in failures
        msg .= " - " . f . "`n"
    FileAppend, %msg%, *
    MsgBox, 16, AgentHotkey Tests Failed, %msg%
    ExitApp, 1
}

FileAppend, AgentHotkey AHK self-tests passed!`n, *
ExitApp, 0
