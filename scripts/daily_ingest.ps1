$ErrorActionPreference = "Continue"
$RepoDir = "C:\capitalos\backend"
$Python  = Join-Path $RepoDir "venv\Scripts\python.exe"
$LogFile = Join-Path $RepoDir "logs\daily_ingest.log"

$env:DATABASE_URL = "sqlite:///C:/capitalos/backend/capitalos.db"

Set-Location $RepoDir
New-Item -ItemType Directory -Force -Path (Split-Path $LogFile) | Out-Null

$Today = Get-Date -Format "yyyy-MM-dd"
$Start = (Get-Date).AddDays(-3).ToString("yyyy-MM-dd")
$Stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

Add-Content -Path $LogFile -Value "=== [$Stamp] Starting bhavcopy ingest ($Start to $Today) ==="
& $Python -m app.cli.fetch_bhavcopy --from $Start --to $Today --cache-dir data\bhavcopy_cache *>> $LogFile
Add-Content -Path $LogFile -Value "=== [$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Finished (exit=$LASTEXITCODE) ===`n"
