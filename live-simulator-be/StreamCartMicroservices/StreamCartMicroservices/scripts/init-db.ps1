# Creates the tables of every service in the local PostgreSQL from the current EF models.
# The upstream migrations cannot build an empty database (Product references a table no migration creates,
# Account's model is ahead of its migrations), so we create from the model and record the migrations as applied.
# Needs the .NET SDK and the postgres container running. Use -Reset to wipe an existing local database first.
param([switch]$Reset)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

if (-not (Test-Path .env)) { throw 'Missing .env (copy .env.example)' }
foreach ($line in Get-Content .env) {
    if ($line -match '^\s*([A-Za-z_]\w*)=(.*)$') { Set-Item "env:$($Matches[1])" $Matches[2] }
}
$connection = "Host=127.0.0.1;Port=5432;Database=$env:POSTGRES_DB;Username=$env:POSTGRES_USER;Password=$env:POSTGRES_PASSWORD"
$env:ConnectionStrings__PostgreSQL = $connection
$env:POSTGRES_CONNECTION = $connection

$compose = 'compose', '-f', 'docker-compose.yml', '-f', 'docker-compose.local.yml'
# AccountService maps its own "Membership" table with different columns from ShopService's, so it gets its own database.
$main = $env:POSTGRES_DB
$account = "$($env:POSTGRES_DB)_account"
function Invoke-Sql([string]$database, [string[]]$arguments) {
    docker @compose exec -T postgres psql -v ON_ERROR_STOP=1 -q -U $env:POSTGRES_USER -d $database @arguments
    if ($LASTEXITCODE -ne 0) { throw "psql failed on ${database}: $arguments" }
}

if (-not (Invoke-Sql $main '-At', '-c', "select 1 from pg_database where datname='$account'")) {
    Invoke-Sql $main '-c', "create database $account"
}
$restartAgentApi = $false
if ($Reset) {
    $restartAgentApi = 'agent-api-service' -in (docker @compose ps --status running --services agent-api-service)
    if ($LASTEXITCODE -ne 0) { throw 'Could not determine AgentApiService container status' }
    if ($restartAgentApi) {
        docker @compose stop agent-api-service
        if ($LASTEXITCODE -ne 0) { throw 'Could not stop AgentApiService before resetting its schema' }
    }
    Invoke-Sql $main '-c', 'drop schema if exists agent_api cascade;'
}
foreach ($database in $main, $account) {
    $tables = Invoke-Sql $database '-At', '-c', "select count(*) from pg_tables where schemaname='public'"
    if ([int]$tables -gt 0) {
        if (-not $Reset) { throw "$database already has $tables tables. Run with -Reset to delete ALL local data and recreate." }
        Invoke-Sql $database '-c', 'drop schema public cascade; create schema public;'
    }
    Invoke-Sql $database '-c', 'create table "__EFMigrationsHistory" ("MigrationId" varchar(150) primary key, "ProductVersion" varchar(32) not null);'
}

$tools = Join-Path $PSScriptRoot '.tools'
$ef = Join-Path $tools 'dotnet-ef.exe'
if (-not (Test-Path $ef)) { dotnet tool install dotnet-ef --version 9.0.5 --tool-path $tools }
$work = Join-Path $tools 'sql'
New-Item -ItemType Directory -Force $work | Out-Null

foreach ($service in 'ShopService', 'AccountService', 'ProductService', 'LivestreamService', 'CartService', 'OrderService') {
    Write-Host "== $service"
    $sql = Join-Path $work "$service.sql"
    & $ef dbcontext script --project "src/$service/$service.Infrastructure" --startup-project "src/$service/$service.Api" -o $sql | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not script $service" }

    # The id is the one in the [Migration("...")] attribute; a few differ from the file name.
    $ids = Get-ChildItem "src/$service/$service.Infrastructure/Migrations/*.cs" |
        Select-String -Pattern '\[Migration\("([^"]+)"\)\]' -AllMatches |
        ForEach-Object { $_.Matches } | ForEach-Object { "('$($_.Groups[1].Value)', '9.0.5')" } | Sort-Object -Unique
    Add-Content $sql "`ninsert into ""__EFMigrationsHistory"" values $($ids -join ', ') on conflict do nothing;"

    docker @compose cp $sql postgres:/tmp/init.sql 2>$null
    $target = if ($service -eq 'AccountService') { $account } else { $main }
    Invoke-Sql $target '-1', '-f', '/tmp/init.sql'
}
# The Account model has foreign keys to its own leftover "Shop" table, which nothing fills: real shops live in
# ShopService. Left in place, saving a shop owner or a shop address fails.
$sql = @'
do $$ declare c record; begin
  for c in select conrelid::regclass as tbl, conname from pg_constraint where contype = 'f' and confrelid = '"Shop"'::regclass
  loop execute format('alter table %s drop constraint %I', c.tbl, c.conname); end loop;
end $$;
'@
$sql | Set-Content (Join-Path $work 'drop-shop-keys.sql')
docker @compose cp (Join-Path $work 'drop-shop-keys.sql') postgres:/tmp/init.sql 2>$null
Invoke-Sql $account '-f', '/tmp/init.sql'

# AgentApi has a complete migration chain and its own history table in agent_api.
# Apply the migration instead of adding its metadata to the shared public history.
Write-Host '== AgentApiService'
$agent = 'src/AgentApiService'
& $ef database update --project "$agent/AgentApiService.Infrastructure" --startup-project "$agent/AgentApiService.Api"
if ($LASTEXITCODE -ne 0) { throw 'Could not migrate AgentApiService' }
if ($restartAgentApi) {
    docker @compose start agent-api-service
    if ($LASTEXITCODE -ne 0) { throw 'Could not restart AgentApiService' }
}
Write-Host 'Database ready.'
