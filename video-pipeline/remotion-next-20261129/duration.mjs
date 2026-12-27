export function durationMatches(duration, frames, fps) {
  return Number.isFinite(duration) && duration > 0 && Number.isInteger(frames) && frames > 0 &&
    Number.isFinite(fps) && fps > 0 && Math.abs(duration - frames / fps) <= 0.10;
}
