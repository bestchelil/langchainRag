<#!
.SYNOPSIS
    Upload a sample file to the local documents API.

.EXAMPLE
    .\tests\manual_upload.ps1

.EXAMPLE
    .\tests\manual_upload.ps1 -BaseUrl http://127.0.0.1:8001 -Topic "policy" -EffectiveDate 2026-01-01
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8000",
    [string]$FilePath = (Join-Path $PSScriptRoot "..\sample_data\policy.txt"),
    [string]$Topic = "policy",
    [string]$EffectiveDate = "2026-10-18"
)

$resolvedFilePath = (Resolve-Path -LiteralPath $FilePath -ErrorAction Stop).Path
$endpoint = "$($BaseUrl.TrimEnd('/'))/api/documents/"
$fileFormValue = "file=@$resolvedFilePath;type=text/plain"
$responseFilePath = (New-TemporaryFile).FullName
$curlArguments = @(
    "--silent",
    "--show-error",
    "--fail-with-body",
    "-X",
    "POST",
    $endpoint,
    "-F",
    $fileFormValue,
    "-F",
    "topic=$Topic",
    "-F",
    "effective_date=$EffectiveDate",
    "--output",
    $responseFilePath
)

try {
    # Decode the curl response as UTF-8 instead of using the console code page.
    & curl.exe @curlArguments
    $exitCode = $LASTEXITCODE
    $response = [System.IO.File]::ReadAllText(
        $responseFilePath,
        [System.Text.Encoding]::UTF8
    )

    if ([string]::IsNullOrWhiteSpace($response)) {
        Write-Host "The API returned no response body (curl exit code: $exitCode)."
    }
    else {
        Write-Host $response
    }

    if ($exitCode -ne 0) {
        exit $exitCode
    }
}
finally {
    Remove-Item -LiteralPath $responseFilePath -Force -ErrorAction SilentlyContinue
}
