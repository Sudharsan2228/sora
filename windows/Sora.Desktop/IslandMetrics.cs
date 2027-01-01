using System.Windows;
using Sora.Desktop.Models;

namespace Sora.Desktop;

public static class IslandMetrics
{
    public static readonly Size Idle = new(120, 14);
    public static readonly Size Hover = new(120, 14);
    public static readonly Size Listening = new(320, 70);
    public static readonly Size Transcribing = new(320, 70);
    public static readonly Size Thinking = new(300, 56);
    public static readonly Size Speaking = new(340, 96);
    public static readonly Size Executing = new(300, 86);
    public static readonly Size Planning = new(340, 180);
    public static readonly Size Approval = new(340, 190);
    public static readonly Size Verifying = new(300, 76);
    public static readonly Size Completed = new(290, 90);
    public static readonly Size Interrupted = new(320, 68);
    public static readonly Size Muted = new(120, 14);
    public static readonly Size Notification = new(280, 64);
    public static readonly Size Conversation = new(360, 200);
    public static readonly Size ConversationActive = new(360, 244);
    public static readonly Size ConversationMax = new(380, 320);
    public static readonly Size ConversationApproval = new(360, 320);
    public static readonly Size Error = new(300, 76);
    public static readonly Size Offline = new(230, 44);

    public const double CompactCornerRadius = 7;
    public const double ExpandedCornerRadius = 26;
    public const double HoverDurationMs = 200;
    public const double ExpansionDurationMs = 220;
    public const double CollapseDurationMs = 220;
    public const double ContentFadeDurationMs = 150;

    public static Size For(IslandState state, string message)
    {
        var size = state switch
        {
            IslandState.Hover => Hover,
            IslandState.Hidden => new Size(0, 0),
            IslandState.CeilingRest => new Size(64, 3),
            IslandState.CeilingHover => new Size(88, 5),
            IslandState.Listening => Listening,
            IslandState.Transcribing => Transcribing,
            IslandState.Thinking => Thinking,
            IslandState.Activating => Thinking,
            IslandState.Speaking => Speaking,
            IslandState.Executing => Executing,
            IslandState.Planning => Planning,
            IslandState.Approval => Approval,
            IslandState.Verifying => Verifying,
            IslandState.Completed => Completed,
            IslandState.Interrupted => Interrupted,
            IslandState.Muted => Muted,
            IslandState.Notification => Notification,
            IslandState.Conversation => Conversation,
            IslandState.Error => Error,
            IslandState.Offline => Offline,
            _ => Idle
        };

        if (state is not (IslandState.Speaking or IslandState.Notification or IslandState.Error
            or IslandState.Conversation or IslandState.Planning or IslandState.Approval or IslandState.Interrupted) ||
            message.Length <= 90)
            return size;

        var extraLines = Math.Ceiling((message.Length - 90) / 72d);
        return new Size(Math.Min(420, Math.Max(size.Width, size.Width + (extraLines > 2 ? 32 : 0))),
            Math.Min(400, size.Height + extraLines * 18));
    }

    /// <summary>
    /// Compact adaptive conversation geometry. Empty voice-and-chat is 360x200;
    /// real history grows up to the 380x320 compact maximum. Pending approvals
    /// always reserve the maximum height so their controls never move offscreen.
    /// </summary>
    public static Size ForConversation(bool hasApproval, bool hasAnswer = false,
        int messageCount = 0, bool hasThinking = false, bool hasPartial = false, bool voiceActive = false)
    {
        if (hasApproval)
            return ConversationApproval;

        bool hasContent = hasAnswer || messageCount > 0 || hasThinking || hasPartial || voiceActive;
        if (!hasContent) return Conversation;

        int units = Math.Max(messageCount, hasAnswer ? 2 : 0);
        if (hasPartial) units += 1;
        if (hasThinking) units += 1;
        if (voiceActive) units += 1;
        double height = 208 + Math.Max(1, units) * 22;
        if (hasAnswer || voiceActive) height += 16;
        height = Math.Clamp(height, ConversationActive.Height, ConversationMax.Height);
        double width = height >= 300 ? ConversationMax.Width : Conversation.Width;
        return new Size(width, height);
    }

    public static CornerRadius ForCorners(IslandState state)
    {
        if (state is IslandState.CeilingRest or IslandState.CeilingHover)
            return new CornerRadius(0, 0, 2, 2);
        var radius = state is IslandState.Idle or IslandState.Hover
            ? CompactCornerRadius
            : ExpandedCornerRadius;
        return new CornerRadius(0, 0, radius, radius);
    }

    public static double TransitionDuration(IslandState next) => next switch
    {
        IslandState.Hover => HoverDurationMs,
        IslandState.CeilingRest => 300,
        IslandState.CeilingHover => 150,
        IslandState.Idle or IslandState.Offline => CollapseDurationMs,
        IslandState.Conversation => ExpansionDurationMs,
        _ => ExpansionDurationMs
    };
}
