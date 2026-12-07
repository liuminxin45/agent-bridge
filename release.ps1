<#
.SYNOPSIS
    Agent Bridge 官方 GitHub Release 发版与验收脚本。
    普通 git commit / git push origin main 会由 release.yml 自动递增 patch 版本并触发 Release 构建
    （提交信息包含 [skip release] 或 [skip ci] 时跳过）。
    若需显式指定 minor/major/custom 版本号、预发布或校验已有 Release 制品，可调用本脚本；
    本脚本提交 VERSION 时会自动附加 [skip release]，避免与后续推送的 v* Tag 重复触发构建。
.EXAMPLE
    .\release.ps1                              # patch 自动递增并等待验证 Release 成功
    .\release.ps1 -Bump minor                  # minor 递增并触发 Release
    .\release.ps1 -Version 0.5.0               # 指定版本号并触发 Release
    .\release.ps1 -DryRun                      # 仅预览计算版本号，不改文件不提交
    .\release.ps1 -VerifyOnly -Version 0.4.0   # 仅校验指定 GitHub Release 制品是否完整
#>
param(
    [ValidateSet("patch", "minor", "major")]
    [string]$Bump = "patch",
    [string]$Version = "",
    [switch]$Prerelease,
    [string]$Notes = "",
    [switch]$DryRun,
    [switch]$NoPush,
    [switch]$AllowDirty,
    [switch]$SkipWait,
    [switch]$VerifyOnly,
    [int]$WaitTimeoutSec = 300
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Parse-SemVer([string]$Raw) {
    $s = ($Raw -replace "^[vV]", "").Trim()
    if ($s -notmatch "^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$") {
        throw "版本号格式无效: '$Raw'（应为 X.Y.Z，例如 0.4.1）"
    }
    return @{
        Major = [int]$Matches[1]
        Minor = [int]$Matches[2]
        Patch = [int]$Matches[3]
        Pre   = $Matches[4]
        Clean = $s
    }
}

function Get-SemVerTuple([string]$Raw) {
    $p = Parse-SemVer $Raw
    $isStable = if ([string]::IsNullOrEmpty($p.Pre)) { 1 } else { 0 }
    return [tuple]::Create($p.Major, $p.Minor, $p.Patch, $isStable, [string]$p.Pre)
}

function Compare-SemVer([string]$A, [string]$B) {
    $pa = Parse-SemVer $A
    $pb = Parse-SemVer $B
    foreach ($k in @("Major", "Minor", "Patch")) {
        if ($pa[$k] -ne $pb[$k]) { return $pa[$k].CompareTo($pb[$k]) }
    }
    $sa = [string]::IsNullOrEmpty($pa.Pre)
    $sb = [string]::IsNullOrEmpty($pb.Pre)
    if ($sa -ne $sb) { return $(if ($sa) { 1 } else { -1 }) }
    return [string]::Compare($pa.Pre, $pb.Pre, [System.StringComparison]::Ordinal)
}

function Assert-GhReady {
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        throw "未找到 GitHub CLI (gh)，请先安装并登录: gh auth login"
    }
    gh auth status 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "GitHub CLI (gh) 尚未认证，请先运行: gh auth login"
    }
}

function Assert-GitHubReleaseReady([string]$Tag, [string]$Ver) {
    Write-Host "[验证] 检查 GitHub Release ($Tag) 与制品完整性..."
    $raw = gh release view $Tag --json tagName,name,url,isDraft,isPrerelease,publishedAt,assets 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "查询 GitHub Release 失败 ($Tag): $raw"
    }
    $rel = $raw | ConvertFrom-Json
    if ($rel.tagName -ne $Tag) {
        throw "Release tagName 不匹配: 期望 $Tag，实际 $($rel.tagName)"
    }
    if ($rel.isDraft) {
        throw "Release $Tag 仍处于 Draft 状态，尚未正式发布"
    }

    $required = @(
        "agent-bridge-v$Ver.zip",
        "SHA256SUMS.txt",
        "release-manifest.json"
    )
    $assetsByName = @{}
    foreach ($a in @($rel.assets)) {
        $assetsByName[$a.name] = $a
    }
    foreach ($req in $required) {
        if (-not $assetsByName.ContainsKey($req)) {
            throw "Release $Tag 缺少必需制品: $req"
        }
        $sz = [int64]$assetsByName[$req].size
        if ($sz -le 0) {
            throw "Release $Tag 制品文件大小为 0: $req"
        }
    }

    Write-Host "  Release 已就绪: $($rel.url) (publishedAt=$($rel.publishedAt), prerelease=$($rel.isPrerelease))"
    foreach ($req in $required) {
        $a = $assetsByName[$req]
        Write-Host ("    - {0} ({1} bytes)" -f $a.name, $a.size)
    }
}

function Wait-ReleaseWorkflow([string]$Tag, [datetime]$StartedUtc, [int]$TimeoutSec) {
    Write-Host "[5/6] 等待 GitHub Actions (release.yml) 为 $Tag 创建构建任务..."
    $findDeadline = (Get-Date).AddSeconds([Math]::Min(90, [Math]::Max(30, $TimeoutSec)))
    $targetRun = $null
    while ((Get-Date) -lt $findDeadline) {
        $json = gh run list --workflow release.yml --limit 15 --json databaseId,headBranch,event,status,conclusion,url,createdAt 2>$null
        if ($LASTEXITCODE -eq 0 -and $json) {
            $runs = @($json | ConvertFrom-Json)
            $hit = $runs | Where-Object {
                if ($_.headBranch -ne $Tag) { return $false }
                try {
                    if ($_.createdAt -is [DateTime]) {
                        $cUtc = if ($_.createdAt.Kind -eq [DateTimeKind]::Local) { $_.createdAt.ToUniversalTime() } else { [DateTime]::SpecifyKind($_.createdAt, [DateTimeKind]::Utc) }
                    } elseif ($_.createdAt -is [DateTimeOffset]) {
                        $cUtc = $_.createdAt.UtcDateTime
                    } else {
                        $cUtc = [DateTimeOffset]::Parse([string]$_.createdAt).UtcDateTime
                    }
                    return $cUtc -ge $StartedUtc.AddSeconds(-90)
                } catch {
                    return $true
                }
            } | Sort-Object databaseId -Descending | Select-Object -First 1
            if ($hit) {
                $targetRun = $hit
                break
            }
        }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $relJson = gh release view $Tag --json tagName,isDraft 2>$null
            if ($LASTEXITCODE -eq 0 -and $relJson) {
                $relObj = $relJson | ConvertFrom-Json
                if ($relObj.tagName -eq $Tag -and -not $relObj.isDraft) {
                    Write-Host "  已检测到 Release $Tag 发布完成。"
                    return
                }
            }
        } catch {} finally {
            $ErrorActionPreference = $prevEap
        }
        Start-Sleep -Seconds 3
    }
    if (-not $targetRun) {
        throw "在 90 秒内未检测到 Tag $Tag 对应的 GitHub Actions release.yml 运行记录"
    }

    $runId = [string]$targetRun.databaseId
    Write-Host "  已定位 Actions Run #$runId : $($targetRun.url)"
    gh run watch $runId --exit-status
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "GitHub Actions 构建失败，正在拉取失败日志..."
        gh run view $runId --log-failed
        throw "GitHub Actions Run #$runId 构建失败"
    }
    Write-Host "  GitHub Actions Run #$runId 执行成功。"
}

if ($VerifyOnly) {
    Assert-GhReady
    $verFile = Join-Path $PSScriptRoot "VERSION"
    $rawVer = if ($Version) { $Version } elseif (Test-Path $verFile) { (Get-Content -LiteralPath $verFile -Raw -Encoding UTF8).Trim() } else { throw "未指定 -Version 且未找到 VERSION 文件" }
    $cleanVer = (Parse-SemVer $rawVer).Clean
    Assert-GitHubReleaseReady "v$cleanVer" $cleanVer
    exit 0
}

if (-not $NoPush -and -not $DryRun) {
    Assert-GhReady
}

$statusLines = @(git status --porcelain)
if (-not $AllowDirty -and $statusLines.Count -gt 0) {
    throw "当前工作区有未提交变更，请先提交/暂存，或传入 -AllowDirty 跳过此检查。"
}

Write-Host "[1/6] 执行发版前语法预检 (scripts/build_release.py --check-only)..."
python scripts\build_release.py --check-only
if ($LASTEXITCODE -ne 0) { throw "预检失败" }

Write-Host "[2/6] 同步远端 Tag 并计算下一版本号..."
if (-not $NoPush) {
    git fetch origin --tags --quiet
    if ($LASTEXITCODE -ne 0) { Write-Warning "git fetch origin --tags 失败，将基于本地标签计算" }
}

$verFile = Join-Path $PSScriptRoot "VERSION"
$cands = New-Object System.Collections.Generic.List[string]
if (Test-Path $verFile) {
    $vtxt = (Get-Content -LiteralPath $verFile -Raw -Encoding UTF8).Trim()
    if ($vtxt) {
        try { [void](Parse-SemVer $vtxt); $cands.Add(($vtxt -replace "^[vV]", "")) } catch {}
    }
}
foreach ($t in @(git tag -l "v*")) {
    $ts = $t.Trim()
    if ($ts) {
        try { [void](Parse-SemVer $ts); $cands.Add(($ts -replace "^[vV]", "")) } catch {}
    }
}

$highest = "0.4.0"
if ($cands.Count -gt 0) {
    $highest = $cands[0]
    foreach ($c in $cands) {
        if ((Compare-SemVer $c $highest) -gt 0) { $highest = $c }
    }
}
$baseParsed = Parse-SemVer $highest

if ($Version) {
    $nextVer = (Parse-SemVer $Version).Clean
} else {
    switch ($Bump) {
        "major" { $nextVer = "$($baseParsed.Major + 1).0.0" }
        "minor" { $nextVer = "$($baseParsed.Major).$($baseParsed.Minor + 1).0" }
        default { $nextVer = "$($baseParsed.Major).$($baseParsed.Minor).$($baseParsed.Patch + 1)" }
    }
}
if ($Prerelease -and $nextVer -notmatch "-") {
    $nextVer = "$nextVer-rc.1"
}
$tag = "v$nextVer"

if (git tag -l $tag) {
    throw "本地已存在 Tag $tag"
}
if (-not $NoPush) {
    $remoteHit = git ls-remote --tags origin "refs/tags/$tag"
    if ($remoteHit) {
        throw "远端 origin 已存在 Tag $tag"
    }
}

Write-Host "  基准版本: $highest -> 目标版本: $nextVer (Tag: $tag)"
if ($DryRun) {
    Write-Host "[DryRun] 预检与版本计算完成，未修改文件或推送 Git。"
    exit 0
}

Write-Host "[3/6] 更新 VERSION 并创建 Git Tag ($tag)..."
[System.IO.File]::WriteAllText($verFile, "$nextVer`n", (New-Object System.Text.UTF8Encoding($false)))
git add VERSION
if ($LASTEXITCODE -ne 0) { throw "git add VERSION 失败" }

git commit -m "chore: release $tag [skip release]"
if ($LASTEXITCODE -ne 0) { throw "git commit 失败" }

$tagMsg = if ($Notes.Trim()) { "Release $tag`n`n$($Notes.Trim())" } else { "Release $tag" }
git tag -a $tag -m $tagMsg
if ($LASTEXITCODE -ne 0) { throw "git tag 失败" }

if ($NoPush) {
    Write-Host "[4/6] 已跳过推送 (-NoPush)。稍后可执行: git push origin HEAD && git push origin $tag"
    exit 0
}

Write-Host "[4/6] 推送分支与 Tag ($tag) 到 origin..."
$startedUtc = [DateTime]::UtcNow
$branch = (git rev-parse --abbrev-ref HEAD).Trim()
git push origin $branch
if ($LASTEXITCODE -ne 0) { throw "git push $branch 失败" }
git push origin $tag
if ($LASTEXITCODE -ne 0) { throw "git push $tag 失败" }

if ($SkipWait) {
    Write-Host "[5/6] 已跳过等待 (-SkipWait)。可稍后执行 .\release.ps1 -VerifyOnly -Version $nextVer 验证。"
    exit 0
}

Wait-ReleaseWorkflow -Tag $tag -StartedUtc $startedUtc -TimeoutSec $WaitTimeoutSec
Write-Host "[6/6] 验证最终 GitHub Release 制品..."
Assert-GitHubReleaseReady -Tag $tag -Ver $nextVer
Write-Host "发布成功并已完整验收：$tag"
