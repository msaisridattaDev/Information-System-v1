# One-time setup: Python 3.12 venv in .venv with every dependency the harvester needs.
# Usage (from the repo root):  powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# 1. uv (fast installer that can also fetch Python 3.12). Installed into the user site of any Python >= 3.8.
py -m pip install --user --quiet uv
if ($LASTEXITCODE) { throw 'pip install uv failed' }
function Invoke-Uv { py -m uv @args; if ($LASTEXITCODE) { throw "uv $args failed" } }

# 2. Python 3.12 (managed by uv; does not touch the system Python) and the venv.
Invoke-Uv python install 3.12
if (-not (Test-Path .venv)) { Invoke-Uv venv -p 3.12 .venv }
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

# 3. Dependencies. gpt-researcher FIRST, then crawl4ai etc.: both ship a `litellm` module
#    (litellm / unclecode-litellm). The harvester never imports litellm (see harvester/patches.py).
Invoke-Uv pip install -p $py 'gpt-researcher==0.17.0'
Invoke-Uv pip install -p $py -r requirements.txt

# 4. Headless Chromium for crawl4ai's browser fallback.
& $py -m playwright install chromium
if ($LASTEXITCODE) { throw 'playwright install failed' }

Write-Host "`nSetup complete. Copy .env.example to .env, add keys, then:"
Write-Host '  .venv\Scripts\python -m harvester "your topic"'
