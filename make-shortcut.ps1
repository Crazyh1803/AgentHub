# Puts an "Agent Hub" shortcut on your desktop that opens the hub in its own
# window, with no console. Run once: right-click > Run with PowerShell.
$root = $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) {
    Write-Host "No virtual environment in $root\.venv; see the README's Setup first."
    exit 1
}
$link = Join-Path ([Environment]::GetFolderPath("Desktop")) "Agent Hub.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = "-m app.desktop"
$shortcut.WorkingDirectory = $root
$shortcut.Description = "Agent Hub"
$icon = Join-Path $root "web\icons\agent-hub.ico"
if (Test-Path $icon) {
    $shortcut.IconLocation = "$icon,0"
}
$shortcut.Save()
Write-Host "Created $link"
