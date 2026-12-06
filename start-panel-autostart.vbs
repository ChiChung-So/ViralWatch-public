' ViralWatch autostart (silent, no console window)
' Triggered at logon. Starts full runner (collect + panel + push + reports).
' IMPORTANT: Keep this file ASCII-only. VBScript reads ANSI on zh-CN Windows;
' non-ASCII chars break string literals (error 800A0409).
On Error Resume Next

Const LOG = "D:\Appdata\WorkBuddy\WorkSpace\2026-12-02-22-27-19\viralwatch-linux\logs\autostart.log"
Const ROOT = "D:\Appdata\WorkBuddy\WorkSpace\2026-12-02-22-27-19\viralwatch-linux"
Const PYW = "D:\Python312\pythonw.exe"

Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

If Not fso.FolderExists(fso.GetParentFolderName(LOG)) Then
    fso.CreateFolder fso.GetParentFolderName(LOG)
End If
Set f = fso.OpenTextFile(LOG, 8, True)
f.WriteLine "=== " & Now & " autostart triggered ==="

' If 8946 is LISTENING, something is already running - skip.
' TIME_WAIT (stale closed connections) does NOT count.
inUse = sh.Run("cmd /c netstat -ano -p tcp | findstr /C:"":8946"" | findstr /C:""LISTENING"" >nul", 0, True)
If inUse = 0 Then
    f.WriteLine "  port 8946 LISTENING, skip (already running)"
    f.Close
    WScript.Quit
End If
f.WriteLine "  port 8946 not listening, starting full runner (collect + panel + push)"

' CMD_RUN starts the collector, the panel, feishu push and scheduled reports.
' Do NOT use 'serve' here - that only opens the read-only panel.
sh.CurrentDirectory = ROOT
rc = sh.Run("""" & PYW & """ viralwatch.py run", 0, False)
f.WriteLine "  start command issued (run), Run rc=" & rc & " (0=ok)"
f.Close
