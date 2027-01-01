# Native WPF voice/device setup smoke against an isolated Core and the local
# provisioned voice assets. It does not claim microphone or speaker quality.
param(
    [ValidateSet("Debug", "Release")]
    [string]$Configuration = "Release"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"
$wpf = Join-Path $root "windows\Sora.Desktop\bin\$Configuration\net8.0-windows\Sora.Desktop.exe"
$temp = Join-Path $env:LOCALAPPDATA ("Temp\opencode\sora-wpf-voice-setup-" + [guid]::NewGuid().ToString("N"))
if (-not (Test-Path $wpf)) { throw "Build the WPF $Configuration project first." }
if (Get-Process -Name "Sora.Desktop" -ErrorAction SilentlyContinue) {
    throw "Close the existing SORA WPF shell first."
}
$voiceTitle = "SORA " + [char]0x00B7 + " Voice setup"
$models = Join-Path $env:LOCALAPPDATA "SORA\models"
$voices = Join-Path $env:LOCALAPPDATA "SORA\voices"
foreach ($asset in @("models\kokoro\kokoro-v1.0.int8.onnx", "models\kokoro\voices-v1.0.bin")) {
    if (-not (Test-Path (Join-Path $env:LOCALAPPDATA "SORA\$asset"))) {
        throw "Missing $asset. Run scripts\setup-kokoro.ps1 first."
    }
}
if (-not (Test-Path (Join-Path $voices "sora_heart\profile.json"))) {
    throw "Missing the stock sora_heart profile. Run scripts\setup-kokoro.ps1 first."
}

Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class SoraVoiceWindowSmoke {
  private delegate bool Visitor(IntPtr window, IntPtr data);
  [DllImport("user32.dll")] private static extern bool EnumWindows(Visitor visitor, IntPtr data);
  [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out int pid);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)]
  private static extern int GetWindowText(IntPtr window, StringBuilder title, int max);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr window, uint message, IntPtr w, IntPtr l);
  public static IntPtr Find(int pid, string targetTitle) {
    IntPtr result = IntPtr.Zero;
    EnumWindows((window, _) => {
      int owner; GetWindowThreadProcessId(window, out owner);
      if (owner != pid) return true;
      var title = new StringBuilder(128); GetWindowText(window, title, title.Capacity);
      if (title.ToString() != targetTitle) return true;
      result = window; return false;
    }, IntPtr.Zero);
    return result;
  }
}
'@

function Wait-For($Probe, [string]$Failure, [int]$Seconds = 25) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($clock.Elapsed.TotalSeconds -lt $Seconds) {
        $value = & $Probe
        if ($value) { return $value }
        Start-Sleep -Milliseconds 250
    }
    throw $Failure
}

function Find-WindowControl($RootElement, [string]$Name) {
    $condition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::NameProperty, $Name)
    return $RootElement.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
}

function Invoke-WindowControl($RootElement, [string]$Name) {
    $button = Wait-For {
        $element = Find-WindowControl $RootElement $Name
        if ($element -and $element.Current.IsEnabled) { $element }
    } "Missing enabled control: $Name"
    $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
}

function Find-TextContaining($RootElement, [string]$Fragment) {
    $condition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Text)
    foreach ($element in $RootElement.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)) {
        if ($element.Current.Name -and $element.Current.Name.Contains($Fragment)) { return $element }
    }
}

function Wait-TextContaining($RootElement, [string]$Fragment) {
    return Wait-For { Find-TextContaining $RootElement $Fragment } "The voice window never showed text containing: $Fragment"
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
try {
    New-Item -ItemType Directory -Force -Path $temp | Out-Null
    New-Item -ItemType Junction -Path (Join-Path $temp "models") -Target $models | Out-Null
    Copy-Item -Path $voices -Destination $temp -Recurse
    $core = Start-Process $python -ArgumentList "-m","sora" -WorkingDirectory $backend -PassThru
    Wait-For {
        if ($core.HasExited) { throw "The test Core exited." }
        try { Invoke-RestMethod "$api/system/info" -Headers $headers -TimeoutSec 1 } catch {}
    } "The test Core did not start." | Out-Null

    $app = Start-Process $wpf -ArgumentList "--voice-setup" -PassThru
    $windowHandle = Wait-For {
        $found = [SoraVoiceWindowSmoke]::Find($app.Id, $voiceTitle)
        if ($found -ne [IntPtr]::Zero) { $found }
    } "The WPF voice setup window did not open."
    $window = [Windows.Automation.AutomationElement]::FromHandle($windowHandle)

    Wait-TextContaining $window "Voice Worker:" | Out-Null
    Wait-TextContaining $window "Active profile:" | Out-Null
    Wait-TextContaining $window "Stock local voice" | Out-Null

    # The profile list shows the provisioned natural stock voice, and activating
    # it goes through the same Core endpoint the tray uses.
    $listItem = Wait-For {
        $condition = [Windows.Automation.PropertyCondition]::new(
            [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::ListItem)
        foreach ($element in $window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)) {
            if ($element.Current.Name -like "*SORA Heart*") { return $element }
        }
    } "The SORA Heart profile was not listed in the voice window."
    $listItem.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
    Invoke-WindowControl $window "Use this voice"
    Wait-For {
        $profiles = Invoke-RestMethod "$api/voice/profiles" -Headers $headers
        $profiles | Where-Object { $_.id -eq "sora_heart" -and $_.active }
    } "Activating SORA Heart from WPF did not update Core." | Out-Null
    Wait-TextContaining $window "Active profile: sora_heart" | Out-Null
    Write-Host "[smoke] WPF activated the provisioned Kokoro profile sora_heart."

    Invoke-WindowControl $window "Save behaviour"
    Wait-TextContaining $window "Voice behaviour saved." | Out-Null

    # Device selectors load through the real Voice Worker. Saving system
    # defaults must be accepted even on a machine without a capture array.
    Invoke-WindowControl $window "Save device selection"
    Wait-TextContaining $window "Device selection saved." | Out-Null

    $mic = Wait-For {
        $control = Find-WindowControl $window "Allow microphone for SORA conversation sessions"
        if ($control -and $control.Current.IsEnabled) { $control }
    } "The microphone permission control was not available."
    $before = (Invoke-RestMethod "$api/voice/microphone" -Headers $headers).allowed
    $mic.GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Toggle()
    Wait-For {
        $now = (Invoke-RestMethod "$api/voice/microphone" -Headers $headers).allowed
        if ($now -ne $before) { $true }
    } "Toggling microphone permission in WPF did not update Core." | Out-Null
    Write-Host "[smoke] WPF voice permission, behaviour and device controls updated Core."
} finally {
    if ($app -and -not $app.HasExited) {
        foreach ($title in @($voiceTitle, "SORA")) {
            $handle = [SoraVoiceWindowSmoke]::Find($app.Id, $title)
            if ($handle -ne [IntPtr]::Zero) {
                [SoraVoiceWindowSmoke]::PostMessage($handle, 0x10, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
            }
        }
        if (-not $app.WaitForExit(6000)) { $app.Kill() }
    }
    if ($core -and -not $core.HasExited) { & taskkill.exe /PID "$($core.Id)" /T /F | Out-Null }
    Write-Host "[smoke] Isolated data: $temp"
}
