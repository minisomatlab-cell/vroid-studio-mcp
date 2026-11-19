param([switch]$Register, [switch]$WithBridge, [string]$StudioDir='D:\gongju\setup')
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) {
    & py -3.12 -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 venv failed.' }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv pip install --python $python -r (Join-Path $root 'requirements.txt')
} else {
    & $python -m pip install -r (Join-Path $root 'requirements.txt')
}
if ($LASTEXITCODE -ne 0) { throw 'Python dependencies failed.' }
& npm.cmd --prefix (Join-Path $root 'viewer') ci --ignore-scripts --no-audit --no-fund
if ($LASTEXITCODE -ne 0) { throw 'Renderer dependencies failed.' }
if ($WithBridge) {
    & $python (Join-Path $root 'install_bridge.py') --source $StudioDir
    if ($LASTEXITCODE -ne 0) { throw 'Private Studio provisioning failed.' }
    & $python (Join-Path $root 'bridge_acceptance.py')
    if ($LASTEXITCODE -ne 0) { throw 'Native parameter and reopen verification failed.' }
    & $python (Join-Path $root 'build_export_controls.py')
    if ($LASTEXITCODE -ne 0) { throw 'Private export controls require the .NET SDK and generated Studio interop assemblies.' }
    & $python (Join-Path $root 'bridge_acceptance.py') --export
    if ($LASTEXITCODE -ne 0) { throw 'Private VRM export verification failed.' }
}
if ($Register) {
    $registeredText = & codex.cmd mcp get vroid-studio --json 2>$null
    if ($LASTEXITCODE -eq 0) {
        $registered = $registeredText | ConvertFrom-Json
        $entrypoint = Join-Path $root 'server.py'
        if ($registered.transport.command -ne $python -or $entrypoint -notin $registered.transport.args) {
            throw 'Another vroid-studio entry already exists. Its command and settings were preserved.'
        }
    } else {
        & codex.cmd mcp add vroid-studio -- $python -u -X utf8 (Join-Path $root 'server.py')
        if ($LASTEXITCODE -ne 0) { throw 'Codex MCP registration failed.' }
    }
}
