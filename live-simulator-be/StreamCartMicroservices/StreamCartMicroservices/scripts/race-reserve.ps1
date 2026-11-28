# A3 acceptance against the local Docker stack: reserve/release by operation id.
# Run from anywhere: pwsh scripts/race-reserve.ps1. Reads the JWT settings from .env to sign a 5-minute internal token.
# Works on a temporary livestream product row that it deletes afterwards.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$jwt = @{}
foreach ($line in Get-Content (Join-Path $root '.env')) {
    if ($line -match '^(JWT_SECRET_KEY|JWT_ISSUER|JWT_AUDIENCE)=(.*)$') { $jwt[$Matches[1]] = $Matches[2] }
}

function ConvertTo-Base64Url([byte[]]$bytes) { [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_') }
$now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
$header = ConvertTo-Base64Url ([Text.Encoding]::UTF8.GetBytes('{"alg":"HS256","typ":"JWT"}'))
$claims = @{ id = [guid]::NewGuid(); agent = 'true'; iss = $jwt.JWT_ISSUER; aud = $jwt.JWT_AUDIENCE; nbf = $now - 5; exp = $now + 300 } | ConvertTo-Json -Compress
$body = "$header.$(ConvertTo-Base64Url ([Text.Encoding]::UTF8.GetBytes($claims)))"
$hmac = [Security.Cryptography.HMACSHA256]::new([Text.Encoding]::UTF8.GetBytes($jwt.JWT_SECRET_KEY))
$token = "$body.$(ConvertTo-Base64Url ($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))))"

$compose = 'compose', '-f', (Join-Path $root 'docker-compose.yml'), '-f', (Join-Path $root 'docker-compose.local.yml')
$base = "http://$((docker @compose port livestream-service 80 2>$null).Trim())/internal/livestream-products"

function Invoke-Sql([string]$sql) {
    $sql | docker exec -i streamcartmicroservices-postgres-1 sh -c 'psql -v ON_ERROR_STOP=1 -q -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    if ($LASTEXITCODE -ne 0) { throw 'psql failed' }
}

function Send-Request([string]$path, $payload) {
    $response = Invoke-WebRequest -Method Post -Uri "$base/$path" -Headers @{ Authorization = "Bearer $token" } `
        -ContentType 'application/json' -Body ($payload | ConvertTo-Json -Compress) -SkipHttpErrorCheck
    [pscustomobject]@{ Status = [int]$response.StatusCode; Body = $response.Content }
}

$product = [guid]::NewGuid()
$live = [guid]::NewGuid()
# A reservation needs a live that is on air.
Invoke-Sql "insert into ""Livestreams"" (""Id"",""Title"",""Description"",""SellerId"",""ShopId"",""LivestreamHostId"",""ScheduledStartTime"",""ActualStartTime"",""Status"",""StreamKey"",""PlaybackUrl"",""ThumbnailUrl"",""ApprovalStatusContent"",""IsPromoted"",""Tags"",""LivekitRoomId"",""CreatedAt"",""CreatedBy"",""IsDeleted"") values ('$live','race','','$live','$live','$live',now(),now(),true,'','','',true,false,'','race-$live',now(),'race-test',false);"
Invoke-Sql "insert into ""LivestreamProducts"" (""Id"",""LivestreamId"",""ProductId"",""VariantId"",""IsPin"",""Price"",""OriginalPrice"",""Stock"",""Version"",""CreatedAt"",""CreatedBy"",""LastModifiedBy"",""IsDeleted"") values ('$product','$live','race-test','',false,1000,1000,1,0,now(),'race-test','race-test',false);"
$failed = 0
function Test-Case([string]$name, [bool]$ok, [string]$detail) {
    Write-Host "$(if ($ok) { 'PASS' } else { 'FAIL' })  $name  $detail"
    if (-not $ok) { $script:failed++ }
}
function Get-Stock { Invoke-Sql "select ""Stock"" from ""LivestreamProducts"" where ""Id""='$product';" }

try {
    $ops = "race-a-$product", "race-b-$product"
    $results = $ops | ForEach-Object -Parallel {
        $r = Invoke-WebRequest -Method Post -Uri "$using:base/$using:product/reserve" -Headers @{ Authorization = "Bearer $using:token" } `
            -ContentType 'application/json' -Body (@{ operationId = $_; quantity = 1; expectedVersion = 0 } | ConvertTo-Json -Compress) -SkipHttpErrorCheck
        [pscustomobject]@{ Operation = $_; Status = [int]$r.StatusCode }
    }
    $codes = ($results.Status | Sort-Object) -join ','
    Test-Case 'two parallel reserves on the last item' ($codes -eq '200,409' -and (Get-Stock) -eq '0') "status=$codes stock=$(Get-Stock)"

    $winner = ($results | Where-Object Status -eq 200 | Select-Object -First 1).Operation
    $again = Send-Request "$product/reserve" @{ operationId = $winner; quantity = 1; expectedVersion = 0 }
    Test-Case 'same operation reserved again' ($again.Status -eq 200 -and (Get-Stock) -eq '0') "status=$($again.Status) stock=$(Get-Stock)"

    $first = Send-Request 'release' @{ operationId = $winner }
    $second = Send-Request 'release' @{ operationId = $winner }
    Test-Case 'release twice adds stock once' ($first.Status -eq 200 -and $second.Status -eq 200 -and (Get-Stock) -eq '1') "stock=$(Get-Stock)"

    $stale = Send-Request "$product/reserve" @{ operationId = "stale-$product"; quantity = 1; expectedVersion = 0 }
    Test-Case 'old expectedVersion' ($stale.Status -eq 409 -and $stale.Body -match 'PRICE_CHANGED') "status=$($stale.Status) $($stale.Body)"
}
finally {
    Invoke-Sql "delete from ""StockReservations"" where ""LivestreamProductId""='$product'; delete from ""LivestreamProducts"" where ""Id""='$product'; delete from ""Livestreams"" where ""Id""='$live';"
}
if ($failed) { exit 1 }
