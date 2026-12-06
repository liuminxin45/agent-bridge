<#
.SYNOPSIS
    将 D:\Leo\agent-bridge 源码安全部署到独立运行目录 D:\Services\AgentBridge，
    并通过 /api/admin/restart 触发优雅排空重启（不强杀正在运行的 Agent 会话）。
#>
param(
    [string]$SourceDir = $PSScriptRoot,
    [string]$TargetDir = "D:\Services\AgentBridge",
    [int]$Port = 8765,
    [string]$HostAddr = "0.0.0.0",
    [switch]$SkipRestart,
    [switch]$ForceRestart,
    [switch]$Rollback
)

$ErrorActionPreference = "Stop"

$CodeFiles = @(
    "VERSION",
    "agy_bridge.py",
    "bridge_supervisor.py",
    "index.html",
    "attachments.py",
    "workspace_fs.py",
    "wb_api.py",
    "wb_bridge.py",
    "wb_bridge.cjs",
    "deploy.ps1",
    "install_keepalive.ps1",
    "autostart.vbs",
    "setup_firewall.ps1"
)

$CodeDirs = @(
    "bridge",
    "static"
)

$RuntimeFiles = @(
    "nodes.json",
    "mirror_cache.json"
)

function Test-CodePreflight([string]$Dir) {
    Write-Host "[1/4] 校验源码语法 (Python + bridge/*.py + HTML/Static JS)..."
    $pyFiles = @("agy_bridge.py", "bridge_supervisor.py", "attachments.py", "workspace_fs.py", "wb_api.py", "wb_bridge.py") |
        ForEach-Object { Join-Path $Dir $_ } | Where-Object { Test-Path $_ }
    $bridgeDir = Join-Path $Dir "bridge"
    if (Test-Path $bridgeDir) {
        $pyFiles += Get-ChildItem -Path $bridgeDir -Filter "*.py" -File | ForEach-Object { $_.FullName }
    }
    python -m py_compile @pyFiles
    if ($LASTEXITCODE -ne 0) { throw "Python 语法校验失败" }

    $idx = Join-Path $Dir "index.html"
    if (Get-Command node -ErrorAction SilentlyContinue) {
        if (Test-Path $idx) {
            $env:AGENT_BRIDGE_IDX_PATH = $idx
            $jsCheck = @'
const fs = require('fs');
const html = fs.readFileSync(process.env.AGENT_BRIDGE_IDX_PATH, 'utf8');
const scripts = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)];
let idx = 0;
for (const m of scripts) {
  const code = m[1].trim();
  if (!code) continue;
  idx++;
  new Function(code);
}
console.log('JS_SYNTAX_OK scripts=' + idx);
'@
            $jsCheck | node -
            if ($LASTEXITCODE -ne 0) { throw "index.html JS 语法校验失败" }
        }
        $jsFiles = @()
        $wbCjs = Join-Path $Dir "wb_bridge.cjs"
        if (Test-Path $wbCjs) { $jsFiles += $wbCjs }
        $swJs = Join-Path $Dir "static\sw.js"
        if (Test-Path $swJs) { $jsFiles += $swJs }
        $appDir = Join-Path $Dir "static\app"
        if (Test-Path $appDir) {
            $jsFiles += Get-ChildItem -Path $appDir -Filter "*.js" -File | ForEach-Object { $_.FullName }
        }
        foreach ($jf in $jsFiles) {
            node --check $jf
            if ($LASTEXITCODE -ne 0) { throw "JS 语法校验失败: $jf" }
        }
        Write-Host ("  Static/CJS JS_CHECK_OK files={0}" -f $jsFiles.Count)
    }
}

function Copy-CleanCodeDir([string]$Src, [string]$Dst) {
    if (Test-Path $Dst) {
        Remove-Item -LiteralPath $Dst -Recurse -Force -ErrorAction Stop
    }
    New-Item -ItemType Directory -Path $Dst -Force | Out-Null
    Get-ChildItem -LiteralPath $Src -Force | Where-Object { $_.Name -ne "__pycache__" } | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $Dst $_.Name) -Recurse -Force
    }
}

function Invoke-Rollback([string]$DeployDir) {
    $relRoot = Join-Path $DeployDir "_releases"
    if (-not (Test-Path $relRoot)) { throw "未找到回滚目录: $relRoot" }
    $latest = Get-ChildItem $relRoot -Directory | Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { throw "没有可用的历史快照可回滚" }
    Write-Host "正在从快照回滚: $($latest.FullName) -> $DeployDir"
    foreach ($f in $CodeFiles) {
        $src = Join-Path $latest.FullName $f
        if (Test-Path $src) {
            Copy-Item -LiteralPath $src -Destination (Join-Path $DeployDir $f) -Force
        }
    }
    foreach ($d in $CodeDirs) {
        $dirSrc = Join-Path $latest.FullName $d
        $dirDst = Join-Path $DeployDir $d
        if (Test-Path $dirSrc) {
            Copy-CleanCodeDir $dirSrc $dirDst
        } elseif ($d -eq "bridge" -and (Test-Path $dirDst)) {
            Remove-Item -LiteralPath $dirDst -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($Rollback) {
    Invoke-Rollback $TargetDir
} else {
    Test-CodePreflight $SourceDir

    Write-Host "[2/4] 准备运行目录与快照备份: $TargetDir"
    New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null

    # 首次初始化：如果运行目录尚未有配置/运行数据，从源码目录迁移（后续发版绝不覆盖）
    foreach ($rf in $RuntimeFiles) {
        $src = Join-Path $SourceDir $rf
        $dst = Join-Path $TargetDir $rf
        if ((Test-Path $src) -and -not (Test-Path $dst)) {
            Copy-Item -LiteralPath $src -Destination $dst -Force
            Write-Host "  初始化迁移运行文件: $rf"
        }
    }
    $srcData = Join-Path $SourceDir "data"
    $dstData = Join-Path $TargetDir "data"
    if ((Test-Path $srcData) -and -not (Test-Path $dstData)) {
        Copy-Item -LiteralPath $srcData -Destination $dstData -Recurse -Force
        Write-Host "  初始化迁移运行目录: data\"
    } elseif (-not (Test-Path $dstData)) {
        New-Item -ItemType Directory -Path $dstData -Force | Out-Null
    }

    # 备份当前已部署代码（保留最近 5 份用于回滚）
    $existingBridge = Join-Path $TargetDir "agy_bridge.py"
    if (Test-Path $existingBridge) {
        $relRoot = Join-Path $TargetDir "_releases"
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        $snapDir = Join-Path $relRoot $stamp
        New-Item -ItemType Directory -Path $snapDir -Force | Out-Null
        foreach ($f in $CodeFiles) {
            $cur = Join-Path $TargetDir $f
            if (Test-Path $cur) { Copy-Item -LiteralPath $cur -Destination (Join-Path $snapDir $f) -Force }
        }
        foreach ($d in $CodeDirs) {
            $curDir = Join-Path $TargetDir $d
            if (Test-Path $curDir) {
                Copy-CleanCodeDir $curDir (Join-Path $snapDir $d)
            }
        }
        $oldSnaps = Get-ChildItem $relRoot -Directory | Sort-Object Name -Descending | Select-Object -Skip 5
        foreach ($old in $oldSnaps) { Remove-Item -LiteralPath $old.FullName -Recurse -Force -ErrorAction SilentlyContinue }
        Write-Host "  已保存回滚快照: $snapDir"
    }

    Write-Host "[3/4] 同步代码文件到 $TargetDir"
    foreach ($f in $CodeFiles) {
        $src = Join-Path $SourceDir $f
        if (Test-Path $src) {
            Copy-Item -LiteralPath $src -Destination (Join-Path $TargetDir $f) -Force
        }
    }
    foreach ($d in $CodeDirs) {
        $srcDir = Join-Path $SourceDir $d
        if (Test-Path $srcDir) {
            Copy-CleanCodeDir $srcDir (Join-Path $TargetDir $d)
        }
    }
}

if ($SkipRestart) {
    Write-Host "[4/4] 已跳过服务重启 (-SkipRestart)。"
    exit 0
}

Write-Host "[4/4] 请求运行中服务优雅排空重启 (http://127.0.0.1:$Port/api/admin/restart)..."
$statusUrl = "http://127.0.0.1:$Port/api/admin/status"
$restartUrl = "http://127.0.0.1:$Port/api/admin/restart"
$body = @{
    reason = $(if ($Rollback) { "rollback" } else { "deploy" })
    force = [bool]$ForceRestart
    grace_s = 2.0
} | ConvertTo-Json -Compress

try {
    $st = Invoke-RestMethod -Uri $statusUrl -TimeoutSec 4 -ErrorAction Stop
    $resp = Invoke-RestMethod -Uri $restartUrl -Method Post -ContentType "application/json" -Body $body -TimeoutSec 5 -ErrorAction Stop
    Write-Host ("  已受理重启: mode={0}, active_count={1}, supervised={2}, dir={3}" -f $resp.mode, $resp.active_count, $resp.supervised, $resp.here)
    if ($resp.active_count -gt 0) {
        $ids = ($resp.active_turns | ForEach-Object { "$($_.agent):$($_.id)" }) -join ", "
        Write-Host "  当前仍有活跃会话 ($ids)，服务将在这些会话全部结束后自动热重启，绝不中断当前回复。"
    } else {
        Write-Host "  当前无活跃会话，等待新进程就绪..."
        $oldPid = $resp.pid
        $ok = $false
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 350
            try {
                $st2 = Invoke-RestMethod -Uri $statusUrl -TimeoutSec 2 -ErrorAction Stop
                if ($st2.ok -and $st2.pid -ne $oldPid) {
                    Write-Host ("  新进程已上线: pid={0}, dir={1}, supervised={2}" -f $st2.pid, $st2.here, $st2.supervised)
                    $ok = $true
                    break
                }
            } catch {}
        }
        if (-not $ok) {
            Write-Warning "  重启已调度，但 10 秒内未观测到新 PID（请检查 $TargetDir\data\supervisor.log）"
        }
    }
} catch {
    Write-Warning "  目标端口 $Port 未响应 /api/admin/restart：$($_.Exception.Message)"
    Write-Host "  注意：如果当前仍运行着旧版未支持 /api/admin/restart 的桥接进程，请勿在当前 Agent 会话内强杀 8765，请使用独立切流任务或在外部终端重启。"
    exit 1
}
