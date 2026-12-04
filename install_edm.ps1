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

# Register Chrome / Edge / Brave Native Messaging Host (auto-launches EDM like IDMMsgHost.exe)
$HostManifest = Join-Path $AppDir "com.emad.edm.json"
if (Test-Path $HostManifest) {
    $BrowserKeys = @(
        "HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.emad.edm",
        "HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.emad.edm",
        "HKCU:\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.emad.edm"
    )
    foreach ($BKey in $BrowserKeys) {
        New-Item -Path $BKey -Force | Out-Null
        Set-ItemProperty -Path $BKey -Name "(Default)" -Value $HostManifest
        Write-Output "Registered Native Messaging Host: $BKey -> $HostManifest"
    }
}
