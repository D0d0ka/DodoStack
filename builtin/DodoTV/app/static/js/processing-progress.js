/* Shared presentation for synchronous and resumable video-processing status. */
((root) => {
  "use strict";
  const stages = { preparing: "Preparing media", copying: "Saving uploaded video", probing: "Analysing video",
    converting: "Converting video", verifying: "Checking converted video", previews: "Generating preview images",
    saving: "Saving media details", complete: "Processing complete", failed: "Processing failed" };
  const finite = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0;
  const duration = (value) => {
    const seconds = Math.floor(value);
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
  };
  const describe = (state = {}) => {
    const label = stages[state.stage] || stages.preparing;
    const percent = state.stage === "complete" ? 100 : finite(state.percent) ? Math.min(99, state.percent) : null;
    const details = [];
    if (state.stage === "converting") {
      if (finite(state.processed_seconds) && finite(state.duration_seconds)) {
        details.push(`${duration(state.processed_seconds)} / ${duration(state.duration_seconds)} processed`);
      }
      if (finite(state.speed) && state.speed > 0) details.push(`${state.speed.toFixed(1)}× speed`);
      if (finite(state.eta_seconds)) details.push(`about ${duration(state.eta_seconds)} remaining`);
    }
    if (finite(state.elapsed_seconds)) details.push(`${duration(state.elapsed_seconds)} elapsed`);
    return { label, percent, detail: details.join(" · ") || "Processing on the server. Please keep this tab open." };
  };
  if (typeof module !== "undefined" && module.exports) module.exports = { describe };
  else root.DodoTVProcessing = { describe };
})(globalThis);
