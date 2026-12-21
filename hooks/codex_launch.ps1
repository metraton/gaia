# Runs a Gaia hook entry for Codex on Windows, the port of codex_launch.sh:
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File codex_launch.ps1 <Event> <entry>
# Stdin and stdout are copied as raw bytes: a text writer would add a UTF-8 BOM the hook cannot parse.
# PreToolUse and PermissionRequest are gates: the hook runs under a 55 s deadline, codex_floor.py turns every
# outcome but a pass into a JSON deny, and a gate that cannot start the floor prints a fixed deny itself.
param([string]$HookEvent, [string]$Entry)

$root = Split-Path -Parent $PSScriptRoot
$deadline = 55
$env:GAIA_HOST = 'codex'
$env:PYTHONUTF8 = '1'
$env:GAIA_STORE_ENTRY_POINT = 'hooks'
$gate = $HookEvent -eq 'PreToolUse' -or $HookEvent -eq 'PermissionRequest'

function Write-Bytes([byte[]]$bytes) {
    $stdout = [Console]::OpenStandardOutput()
    $stdout.Write($bytes, 0, $bytes.Length)
    $stdout.Flush()
}

function Deny([string]$why) {
    $reason = ($why -replace '[\\"]', "'")
    if ($HookEvent -eq 'PermissionRequest') {
        $text = '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"GAIA_FLOOR ' + $reason + '"}}}' + "`n"
    } else {
        $text = '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"GAIA_FLOOR ' + $reason + '"}}' + "`n"
    }
    Write-Bytes ([Text.Encoding]::UTF8.GetBytes($text))
    exit 0
}

function Find-Python {
    foreach ($candidate in @(@('python3'), @('python'), @('py', '-3'))) {
        $command = Get-Command $candidate[0] -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $command) { continue }
        $prefix = @($candidate | Select-Object -Skip 1)
        & $command.Source @prefix -c 'import sys; sys.exit(sys.version_info[0] != 3)' 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return , (@($command.Source) + $prefix) }
    }
    return $null
}

function Invoke-Python([string[]]$python, [string[]]$arguments, [byte[]]$stdin, [int]$seconds) {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $python[0]
    $info.Arguments = ((@($python | Select-Object -Skip 1) + $arguments | ForEach-Object { '"' + $_ + '"' }) -join ' ')
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.CreateNoWindow = $true
    $process = [System.Diagnostics.Process]::Start($info)
    $out = New-Object System.IO.MemoryStream
    $outTask = $process.StandardOutput.BaseStream.CopyToAsync($out)
    $errTask = $process.StandardError.ReadToEndAsync()
    $process.StandardInput.BaseStream.Write($stdin, 0, $stdin.Length)
    $process.StandardInput.Close()
    if ($seconds -gt 0 -and -not $process.WaitForExit($seconds * 1000)) {
        try { $process.Kill() } catch { }
        return @{ Rc = 124; Out = [byte[]]@(); Err = '' }
    }
    $process.WaitForExit()
    $outTask.Wait()
    return @{ Rc = $process.ExitCode; Out = $out.ToArray(); Err = $errTask.Result }
}

try {
    $buffer = New-Object System.IO.MemoryStream
    [Console]::OpenStandardInput().CopyTo($buffer)
    $stdin = $buffer.ToArray()
    $python = Find-Python
    if (-not $python) {
        if ($gate) { Deny 'no Python 3 found on PATH (tried python3, python, py -3)' }
        [Console]::Error.WriteLine('gaia: no Python 3 found on PATH (tried python3, python, py -3)')
        exit 1
    }
    $script = Join-Path $root $Entry
    if (-not $gate) {
        $run = Invoke-Python $python @($script) $stdin 0
        Write-Bytes $run.Out
        [Console]::Error.Write($run.Err)
        exit $run.Rc
    }
    $run = Invoke-Python $python @($script) $stdin $deadline
    $folder = Join-Path ([IO.Path]::GetTempPath()) ('gaia-codex-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $folder | Out-Null
    [IO.File]::WriteAllBytes((Join-Path $folder 'out'), $run.Out)
    [IO.File]::WriteAllText((Join-Path $folder 'err'), $run.Err)
    $floor = Invoke-Python $python @((Join-Path $root 'hooks\codex_floor.py'), $folder, [string]$run.Rc, [string]$deadline, $HookEvent) ([byte[]]@()) 0
    Remove-Item -Recurse -Force $folder -ErrorAction SilentlyContinue
    if ($floor.Rc -ne 0) { Deny ('the floor check exited ' + $floor.Rc + ' after the hook exited ' + $run.Rc) }
    Write-Bytes $floor.Out
    exit 0
} catch {
    if ($gate) { Deny ('the launcher could not run the hook: ' + $_.Exception.Message) }
    [Console]::Error.WriteLine('gaia: the launcher could not run the hook: ' + $_.Exception.Message)
    exit 1
}
