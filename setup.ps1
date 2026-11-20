param(
    [switch]$Register,
    [string]$StudioDir = $(if ($env:VROID_LITE_CODEX_STUDIO_DIR) { $env:VROID_LITE_CODEX_STUDIO_DIR } else { 'D:\youxi\zjs\vroid-studio-mcp\.runtime\Studio-2.16.0' }),
    [string]$ServerName = 'vroid-lite-a'
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (!(Test-Path -LiteralPath $python)) {
    & py -3.12 -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 venv creation failed.' }
}

if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv pip install --python $python -r (Join-Path $root 'requirements.txt')
} else {
    & $python -m pip install -r (Join-Path $root 'requirements.txt')
}
if ($LASTEXITCODE -ne 0) { throw 'Python dependency install failed.' }

& $python (Join-Path $root 'build_companion.py') --studio-dir $StudioDir
if ($LASTEXITCODE -ne 0) { throw 'Companion DLL build failed.' }

if ($Register) {
    $entrypoint = Join-Path $root 'server.py'
    & codex.cmd mcp add $ServerName --env "VROID_LITE_CODEX_STUDIO_DIR=$StudioDir" -- $python -u -X utf8 $entrypoint
    if ($LASTEXITCODE -ne 0) { throw "Codex MCP registration failed for '$ServerName'." }
    Write-Host "Registered MCP server '$ServerName' in Codex."
}
Write-Host "vroid-lite-codex setup complete."
