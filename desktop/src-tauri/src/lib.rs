mod backend;

use std::{fs, sync::Arc};

use backend::{Backend, BackendConfig};
use tauri::{
    menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, RunEvent,
};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt};

/// Event name used by the tray menu to talk to the island UI.
const TRAY_EVENT: &str = "sora://tray";

/// Hands the webview the local core location and bearer token.
#[tauri::command]
fn get_backend_config(backend: tauri::State<'_, Arc<Backend>>) -> BackendConfig {
    backend.config()
}

#[tauri::command]
fn show_island_window(app: AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn wake_from_tray(app: &AppHandle) {
    let _ = app.emit(TRAY_EVENT, "wake");
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn setup_tray(app: &tauri::App) -> tauri::Result<()> {
    let autostart_enabled = app.autolaunch().is_enabled().unwrap_or(false);

    let wake = MenuItem::with_id(app, "wake", "Wake SORA", true, None::<&str>)?;
    let hide = MenuItem::with_id(app, "hide", "Hide SORA", true, None::<&str>)?;
    let autostart = CheckMenuItem::with_id(
        app,
        "autostart",
        "Start with Windows",
        true,
        autostart_enabled,
        None::<&str>,
    )?;
    let quit = MenuItem::with_id(app, "quit", "Quit SORA", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&wake, &hide, &autostart, &separator, &quit])?;

    let autostart_item = autostart.clone();
    let mut builder = TrayIconBuilder::with_id("sora-tray")
        .tooltip("SORA")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "wake" => wake_from_tray(app),
            "hide" => {
                let _ = app.emit(TRAY_EVENT, "hide");
            }
            "autostart" => {
                let manager = app.autolaunch();
                let currently_enabled = manager.is_enabled().unwrap_or(false);
                let result = if currently_enabled {
                    manager.disable()
                } else {
                    manager.enable()
                };
                if result.is_ok() {
                    let _ = autostart_item.set_checked(!currently_enabled);
                }
            }
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                wake_from_tray(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}

/// Enable Windows startup on first launch, while respecting a later opt-out
/// from the tray menu.
fn configure_startup_default(app: &tauri::App) {
    let Ok(config_dir) = app.path().app_config_dir() else {
        return;
    };
    let marker = config_dir.join("startup-default-configured");
    if marker.exists() {
        return;
    }

    if app.autolaunch().enable().is_ok() {
        let _ = fs::create_dir_all(&config_dir);
        let _ = fs::write(marker, b"enabled");
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            Some(vec!["--autostart"]),
        ))
        .setup(|app| {
            let resource_dir = app.path().resource_dir().ok();
            let exe_dir = std::env::current_exe()
                .ok()
                .and_then(|path| path.parent().map(|dir| dir.to_path_buf()));

            let backend = Backend::start(resource_dir, exe_dir);
            backend.spawn_supervisor();
            app.manage(backend);

            configure_startup_default(app);
            setup_tray(app)?;

            // Startup launches stay quiet until the frontend has positioned
            // and activated the compact island.
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![get_backend_config, show_island_window])
        .build(tauri::generate_context!())
        .expect("error while building the SORA desktop shell");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            if let Some(backend) = handle.try_state::<Arc<Backend>>() {
                backend.shutdown();
            }
        }
    });
}
