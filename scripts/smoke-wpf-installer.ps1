param(
    [string]$Installer = (Join-Path (Split-Path -Parent $PSScriptRoot) "dist\SORA-WPF-Setup.exe"),
    [switch]$TextTurn
)

$ErrorActionPreference = "Stop"
if ((Test-Path "HKCU:\Software\SORA\WPF") -or (Get-Process -Name Sora.Desktop -ErrorAction SilentlyContinue)) {
    throw "Run the installer smoke in an account without an installed or running WPF SORA."
}

Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class InstalledSora {
    private delegate bool Visitor(IntPtr window, IntPtr data);
    [DllImport("user32.dll")] private static extern bool EnumWindows(Visitor callback, IntPtr data);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out int pid);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr window, StringBuilder title, int max);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr window, uint message, IntPtr w, IntPtr l);
    public static IntPtr Window(int pid) {
        IntPtr found = IntPtr.Zero;
        EnumWindows((window, data) => {
            int owner;
            GetWindowThreadProcessId(window, out owner);
            if (owner != pid) return true;
            var title = new StringBuilder(80);
            GetWindowText(window, title, title.Capacity);
            if (title.ToString() != "SORA") return true;
            found = window;
            return false;
        }, IntPtr.Zero);
        return found;
    }
}
'@

function Wait-Sora($Probe, [string]$Failure, [int]$Seconds = 35) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt $Seconds) {
        $result = & $Probe
        if ($result) { return $result }
        Start-Sleep -Milliseconds 250
    }
    throw $Failure
}

function Find-Core {
    Get-CimInstance Win32_Process -Filter "Name = 'sora-core.exe'" |
        Where-Object { $_.ExecutablePath -eq $sidecar }
}

function Find-Control([string]$Name) {
    $window = [Windows.Automation.AutomationElement]::FromHandle($handle)
    $match = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::NameProperty, $Name)
    $window.FindFirst([Windows.Automation.TreeScope]::Descendants, $match)
}

$tempBase = Join-Path $env:LOCALAPPDATA "Temp\opencode"
if (-not (Test-Path $tempBase)) { $tempBase = [IO.Path]::GetTempPath() }
$staging = Join-Path $tempBase ("sora-wpf-install-smoke-" + [guid]::NewGuid().ToString("N"))
$install = Join-Path $staging "installed"
$data = Join-Path $staging "data"
$log = Join-Path $data "logs\core.log"
$executable = Join-Path $install "app\Sora.Desktop.exe"
$sidecar = Join-Path $install "app\backend\sora-core.exe"
$uninstall = Join-Path $install "Uninstall.exe"
$app = $null
$failure = $null
try {
    New-Item -ItemType Directory -Path $staging | Out-Null
    $setup = Start-Process (Resolve-Path $Installer) -ArgumentList "/S", "/D=$install" -Wait -PassThru
    if ($setup.ExitCode -ne 0 -or -not ((Test-Path $executable) -and (Test-Path $sidecar))) {
        throw "Silent WPF install failed (exit $($setup.ExitCode))."
    }
    $start = [Diagnostics.ProcessStartInfo]::new($executable, "--conversation")
    $start.UseShellExecute = $false
    foreach ($name in @("SORA_API_BASE", "SORA_API_TOKEN", "SORA_TEST_INPUT_WAV", "PYTHONPATH")) {
        $start.EnvironmentVariables.Remove($name)
    }
    $start.EnvironmentVariables["SORA_DATA_DIR"] = $data
    $app = [Diagnostics.Process]::Start($start)
    $health = Wait-Sora {
        if ($app.HasExited) { throw "The installed app exited before startup." }
        if (Test-Path $log) {
            $line = Select-String -Path $log -Pattern 'Uvicorn running on http://127\.0\.0\.1:(\d+)' |
                Select-Object -Last 1
            if ($line) {
                $port = $line.Matches[0].Groups[1].Value
                try { Invoke-RestMethod "http://127.0.0.1:$port/api/v1/health" -TimeoutSec 2 } catch {}
            }
        }
    } "The bundled Core did not report healthy. Check $log."
    $handle = Wait-Sora {
        $window = [InstalledSora]::Window($app.Id)
        if ($window -ne [IntPtr]::Zero) { $window }
    } "The installed native window did not open."
    if (@(Find-Core).Count -eq 0) { throw "The running sidecar is not the installed executable." }
    Write-Host "[smoke] Installed WPF launched its bundled Core; local model available: $($health.model.available)"
    if ($TextTurn) {
        [InstalledSora]::PostMessage($handle, 0x312, [IntPtr]0x534F, [IntPtr]::Zero) | Out-Null
        $composer = Wait-Sora {
            $element = Find-Control "Message to SORA"
            if ($element -and $element.Current.IsEnabled) { $element }
        } "The installed composer did not become ready."
        $composer.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue(
            "What is two plus two? Answer in one short sentence.")
        $send = Wait-Sora {
            $button = Find-Control "Send"
            if ($button -and $button.Current.IsEnabled) { $button }
        } "The installed Send button did not become ready."
        $send.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
        Wait-Sora {
            $window = [Windows.Automation.AutomationElement]::FromHandle($handle)
            $match = [Windows.Automation.PropertyCondition]::new(
                [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Text)
            foreach ($element in $window.FindAll([Windows.Automation.TreeScope]::Descendants, $match)) {
                if ($element.Current.Name -match '\b(four|4)\b') { return $element.Current.Name }
            }
        } "The installed app did not show the local-model reply." 60 |
            ForEach-Object { Write-Host "[smoke] Installed text reply: $_" }
    }
    [InstalledSora]::PostMessage($handle, 0x10, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
    if (-not $app.WaitForExit(15000)) { throw "The installed app did not exit normally." }
    if (@(Find-Core).Count -ne 0) { throw "The bundled Core outlived its owning shell." }
    Write-Host "[smoke] The shell and Core shut down."
    $app = [Diagnostics.Process]::Start($start)
    Wait-Sora {
        if ($app.HasExited) { throw "The app exited before the crash-recovery check." }
        @(Find-Core).Count -gt 0 -and [InstalledSora]::Window($app.Id) -ne [IntPtr]::Zero
    } "The bundled app did not restart." | Out-Null
    Stop-Process -Id $app.Id
    $app.WaitForExit()
    Wait-Sora { @(Find-Core).Count -eq 0 } "Core did not stop after the owner was terminated." 18 | Out-Null
    Write-Host "[smoke] Core also shut down after the test shell was terminated."
} catch {
    $failure = $_
    throw
} finally {
    if ($app -and -not $app.HasExited) {
        Stop-Process -Id $app.Id
        $app.WaitForExit()
    }
    if (Test-Path $uninstall) {
        try {
            Wait-Sora { @(Find-Core).Count -eq 0 } "Bundled Core did not release its files for uninstall." 18 | Out-Null
            $result = Start-Process $uninstall -ArgumentList "/S" -Wait -PassThru
            if ($result.ExitCode -ne 0 -or (Test-Path $executable)) { throw "Silent uninstall failed: $staging" }
            if (Test-Path "HKCU:\Software\SORA\WPF") { throw "The test install registration remains." }
            if ((Test-Path $data) -and -not (Test-Path $log)) { throw "Uninstall removed the private run logs." }
            Write-Host "[smoke] Silent uninstall passed and preserved user data."
        } catch {
            if (-not $failure) { throw }
            Write-Warning $_.Exception.Message
        }
    }
    Write-Host "[smoke] Isolated logs and state: $staging"
}
