$ErrorActionPreference = "Stop"

$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonW = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $PythonW) {
    $PythonW = (Get-Command python.exe).Source
}
$ScriptPath = Join-Path $AppDir "edm.py"
$IconPath = Join-Path $AppDir "edm.ico"

$WshShell = New-Object -ComObject WScript.Shell

$DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "EDM.lnk"
$StartMenuShortcut = Join-Path ([Environment]::GetFolderPath("Programs")) "EDM.lnk"

foreach ($TargetLnk in @($DesktopShortcut, $StartMenuShortcut)) {
    $Shortcut = $WshShell.CreateShortcut($TargetLnk)
    $Shortcut.TargetPath = $PythonW
    $Shortcut.Arguments = "`"$ScriptPath`""
    $Shortcut.WorkingDirectory = $AppDir
    if (Test-Path $IconPath) {
        $Shortcut.IconLocation = $IconPath
    }
    $Shortcut.Description = "EDM - Emad Download Manager"
    $Shortcut.Save()
    Write-Output "Created shortcut: $TargetLnk"
}

# Register EDM to start in system tray on Windows boot
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$StartupCmd = "`"$PythonW`" `"$ScriptPath`" --tray"
Set-ItemProperty -Path $RunKey -Name "EDM" -Value $StartupCmd
Write-Output "Registered Windows Startup: $StartupCmd"
