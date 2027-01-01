using Sora.Desktop.Models;
using Sora.Desktop.Services;

namespace Sora.Desktop.Tests;

[TestClass]
public class AdaptivePresenceTests
{
    [TestMethod]
    public void AdaptiveRestDistinguishesDesktopApplicationsAndFullscreen()
    {
        var settings = new PresenceSettings();
        Assert.AreEqual(IslandState.Idle, settings.RestingState(ForegroundKind.Desktop, null, false));
        Assert.AreEqual(IslandState.CeilingRest, settings.RestingState(ForegroundKind.Application, "chrome.exe", false));
        Assert.AreEqual(IslandState.Hidden, settings.RestingState(ForegroundKind.Fullscreen, "chrome.exe", false));
    }

    [TestMethod]
    public void GamingWinsOverManualAndPerApplicationPresence()
    {
        var settings = new PresenceSettings { Mode = PresenceMode.AlwaysVisible };
        Assert.AreEqual(IslandState.Idle, settings.RestingState(ForegroundKind.Fullscreen, null, false));
        Assert.AreEqual(IslandState.Hidden, settings.RestingState(ForegroundKind.Desktop, null, true));
        settings = settings with
        {
            Mode = PresenceMode.Adaptive,
            ApplicationProfiles = new() { [@"C:\Apps\Example.exe"] = PresenceMode.Hidden }
        };
        Assert.AreEqual(IslandState.Hidden,
            settings.RestingState(ForegroundKind.Application, @"c:\apps\example.exe", false));
        Assert.AreEqual(IslandState.CeilingRest,
            settings.RestingState(ForegroundKind.Application, @"c:\other\example.exe", false));
    }

    [TestMethod]
    public void AssistantInactivityUsesAllConfiguredBoundaries()
    {
        var settings = new PresenceSettings();
        Assert.AreEqual(PowerMode.Active, settings.AutomaticPower(TimeSpan.FromSeconds(14)));
        Assert.AreEqual(PowerMode.Idle, settings.AutomaticPower(TimeSpan.FromSeconds(15)));
        Assert.AreEqual(PowerMode.LightSleep, settings.AutomaticPower(TimeSpan.FromSeconds(120)));
        Assert.AreEqual(PowerMode.DeepSleep, settings.AutomaticPower(TimeSpan.FromSeconds(600)));
        Assert.AreEqual(PowerMode.Normal,
            (settings with { AutomaticSleep = false }).AutomaticPower(TimeSpan.FromHours(1)));
    }
}
