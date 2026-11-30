[CmdletBinding()]
param(
    [string]$ExecutablePath
)

$ErrorActionPreference = 'Stop'

$AppRoot = $PSScriptRoot
$DesktopPath = [Environment]::GetFolderPath([Environment+SpecialFolder]::DesktopDirectory)
$ShortcutPath = Join-Path $DesktopPath 'Harness代理启动.lnk'
$Arguments = ''

if ($PSBoundParameters.ContainsKey('ExecutablePath')) {
    if (-not $ExecutablePath -or -not (Test-Path -LiteralPath $ExecutablePath -PathType Leaf) -or
        [IO.Path]::GetExtension($ExecutablePath) -ne '.exe') {
        throw "ExecutablePath must point to an existing .exe file."
    }
} else {
    $DefaultExe = Join-Path $AppRoot 'dist\HarnessProxyLauncher\HarnessProxyLauncher.exe'
    if (Test-Path -LiteralPath $DefaultExe -PathType Leaf) {
        $ExecutablePath = $DefaultExe
    }
}

if ($ExecutablePath) {
    $Target = (Get-Item -LiteralPath $ExecutablePath).FullName
    $WorkingDirectory = Split-Path -Parent $Target
    $IconPath = $Target
} else {
    $Python = (Get-Command python.exe -CommandType Application).Source
    $Pythonw = Join-Path (Split-Path -Parent $Python) 'pythonw.exe'
    $Target = if (Test-Path -LiteralPath $Pythonw -PathType Leaf) { $Pythonw } else { $Python }
    $Arguments = '"' + (Join-Path $AppRoot 'main.py') + '"'
    $WorkingDirectory = $AppRoot
    $IconPath = Join-Path $AppRoot 'assets\icon.ico'
}

$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $Target
$Shortcut.Arguments = $Arguments
$Shortcut.WorkingDirectory = $WorkingDirectory
$Shortcut.IconLocation = "$IconPath,0"
$Shortcut.Description = '通过代理启动 Antigravity 和 Codex'
$Shortcut.Save()

Get-Item -LiteralPath $ShortcutPath | Select-Object -ExpandProperty FullName
