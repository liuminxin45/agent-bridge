<#
.SYNOPSIS
    本地一键发版脚本：运行预检 -> 更新 VERSION -> 提交并打 Tag -> 推送至 GitHub 触发 Release 自动构建。
.EXAMPLE
    .\release.ps1                 # patch 自动递增 (0.4.0 -> 0.4.1)
    .\release.ps1 -Bump minor     # minor 递增 (0.4.0 -> 0.5.0)
    .\release.ps1 -Version 0.5.0  # 指定版本号
    .\release.ps1 -DryRun         # 仅预览不提交不推送
#>
param(
    [ValidateSet("patch", "minor", "major")]
    [string]$Bump = "patch",
    [string]$Version = "",
    [switch]$DryRun,
    [switch]$NoPush,
    [switch]$AllowDirty
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Parse-SemVer([string]$Raw) {
    $s = ($Raw -replace "^v", "").Trim()
    if ($s -notmatch "^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$") {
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

$statusLines = @(git status --porcelain)
if (-not $AllowDirty -and $statusLines.Count -gt 0) {
    throw "当前工作区有未提交变更，请先提交/暂存，或传入 -AllowDirty 跳过此检查。"
}

Write-Host "[1/4] 执行发版前语法预检 (scripts/build_release.py --check-only)..."
python scripts\build_release.py --check-only
if ($LASTEXITCODE -ne 0) { throw "预检失败" }

Write-Host "[2/4] 计算发布版本号..."
$verFile = Join-Path $PSScriptRoot "VERSION"
$curRaw = if (Test-Path $verFile) { (Get-Content -LiteralPath $verFile -Raw -Encoding UTF8).Trim() } else { "0.4.0" }
$curParsed = Parse-SemVer $curRaw

if ($Version) {
    $nextVer = (Parse-SemVer $Version).Clean
} else {
    switch ($Bump) {
        "major" { $nextVer = "$($curParsed.Major + 1).0.0" }
        "minor" { $nextVer = "$($curParsed.Major).$($curParsed.Minor + 1).0" }
        default { $nextVer = "$($curParsed.Major).$($curParsed.Minor).$($curParsed.Patch + 1)" }
    }
}
$tag = "v$nextVer"

$existingLocalTag = git tag -l $tag
if ($existingLocalTag) {
    throw "本地已存在 Tag $tag"
}

Write-Host "  当前版本: $($curParsed.Clean) -> 目标版本: $nextVer (Tag: $tag)"
if ($DryRun) {
    Write-Host "[DryRun] 预检与版本计算完成，未修改文件或提交 Git。"
    exit 0
}

Write-Host "[3/4] 更新 VERSION 并创建 Git Tag ($tag)..."
[System.IO.File]::WriteAllText($verFile, "$nextVer`n", (New-Object System.Text.UTF8Encoding($false)))
git add VERSION
if ($LASTEXITCODE -ne 0) { throw "git add VERSION 失败" }

git commit -m "chore: release $tag [skip release]"
if ($LASTEXITCODE -ne 0) { throw "git commit 失败" }

git tag -a $tag -m "Release $tag"
if ($LASTEXITCODE -ne 0) { throw "git tag 失败" }

if ($NoPush) {
    Write-Host "[4/4] 已跳过推送 (-NoPush)。稍后可执行: git push origin HEAD && git push origin $tag"
    exit 0
}

Write-Host "[4/4] 推送分支与 Tag 到 origin，GitHub Actions 将自动打包发布 Release..."
$branch = (git rev-parse --abbrev-ref HEAD).Trim()
git push origin $branch
if ($LASTEXITCODE -ne 0) { throw "git push $branch 失败" }
git push origin $tag
if ($LASTEXITCODE -ne 0) { throw "git push $tag 失败" }
Write-Host "发布已触发：$tag"
