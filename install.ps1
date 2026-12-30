# Creates the virtual environment if needed, and the Golos shortcuts (desktop and Start menu).
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    py -3 -m venv (Join-Path $root '.venv')
    & $python -m pip install -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE) { throw 'pip install failed' }
}
# Makes "python -m golos" work from any folder, which start with Windows relies on.
[IO.File]::WriteAllText((Join-Path $root '.venv\Lib\site-packages\golos.pth'), $root)
$icon = Join-Path $root 'golos.ico'
& $python -m golos.ui.make_icon $icon
if ($LASTEXITCODE) { throw 'icon failed' }

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs')) {
    $link = $shell.CreateShortcut((Join-Path $folder 'Golos.lnk'))
    $link.TargetPath = Join-Path $root '.venv\Scripts\pythonw.exe'
    $link.Arguments = '-m golos'
    $link.WorkingDirectory = $root
    $link.IconLocation = $icon
    $link.Save()
    "shortcut: $($link.FullName)"
}
