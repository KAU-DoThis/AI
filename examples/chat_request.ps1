param(
    [string]$BaseUrl = "http://127.0.0.1:8000",
    [string]$InternalToken = $env:FINTRIS_INTERNAL_TOKEN
)
$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($InternalToken)) {
    throw "Set FINTRIS_INTERNAL_TOKEN in this shell."
}
$headers = @{"X-Internal-Token" = $InternalToken; "Idempotency-Key" = [guid]::NewGuid().ToString()}
$payload = Get-Content -Raw -Encoding UTF8 (Join-Path $PSScriptRoot "coach_chat_request.json") | ConvertFrom-Json
$payload.requestId = $headers["Idempotency-Key"]
$body = [System.Text.Encoding]::UTF8.GetBytes(($payload | ConvertTo-Json -Depth 10))
$base = $BaseUrl.TrimEnd('/')
$job = Invoke-RestMethod -Method Post -Uri "$base/internal/ai/coach/chat" -Headers $headers `
    -ContentType "application/json; charset=utf-8" -Body $body
do {
    Start-Sleep -Seconds $job.pollAfterSeconds
    $snapshot = Invoke-RestMethod -Uri ($base + $job.statusUrl) -Headers $headers
} while ($snapshot.status -in "queued", "running")
$snapshot | ConvertTo-Json -Depth 20
