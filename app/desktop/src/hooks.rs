//! Global listen-only Windows keyboard hook (WH_KEYBOARD_LL) for double-Esc emergency stop.

#[cfg(windows)]
fn record_esc_press(last: &mut Option<std::time::Instant>, now: std::time::Instant) -> bool {
    let triggered = last
        .map(|prev| now.duration_since(prev) <= std::time::Duration::from_millis(650))
        .unwrap_or(false);
    if triggered {
        *last = None;
        true
    } else {
        *last = Some(now);
        false
    }
}

#[cfg(windows)]
pub fn start_double_esc_hook<F>(on_double_esc: F)
where
    F: Fn() + Send + Sync + 'static,
{
    use std::sync::{Mutex, OnceLock};
    use std::time::Instant;
    use windows::Win32::Foundation::{HINSTANCE, LPARAM, LRESULT, WPARAM};
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::Input::KeyboardAndMouse::VK_ESCAPE;
    use windows::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, DispatchMessageW, GetMessageW, KBDLLHOOKSTRUCT, MSG, PM_NOREMOVE,
        PeekMessageW, SetWindowsHookExW, TranslateMessage, UnhookWindowsHookEx, WH_KEYBOARD_LL,
        WM_KEYDOWN, WM_SYSKEYDOWN,
    };

    static CALLBACK: OnceLock<Box<dyn Fn() + Send + Sync>> = OnceLock::new();
    static LAST_ESC: OnceLock<Mutex<Option<Instant>>> = OnceLock::new();

    let _ = CALLBACK.set(Box::new(on_double_esc));
    let _ = LAST_ESC.set(Mutex::new(None));

    unsafe extern "system" fn hook_proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code >= 0 && (wparam.0 as u32 == WM_KEYDOWN || wparam.0 as u32 == WM_SYSKEYDOWN) {
            let kb = &*(lparam.0 as *const KBDLLHOOKSTRUCT);
            if kb.vkCode == VK_ESCAPE.0 as u32 {
                if let Some(lock) = LAST_ESC.get() {
                    if let Ok(mut guard) = lock.lock() {
                        if record_esc_press(&mut guard, Instant::now()) {
                            if let Some(cb) = CALLBACK.get() {
                                cb();
                            }
                        }
                    }
                }
            }
        }
        CallNextHookEx(None, code, wparam, lparam)
    }

    std::thread::Builder::new()
        .name("skydive-esc-hook".into())
        .spawn(move || unsafe {
            let mut msg = MSG::default();
            // Ensure this thread's message queue exists before installing the low-level hook.
            let _ = PeekMessageW(&mut msg, None, 0, 0, PM_NOREMOVE);
            let hmod: Option<HINSTANCE> = GetModuleHandleW(None).ok().map(HINSTANCE::from);
            let hook = SetWindowsHookExW(WH_KEYBOARD_LL, Some(hook_proc), hmod, 0);
            if let Ok(hhook) = hook {
                while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
                let _ = UnhookWindowsHookEx(hhook);
            }
        })
        .ok();
}

#[cfg(not(windows))]
pub fn start_double_esc_hook<F>(_on_double_esc: F)
where
    F: Fn() + Send + Sync + 'static,
{
}

#[cfg(windows)]
pub fn start_ctrl_space_hotkey<F>(on_activate: F) -> bool
where
    F: Fn() + Send + Sync + 'static,
{
    use std::sync::mpsc;
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        MOD_CONTROL, MOD_NOREPEAT, RegisterHotKey, UnregisterHotKey, VK_SPACE,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        DispatchMessageW, GetMessageW, MSG, TranslateMessage, WM_HOTKEY,
    };

    const HOTKEY_ID: i32 = 1;
    let (tx, rx) = mpsc::sync_channel::<bool>(1);

    let spawned = std::thread::Builder::new()
        .name("skydive-ctrl-space-hotkey".into())
        .spawn(move || unsafe {
            let ok = RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_NOREPEAT, VK_SPACE.0 as u32).is_ok();
            let _ = tx.send(ok);
            if !ok {
                return;
            }
            let mut msg = MSG::default();
            while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
                if msg.message == WM_HOTKEY && msg.wParam.0 as i32 == HOTKEY_ID {
                    on_activate();
                }
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            let _ = UnregisterHotKey(None, HOTKEY_ID);
        });

    if spawned.is_err() {
        return false;
    }
    rx.recv().unwrap_or(false)
}

#[cfg(not(windows))]
pub fn start_ctrl_space_hotkey<F>(_on_activate: F) -> bool
where
    F: Fn() + Send + Sync + 'static,
{
    false
}

#[cfg(all(test, windows))]
mod tests {
    use super::record_esc_press;
    use std::time::{Duration, Instant};

    #[test]
    fn double_esc_detector_triggers_within_window() {
        let t0 = Instant::now();
        let mut last = None;
        assert!(!record_esc_press(&mut last, t0));
        assert!(!record_esc_press(&mut last, t0 + Duration::from_millis(800)));
        assert!(record_esc_press(&mut last, t0 + Duration::from_millis(1000)));
        assert!(last.is_none());
    }
}
