' ViralWatch - one-click launcher
' Starts the full runner (collect + panel + push + reports) silently if not
' running, then opens the panel in the default browser.
' IMPORTANT: Keep this file ASCII-only (VBScript reads ANSI on zh-CN Windows).
On Error Resume Next

Const ROOT = "D:\Appdata\WorkBuddy\WorkSpace\2026-12-02-22-27-19\viralwatch-linux"
Const PYW  = "D:\Python312\pythonw.exe"
Const URL  = "http://127.0.0.1:8946"

Set sh = CreateObject("WScript.Shell")

' Check whether port 8946 is LISTENING (TIME_WAIT does NOT count - it is a stale
' connection left by closed browsers and must not block a fresh start).
inUse = sh.Run("cmd /c netstat -ano -p tcp | findstr /C:"":8946"" | findstr /C:""LISTENING"" >nul", 0, True)

If inUse <> 0 Then
    ' Not listening - start the full runner silently.
    ' Use 'run' (collect + panel + push + reports), NOT 'serve' (panel only).
    sh.CurrentDirectory = ROOT
    sh.Run """" & PYW & """ viralwatch.py run", 0, False
    ' Wait up to 12 seconds for the port to start listening.
    For i = 1 To 12
        WScript.Sleep 1000
        inUse = sh.Run("cmd /c netstat -ano -p tcp | findstr /C:"":8946"" | findstr /C:""LISTENING"" >nul", 0, True)
        If inUse = 0 Then Exit For
    Next
End If

' Open the panel in the default browser.
sh.Run URL, 1, False
