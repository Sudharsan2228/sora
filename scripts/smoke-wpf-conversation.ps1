# UI Automation smoke for SORA's own window against local Ollama and an isolated Core.
param(
    [switch]$Microphone,
    [switch]$WorkspaceDemo,
    [ValidateSet("Debug", "Release")]
    [string]$Configuration = "Debug"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"
$wpf = Join-Path $root "windows\Sora.Desktop\bin\$Configuration\net8.0-windows\Sora.Desktop.exe"
$temp = Join-Path $env:LOCALAPPDATA ("Temp\opencode\sora-wpf-smoke-" + [guid]::NewGuid().ToString("N"))
if (-not (Test-Path $wpf)) { throw "Build the WPF $Configuration project first." }
$targetPath = [IO.Path]::GetFullPath($wpf)
if (Get-Process -Name "Sora.Desktop" -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $targetPath }) { throw "Close the existing WPF $Configuration shell first." }

Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class SoraWpfSmoke {
  private delegate bool WindowVisitor(IntPtr window, IntPtr data);
  [DllImport("user32.dll")] private static extern bool EnumWindows(WindowVisitor visitor, IntPtr data);
  [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out int pid);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)]
  private static extern int GetWindowText(IntPtr window, StringBuilder title, int max);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr window, uint message, IntPtr w, IntPtr l);
  public static IntPtr Find(int pid) {
    IntPtr result = IntPtr.Zero;
    return Find(pid, "SORA");
  }
  public static IntPtr Find(int pid, string targetTitle) {
    IntPtr result = IntPtr.Zero;
    EnumWindows((window, _) => {
      int owner;
      GetWindowThreadProcessId(window, out owner);
      if (owner != pid) return true;
      var title = new StringBuilder(40);
      GetWindowText(window, title, title.Capacity);
      if (title.ToString() != targetTitle) return true;
      result = window; return false;
    }, IntPtr.Zero);
    return result;
  }
  public static string[] Titles(int pid) {
    var titles = new List<string>();
    EnumWindows((window, _) => {
      int owner;
      GetWindowThreadProcessId(window, out owner);
      if (owner != pid) return true;
      var title = new StringBuilder(128);
      GetWindowText(window, title, title.Capacity);
      titles.Add(title.ToString());
      return true;
    }, IntPtr.Zero);
    return titles.ToArray();
  }
}
'@

function Wait-For($Probe, [string]$Failure, [int]$Seconds = 25) {
    $deadline = [Diagnostics.Stopwatch]::StartNew()
    while ($deadline.Elapsed.TotalSeconds -lt $Seconds) {
        $value = & $Probe
        if ($value) { return $value }
        Start-Sleep -Milliseconds 250
    }
    throw $Failure
}

function Find-Control([string]$Name) {
    $window = [Windows.Automation.AutomationElement]::FromHandle($handle)
    $condition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::NameProperty, $Name)
    return $window.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
}

function Invoke-Control([string]$Name) {
    $button = Wait-For { $element = Find-Control $Name; if ($element -and $element.Current.IsEnabled) { $element } } "Missing enabled control: $Name"
    $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
}

$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = $listener.LocalEndpoint.Port
$listener.Stop()
$env:SORA_API_BASE = "http://127.0.0.1:$port"
$env:SORA_PORT = "$port"
$env:SORA_HOST = "127.0.0.1"
$env:SORA_API_TOKEN = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
$env:SORA_DATA_DIR = $temp
$env:SORA_VOICE_PYTHON = Join-Path $root "voice\.venv\Scripts\python.exe"
$env:SORA_VOICE_SOURCE_DIR = Join-Path $root "voice\src"
$headers = @{ Authorization = "Bearer $env:SORA_API_TOKEN" }
$api = "$env:SORA_API_BASE/api/v1"
$core = $null
$app = $null
$handle = [IntPtr]::Zero
try {
    New-Item -ItemType Directory -Force -Path $temp | Out-Null
    if ($WorkspaceDemo) {
        $demo = Join-Path $temp "workspace\phase4-demo"
        New-Item -ItemType Directory -Force -Path $demo | Out-Null
        Set-Content (Join-Path $demo "check.cjs") -Encoding Ascii -Value 'setTimeout(() => process.exit(0), 45000);'
    }
    if ($Microphone) {
        $models = Join-Path $env:LOCALAPPDATA "SORA\models"
        $voices = Join-Path $env:LOCALAPPDATA "SORA\voices"
        if (-not (Test-Path $models)) { throw "Local voice assets were not found." }
        if (-not (Test-Path $voices)) { throw "Local voice profiles were not found." }
        New-Item -ItemType Junction -Path (Join-Path $temp "models") -Target $models | Out-Null
        Copy-Item -Path $voices -Destination $temp -Recurse
    }
    $core = Start-Process $python -ArgumentList "-m","sora" -WorkingDirectory $backend -PassThru
    Wait-For {
        if ($core.HasExited) { throw "The test Core exited." }
        try { Invoke-RestMethod "$api/system/info" -Headers $headers -TimeoutSec 1 } catch {}
    } "The test Core did not start." | Out-Null
    $app = Start-Process $wpf -PassThru
    $handle = Wait-For {
        $found = [SoraWpfSmoke]::Find($app.Id)
        if ($found -ne [IntPtr]::Zero) { $found }
    } "The WPF island window did not start."
    # Presence may start in the 64x3 ceiling-rest sliver while a normal app is
    # focused; the hotkey wakes SORA into the expanded voice-and-chat surface.
    [SoraWpfSmoke]::PostMessage($handle, 0x312, [IntPtr]0x534F, [IntPtr]::Zero) | Out-Null
    $composer = Wait-For {
        $element = Find-Control "Message to SORA"
        if ($element -and $element.Current.IsEnabled) { $element }
    } "The WPF composer did not open or never became ready."
    Wait-For { Find-Control "Ready when you are." } "The empty conversation greeting did not appear." | Out-Null
    $secondaryTranscript = [SoraWpfSmoke]::Find($app.Id, "SORA transcript")
    if ($secondaryTranscript -ne [IntPtr]::Zero) {
        throw "The removed compact transcript window is still opening."
    }
    $composer.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue(
        "What is two plus two? Answer in one short sentence.")
    Invoke-Control "Send"
    Wait-For { Find-Control "Thinking" } "The island did not show its active thinking state." 8 | Out-Null
    Write-Host "[smoke] The island showed its thinking state in the foreground."
    Wait-For {
        $island = [Windows.Automation.AutomationElement]::FromHandle($handle)
        $text = $island.FindAll([Windows.Automation.TreeScope]::Descendants,
            [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,
                [Windows.Automation.ControlType]::Text))
        foreach ($element in $text) {
            if ($element.Current.Name -match '\b(four|4)\b') { return $element.Current.Name }
        }
    } "The assistant answer did not appear in the foreground island." 45 | ForEach-Object { Write-Host "[smoke] Island showed: $_" }

    if ($WorkspaceDemo) {
        $composer = Wait-For { Find-Control "Message to SORA" } "The workspace-demo composer did not appear."
        $composer.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue(
            "Prepare my development workspace. List the folder phase4-demo, then open that folder in VS Code " +
            "(app_id vscode, expected process Code.exe), then start phase4-demo/check.cjs using Node " +
            "(runtime node, expected process node.exe) with no arguments. Use these exact relative paths. " +
            "Do not modify files, terminate processes, or run any other commands.")
        Invoke-Control "Send"
        $task = Wait-For {
            $tasks = Invoke-RestMethod "$api/tasks?limit=1" -Headers $headers
            $tasks | Where-Object id | Select-Object -First 1
        } "Core did not start a workspace task." 45
        $taskId = $task.id
        $approved = @{}
        $deadline = [Diagnostics.Stopwatch]::StartNew()
        while ($deadline.Elapsed.TotalSeconds -lt 100) {
            $task = Invoke-RestMethod "$api/tasks/$taskId" -Headers $headers
            if ($task.status -eq "completed") { break }
            if ($task.status -in @("blocked", "failed", "cancelled")) {
                throw "Workspace demo $($task.status): $($task.error_code) $($task.error_message)"
            }
            $approvals = Invoke-RestMethod "$api/approvals?task_id=$taskId&status=pending" -Headers $headers
            $pending = $approvals | Where-Object { $_.id -and -not $approved.ContainsKey($_.id) } |
                Select-Object -First 1
            if ($pending) {
                $action = $pending.request
                $argsForAction = $action.arguments
                $keys = @($argsForAction.PSObject.Properties.Name)
                $valid = switch ($action.skill_slug) {
                    'windows.launch_app' {
                        $keys.Count -eq 2 -and $argsForAction.app_id -eq 'vscode' -and
                            $argsForAction.workspace_path -eq 'phase4-demo'
                    }
                    'windows.start_process' {
                        $keys.Count -le 3 -and $argsForAction.runtime -eq 'node' -and
                            $argsForAction.workspace_path -eq 'phase4-demo/check.cjs' -and
                            (-not $argsForAction.arguments)
                    }
                    default { $false }
                }
                if (-not $valid) { throw "The real model proposed an unexpected action: $($action.skill_slug)." }
                if (-not (Find-Control "Message to SORA")) {
                    [SoraWpfSmoke]::PostMessage($handle, 0x312, [IntPtr]0x534F, [IntPtr]::Zero) | Out-Null
                }
                $reviewText = Wait-For {
                    $review = Find-Control "Exact action and approval details"
                    if ($review -and $review.Current.HelpText.Contains($action.skill_slug) -and
                        $review.Current.HelpText.Contains($argsForAction.workspace_path)) {
                        return $review.Current.HelpText
                    }
                    $island = [Windows.Automation.AutomationElement]::FromHandle($handle)
                    $search = [Windows.Automation.PropertyCondition]::new(
                        [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Text)
                    foreach ($line in $island.FindAll([Windows.Automation.TreeScope]::Descendants, $search)) {
                        $content = $line.Current.Name
                        if ($content -and $content.Contains($action.skill_slug) -and
                            $content.Contains($argsForAction.workspace_path)) { return $content }
                    }
                } "The island did not show the exact action and workspace path."
                Invoke-Control "Approve"
                $approved[$pending.id] = $action.skill_slug
                Write-Host "[smoke] Island approved $($action.skill_slug) for $($argsForAction.workspace_path)."
            }
            Start-Sleep -Milliseconds 350
        }
        if ($task.status -ne "completed" -or $approved.Count -ne 2) {
            throw "Expected a completed task with two explicit WPF approvals. Actual status: $($task.status)."
        }
        $skills = @($task.plan.steps | Where-Object status -eq 'verified' | ForEach-Object skill_slug)
        foreach ($skill in @("fs.list_directory", "windows.launch_app", "windows.start_process")) {
            if ($skills -notcontains $skill) { throw "The real plan did not verify $skill." }
        }
        $timeline = Invoke-RestMethod "$api/tasks/$taskId/timeline" -Headers $headers
        $timeline | ConvertTo-Json -Depth 16 | Set-Content (Join-Path $temp "phase4-timeline.json") -Encoding UTF8
        Write-Host "[smoke] Workspace demo $taskId verified the folder and both real Windows launches."
    }

    if ($Microphone) {
        Invoke-Control "Start voice conversation"
        Wait-For {
            $voice = Invoke-RestMethod "$api/voice/status" -Headers $headers
            if ($voice.last_error -and -not $voice.session.active) { throw $voice.last_error.message }
            if ($voice.worker.connected -and $voice.session.active -and $voice.active_profile_id) { $voice }
        } "The real microphone and selected voice profile did not start." 80 | Out-Null
        # The chat may have collapsed on focus loss while the worker loaded, which
        # already yields the standalone capsule. If it is still expanded, collapse
        # it explicitly and verify voice stays active in the standalone capsule.
        Start-Sleep -Milliseconds 400
        if (Find-Control "Collapse chat") { Invoke-Control "Collapse chat" }
        Wait-For { Find-Control "Mute microphone and stop listening" } "The standalone voice capsule did not stay active after collapsing chat." 8 | Out-Null
        Write-Host "[smoke] Active voice survived chat collapse in the standalone capsule."
        Invoke-Control "Mute microphone and stop listening"
        Wait-For {
            $voice = Invoke-RestMethod "$api/voice/status" -Headers $headers
            if (-not $voice.session.active) { $voice }
        } "The microphone session did not stop." | Out-Null
        Wait-For { Find-Control "Start voice after microphone is permitted" } "The muted presentation did not appear after stopping capture." 6 | Out-Null
        Write-Host "[smoke] The WPF voice control activated the selected profile, kept voice on chat collapse, and stopped the real Voice Worker session."
    }
} finally {
    if ($app -and -not $app.HasExited) {
        if ($handle -ne [IntPtr]::Zero) {
            [SoraWpfSmoke]::PostMessage($handle, 0x10, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
        }
        if (-not $app.WaitForExit(6000)) { $app.Kill() }
    }
    if ($core -and -not $core.HasExited) { & taskkill.exe /PID "$($core.Id)" /T /F | Out-Null }
    Write-Host "[smoke] Isolated data: $temp"
}
