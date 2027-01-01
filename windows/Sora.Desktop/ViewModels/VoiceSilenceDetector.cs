namespace Sora.Desktop.ViewModels;

/// <summary>
/// Distinguishes a quiet room from a microphone that is delivering digital
/// silence (Windows endpoint muted, hardware mic-mute key, or no capture device
/// attached). A real microphone always has a small noise floor; exact zeros for
/// several seconds while listening mean no audio is arriving at all.
/// </summary>
internal sealed class VoiceSilenceDetector
{
    public const double DigitalSilenceCeiling = 0.0005;
    public static readonly TimeSpan Grace = TimeSpan.FromSeconds(6);

    private DateTime? _silentSince;

    public bool IsSilent { get; private set; }

    public bool Update(bool listening, bool hasPartialTranscript, double level, DateTime now)
    {
        if (!listening || hasPartialTranscript || level > DigitalSilenceCeiling)
        {
            _silentSince = null;
            IsSilent = false;
            return false;
        }

        _silentSince ??= now;
        if (!IsSilent && now - _silentSince.Value >= Grace) IsSilent = true;
        return IsSilent;
    }

    public void Reset()
    {
        _silentSince = null;
        IsSilent = false;
    }
}
