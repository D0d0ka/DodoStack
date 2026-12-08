/* Native WebVTT timing corrections; source timings are never overwritten. */
((scope) => {
  "use strict";
  class SubtitleTiming {
    constructor() { this.originals = new WeakMap(); }
    apply(cues, seconds) {
      if (!Number.isFinite(seconds) || Math.abs(seconds) > 3600) throw new RangeError("Invalid subtitle timing");
      // Changing times can reorder TextTrackCueList, so work from a snapshot.
      for (const cue of Array.from(cues || [])) {
        if (!Number.isFinite(cue.startTime) || !Number.isFinite(cue.endTime)) continue;
        if (!this.originals.has(cue)) this.originals.set(cue, {start: cue.startTime, end: cue.endTime});
        const original = this.originals.get(cue);
        const start = Math.max(0, original.start + seconds);
        const end = Math.max(0, original.end + seconds);
        // Keep start <= end even on browsers validating each setter separately.
        if (start > cue.endTime) {
          cue.endTime = end;
          cue.startTime = start;
        } else {
          cue.startTime = start;
          cue.endTime = end;
        }
      }
    }
  }
  if (typeof module !== "undefined" && module.exports) module.exports = SubtitleTiming;
  else scope.DodoSubtitleTiming = SubtitleTiming;
})(typeof window !== "undefined" ? window : globalThis);
