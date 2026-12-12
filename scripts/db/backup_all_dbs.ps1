<#
.SYNOPSIS
    Module: scripts/db/backup_all_dbs.ps1
    Nhiệm vụ: Sao lưu độc lập 6 cơ sở dữ liệu PostgreSQL của hệ thống FruitStore SOA (FR-H04):
              fruitstore_auth_db, fruitstore_catalog_db, fruitstore_inventory_db,
              fruitstore_order_db, fruitstore_payment_db, fruitstore_reporting_db
              (hỗ trợ thêm -IncludeChatbot cho fruitstore_chatbot_db hoặc -Database để backup lẻ 1 DB).
#>

[CmdletBinding()]
param(
    [string]$Database = "",
    [switch]$IncludeChatbot,
    [string]$OutputRoot = "",
    [string]$PgHost = $(if ($env:PGHOST) { $env:PGHOST } else { "localhost" }),
    [string]$PgPort = $(if ($env:PGPORT) { $env:PGPORT } else { "5432" }),
    [string]$PgUser = $(if ($env:PGUSER) { $env:PGUSER } else { "postgres" }),
    [string]$PgBinDir = $(if ($env:PG_BIN_DIR) { $env:PG_BIN_DIR } else { "" })
)

$ErrorActionPreference = "Stop"

function Resolve-PgTool {
    param(
        [Parameter(Mandatory = $true)][string]$ToolName,
        [string]$CustomBinDir = ""
    )

    if ($CustomBinDir) {
        $candidate = Join-Path $CustomBinDir "$ToolName.exe"
        if (Test-Path $candidate) { return $candidate }
    }

    $cmd = Get-Command $ToolName -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }

    $pgRoots = @(
        "C:\Program Files\PostgreSQL",
        "C:\Program Files (x86)\PostgreSQL"
    )
    foreach ($root in $pgRoots) {
        if (Test-Path $root) {
            $versions = Get-ChildItem -Path $root -Directory | Sort-Object Name -Descending
            foreach ($ver in $versions) {
                $candidate = Join-Path (Join-Path $ver.FullName "bin") "$ToolName.exe"
                if (Test-Path $candidate) { return $candidate }
            }
        }
    }

    throw "Khong tim thay cong cu '$ToolName.exe'. Vui long them PostgreSQL bin vao PATH hoac truyen -PgBinDir."
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
if (-not $OutputRoot) {
    $OutputRoot = Join-Path $RepoRoot "backups"
}

$CoreDatabases = @(
    "fruitstore_auth_db",
    "fruitstore_catalog_db",
    "fruitstore_inventory_db",
    "fruitstore_order_db",
    "fruitstore_payment_db",
    "fruitstore_reporting_db"
)

if ($Database) {
    $TargetDatabases = @($Database)
} else {
    $TargetDatabases = @($CoreDatabases)
    if ($IncludeChatbot) {
        $TargetDatabases += "fruitstore_chatbot_db"
    }
}

$PgDumpPath = Resolve-PgTool -ToolName "pg_dump" -CustomBinDir $PgBinDir
$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$BackupDir = Join-Path $OutputRoot $Timestamp
New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null

Write-Host "============================================================================" -ForegroundColor Cyan
Write-Host "  SAO LUU CO SO DU LIEU FRUITSTORE SOA (FR-H04)" -ForegroundColor Cyan
Write-Host "============================================================================" -ForegroundColor Cyan
Write-Host "Cong cu pg_dump : $PgDumpPath"
Write-Host "May chu / Cong  : ${PgHost}:${PgPort} (User: $PgUser)"
Write-Host "Thu muc dich    : $BackupDir"
Write-Host ""

$Results = @()
$FailureCount = 0

foreach ($DbName in $TargetDatabases) {
    $DumpFile = Join-Path $BackupDir "$DbName.dump"
    Write-Host "[BACKUP] Dang sao luu '$DbName'..." -ForegroundColor Yellow

    & $PgDumpPath `
        -Fc `
        --no-owner `
        --no-acl `
        -h $PgHost `
        -p $PgPort `
        -U $PgUser `
        -f $DumpFile `
        $DbName

    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $DumpFile)) {
        Write-Host "[LOI] Sao luu '$DbName' that bai (exit code: $LASTEXITCODE)." -ForegroundColor Red
        $FailureCount++
        $Results += [PSCustomObject]@{
            database   = $DbName
            file       = "$DbName.dump"
            status     = "FAILED"
            size_bytes = 0
            sha256     = $null
        }
        continue
    }

    $FileInfo = Get-Item $DumpFile
    $HashInfo = Get-FileHash -Path $DumpFile -Algorithm SHA256
    Write-Host ("[OK] {0} -> {1} ({2} bytes)" -f $DbName, $DumpFile, $FileInfo.Length) -ForegroundColor Green

    $Results += [PSCustomObject]@{
        database   = $DbName
        file       = "$DbName.dump"
        status     = "SUCCESS"
        size_bytes = $FileInfo.Length
        sha256     = $HashInfo.Hash
    }
}

$Manifest = [PSCustomObject]@{
    created_at_utc = (Get-Date).ToUniversalTime().ToString("o")
    pg_host        = $PgHost
    pg_port        = $PgPort
    pg_user        = $PgUser
    backup_dir     = $BackupDir
    total          = $TargetDatabases.Count
    succeeded      = ($TargetDatabases.Count - $FailureCount)
    failed         = $FailureCount
    databases      = $Results
}

$ManifestPath = Join-Path $BackupDir "manifest.json"
$Manifest | ConvertTo-Json -Depth 5 | Out-File -FilePath $ManifestPath -Encoding utf8

Write-Host ""
Write-Host "Da xuat manifest kiem tra tai: $ManifestPath" -ForegroundColor Cyan

if ($FailureCount -gt 0) {
    Write-Host "[CANH BAO] Co $FailureCount database sao luu that bai." -ForegroundColor Red
    exit 1
}

Write-Host "[HOAN TAT] Da sao luu thanh cong $($TargetDatabases.Count)/$($TargetDatabases.Count) database." -ForegroundColor Green
exit 0
