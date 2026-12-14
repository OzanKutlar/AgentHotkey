@echo off
setlocal
cd /d "%~dp0"
echo Starting AgentHotkey local daemon...
python -m agenthotkey serve %*
pause
