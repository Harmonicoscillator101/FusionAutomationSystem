param(
    [string]$Python = (Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe')
)

$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $Repo
try {
    & $Python -m pip install -r requirements.txt -r desktop/requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Desktop build dependencies could not be installed.' }

    $BuildArgs = @(
        '--noconfirm', '--clean', '--onefile', '--windowed', '--noupx',
        '--name', 'FAS', '--paths', $Repo, '--specpath', 'build',
        '--workpath', 'build/pyinstaller', '--distpath', 'dist',
        '--icon', "${Repo}\web\static\fas.ico",
        '--add-data', "${Repo}\web:web", '--collect-data', 'webview', 'desktop/launcher.py'
    )
    $RuntimeCertificate = & $Python -c "from pathlib import Path; import ssl; print(Path(ssl.__file__).with_name('codex-rejected-cas.pem'))"
    if ($LASTEXITCODE -ne 0) { throw 'Could not locate Python TLS runtime data.' }
    if (Test-Path -LiteralPath $RuntimeCertificate -PathType Leaf) {
        $BuildArgs = $BuildArgs[0..($BuildArgs.Length - 2)] + @('--add-data', "${RuntimeCertificate}:.", 'desktop/launcher.py')
    }
    & $Python -m PyInstaller @BuildArgs
    if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed.' }
    Get-Item -LiteralPath 'dist/FAS.exe' | Select-Object FullName, Length
} finally {
    Pop-Location
}
