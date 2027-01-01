using Sora.Desktop.ViewModels;
using Sora.Desktop;
using Sora.Desktop.Models;

namespace Sora.Desktop.Tests;

[TestClass]
public class UnitTest1
{
    [TestMethod]
    public void ToggleCommandOpensAndClosesIsland()
    {
        var viewModel = new MainViewModel();

        Assert.IsFalse(viewModel.IsExpanded);
        viewModel.ToggleExpandedCommand.Execute(null);
        Assert.IsTrue(viewModel.IsExpanded);
        viewModel.ToggleExpandedCommand.Execute(null);
        Assert.IsFalse(viewModel.IsExpanded);
    }

    [TestMethod]
    public void IslandStatesHaveCompactAndConversationDimensions()
    {
        Assert.AreEqual(new System.Windows.Size(120, 14), IslandMetrics.For(IslandState.Idle, ""));
        Assert.AreEqual(new System.Windows.Size(120, 14), IslandMetrics.For(IslandState.Hover, ""));
        Assert.AreEqual(new System.Windows.Size(320, 70), IslandMetrics.For(IslandState.Listening, ""));
        Assert.AreEqual(new System.Windows.Size(320, 70), IslandMetrics.For(IslandState.Transcribing, ""));
        Assert.AreEqual(new System.Windows.Size(360, 200), IslandMetrics.For(IslandState.Conversation, ""));
        Assert.AreEqual(new System.Windows.Size(360, 200), IslandMetrics.ForConversation(false));
        Assert.AreEqual(new System.Windows.Size(360, 320), IslandMetrics.ForConversation(true));
        Assert.AreEqual(new System.Windows.Size(360, 268), IslandMetrics.ForConversation(false, true));
        Assert.AreEqual(new System.Windows.Size(360, 320), IslandMetrics.ForConversation(true, true));
        // Active conversation grows up to the 380 x 320 compact maximum.
        Assert.AreEqual(new System.Windows.Size(360, 246), IslandMetrics.ForConversation(false, false, 0, false, false, true));
        Assert.AreEqual(new System.Windows.Size(360, 244), IslandMetrics.ForConversation(false, false, 0, true));
        Assert.AreEqual(new System.Windows.Size(380, 320), IslandMetrics.ForConversation(false, false, 6));
        Assert.AreEqual(new System.Windows.Size(340, 180), IslandMetrics.For(IslandState.Planning, ""));
        Assert.AreEqual(new System.Windows.Size(340, 190), IslandMetrics.For(IslandState.Approval, ""));
        Assert.AreEqual(new System.Windows.Size(230, 44), IslandMetrics.For(IslandState.Offline, ""));
    }

    [TestMethod]
    public void EveryReferenceStateHasAUsableLayout()
    {
        foreach (var state in Enum.GetValues<IslandState>().Where(value => value != IslandState.Hidden))
        {
            var size = IslandMetrics.For(state, "A SORA state");
            Assert.IsTrue(size.Width > 0 && size.Height > 0, $"{state} should have a visible size.");
        }

        Assert.AreEqual(new System.Windows.Size(0, 0), IslandMetrics.For(IslandState.Hidden, ""));
        Assert.AreEqual(new System.Windows.Size(64, 3), IslandMetrics.For(IslandState.CeilingRest, ""));
        Assert.AreEqual(new System.Windows.Size(88, 5), IslandMetrics.For(IslandState.CeilingHover, ""));
    }

    [TestMethod]
    public void StateChangesUpdatePresentationWithoutChangingConversationToggle()
    {
        var viewModel = new MainViewModel();
        viewModel.SetState(IslandState.Listening, "Speak now");

        Assert.AreEqual(IslandState.Listening, viewModel.State);
        Assert.IsFalse(viewModel.IsExpanded);
        Assert.AreEqual("Speak now", viewModel.Message);

        viewModel.ToggleConversationCommand.Execute(null);
        Assert.AreEqual(IslandState.Conversation, viewModel.State);
        Assert.IsTrue(viewModel.IsExpanded);
    }

    [TestMethod]
    public void AudioAndProgressMetersDoNotInventActivity()
    {
        var viewModel = new MainViewModel();
        Assert.AreEqual(0, viewModel.AudioLevelWidth);
        Assert.AreEqual(0, viewModel.ProgressWidth);

        viewModel.SetAudioLevel(0.5);
        viewModel.SetProgress(0.25);

        Assert.AreEqual(141, viewModel.AudioLevelWidth, 0.01);
        Assert.AreEqual(64, viewModel.ProgressWidth, 0.01);
    }
}
