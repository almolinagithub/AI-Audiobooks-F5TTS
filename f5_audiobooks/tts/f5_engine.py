from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class F5Settings:
    model: str = "F5TTS_v1_Base"
    speed: float = 1.0
    nfe_step: int = 32
    cfg_strength: float = 2.0
    cross_fade_duration: float = 0.15
    remove_silence: bool = False
    device: str | None = None


class F5Engine:
    def __init__(self, settings: F5Settings | None = None) -> None:
        self.settings = settings or F5Settings()

        try:
            from f5_tts.api import F5TTS
        except Exception as exc:  # pragma: no cover - depends on heavy runtime deps
            raise RuntimeError(
                "F5-TTS is not installed. Activate your env and run: pip install -r requirements.txt"
            ) from exc

        device = self.settings.device or None
        self.client = F5TTS(model=self.settings.model, device=device)

    def synthesize(
        self,
        *,
        text: str,
        ref_audio: Path,
        ref_text: str,
        output_wav: Path,
        show_info: Callable[[str], None] = print,
    ) -> Path:
        output_wav.parent.mkdir(parents=True, exist_ok=True)
        self.client.infer(
            ref_file=str(ref_audio),
            ref_text=ref_text,
            gen_text=text,
            file_wave=str(output_wav),
            speed=self.settings.speed,
            nfe_step=self.settings.nfe_step,
            cfg_strength=self.settings.cfg_strength,
            cross_fade_duration=self.settings.cross_fade_duration,
            remove_silence=self.settings.remove_silence,
            show_info=show_info,
        )
        return output_wav

