param(
    [switch]$StartOvms,
    [switch]$CheckOnly,
    [switch]$AudioDiag,
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 8765,
    [string]$DashboardUrl = "http://127.0.0.1:5173",
    [ValidateSet("unified","vision","reasoning")][string]$OvmsRole = "unified",
    [int]$OvmsPort = 8101,
    [ValidateSet("B","A","C","D","E")][string]$Profile = "B",
    [ValidateSet("client_ingress","backend")][string]$AudioMode = "client_ingress",
    [double]$WaitReadySec = 240
)
$Root = Split-Path -Parent $PSScriptRoot
$ArgsList = @(
    "-m", "ui.launcher",
    "--host", $HostAddress,
    "--port", "$Port",
    "--dashboard-url", $DashboardUrl,
    "--ovms-role", $OvmsRole,
    "--ovms-port", "$OvmsPort",
    "--profile", $Profile,
    "--audio-mode", $AudioMode,
    "--wait-ready", "$WaitReadySec"
)
if ($StartOvms) { $ArgsList += "--start-ovms" }
if ($CheckOnly) { $ArgsList += "--check-only" }
if ($AudioDiag) { $ArgsList += "--audio-diag" }
Push-Location $Root
try {
    & python @ArgsList
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
