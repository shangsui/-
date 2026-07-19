param(
  [Parameter(Mandatory = $true)]
  [string]$HostName,

  [string]$User = "root",
  [string]$Domain = "_",
  [string]$RemoteDir = "/tmp/lingshan-ai-deploy",
  [string]$IdentityFile = ""
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$archive = Join-Path $env:TEMP "lingshan-ai-deploy.tar.gz"
$sshTarget = "$User@$HostName"
$sshArgs = @()

if ($IdentityFile) {
  $sshArgs += @("-i", $IdentityFile)
}

Push-Location $projectRoot
try {
  if (Test-Path $archive) {
    Remove-Item -LiteralPath $archive -Force
  }

  tar `
    --exclude=.git `
    --exclude=.idea `
    --exclude=node_modules `
    --exclude=__pycache__ `
    --exclude=tmp `
    --exclude=*.log `
    -czf $archive .

  ssh @sshArgs $sshTarget "rm -rf '$RemoteDir' && mkdir -p '$RemoteDir'"
  scp @sshArgs $archive "${sshTarget}:$RemoteDir/app.tar.gz"
  ssh @sshArgs $sshTarget "cd '$RemoteDir' && tar -xzf app.tar.gz && chmod +x deploy/install_ubuntu.sh && DOMAIN='$Domain' bash deploy/install_ubuntu.sh"
}
finally {
  Pop-Location
}
