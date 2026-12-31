import { useEffect, useState } from "react";

/**
 * Collapse frequency-bin energy (0..255) into `bars` normalised heights (0..1)
 * for the audio-reactive waveform. Pure so it can be unit tested without Web Audio.
 */
export function normalizeLevels(bins: ArrayLike<number>, bars: number): number[] {
  if (bars <= 0) return [];
  if (bins.length === 0) return new Array<number>(bars).fill(0);
  const result: number[] = [];
  for (let bar = 0; bar < bars; bar += 1) {
    const start = Math.floor((bar * bins.length) / bars);
    const end = Math.max(start + 1, Math.floor(((bar + 1) * bins.length) / bars));
    let sum = 0;
    let count = 0;
    for (let index = start; index < end && index < bins.length; index += 1) {
      sum += bins[index] ?? 0;
      count += 1;
    }
    const average = count > 0 ? sum / count : 0;
    result.push(Math.max(0, Math.min(1, average / 255)));
  }
  return result;
}

/**
 * Sample live audio levels from a microphone/playback MediaStream using the
 * Web Audio API. The voice worker phase will pass its capture/playback stream
 * here; until then `stream` is null and the waveform uses its activity motion.
 */
export function useAudioLevels(stream: MediaStream | null, bars = 7): number[] {
  const [levels, setLevels] = useState<number[]>([]);

  useEffect(() => {
    if (!stream || typeof window === "undefined") {
      setLevels([]);
      return;
    }
    const Ctor =
      window.AudioContext ??
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return;

    let context: AudioContext;
    try {
      context = new Ctor();
    } catch {
      return;
    }
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 64;
    analyser.smoothingTimeConstant = 0.72;
    source.connect(analyser);

    const buffer = new Uint8Array(new ArrayBuffer(analyser.frequencyBinCount));
    let frame = 0;

    const tick = () => {
      analyser.getByteFrequencyData(buffer);
      setLevels(normalizeLevels(buffer, bars));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(frame);
      source.disconnect();
      void context.close().catch(() => {});
    };
  }, [stream, bars]);

  return levels;
}
