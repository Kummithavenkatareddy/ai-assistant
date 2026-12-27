$d="docs/report_evaluation"
$env:PYTHONPATH=(Get-Location).Path
$env:PYTHONDONTWRITEBYTECODE="1"
$env:TESTING="1"
$env:PYTHONUTF8="1"
$env:PLAYWRIGHT_BROWSERS_PATH="C:\Users\kvred\AppData\Local\ms-playwright"
$env:SAM_DATA_DIR=Join-Path $env:TEMP "sam-bit-$([guid]::NewGuid())"
$env:SAM_LOG_DIR=Join-Path $env:SAM_DATA_DIR logs
$env:SAM_VECTOR_DIR=Join-Path $env:SAM_DATA_DIR chroma
$env:ANONYMIZED_TELEMETRY="False"
$env:HF_HUB_OFFLINE="1"
foreach($key in 'SAM_DATABASE_PATH','SAM_MEMORY_DATABASE_PATH','SAM_CONTACTS_DATABASE_PATH'){[Environment]::SetEnvironmentVariable($key,$null,'Process')}

