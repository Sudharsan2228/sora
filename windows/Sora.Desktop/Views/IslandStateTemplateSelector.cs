using System.Windows;
using System.Windows.Controls;
using Sora.Desktop.Models;
using Sora.Desktop.ViewModels;

namespace Sora.Desktop.Views;

public sealed class IslandStateTemplateSelector : DataTemplateSelector
{
    public DataTemplate? Idle { get; set; }
    public DataTemplate? Hover { get; set; }
    public DataTemplate? Listening { get; set; }
    public DataTemplate? Transcribing { get; set; }
    public DataTemplate? Thinking { get; set; }
    public DataTemplate? Activating { get; set; }
    public DataTemplate? Speaking { get; set; }
    public DataTemplate? Executing { get; set; }
    public DataTemplate? Planning { get; set; }
    public DataTemplate? Approval { get; set; }
    public DataTemplate? Verifying { get; set; }
    public DataTemplate? Completed { get; set; }
    public DataTemplate? Interrupted { get; set; }
    public DataTemplate? Muted { get; set; }
    public DataTemplate? Notification { get; set; }
    public DataTemplate? Conversation { get; set; }
    public DataTemplate? Error { get; set; }
    public DataTemplate? Offline { get; set; }

    public override DataTemplate? SelectTemplate(object item, DependencyObject container)
    {
        if (item is not MainViewModel viewModel)
            return Idle;

        return viewModel.State switch
        {
            IslandState.Hover => Hover ?? Idle,
            IslandState.Listening => Listening,
            IslandState.Transcribing => Transcribing,
            IslandState.Thinking => Thinking,
            IslandState.Activating => Activating,
            IslandState.Speaking => Speaking,
            IslandState.Executing => Executing,
            IslandState.Planning => Planning,
            IslandState.Approval => Approval,
            IslandState.Verifying => Verifying,
            IslandState.Completed => Completed,
            IslandState.Interrupted => Interrupted,
            IslandState.Muted => Muted ?? Idle,
            IslandState.Notification => Notification,
            IslandState.Conversation => Conversation,
            IslandState.Error => Error,
            IslandState.Offline => Offline,
            _ => Idle
        };
    }
}
