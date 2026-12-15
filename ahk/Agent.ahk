; =============================================================================
; AgentHotkey - Vision-Enabled LLM Automation Library for AutoHotkey v1.1
; =============================================================================
; Place in %USERPROFILE%\Documents\AutoHotkey\Lib\Agent.ahk (via install_lib.bat)
; to call Agent("...") from ANY AHK v1.1 script without #Include, or use:
;   #Include path\to\Agent.ahk
;
; Public API:
;   reply := Agent(prompt, opts := "")
;   cfg   := Agent_Config(opts := "")
;   Agent_NewSession()
;   res   := Agent_LastResult()
;   Agent_Cancel()
;   info  := Agent_Health()
;   Agent_StopDaemon()
; =============================================================================

Agent(prompt, opts := "") {
    state := Agent__State()
    cfg := Agent__MergeConfig(state.config, opts)
    if (IsObject(opts) && opts.HasKey("llm_url") && !(opts.llm_url == state.config.llm_url) && !opts.HasKey("api_key"))
        cfg.api_key := ""
    if (state.busy)
        throw Exception("Another Agent call is active")
    state.busy := true
    state.cancel_requested := false
    state.request_id := ""
    state.active_url := Agent__NormalizeHttpUrl(cfg.daemon_url)
    state.finished := false
    state.failure_status := "error"
    try {
        return Agent__Run(prompt, cfg, state)
    } catch e {
        if (InStr(e.Message, "AgentHotkey Error: ") = 1)
            throw e
        return Agent__HandleError(cfg, state, e.Message, 0)
    } finally {
        if (!state.finished && state.request_id != "")
            Agent__NotifyCancel(state)
        Agent__ClearTrayTip(cfg)
        state.request_id := ""
        state.cancel_requested := false
        state.busy := false
    }
}

Agent__Run(prompt, cfg, state) {
    if (!RegExMatch(state.active_url, "i)^http://(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]{1,5}$") || !Agent__ExtractPort(state.active_url, 0))
        throw Exception("Expected a local daemon URL with a valid port")
    if (cfg.timeout_s < 1 || cfg.timeout_s > 3600)
        throw Exception("timeout_s must be 1..3600")
    promptStr := Trim("" . prompt)
    if (promptStr = "") {
        return Agent__HandleError(cfg, state, "Agent prompt must not be empty.", 0)
    }

    if (!Agent__EnsureDaemon(cfg, errMsg)) {
        return Agent__HandleError(cfg, state, errMsg, 0)
    }

    payload := {}
    payload["prompt"] := promptStr
    if (state.cancel_requested)
        throw Exception("Cancelled")
    VarSetCapacity(guid, 16, 0)
    VarSetCapacity(buffer, 78, 0)
    if (DllCall("ole32\CoCreateGuid", "Ptr", &guid) != 0 || !DllCall("ole32\StringFromGUID2", "Ptr", &guid, "Ptr", &buffer, "Int", 39))
        throw Exception("Could not allocate request ID")
    state.request_id := SubStr(StrGet(&buffer, "UTF-16"), 2, 36)
    payload["request_id"] := state.request_id
    payload["timeout_s"] := cfg.timeout_s + 0
    if (cfg.approve != "")
        payload["auto_approve"] := Agent__NormalizeApprove(cfg.approve)
    if (cfg.window != "") {
        payload["window_hint"] := cfg.window
    }
    if (cfg.session_id != "") {
        payload["session_id"] := cfg.session_id
    } else if (cfg.keep_session && state.session_id != "") {
        payload["session_id"] := state.session_id
    }
    if (cfg.llm_url != "") {
        payload["llm_base_url"] := Agent__NormalizeHttpUrl(cfg.llm_url)
    }
    if (cfg.model != "") {
        payload["llm_model"] := cfg.model
    }
    if (cfg.api_key != "") {
        payload["llm_api_key"] := cfg.api_key
    }

    Agent__SetTrayTip(cfg, "AgentHotkey: " . Agent__Shorten(promptStr, 48))
    try {
        started := A_TickCount
        url := Agent__NormalizeHttpUrl(cfg.daemon_url) . "/v1/agent"
        httpRes := Agent__HttpRequest("POST", url, Agent__JsonEncode(payload), cfg.timeout_s)
        if (!httpRes.ok) {
            Agent__ClearTrayTip(cfg)
            return Agent__HandleError(cfg, state, httpRes.error, httpRes.status)
        }

        data := Agent__JsonDecode(httpRes.body)
        if (!IsObject(data)) {
            Agent__ClearTrayTip(cfg)
            return Agent__HandleError(cfg, state, "Daemon returned invalid JSON response.", httpRes.status)
        }
        if (httpRes.status != 200 || data["ok"] != 1) {
            state.failure_status := data.HasKey("status") ? data.status : "error"
            errText := data.HasKey("error") ? data["error"] : ("HTTP " . httpRes.status)
            Agent__ClearTrayTip(cfg)
            return Agent__HandleError(cfg, state, errText, httpRes.status)
        }

        ; Bounded confirmation loop for gated high-risk actions
        maxConfirmations := 12
        Loop, %maxConfirmations% {
            if (data["status"] != "confirmation_required") {
                break
            }
            pending := data["pending_confirmation"]
            if (!IsObject(pending) || pending["confirmation_id"] = "") {
                break
            }

            approved := false
            rejReason := ""
            if (cfg.on_confirm = "reject") {
                approved := false
                rejReason := "Script configured with on_confirm=reject"
            } else {
                desc := pending.HasKey("description") ? pending["description"] : "Allow gated agent action?"
                MsgBox, 262436, AgentHotkey Confirmation, % "Allow agent action?`n`n" . desc
                IfMsgBox, Yes
                    approved := true
                else {
                    approved := false
                    rejReason := "User clicked No"
                }
            }

            if (state.cancel_requested)
                throw Exception("Cancelled")
            left := cfg.timeout_s - (A_TickCount - started) / 1000
            if (left <= 0)
                throw Exception("Agent deadline expired")
            confirmPayload := {}
            confirmPayload["request_id"] := state.request_id
            confirmPayload["session_id"] := data["session_id"]
            confirmPayload["confirmation_id"] := pending["confirmation_id"]
            confirmPayload["approved"] := Agent__Bool(approved)
            if (!approved && rejReason != "") {
                confirmPayload["rejection_reason"] := rejReason
            }

            confirmUrl := Agent__NormalizeHttpUrl(cfg.daemon_url) . "/v1/agent/confirm"
            httpRes := Agent__HttpRequest("POST", confirmUrl, Agent__JsonEncode(confirmPayload), left)
            if (!httpRes.ok) {
                Agent__ClearTrayTip(cfg)
                return Agent__HandleError(cfg, state, httpRes.error, httpRes.status)
            }
            data := Agent__JsonDecode(httpRes.body)
            if (!IsObject(data) || httpRes.status != 200 || data["ok"] != 1) {
                state.failure_status := (IsObject(data) && data.HasKey("status")) ? data.status : "error"
                errText := (IsObject(data) && data.HasKey("error")) ? data["error"] : ("HTTP " . httpRes.status)
                Agent__ClearTrayTip(cfg)
                return Agent__HandleError(cfg, state, errText, httpRes.status)
            }
        }

        Agent__ClearTrayTip(cfg)
        if (state.cancel_requested || data.status != "completed" || Trim(data.reply) = "")
            throw Exception("Agent did not complete or exceeded confirmation limit")
        state.finished := true
        if (cfg.keep_session && data.HasKey("session_id")) {
            state.session_id := data["session_id"]
        }
        reply := data.HasKey("reply") ? data["reply"] : ""
        res := {}
        res.ok := true
        res.status := data.HasKey("status") ? data["status"] : "completed"
        res.reply := reply
        res.error := ""
        res.session_id := data.HasKey("session_id") ? data["session_id"] : ""
        res.tool_calls := data.HasKey("tool_calls") ? data["tool_calls"] : []
        res.thinking := data.HasKey("thinking") ? data["thinking"] : ""
        res.http_status := httpRes.status
        state.last_result := res
        return reply
    } catch e {
        Agent__ClearTrayTip(cfg)
        throw e
    }
}

Agent_Config(opts := "") {
    state := Agent__State()
    if (IsObject(opts)) {
        if (opts.HasKey("llm_url") && !(opts.llm_url == state.config.llm_url) && !opts.HasKey("api_key"))
            state.config.api_key := ""
        for key, val in opts {
            state.config[key] := val
        }
    }
    copy := {}
    for key, val in state.config {
        copy[key] := val
    }
    return copy
}

Agent_NewSession() {
    state := Agent__State()
    state.session_id := ""
}

Agent_LastResult() {
    state := Agent__State()
    return state.last_result
}

Agent_Cancel() {
    state := Agent__State()
    if (!state.busy)
        return
    state.cancel_requested := true
    if (state.request_id != "")
        Agent__NotifyCancel(state)
}

Agent__NotifyCancel(state) {
    body := Agent__JsonEncode({request_id: state.request_id})
    return Agent__HttpRequest("POST", state.active_url . "/v1/agent/cancel", body, 2, true)
}

Agent_Health() {
    state := Agent__State()
    cfg := state.config
    url := Agent__NormalizeHttpUrl(cfg.daemon_url) . "/health"
    httpRes := Agent__HttpRequest("GET", url, "", 3)
    if (!httpRes.ok) {
        return {ok: false, error: httpRes.error, http_status: httpRes.status}
    }
    try {
        data := Agent__JsonDecode(httpRes.body)
    } catch e {
        return {ok: false, error: e.Message, http_status: httpRes.status}
    }
    if (httpRes.status != 200 || !IsObject(data) || data.ok != 1) {
        return {ok: false, error: "Invalid JSON from /health", http_status: httpRes.status}
    }
    return data
}

Agent_StopDaemon() {
    state := Agent__State()
    cfg := state.config
    url := Agent__NormalizeHttpUrl(cfg.daemon_url) . "/v1/shutdown"
    httpRes := Agent__HttpRequest("POST", url, "{}", 3)
    if (!httpRes.ok || httpRes.status != 200)
        return false
    try {
        info := Agent__JsonDecode(httpRes.body)
        return (info.ok = 1 && info.status = "shutting_down")
    } catch {
        return false
    }
}

; =============================================================================
; Internal State, Config, and Daemon Auto-Start
; =============================================================================

Agent__State() {
    static state := ""
    if (!IsObject(state)) {
        EnvGet, envPort, AGENTHOTKEY_PORT
        port := (envPort != "" && envPort > 0) ? envPort : 18765
        EnvGet, envLlmUrl, AGENTHOTKEY_LLM_URL
        EnvGet, envModel, AGENTHOTKEY_LLM_MODEL
        EnvGet, envApprove, AGENTHOTKEY_AUTO_APPROVE
        cfg := {}
        cfg.daemon_url := "http://127.0.0.1:" . port
        cfg.auto_start := true
        cfg.approve := envApprove
        cfg.on_confirm := "ask"
        cfg.on_error := "throw"
        cfg.keep_session := false
        cfg.timeout_s := 120
        cfg.show_tray_tip := true
        cfg.window := ""
        cfg.session_id := ""
        cfg.llm_url := envLlmUrl
        cfg.model := envModel
        cfg.api_key := ""
        cfg.repo_dir := Agent__DetectRepoDir()
        cfg.python_exe := "pythonw.exe"

        state := {}
        state.session_id := ""
        state.cancel_requested := false
        state.last_result := {ok: false, status: "idle", reply: "", error: "", session_id: "", tool_calls: [], thinking: "", http_status: 0}
        state.config := cfg
    }
    return state
}

Agent__MergeConfig(baseCfg, opts) {
    merged := {}
    for key, val in baseCfg {
        merged[key] := val
    }
    if (IsObject(opts)) {
        for key, val in opts {
            merged[key] := val
        }
    }
    return merged
}

Agent__DetectRepoDir() {
    SplitPath, A_LineFile, , libDir
    iniPath := libDir . "\AgentHotkey.ini"
    if (FileExist(iniPath)) {
        IniRead, iniRepo, %iniPath%, AgentHotkey, repo_dir, %A_Space%
        iniRepo := Trim(iniRepo)
        if (iniRepo != "" && FileExist(iniRepo . "\agenthotkey\daemon.py")) {
            return iniRepo
        }
    }
    SplitPath, libDir, , parentDir
    if (parentDir != "" && FileExist(parentDir . "\agenthotkey\daemon.py")) {
        return parentDir
    }
    return ""
}

Agent__EnsureDaemon(cfg, ByRef errOut) {
    errOut := ""
    healthUrl := Agent__NormalizeHttpUrl(cfg.daemon_url) . "/health"
    probe := Agent__HttpRequest("GET", healthUrl, "", 1.5)
    if (Agent__State().cancel_requested)
        throw Exception("Cancelled")
    if (probe.ok && probe.status = 200) {
        info := Agent__JsonDecode(probe.body)
        if (info.version != "0.2.0")
            throw Exception("Restart AgentHotkey with the matching updated daemon")
        return true
    }
    if (!cfg.auto_start) {
        errOut := "AgentHotkey daemon is not running at " . cfg.daemon_url . ". Start it with run_daemon.bat or enable auto_start."
        return false
    }
    repoDir := (cfg.repo_dir != "") ? cfg.repo_dir : Agent__DetectRepoDir()
    if (repoDir = "" || !FileExist(repoDir . "\agenthotkey\daemon.py")) {
        errOut := "AgentHotkey daemon is not running and repo_dir could not be located. Run install_lib.bat or set Agent_Config({repo_dir: ...})."
        return false
    }

    port := Agent__ExtractPort(cfg.daemon_url, 18765)
    pyExe := (cfg.python_exe != "") ? cfg.python_exe : "pythonw.exe"
    host := InStr(cfg.daemon_url, "[::1]") ? "::1" : "127.0.0.1"
    cmd := """" . pyExe . """ -m agenthotkey serve --host " . host . " --port " . port
    try {
        Run, %cmd%, %repoDir%, Hide
    } catch {
        fallbackCmd := "python.exe -m agenthotkey serve --host " . host . " --port " . port
        try {
            Run, %fallbackCmd%, %repoDir%, Hide
        } catch e {
            errOut := "Failed to launch AgentHotkey daemon via Python: " . e.Message
            return false
        }
    }

    ; Bounded poll for up to 10 seconds (40 x 250ms)
    Loop, 40 {
        Sleep, 250
        if (Agent__State().cancel_requested) {
            errOut := "Agent request cancelled while starting daemon."
            return false
        }
        check := Agent__HttpRequest("GET", healthUrl, "", 1.0)
        if (check.ok && check.status = 200) {
            info := Agent__JsonDecode(check.body)
            if (info.version = "0.2.0")
                return true
        }
    }
    errOut := "Timed out waiting for AgentHotkey daemon to start at " . cfg.daemon_url . ". An older daemon or another process may already be using port " . port . ". Stop it or run run_daemon.bat to inspect startup logs."
    return false
}

Agent__HandleError(cfg, state, errMsg, httpStatus) {
    if (state.request_id != "" && !state.finished) {
        Agent__NotifyCancel(state)
        state.request_id := ""
    }
    res := {}
    res.ok := false
    res.status := state.cancel_requested ? "cancelled" : state.failure_status
    res.reply := ""
    res.error := errMsg
    res.session_id := state.session_id
    res.tool_calls := []
    res.thinking := ""
    res.http_status := httpStatus
    state.last_result := res
    if (cfg.on_error = "return") {
        return ""
    }
    if (cfg.on_error = "msgbox") {
        MsgBox, 262160, AgentHotkey Error, % errMsg
        return ""
    }
    throw Exception("AgentHotkey Error: " . errMsg, -1)
}

Agent__NormalizeApprove(raw) {
    clean := Trim("" . raw)
    StringLower, clean, clean
    if (clean = "ask" || clean = "none") {
        return "none"
    }
    if (clean = "all") {
        return "all"
    }
    if (clean = "ui")
        return "ui"
    throw Exception("Invalid approval mode")
}

Agent__NormalizeHttpUrl(url) {
    clean := Trim("" . url)
    if (SubStr(clean, 1, 5) = "ws://") {
        clean := "http://" . SubStr(clean, 6)
    } else if (SubStr(clean, 1, 6) = "wss://") {
        clean := "https://" . SubStr(clean, 7)
    } else if (SubStr(clean, 1, 7) != "http://" && SubStr(clean, 1, 8) != "https://") {
        clean := "http://" . clean
    }
    Loop, 8 {
        if (SubStr(clean, 0) != "/") {
            break
        }
        clean := SubStr(clean, 1, StrLen(clean) - 1)
    }
    return clean
}

Agent__ExtractPort(url, defaultPort) {
    if (RegExMatch(url, ":([0-9]{1,5})(?:/|$)", m)) {
        port := m1 + 0
        if (port >= 1 && port <= 65535) {
            return port
        }
    }
    return defaultPort
}

Agent__Shorten(text, maxLen) {
    clean := RegExReplace(text, "\s+", " ")
    if (StrLen(clean) <= maxLen) {
        return clean
    }
    return SubStr(clean, 1, maxLen - 3) . "..."
}

Agent__SetTrayTip(cfg, tip) {
    if (!cfg.show_tray_tip) {
        return
    }
    try {
        Menu, Tray, Tip, %tip%
    }
}

Agent__ClearTrayTip(cfg) {
    if (!cfg.show_tray_tip) {
        return
    }
    try {
        Menu, Tray, Tip, %A_ScriptName%
    }
}

; =============================================================================
; Async WinHttp Client with Lossless UTF-8 Response Decoding
; =============================================================================

Agent__HttpRequest(method, url, bodyStr, timeoutS, control := false) {
    state := Agent__State()
    timeoutMs := Max(1000, Round(timeoutS * 1000))
    try {
        if (!RegExMatch(url, "i)^http://(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})/", match))
            throw Exception("Expected loopback daemon URL with explicit port")
        EnvGet, localDir, LOCALAPPDATA
        tokenFile := localDir . "\AgentHotkey\daemon-" . match1 . ".token"
        FileRead, token, %tokenFile%
        if (ErrorLevel || !RegExMatch(token, "^[a-f0-9]{64}$"))
            throw Exception("Daemon token unavailable")
        if (!control && state.cancel_requested)
            throw Exception("Cancelled")
        req := ComObjCreate("WinHttp.WinHttpRequest.5.1")
        req.SetTimeouts(5000, 5000, timeoutMs, timeoutMs)
        req.Open(method, url, true)
        req.SetProxy(1)
        req.Option(6) := false
        req.SetRequestHeader("Authorization", "Bearer " . token)
        if (method = "POST") {
            req.SetRequestHeader("Content-Type", "application/json; charset=utf-8")
            req.Send(bodyStr)
        } else {
            req.Send()
        }

        ; WinHttp WaitForResponse coerces timeout to integer seconds, so poll with 0 + Sleep
        startTick := A_TickCount
        maxPolls := Max(10, Ceil(timeoutMs / 50) + 10)
        done := false
        Loop, %maxPolls% {
            if (!control && state.cancel_requested) {
                try req.Abort()
                return {ok: false, status: 0, body: "", error: "Agent request cancelled."}
            }
            if (req.WaitForResponse(0)) {
                done := true
                break
            }
            elapsed := A_TickCount - startTick
            if (elapsed >= timeoutMs || elapsed < 0) {
                break
            }
            Sleep, 50
        }
        if (!done) {
            try req.Abort()
            return {ok: false, status: 0, body: "", error: "HTTP request timed out after " . timeoutS . "s."}
        }
        status := req.Status + 0
        respBody := Agent__DecodeUtf8Body(req)
        return {ok: true, status: status, body: respBody, error: ""}
    } catch e {
        return {ok: false, status: 0, body: "", error: "HTTP error: " . e.Message}
    }
}

Agent__DecodeUtf8Body(req) {
    try {
        rawBytes := req.ResponseBody
        if (IsObject(rawBytes) || rawBytes != "") {
            stream := ComObjCreate("ADODB.Stream")
            stream.Type := 1
            stream.Open()
            stream.Write(rawBytes)
            stream.Position := 0
            stream.Type := 2
            stream.Charset := "utf-8"
            text := stream.ReadText()
            stream.Close()
            return text
        }
    }
    return req.ResponseText
}

; =============================================================================
; Pure AutoHotkey v1.1 JSON Codec (UTF-8 / Unicode \uXXXX Safe)
; =============================================================================

Agent__True() {
    static t := {__agent_json_bool__: true}
    return t
}

Agent__False() {
    static f := {__agent_json_bool__: false}
    return f
}

Agent__Bool(val) {
    return val ? Agent__True() : Agent__False()
}

Agent__JsonEncode(val, depth := 0) {
    if (depth > 32) {
        throw Exception("JSON encoding exceeded maximum nesting depth.")
    }
    if (IsObject(val)) {
        if (val.HasKey("__agent_json_bool__")) {
            return val.__agent_json_bool__ ? "true" : "false"
        }
        if (Agent__IsArray(val)) {
            out := "["
            len := val.Length()
            Loop, %len% {
                if (A_Index > 1)
                    out .= ","
                out .= Agent__JsonEncode(val[A_Index], depth + 1)
            }
            return out . "]"
        }
        out := "{"
        first := true
        for key, item in val {
            if (!first)
                out .= ","
            first := false
            out .= Agent__JsonEncodeString("" . key) . ":" . Agent__JsonEncode(item, depth + 1)
        }
        return out . "}"
    }
    ; Pure numeric values have empty string capacity in AHK v1.1
    if (val != "" && [val].GetCapacity(1) = "") {
        return val
    }
    return Agent__JsonEncodeString("" . val)
}

Agent__IsArray(obj) {
    count := 0
    for key in obj {
        count += 1
        if (key != count) {
            return false
        }
    }
    return (count > 0 && count = obj.Length())
}

Agent__JsonEncodeString(str) {
    out := """"
    len := StrLen(str)
    Loop, %len% {
        ch := SubStr(str, A_Index, 1)
        code := Ord(ch)
        if (ch == """") {
            out .= "\"""
        } else if (ch == "\") {
            out .= "\\"
        } else if (code = 8) {
            out .= "\b"
        } else if (code = 12) {
            out .= "\f"
        } else if (code = 10) {
            out .= "\n"
        } else if (code = 13) {
            out .= "\r"
        } else if (code = 9) {
            out .= "\t"
        } else if (code < 32 || code > 126) {
            if (code > 0xFFFF) {
                adj := code - 0x10000
                high := 0xD800 + (adj >> 10)
                low := 0xDC00 + (adj & 0x3FF)
                out .= "\u" . Format("{:04x}", high) . "\u" . Format("{:04x}", low)
            } else {
                out .= "\u" . Format("{:04x}", code)
            }
        } else {
            out .= ch
        }
    }
    return out . """"
}

Agent__JsonDecode(text) {
    parser := {src: "" . text, pos: 1, len: StrLen(text)}
    Agent__JsonSkipWs(parser)
    if (parser.pos > parser.len) {
        throw Exception("Empty JSON")
    }
    value := Agent__JsonParseValue(parser, 0)
    Agent__JsonSkipWs(parser)
    if (parser.pos <= parser.len)
        throw Exception("Trailing JSON content")
    return value
}

Agent__JsonSkipWs(p) {
    maxSteps := p.len - p.pos + 1
    Loop, %maxSteps% {
        if (p.pos > p.len)
            break
        ch := SubStr(p.src, p.pos, 1)
        if (ch = " " || ch = "`t" || ch = "`n" || ch = "`r")
            p.pos += 1
        else
            break
    }
}

Agent__JsonParseValue(p, depth) {
    if (depth > 32) {
        throw Exception("JSON decoding exceeded maximum nesting depth.")
    }
    Agent__JsonSkipWs(p)
    if (p.pos > p.len) {
        throw Exception("Missing JSON value")
    }
    ch := SubStr(p.src, p.pos, 1)
    if (ch == "{")
        return Agent__JsonParseObject(p, depth + 1)
    if (ch == "[")
        return Agent__JsonParseArray(p, depth + 1)
    if (ch == """")
        return Agent__JsonParseString(p)
    if (SubStr(p.src, p.pos, 4) == "true") {
        p.pos += 4
        return 1
    }
    if (SubStr(p.src, p.pos, 5) == "false") {
        p.pos += 5
        return 0
    }
    if (SubStr(p.src, p.pos, 4) == "null") {
        p.pos += 4
        return ""
    }
    return Agent__JsonParseNumber(p)
}

Agent__JsonParseObject(p, depth) {
    obj := {}
    p.pos += 1
    Agent__JsonSkipWs(p)
    if (SubStr(p.src, p.pos, 1) == "}") {
        p.pos += 1
        return obj
    }
    maxKeys := 4096
    Loop, %maxKeys% {
        Agent__JsonSkipWs(p)
        if (p.pos > p.len)
            break
        key := Agent__JsonParseString(p)
        Agent__JsonSkipWs(p)
        if (SubStr(p.src, p.pos, 1) != ":")
            throw Exception("Expected ':' in JSON object at pos " . p.pos)
        p.pos += 1
        obj[key] := Agent__JsonParseValue(p, depth)
        Agent__JsonSkipWs(p)
        sep := SubStr(p.src, p.pos, 1)
        if (sep == "}") {
            p.pos += 1
            return obj
        }
        if (sep != ",")
            throw Exception("Expected ',' or '}' in JSON object at pos " . p.pos)
        p.pos += 1
    }
    throw Exception("Incomplete or oversized JSON object")
}

Agent__JsonParseArray(p, depth) {
    arr := []
    p.pos += 1
    Agent__JsonSkipWs(p)
    if (SubStr(p.src, p.pos, 1) == "]") {
        p.pos += 1
        return arr
    }
    maxItems := 16384
    Loop, %maxItems% {
        arr.Push(Agent__JsonParseValue(p, depth))
        Agent__JsonSkipWs(p)
        sep := SubStr(p.src, p.pos, 1)
        if (sep == "]") {
            p.pos += 1
            return arr
        }
        if (sep != ",")
            throw Exception("Expected ',' or ']' in JSON array at pos " . p.pos)
        p.pos += 1
    }
    throw Exception("Incomplete or oversized JSON array")
}

Agent__JsonParseString(p) {
    if (SubStr(p.src, p.pos, 1) != """")
        throw Exception("Expected opening quote at pos " . p.pos)
    p.pos += 1
    out := ""
    maxChars := p.len - p.pos + 2
    Loop, %maxChars% {
        if (p.pos > p.len)
            throw Exception("Unterminated JSON string.")
        ch := SubStr(p.src, p.pos, 1)
        p.pos += 1
        if (ch == """")
            return out
        if (ch == "\") {
            if (p.pos > p.len)
                throw Exception("Unterminated escape in JSON string.")
            esc := SubStr(p.src, p.pos, 1)
            p.pos += 1
            if (esc == """" || esc == "\" || esc == "/")
                out .= esc
            else if (esc == "b")
                out .= Chr(8)
            else if (esc == "f")
                out .= Chr(12)
            else if (esc == "n")
                out .= "`n"
            else if (esc == "r")
                out .= "`r"
            else if (esc == "t")
                out .= "`t"
            else if (esc == "u") {
                hexStr := SubStr(p.src, p.pos, 4)
                if (!RegExMatch(hexStr, "^[0-9A-Fa-f]{4}$"))
                    throw Exception("Invalid Unicode escape")
                p.pos += 4
                code := Agent__HexToInt(hexStr)
                if (code >= 0xD800 && code <= 0xDBFF && SubStr(p.src, p.pos, 2) == "\u") {
                    lowHex := SubStr(p.src, p.pos + 2, 4)
                    if (RegExMatch(lowHex, "^[0-9A-Fa-f]{4}$")) {
                        lowCode := Agent__HexToInt(lowHex)
                        if (lowCode >= 0xDC00 && lowCode <= 0xDFFF) {
                            p.pos += 6
                            code := 0x10000 + ((code - 0xD800) << 10) + (lowCode - 0xDC00)
                        }
                    }
                }
                out .= Chr(code)
            } else {
                throw Exception("Invalid JSON escape")
            }
        } else {
            if (Ord(ch) < 32)
                throw Exception("Invalid JSON control character")
            out .= ch
        }
    }
    throw Exception("Unterminated string")
}

Agent__HexToInt(hexStr) {
    val := 0
    Loop, 4 {
        c := Ord(SubStr(hexStr, A_Index, 1))
        if (c >= 48 && c <= 57)
            d := c - 48
        else if (c >= 65 && c <= 70)
            d := c - 55
        else if (c >= 97 && c <= 102)
            d := c - 87
        else
            throw Exception("Invalid Unicode escape")
        val := val * 16 + d
    }
    return val
}

Agent__JsonParseNumber(p) {
    if (RegExMatch(SubStr(p.src, p.pos), "^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", m)) {
        p.pos += StrLen(m)
        return m + 0
    }
    throw Exception("Unexpected token in JSON at pos " . p.pos)
}
