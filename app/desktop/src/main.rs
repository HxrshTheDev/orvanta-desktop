#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod brain_proc;
mod credman;
mod hooks;

use brain_proc::{BrainSupervisor, BridgeInfo};
use std::collections::HashMap;
use std::sync::Mutex;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, LogicalSize, Manager, Size, State};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

struct AppState {
    supervisor: Mutex<BrainSupervisor>,
    active_shortcut: Mutex<String>,
}

fn show_and_focus_main(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}

#[tauri::command]
fn get_bridge_info(state: State<'_, AppState>) -> Result<BridgeInfo, String> {
    let guard = state.supervisor.lock().map_err(|_| "lock failed".to_string())?;
    Ok(guard.info())
}

#[tauri::command]
fn restart_brain(state: State<'_, AppState>) -> Result<BridgeInfo, String> {
    let mut guard = state.supervisor.lock().map_err(|_| "lock failed".to_string())?;
    Ok(guard.start_or_restart())
}

#[tauri::command]
fn emergency_stop(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    let guard = state.supervisor.lock().map_err(|_| "lock failed".to_string())?;
    guard.trigger_stop();
    let _ = app.emit("skydive://emergency-stop", ());
    Ok(())
}

#[tauri::command]
fn save_api_key(vendor: String, secret: String, state: State<'_, AppState>) -> Result<HashMap<String, bool>, String> {
    let env_name = credman::env_var_for_vendor(&vendor)
        .ok_or_else(|| format!("Unsupported vendor for Credential Manager: {vendor}"))?;
    let cleaned_secret = credman::normalize_secret(&secret);
    if cleaned_secret.is_empty() {
        credman::delete_key(&vendor)?;
    } else {
        credman::save_key(&vendor, &cleaned_secret)?;
    }
    // Push in-memory secret to running brain over loopback without restarting
    let info = {
        let guard = state.supervisor.lock().map_err(|_| "lock failed".to_string())?;
        guard.info()
    };
    if info.ready {
        let mut secrets = HashMap::new();
        secrets.insert(env_name.to_string(), cleaned_secret);
        let body = serde_json::json!({ "secrets": secrets }).to_string();
        let _ = ureq::post(&format!("{}/v1/secrets/apply", info.url))
            .set("Authorization", &format!("Bearer {}", info.token))
            .set("Content-Type", "application/json")
            .send_string(&body);
    }
    Ok(credman::key_presence_map())
}

#[tauri::command]
fn get_key_status() -> HashMap<String, bool> {
    credman::key_presence_map()
}

#[tauri::command]
fn delete_api_key(vendor: String, state: State<'_, AppState>) -> Result<HashMap<String, bool>, String> {
    let env_name = credman::env_var_for_vendor(&vendor)
        .ok_or_else(|| format!("Unsupported vendor for Credential Manager: {vendor}"))?;
    credman::delete_key(&vendor)?;
    let info = {
        let guard = state.supervisor.lock().map_err(|_| "lock failed".to_string())?;
        guard.info()
    };
    if info.ready {
        let mut secrets = HashMap::new();
        secrets.insert(env_name.to_string(), String::new());
        let body = serde_json::json!({ "secrets": secrets }).to_string();
        let _ = ureq::post(&format!("{}/v1/secrets/apply", info.url))
            .set("Authorization", &format!("Bearer {}", info.token))
            .set("Content-Type", "application/json")
            .send_string(&body);
    }
    Ok(credman::key_presence_map())
}

#[tauri::command]
fn set_window_size(app: AppHandle, width: f64, height: f64) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("main") {
        win.set_size(Size::Logical(LogicalSize {
            width: width.clamp(420.0, 960.0),
            height: height.clamp(88.0, 820.0),
        }))
        .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn update_global_shortcut(app: AppHandle, state: State<'_, AppState>, shortcut: String) -> Result<(), String> {
    let parsed: Shortcut = shortcut.parse().map_err(|e| format!("Invalid shortcut '{shortcut}': {e:?}"))?;
    let mut cur = state.active_shortcut.lock().map_err(|_| "lock failed".to_string())?;
    if !cur.is_empty() {
        if let Ok(old) = cur.parse::<Shortcut>() {
            let _ = app.global_shortcut().unregister(old);
        }
    }
    app.global_shortcut()
        .register(parsed)
        .map_err(|e| format!("Failed to register shortcut: {e}"))?;
    *cur = shortcut;
    Ok(())
}

fn main() {
    let supervisor = BrainSupervisor::new();
    let app_state = AppState {
        supervisor: Mutex::new(supervisor),
        active_shortcut: Mutex::new("CommandOrControl+Space".into()),
    };

    tauri::Builder::default()
        .manage(app_state)
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, _shortcut, event| {
                    if event.state() == ShortcutState::Pressed {
                        show_and_focus_main(app);
                        let _ = app.emit("skydive://shortcut-activated", ());
                    }
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![
            get_bridge_info,
            restart_brain,
            emergency_stop,
            save_api_key,
            get_key_status,
            delete_api_key,
            set_window_size,
            update_global_shortcut,
        ])
        .setup(|app| {
            let handle = app.handle().clone();

            // Register true global Windows hotkey for Ctrl+Space (MOD_CONTROL | MOD_NOREPEAT, VK_SPACE)
            let hk_handle = handle.clone();
            let native_hotkey_ok = hooks::start_ctrl_space_hotkey(move || {
                let app_h = hk_handle.clone();
                let _ = hk_handle.run_on_main_thread(move || {
                    show_and_focus_main(&app_h);
                    let _ = app_h.emit("skydive://shortcut-activated", ());
                });
            });
            if !native_hotkey_ok {
                // Fallback to plugin global shortcut if native RegisterHotKey was unavailable
                if let Ok(sc) = "CommandOrControl+Space".parse::<Shortcut>() {
                    let _ = app.global_shortcut().register(sc);
                }
            }

            // Global low-level double-Esc emergency killswitch
            let esc_handle = handle.clone();
            hooks::start_double_esc_hook(move || {
                let app_h = esc_handle.clone();
                std::thread::spawn(move || {
                    let app_emit = app_h.clone();
                    let _ = app_h.run_on_main_thread(move || {
                        let _ = app_emit.emit("skydive://emergency-stop", ());
                    });
                    let state: State<'_, AppState> = app_h.state();
                    if let Ok(guard) = state.supervisor.lock() {
                        guard.trigger_stop();
                    };
                });
            });

            // System Tray icon & menu
            let show_item = MenuItem::with_id(app, "show", "Show / Hide Skydive", true, None::<&str>)?;
            let mode_dry = MenuItem::with_id(app, "mode_dry", "Mode: Dry Run (Safe)", true, None::<&str>)?;
            let mode_drive = MenuItem::with_id(app, "mode_drive", "Mode: Drive (Live Control)", true, None::<&str>)?;
            let mode_bg = MenuItem::with_id(app, "mode_bg", "Mode: Background (UIA)", true, None::<&str>)?;
            let mode_guide = MenuItem::with_id(app, "mode_guide", "Mode: Guide", true, None::<&str>)?;
            let stop_item = MenuItem::with_id(app, "stop", "Emergency Stop (Esc x2)", true, None::<&str>)?;
            let settings_item = MenuItem::with_id(app, "settings", "Settings...", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Quit Skydive", true, None::<&str>)?;
            let sep1 = PredefinedMenuItem::separator(app)?;
            let sep2 = PredefinedMenuItem::separator(app)?;

            let tray_menu = Menu::with_items(
                app,
                &[
                    &show_item,
                    &sep1,
                    &mode_dry,
                    &mode_drive,
                    &mode_bg,
                    &mode_guide,
                    &sep2,
                    &stop_item,
                    &settings_item,
                    &quit_item,
                ],
            )?;

            let icon = app.default_window_icon().cloned();
            let mut tray_builder = TrayIconBuilder::new()
                .menu(&tray_menu)
                .tooltip("Skydive AI Desktop Assistant");
            if let Some(ic) = icon {
                tray_builder = tray_builder.icon(ic);
            }
            tray_builder
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        let app = tray.app_handle();
                        if let Some(win) = app.get_webview_window("main") {
                            if win.is_visible().unwrap_or(false) {
                                let _ = win.hide();
                            } else {
                                show_and_focus_main(app);
                            }
                        }
                    }
                })
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => {
                        if let Some(win) = app.get_webview_window("main") {
                            if win.is_visible().unwrap_or(false) {
                                let _ = win.hide();
                            } else {
                                show_and_focus_main(app);
                            }
                        }
                    }
                    "mode_dry" => {
                        let _ = app.emit("skydive://set-mode", "dry-run");
                    }
                    "mode_drive" => {
                        let _ = app.emit("skydive://set-mode", "drive");
                    }
                    "mode_bg" => {
                        let _ = app.emit("skydive://set-mode", "background");
                    }
                    "mode_guide" => {
                        let _ = app.emit("skydive://set-mode", "guide");
                    }
                    "stop" => {
                        let state: State<'_, AppState> = app.state();
                        if let Ok(guard) = state.supervisor.lock() {
                            guard.trigger_stop();
                        };
                        let _ = app.emit("skydive://emergency-stop", ());
                    }
                    "settings" => {
                        show_and_focus_main(app);
                        let _ = app.emit("skydive://open-settings", ());
                    }
                    "quit" => {
                        let state: State<'_, AppState> = app.state();
                        if let Ok(mut guard) = state.supervisor.lock() {
                            guard.stop();
                        };
                        app.exit(0);
                    }
                    _ => {}
                })
                .build(app)?;

            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                // Hide to system tray instead of killing active assistant unless user chooses Quit
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running Skydive desktop");
}
