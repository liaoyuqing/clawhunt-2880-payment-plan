# 一条命令起测试库并跑完整集成测试（Windows / PowerShell）。
# 用法：pwsh -File scripts/pg-test.ps1
# 前置：Docker Desktop 已启动、已安装 psycopg 3（requirements.txt）与 pytest。
# docker-compose.yml 的测试库只监听 127.0.0.1 且用 trust 认证，因此连接串无需口令，
# 脚本与仓库中也不出现任何口令；需要口令的自有实例请用 CRMPAY_TEST_DATABASE_URL 覆盖。

param(
    [int]$Port = 15543,
    [string]$Database = "crmpay_test",
    [string]$User = "postgres"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    Write-Host "[1/4] 启动 postgres:16 ..."
    docker compose up -d db
    if ($LASTEXITCODE -ne 0) { throw "docker compose up 失败" }

    Write-Host "[2/4] 等待数据库就绪 ..."
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        docker compose exec -T db pg_isready -U $User -d $Database *> $null
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) { throw "postgres 在 60 秒内未就绪" }

    # 必须用 psycopg 3 方言 postgresql+psycopg://；写成 postgresql:// 时 SQLAlchemy 会去找 psycopg2。
    $env:CRMPAY_TEST_DATABASE_URL = "postgresql+psycopg://${User}@127.0.0.1:${Port}/${Database}"
    $env:DATABASE_URL = $env:CRMPAY_TEST_DATABASE_URL
    # alembic/env.py 只读 DB_URL 或 alembic.ini 的 sqlalchemy.url，两者都为空，必须一并导出。
    $env:DB_URL = $env:CRMPAY_TEST_DATABASE_URL

    Write-Host "[3/4] alembic upgrade head ..."
    python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "alembic upgrade 失败" }

    Write-Host "[4/4] pytest ..."
    python -m pytest -q
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
