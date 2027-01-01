using Sora.Desktop.ViewModels;

namespace Sora.Desktop.Tests;

[TestClass]
public class VoiceSetupTests
{
    [TestMethod]
    public void SummaryReportsWorkerProfileAndMicrophoneHonestly()
    {
        string connected = VoiceSetupFormatting.Summary(true, true, "1.0", null, false, false, "idle", "sora_heart");
        StringAssert.Contains(connected, "Voice: enabled");
        StringAssert.Contains(connected, "Voice Worker: connected (v1.0)");
        StringAssert.Contains(connected, "Microphone: not permitted · Session: idle");
        StringAssert.Contains(connected, "Active profile: sora_heart");

        string offline = VoiceSetupFormatting.Summary(false, false, null, "worker exited", true, true, "listening", null);
        StringAssert.Contains(offline, "disabled in Core configuration");
        StringAssert.Contains(offline, "not connected — worker exited");
        StringAssert.Contains(offline, "Session: active (listening)");
        StringAssert.Contains(offline, "Active profile: none selected");
    }

    [TestMethod]
    public void ProfileDisplayMarksStockVoiceAndInvalidProfiles()
    {
        string ready = VoiceSetupFormatting.ProfileDisplay("SORA Heart", "kokoro", "af_heart", false, true, null);
        Assert.AreEqual("SORA Heart · kokoro / af_heart · ready", ready);
        string active = VoiceSetupFormatting.ProfileDisplay("SORA Heart", "kokoro", "af_heart", true, true, null);
        Assert.AreEqual("● SORA Heart · kokoro / af_heart · active", active);
        string invalid = VoiceSetupFormatting.ProfileDisplay("Broken", "f5_tts", null, false, false, "missing reference");
        Assert.AreEqual("Broken · f5_tts · needs attention: missing reference", invalid);
    }

    [TestMethod]
    public void ProfileDetailExplainsActivationAndVoiceKind()
    {
        StringAssert.Contains(VoiceSetupFormatting.ProfileDetail(true, null, "kokoro", "af_heart", "Apache-2.0"),
            "Stock local voice · preset af_heart");
        StringAssert.Contains(VoiceSetupFormatting.ProfileDetail(true, null, "f5_tts", null, "Owned recording"),
            "Reference voice · Owned recording");
        StringAssert.Contains(VoiceSetupFormatting.ProfileDetail(false, "no reference", "f5_tts", null, ""),
            "cannot be activated");
    }

    [TestMethod]
    public void DeviceLabelsKeepIndexAndHostApi()
    {
        Assert.AreEqual("Microphone Array (#2) · WASAPI", VoiceSetupFormatting.DeviceLabel("Microphone Array", 2, "WASAPI", "microphone"));
        Assert.AreEqual("Unnamed speaker", VoiceSetupFormatting.DeviceLabel(null, null, null, "speaker"));
    }
}
