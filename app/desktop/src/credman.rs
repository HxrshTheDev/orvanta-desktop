//! Secure API key storage using Windows Credential Manager (Win32 DPAPI-backed).
//! Keys never touch plaintext config files and are never sent back to the frontend.

use std::collections::HashMap;

pub const VENDOR_ENV_MAP: &[(&str, &str)] = &[
    ("openai", "OPENAI_API_KEY"),
    ("anthropic", "ANTHROPIC_API_KEY"),
    ("gemini", "GEMINI_API_KEY"),
    ("openrouter", "OPENROUTER_API_KEY"),
    ("nvidia", "NVIDIA_API_KEY"),
    ("deepseek", "DEEPSEEK_API_KEY"),
    ("ollama", "OLLAMA_API_KEY"),
    ("openai-compatible", "OPENAI_COMPATIBLE_API_KEY"),
];

pub fn normalize_secret(raw: &str) -> String {
    let mut s = raw.trim();
    loop {
        let next = s.trim_matches(|c: char| c.is_whitespace() || c == '"' || c == '\'');
        if next == s {
            return next.to_string();
        }
        s = next;
    }
}

pub fn env_var_for_vendor(vendor: &str) -> Option<&'static str> {
    let v = vendor.trim().to_lowercase();
    VENDOR_ENV_MAP
        .iter()
        .find(|(name, _)| *name == v)
        .map(|(_, env)| *env)
}

#[cfg(windows)]
mod imp {
    use std::ffi::c_void;
    use std::ptr;
    use windows::Win32::Foundation::GetLastError;
    use windows::Win32::Security::Credentials::{
        CREDENTIALW, CRED_FLAGS, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC, CredDeleteW,
        CredFree, CredReadW, CredWriteW,
    };
    use windows::core::PCWSTR;

    fn target_wide(vendor: &str) -> Vec<u16> {
        format!("Skydive/api/{}", vendor.trim().to_lowercase())
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect()
    }

    pub fn save_key(vendor: &str, secret: &str) -> Result<(), String> {
        let cleaned = super::normalize_secret(secret);
        let mut target = target_wide(vendor);
        let bytes: Vec<u16> = cleaned.encode_utf16().collect();
        let byte_len = (bytes.len() * 2) as u32;
        let cred = CREDENTIALW {
            Flags: CRED_FLAGS(0),
            Type: CRED_TYPE_GENERIC,
            TargetName: windows::core::PWSTR(target.as_mut_ptr()),
            Comment: windows::core::PWSTR::null(),
            LastWritten: Default::default(),
            CredentialBlobSize: byte_len,
            CredentialBlob: if byte_len > 0 {
                bytes.as_ptr() as *mut u8
            } else {
                ptr::null_mut()
            },
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            AttributeCount: 0,
            Attributes: ptr::null_mut(),
            TargetAlias: windows::core::PWSTR::null(),
            UserName: windows::core::PWSTR::null(),
        };
        unsafe { CredWriteW(&cred, 0) }.map_err(|e| format!("CredWriteW failed: {e}"))
    }

    pub fn read_key(vendor: &str) -> Option<String> {
        let target = target_wide(vendor);
        let mut pcred: *mut CREDENTIALW = ptr::null_mut();
        let ok = unsafe { CredReadW(PCWSTR(target.as_ptr()), CRED_TYPE_GENERIC, Some(0), &mut pcred) };
        if ok.is_err() || pcred.is_null() {
            return None;
        }
        let out = unsafe {
            let cred = &*pcred;
            if cred.CredentialBlob.is_null() || cred.CredentialBlobSize < 2 {
                None
            } else {
                let slice = std::slice::from_raw_parts(
                    cred.CredentialBlob as *const u16,
                    (cred.CredentialBlobSize as usize) / 2,
                );
                Some(String::from_utf16_lossy(slice))
            }
        };
        unsafe { CredFree(pcred as *const c_void) };
        out.map(|s| super::normalize_secret(&s))
            .filter(|s| !s.is_empty())
    }

    pub fn delete_key(vendor: &str) -> Result<(), String> {
        let target = target_wide(vendor);
        let res = unsafe { CredDeleteW(PCWSTR(target.as_ptr()), CRED_TYPE_GENERIC, Some(0)) };
        match res {
            Ok(()) => Ok(()),
            Err(e) => {
                // ERROR_NOT_FOUND (1168) is fine when already absent
                if unsafe { GetLastError().0 } == 1168 {
                    Ok(())
                } else {
                    Err(format!("CredDeleteW failed: {e}"))
                }
            }
        }
    }
}

#[cfg(not(windows))]
mod imp {
    pub fn save_key(_vendor: &str, _secret: &str) -> Result<(), String> {
        Err("Windows Credential Manager only available on Windows".into())
    }
    pub fn read_key(_vendor: &str) -> Option<String> {
        None
    }
    pub fn delete_key(_vendor: &str) -> Result<(), String> {
        Ok(())
    }
}

pub use imp::{delete_key, read_key, save_key};

pub fn key_presence_map() -> HashMap<String, bool> {
    let mut map = HashMap::new();
    for (vendor, env_name) in VENDOR_ENV_MAP {
        let present = read_key(vendor).is_some()
            || std::env::var(env_name)
                .map(|v| !v.trim().is_empty())
                .unwrap_or(false);
        map.insert((*vendor).to_string(), present);
    }
    map
}

pub fn load_env_secrets() -> HashMap<String, String> {
    let mut out = HashMap::new();
    for (vendor, env_name) in VENDOR_ENV_MAP {
        if let Some(val) = read_key(vendor) {
            out.insert((*env_name).to_string(), val);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_supported_vendors() {
        assert_eq!(env_var_for_vendor("openai"), Some("OPENAI_API_KEY"));
        assert_eq!(env_var_for_vendor("GEMINI"), Some("GEMINI_API_KEY"));
        assert_eq!(env_var_for_vendor("nvidia"), Some("NVIDIA_API_KEY"));
        assert_eq!(env_var_for_vendor("openai-compatible"), Some("OPENAI_COMPATIBLE_API_KEY"));
        assert_eq!(env_var_for_vendor("unknown"), None);
    }

    #[test]
    fn trims_whitespace_and_quotes_from_secrets() {
        assert_eq!(normalize_secret("  \"nvapi-abc123\" \r\n"), "nvapi-abc123");
        assert_eq!(normalize_secret("  'sk-test-key'  "), "sk-test-key");
        assert_eq!(normalize_secret("  \"\"  "), "");
    }
}
