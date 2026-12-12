<#
.SYNOPSIS
    Module: scripts/db/restore_db.ps1
    Nhiệm vụ: Phục hồi độc lập từng DB hoặc toàn bộ 6 DB PostgreSQL của FruitStore SOA
              từ file .dump chuẩn `pg_dump -Fc` (FR-H04). Hỗ trợ `-VerifyOnly` kiểm tra
              SHA-256 và mục lục dump trước khi phục hồi thật.
#>

[CmdletBinding()]
param(
    [string]$Database = "",
    [string]$DumpFile = "",
    [string]$BackupDir = "",
    [switch]$IncludeChatbot,
    [switch]$VerifyOnly,
    [switch]$Force,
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

$Targets = @()
if ($Database -and $DumpFile) {
    $Targets += [PSCustomObject]@{ Database = $Database; DumpFile = $DumpFile }
} elseif ($BackupDir) {
    if (-not (Test-Path $BackupDir)) {
        throw "Khong tim thay thu muc backup: $BackupDir"
    }
    $CoreDatabases = @(
        "fruitstore_auth_db",
        "fruitstore_catalog_db",
        "fruitstore_inventory_db",
        "fruitstore_order_db",
        "fruitstore_payment_db",
        "fruitstore_reporting_db"
    )
    if ($IncludeChatbot) {
        $CoreDatabases += "fruitstore_chatbot_db"
    }
    foreach ($DbName in $CoreDatabases) {
        $CandidateDump = Join-Path $BackupDir "$DbName.dump"
        if (Test-Path $CandidateDump) {
            $Targets += [PSCustomObject]@{ Database = $DbName; DumpFile = $CandidateDump }
        }
    }
    if ($Targets.Count -eq 0) {
        throw "Khong tim thay file .dump hop le nao trong thu muc: $BackupDir"
    }
} else {
    throw "Vui long truyen (-Database <ten_db> -DumpFile <duong_dan.dump>) hoac (-BackupDir <thu_muc_backup>)."
}

$PgRestorePath = Resolve-PgTool -ToolName "pg_restore" -CustomBinDir $PgBinDir
$PsqlPath = Resolve-PgTool -ToolName "psql" -CustomBinDir $PgBinDir

Write-Host "============================================================================" -ForegroundColor Cyan
Write-Host "  PHUC HOI CO SO DU LIEU FRUITSTORE SOA (FR-H04)" -ForegroundColor Cyan
Write-Host "============================================================================" -ForegroundColor Cyan
Write-Host "Cong cu pg_restore : $PgRestorePath"
Write-Host "May chu / Cong     : ${PgHost}:${PgPort} (User: $PgUser)"
Write-Host "Che do             : $(if ($VerifyOnly) { 'CHI KIEM TRA (-VerifyOnly)' } else { 'PHUC HOI GHI DE (--clean)' })"
Write-Host ""

if (-not $VerifyOnly -and -not $Force) {
    $DbListText = ($Targets | ForEach-Object { $_.Database }) -join ", "
    $Confirm = Read-Host "XAC NHAN phuc hoi (ghi de du lieu hien tai) cho: [$DbListText]? Nhap 'YES' de tiep tuc"
    if ($Confirm -ne "YES") {
        Write-Host "Da huy thao tac phuc hoi." -ForegroundColor Yellow
        exit 0
    }
}

$FailureCount = 0

foreach ($Item in $Targets) {
    $DbName = $Item.Database
    $FilePath = $Item.DumpFile

    if (-not (Test-Path $FilePath)) {
        Write-Host "[LOI] Khong tim thay file dump: $FilePath" -ForegroundColor Red
        $FailureCount++
        continue
    }

    # Doi chieu SHA-256 voi manifest.json neu co cung thu muc
    $ParentDir = Split-Path -Path $FilePath -Parent
    $ManifestFile = Join-Path $ParentDir "manifest.json"
    if (Test-Path $ManifestFile) {
        $ManifestJson = Get-Content -Path $ManifestFile -Raw -Encoding utf8 | ConvertFrom-Json
        $Entry = $ManifestJson.databases | Where-Object { $_.database -eq $DbName } | Select-Object -First 1
        if ($Entry -and $Entry.sha256) {
            $ActualHash = (Get-FileHash -Path $FilePath -Algorithm SHA256).Hash
            if ($ActualHash -ne $Entry.sha256) {
                Write-Host "[LOI] Checksum SHA-256 khong khop cho '$FilePath'!" -ForegroundColor Red
                $FailureCount++
                continue
            }
            Write-Host "[CHECKSUM OK] SHA-256 khop cho '$DbName'." -ForegroundColor DarkGreen
        }
    }

    if ($VerifyOnly) {
        Write-Host "[VERIFY] Kiem tra muc luc file dump '$FilePath'..." -ForegroundColor Yellow
        $TocLines = & $PgRestorePath --list $FilePath
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[LOI] File dump '$FilePath' khong hop le." -ForegroundColor Red
            $FailureCount++
            continue
        }
        Write-Host "[OK] '$DbName' dump hop le ($($TocLines.Count) muc trong muc luc)." -ForegroundColor Green
        continue
    }

    Write-Host "[RESTORE] Dang phuc hoi '$DbName' tu '$FilePath'..." -ForegroundColor Yellow
    & $PgRestorePath `
        --clean `
        --if-exists `
        --no-owner `
        --no-acl `
        --exit-on-error `
        -h $PgHost `
        -p $PgPort `
        -U $PgUser `
        -d $DbName `
        $FilePath

    if ($LASTEXITCODE -ne 0) {
        Write-Host "[LOI] Phuc hoi '$DbName' that bai (exit code: $LASTEXITCODE)." -ForegroundColor Red
        $FailureCount++
        continue
    }

    $TableCount = & $PsqlPath `
        -h $PgHost `
        -p $PgPort `
        -U $PgUser `
        -d $DbName `
        -t -A `
        -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';"

    if ($LASTEXITCODE -eq 0) {
        Write-Host ("[OK] Da phuc hoi '{0}' thanh cong (so bang trong schema public: {1})." -f $DbName, ($TableCount.Trim())) -ForegroundColor Green
    } else {
        Write-Host "[CANH BAO] Da phuc hoi '$DbName' nhung hau kiem psql tra loi." -ForegroundColor Yellow
    }
}

if ($FailureCount -gt 0) {
    Write-Host "[CANH BAO] Co $FailureCount database xu ly that bai." -ForegroundColor Red
    exit 1
}

Write-Host "[HOAN TAT] Da xu ly thanh cong $($Targets.Count)/$($Targets.Count) database." -ForegroundColor Green
exit 0
