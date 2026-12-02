"""Compare every configured British female voice for FRIDAY across edge-tts and Kokoro."""

from __future__ import annotations

import argparse
import sys
import time

import tts

TEST_LINES: tuple[str, ...] = (
    "Good evening, Zuko. All systems are running smoothly.",
    "I'd suggest backing up first. That deletion is irreversible.",
    "Done. Though I'll admit, I enjoyed that more than I should have.",
)


def _try_voice(engine: str, voice: str) -> None:
    print(f"\n=== Engine: {engine} | Voice: {voice} ===")
    for idx, line in enumerate(TEST_LINES, start=1):
        print(f"  [{idx}] {line}")
        try:
            cfg = tts.load_tts_config()
            if engine == "edge-tts":
                pcm = tts._synthesize_edge_tts(line, voice, float(cfg.get("speed", 1.07)))
            else:
                pcm = tts._synthesize_kokoro(line, voice, float(cfg.get("speed", 1.07)), cfg)
            tts._play_pcm_interruptible(pcm[0], pcm[1], float(cfg.get("volume", 0.9)))
            time.sleep(0.25)
        except Exception as exc:
            print(f"  [skipped] {engine} / {voice}: {exc}")
            break


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare FRIDAY's configured British voices.")
    parser.add_argument("--engine", choices=["all", "edge-tts", "kokoro"], default="all")
    args = parser.parse_args()

    cfg = tts.load_tts_config()

    if args.engine in {"all", "edge-tts"}:
        edge_voices = [cfg.get("edge_voice", "en-GB-SoniaNeural"), *cfg.get("edge_alternatives", [])]
        for voice in dict.fromkeys(edge_voices):
            _try_voice("edge-tts", voice)

    if args.engine in {"all", "kokoro"}:
        kokoro_voices = [cfg.get("kokoro_voice", "bf_emma"), *cfg.get("kokoro_alternatives", [])]
        for voice in dict.fromkeys(kokoro_voices):
            _try_voice("kokoro", voice)

    print("\nDone. Update 'edge_voice', 'kokoro_voice', or 'engine' in tts_config.json to pick your favourite.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
