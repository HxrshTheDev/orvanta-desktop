"""Optional offline spoken responses via Windows SAPI5 (pywin32 COM) with truthful voice enumeration."""

from __future__ import annotations

import queue
import sys
import threading
from typing import Any


def enumerate_installed_voices() -> list[dict[str, Any]]:
    """Enumerate installed Windows SAPI5 voices from the Windows Registry safely (no COM lifetime risk)."""
    if sys.platform != "win32":
        return []
    import winreg

    voices: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Speech\Voices\Tokens", "windows_sapi5", "standard_sapi5"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Speech\Voices\Tokens", "windows_sapi5", "standard_sapi5"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Speech_OneCore\Voices\Tokens", "windows_onecore", "windows_onecore"),
    )
    for hive, subkey, engine, default_tier in roots:
        try:
            with winreg.OpenKey(hive, subkey) as k:
                count = winreg.QueryInfoKey(k)[0]
                for i in range(count):
                    tok_name = winreg.EnumKey(k, i)
                    full_id = f"HKEY\\{subkey}\\{tok_name}"
                    if full_id in seen_ids:
                        continue
                    seen_ids.add(full_id)
                    try:
                        with winreg.OpenKey(k, tok_name) as vk:
                            try:
                                desc, _ = winreg.QueryValueEx(vk, "")
                            except OSError:
                                desc = tok_name
                            gender = ""
                            lang = ""
                            attr_name = ""
                            try:
                                with winreg.OpenKey(vk, "Attributes") as ak:
                                    for attr_k, target in (("Gender", "gender"), ("Language", "lang"), ("Name", "attr_name")):
                                        try:
                                            val, _ = winreg.QueryValueEx(ak, attr_k)
                                            if target == "gender":
                                                gender = str(val)
                                            elif target == "lang":
                                                lang = str(val)
                                            else:
                                                attr_name = str(val)
                                        except OSError:
                                            pass
                            except OSError:
                                pass
                            display = str(attr_name or desc or tok_name).strip()
                            voices.append(
                                {
                                    "id": tok_name,
                                    "name": display,
                                    "gender": gender,
                                    "language": lang,
                                    "engine": engine,
                                    "quality_tier": default_tier,
                                    "neural": False,
                                    "sapi5_usable": (engine == "windows_sapi5"),
                                }
                            )
                    except OSError:
                        continue
        except OSError:
            continue
    return voices


def pick_best_offline_voice(voices: list[dict[str, Any]] | None = None, preferred_name: str = "") -> dict[str, Any] | None:
    items = voices if voices is not None else enumerate_installed_voices()
    sapi_items = [v for v in items if v.get("sapi5_usable", True)] or items
    if not sapi_items:
        return None
    if preferred_name.strip():
        q = preferred_name.strip().lower()
        for v in sapi_items:
            if q in v["name"].lower():
                return v
    for v in sapi_items:
        if "zira" in v["name"].lower() or "david" in v["name"].lower():
            return v
    return sapi_items[0]


def voice_pipeline_architecture() -> dict[str, Any]:
    """Truthfully separate voice subsystem stages without conflating ASR/TTS with conversational LLM."""
    voices = enumerate_installed_voices()
    best = pick_best_offline_voice(voices)
    return {
        "wake_word": {"supported": False, "mode": "push_to_talk_only", "hotkey": "Ctrl+Space"},
        "vad": {"implemented": True, "engine": "PttSilenceDetector (RMS energy + trailing silence auto-stop)"},
        "stt": {"offline_capable": True, "engines": ["onnx-asr (parakeet/whisper)", "loopback whisper-local", "optional cloud STT"]},
        "conversational_intelligence": {"separate_from_asr": True, "blocked_in_local_mode": True},
        "tts": {
            "engine": "windows_sapi5",
            "installed_voices": voices,
            "selected_default": best,
            "note": "Windows SAPI5 voices are local desktop speech voices whose quality depends on installed Windows Speech packs (Settings -> Time & Language -> Speech).",
        },
        "playback_interruption": {"supported": True, "mechanism": "STA-safe SVSFPurgeBeforeSpeak + stop event + double-Esc / stop endpoint"},
    }


class SpeechSynthesizer:
    """Thread-safe STA COM TTS worker on Windows SAPI5 with voice selection and instant stop/interrupt."""

    def __init__(self, enabled: bool = False, preferred_voice: str = ""):
        self.enabled = enabled
        self.preferred_voice = preferred_voice
        self.selected_voice_name: str = ""
        self.last_spoken_text: str = ""
        self._q: queue.Queue[str | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._speaking = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_speaking(self) -> bool:
        return self._speaking.is_set()

    def start(self) -> None:
        if self._thread is not None or sys.platform != "win32":
            return
        self._thread = threading.Thread(target=self._run, name="skydive-tts", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        voice = None
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voice.Rate = 1
            tokens = voice.GetVoices()
            if tokens.Count > 0:
                chosen_idx = 0
                pref = self.preferred_voice.strip().lower()
                if pref:
                    for i in range(int(tokens.Count)):
                        if pref in str(tokens.Item(i).GetDescription() or "").lower():
                            chosen_idx = i
                            break
                voice.Voice = tokens.Item(chosen_idx)
                self.selected_voice_name = str(tokens.Item(chosen_idx).GetDescription() or "")

            while True:
                try:
                    text = self._q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if text is None:
                    break
                if not self.enabled or self._stop_event.is_set() or not text.strip():
                    self._speaking.clear()
                    continue
                try:
                    self._speaking.set()
                    self.last_spoken_text = text[:600]
                    voice.Speak(text[:600], 3)
                    while not voice.WaitUntilDone(40):
                        if self._stop_event.is_set() or not self.enabled:
                            voice.Speak("", 3)
                            break
                except Exception:
                    pass
                finally:
                    self._speaking.clear()
        except Exception:
            self._speaking.clear()
        finally:
            voice = None

    def speak(self, text: str) -> bool:
        if not self.enabled or sys.platform != "win32" or not text.strip():
            return False
        self._stop_event.clear()
        self.start()
        self._speaking.set()
        self._q.put(text)
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self._speaking.clear()
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def close(self) -> None:
        self.stop()
        if self._thread is not None:
            self._q.put(None)
            self._thread.join(timeout=1.5)
            self._thread = None
