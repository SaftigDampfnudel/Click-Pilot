# Creates "ClickPilot" shortcuts (with icon) on the Desktop and in the Start Menu.
$ErrorActionPreference = "Stop"
$dir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$main = Join-Path $dir "main.py"
$icon = Join-Path $dir "assets\icon.ico"

$runner = Get-Command pyw.exe -ErrorAction SilentlyContinue
if (-not $runner) { $runner = Get-Command pythonw.exe -ErrorAction SilentlyContinue }
if (-not $runner) { Write-Host "pyw.exe / pythonw.exe not found. Is Python installed and in PATH?"; exit 1 }

$shell = New-Object -ComObject WScript.Shell
$targets = @(
  (Join-Path ([Environment]::GetFolderPath("Desktop")) "ClickPilot.lnk"),
  (Join-Path ([Environment]::GetFolderPath("Programs")) "ClickPilot.lnk")
)
foreach ($path in $targets) {
  $lnk = $shell.CreateShortcut($path)
  $lnk.TargetPath       = $runner.Source
  $lnk.Arguments        = '"' + $main + '"'
  $lnk.WorkingDirectory = $dir
  $lnk.IconLocation     = $icon
  $lnk.Description      = "ClickPilot Auto Clicker"
  $lnk.Save()
  Write-Host "Created $path"
}
