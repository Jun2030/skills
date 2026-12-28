param(
    [Parameter(Mandatory = $true)]
    [string]$AgentHome,

    [ValidateSet("auto", "opencode", "claude", "agents", "both")]
    [string]$Flavor = "auto",

    [switch]$Force,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$skillRoot = Split-Path -Parent $PSScriptRoot
$skillName = "cumora-requirement-review"
$agentHomeFull = [IO.Path]::GetFullPath($AgentHome)

if (-not (Test-Path -LiteralPath $agentHomeFull -PathType Container)) {
    throw "Agent home not found: $agentHomeFull"
}

function Get-TargetDirs {
    param([string]$AgentHomeRoot, [string]$Mode)

    $opencode = Join-Path $AgentHomeRoot ".opencode\skills"
    $claude = Join-Path $AgentHomeRoot ".claude\skills"
    $agents = Join-Path $AgentHomeRoot ".agents\skills"

    switch ($Mode) {
        "opencode" { return @($opencode) }
        "claude" { return @($claude) }
        "agents" { return @($agents) }
        "both" { return @($opencode, $claude) }
        "auto" {
            $existing = @()
            foreach ($candidate in @($opencode, $claude, $agents)) {
                if (Test-Path -LiteralPath (Split-Path -Parent $candidate) -PathType Container) {
                    $existing += $candidate
                }
            }
            if ($existing.Count -eq 0) { return @($opencode) }
            return $existing
        }
    }
}

$sourceItems = @(
    "SKILL.md",
    "README.md",
    "references",
    "scripts",
    "config",
    "agents",
    "evals"
)

foreach ($targetSkillsDir in Get-TargetDirs -AgentHomeRoot $agentHomeFull -Mode $Flavor) {
    $target = Join-Path $targetSkillsDir $skillName
    $targetFull = [IO.Path]::GetFullPath($target)
    if (-not $targetFull.StartsWith($agentHomeFull, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to write outside agent home: $targetFull"
    }

    Write-Host "Target: $targetFull"
    if ($DryRun) { continue }

    $preservedConfig = $null
    $preservedCredentials = $null
    if (Test-Path -LiteralPath $targetFull) {
        if (-not $Force) {
            throw "Target exists: $targetFull. Re-run with -Force to replace it."
        }
        $existingConfig = Join-Path $targetFull "review.config.json"
        if (Test-Path -LiteralPath $existingConfig -PathType Leaf) {
            $preservedConfig = [IO.File]::ReadAllBytes($existingConfig)
        }
        $existingCredentials = Join-Path $targetFull "config\tc-credentials.json"
        if (Test-Path -LiteralPath $existingCredentials -PathType Leaf) {
            $preservedCredentials = [IO.File]::ReadAllBytes($existingCredentials)
        }
        Remove-Item -LiteralPath $targetFull -Recurse -Force
    }

    New-Item -ItemType Directory -Path $targetFull -Force | Out-Null
    foreach ($item in $sourceItems) {
        $sourcePath = Join-Path $skillRoot $item
        if (-not (Test-Path -LiteralPath $sourcePath)) { continue }
        Copy-Item -LiteralPath $sourcePath -Destination $targetFull -Recurse -Force
    }
    Get-ChildItem -LiteralPath $targetFull -Recurse -Directory -Filter "__pycache__" |
        Remove-Item -Recurse -Force
    if ($null -ne $preservedConfig) {
        [IO.File]::WriteAllBytes((Join-Path $targetFull "review.config.json"), $preservedConfig)
        Write-Host "Preserved review.config.json"
    } elseif (Test-Path -LiteralPath (Join-Path $targetFull "config\review.config.example.json")) {
        Copy-Item -LiteralPath (Join-Path $targetFull "config\review.config.example.json") `
            -Destination (Join-Path $targetFull "review.config.json")
        Write-Host "Created review.config.json from example; edit repository paths if needed"
    }
    if ($null -ne $preservedCredentials) {
        $targetCredentialsDir = Join-Path $targetFull "config"
        if (-not (Test-Path -LiteralPath $targetCredentialsDir -PathType Container)) {
            New-Item -ItemType Directory -Path $targetCredentialsDir -Force | Out-Null
        }
        [IO.File]::WriteAllBytes((Join-Path $targetFull "config\tc-credentials.json"), $preservedCredentials)
        Write-Host "Preserved config\tc-credentials.json"
    }
    Write-Host "Installed $skillName -> $targetFull"
}
