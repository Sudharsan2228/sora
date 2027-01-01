using System.Windows;
using Sora.Desktop.Models;
using Sora.Desktop.Services;
using Sora.Desktop.ViewModels;

namespace Sora.Desktop.Tests;

[TestClass]
public class RedesignTests
{
    [TestMethod]
    public void SculptedSilhouetteIsAsymmetricAndTransparentOutside()
    {
        var outer = IslandGeometry.Outer(new Size(360, 200), IslandSilhouette.Sculpted);
        Assert.AreEqual(new Rect(0, 0, 360, 200), outer.Bounds);

        // Smaller, lower left identity hump.
        Assert.IsTrue(outer.FillContains(new Point(60, 24)));
        // Larger, taller right voice hump.
        Assert.IsTrue(outer.FillContains(new Point(250, 6)));
        // The curved valley descends between the humps.
        Assert.IsFalse(outer.FillContains(new Point(122, 8)));
        Assert.IsTrue(outer.FillContains(new Point(122, 46)));
        // Top-left corner above the identity hump is outside the surface.
        Assert.IsFalse(outer.FillContains(new Point(4, 4)));
        // Generously rounded bottom corners stay transparent outside the curve.
        Assert.IsFalse(outer.FillContains(new Point(1, 199)));
        Assert.IsFalse(outer.FillContains(new Point(359, 199)));
        Assert.IsTrue(outer.FillContains(new Point(180, 196)));
    }

    [TestMethod]
    public void HeaderGeometrySpansBothHumpsAboveTheBody()
    {
        var header = IslandGeometry.Header(new Size(380, 320));
        Assert.IsTrue(header.FillContains(new Point(60, 42)));
        Assert.IsTrue(header.FillContains(new Point(300, 30)));
        Assert.IsTrue(header.FillContains(new Point(190, 70)));
        Assert.IsFalse(header.FillContains(new Point(190, 120)));
        Assert.IsFalse(header.FillContains(new Point(120, 5)));
    }

    [TestMethod]
    public void CompactSilhouetteRoundsOnlyTheBottomCorners()
    {
        var compact = IslandGeometry.Outer(new Size(120, 26), IslandSilhouette.Compact);
        Assert.IsTrue(compact.FillContains(new Point(60, 2)));
        Assert.IsTrue(compact.FillContains(new Point(2, 2)));
        Assert.IsFalse(compact.FillContains(new Point(1, 25)));
        Assert.IsFalse(compact.FillContains(new Point(119, 25)));

        // A sculpted request below conversation height still resolves safely to the compact silhouette.
        var capsule = IslandGeometry.Outer(new Size(320, 70), IslandSilhouette.Sculpted);
        Assert.IsTrue(capsule.FillContains(new Point(2, 2)));
        Assert.AreEqual(new Rect(0, 0, 320, 70), capsule.Bounds);
    }

    [TestMethod]
    public void DirectVoiceFromRestingIslandSurvivesChatCollapse()
    {
        var manager = new ConversationStateManager();
        manager.SetAmbient(IslandState.Idle);
        manager.SetConnected(true, voiceEnabled: true);
        Assert.AreEqual(ConversationState.Ready, manager.State);
        Assert.AreEqual(IslandState.Idle, manager.IslandState);

        manager.SyncVoice(true, "listening", microphoneAllowed: true, muted: false, voiceError: false);
        Assert.AreEqual(ConversationState.Listening, manager.State);
        Assert.AreEqual(IslandState.Listening, manager.IslandState);
        Assert.IsTrue(manager.ShowsVoiceCapsule);

        // Hover and focus-rest events must not overwrite an active voice presentation.
        manager.SetAmbient(IslandState.Hover);
        Assert.AreEqual(IslandState.Listening, manager.IslandState);
        manager.SetAmbient(IslandState.CeilingRest);
        Assert.AreEqual(IslandState.Listening, manager.IslandState);

        manager.SetChatExpanded(true);
        Assert.AreEqual(ConversationState.ChatExpanded, manager.State);
        Assert.AreEqual(IslandState.Conversation, manager.IslandState);

        manager.SetChatExpanded(false);
        Assert.AreEqual(ConversationState.Listening, manager.State);
        Assert.AreEqual(IslandState.Listening, manager.IslandState);
    }

    [TestMethod]
    public void VoicePhasesMapToTheirOwnIslandStates()
    {
        var manager = new ConversationStateManager();
        manager.SetConnected(true);
        var phases = new (string Phase, IslandState Expected)[]
        {
            ("listening", IslandState.Listening),
            ("transcribing", IslandState.Transcribing),
            ("thinking", IslandState.Thinking),
            ("speaking", IslandState.Speaking),
            ("interrupted", IslandState.Interrupted),
            ("error", IslandState.Error)
        };
        foreach (var (phase, expected) in phases)
        {
            manager.SyncVoice(true, phase, true, false, false);
            Assert.AreEqual(expected, manager.IslandState, phase);
        }

        manager.SyncVoice(false, "idle", true, false, false);
        Assert.AreEqual(IslandState.Idle, manager.IslandState);
    }

    [TestMethod]
    public void MuteAndMicrophonePermissionAreExplicitStates()
    {
        var manager = new ConversationStateManager();
        manager.SetConnected(true);
        manager.SyncVoice(false, "idle", microphoneAllowed: false, muted: false, voiceError: false);
        Assert.AreEqual(ConversationState.Muted, manager.State);
        Assert.AreEqual(IslandState.Muted, manager.IslandState);
        Assert.IsTrue(manager.IsMuted);

        manager.SyncVoice(false, "idle", microphoneAllowed: true, muted: false, voiceError: false);
        Assert.AreEqual(IslandState.Idle, manager.IslandState);
        manager.SyncVoice(false, "idle", microphoneAllowed: true, muted: true, voiceError: false);
        Assert.AreEqual(IslandState.Muted, manager.IslandState);

        // Starting a new session clears the muted presentation.
        manager.SyncVoice(true, "listening", true, false, false);
        Assert.AreEqual(IslandState.Listening, manager.IslandState);
        Assert.IsFalse(manager.IsMuted);
    }

    [TestMethod]
    public void DeepSleepAndGamingSuppressVoicePresentation()
    {
        var manager = new ConversationStateManager();
        manager.SetConnected(true);
        manager.SyncVoice(true, "speaking", true, false, false);
        Assert.AreEqual(IslandState.Speaking, manager.IslandState);

        manager.SetPower(PowerMode.DeepSleep);
        Assert.AreEqual(ConversationState.DeepSleep, manager.State);
        Assert.AreEqual(IslandState.CeilingRest, manager.IslandState);

        manager.SetPower(PowerMode.Normal);
        manager.SyncVoice(false, "idle", true, false, false);
        Assert.AreEqual(IslandState.Idle, manager.IslandState);

        manager.SetPower(PowerMode.Gaming);
        Assert.AreEqual(ConversationState.PerformanceMode, manager.State);
        Assert.AreEqual(IslandState.Hidden, manager.IslandState);
    }

    [TestMethod]
    public void WaveformFollowsRealLevelAndResetsImmediately()
    {
        var waveform = new WaveformBars();
        Assert.AreEqual(28, waveform.Bars.Count);
        Assert.IsTrue(waveform.Bars.All(height => height == 4));

        waveform.SetAmplitude(0.9);
        Assert.IsTrue(waveform.Bars[13] > 4);
        Assert.IsTrue(waveform.Bars[13] > waveform.Bars[0]);
        Assert.IsTrue(waveform.Bars.All(height => height <= 22.001));

        // Silence smooths down instead of snapping while the session is live.
        double peak = waveform.Bars[13];
        waveform.SetAmplitude(0);
        Assert.IsTrue(waveform.Bars[13] < peak);
        Assert.IsTrue(waveform.Bars[13] > 4);

        // Once audio activity ends the bars return to rest immediately.
        waveform.Reset();
        Assert.IsTrue(waveform.Bars.All(height => height == 4));
    }

    [TestMethod]
    public void SilentMicrophoneIsReportedOnlyAfterSustainedDigitalSilence()
    {
        var detector = new VoiceSilenceDetector();
        var t0 = new DateTime(2027, 1, 1, 12, 0, 0, DateTimeKind.Utc);

        // The observed muted-device floor (~0.0001) stays silent through grace.
        Assert.IsFalse(detector.Update(true, false, 0.00001, t0));
        Assert.IsFalse(detector.Update(true, false, 0.00001, t0.AddSeconds(5.9)));
        Assert.IsTrue(detector.Update(true, false, 0.00001, t0.AddSeconds(6)));

        // Real sound clears the hint immediately and restarts the grace window.
        Assert.IsFalse(detector.Update(true, false, 0.02, t0.AddSeconds(6.1)));
        Assert.IsFalse(detector.Update(true, false, 0.0, t0.AddSeconds(6.2)));
        Assert.IsTrue(detector.Update(true, false, 0.0, t0.AddSeconds(12.3)));
        // A partial transcript also clears it.
        Assert.IsFalse(detector.Update(true, true, 0.0, t0.AddSeconds(12.4)));
        // Not listening is never reported as a silent microphone.
        Assert.IsFalse(detector.Update(false, false, 0.0, t0.AddSeconds(13)));
        Assert.IsFalse(detector.Update(true, false, 0.0, t0.AddSeconds(13.1)));
        Assert.IsTrue(detector.Update(true, false, 0.0, t0.AddSeconds(19.2)));
    }
}
