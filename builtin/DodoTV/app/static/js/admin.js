/* Dodo TV — admin studio interactions */
(() => {
  "use strict";

  /* Restore the studio's own scroll container after POST/redirect or XHR save. */
  const scrollKey = "dodo-admin-submit-scroll";
  const pageAddress = () => window.location.pathname + window.location.search;
  const rememberScroll = () => {
    const main = document.querySelector(".admin-main");
    try {
      sessionStorage.setItem(scrollKey, JSON.stringify({ path: pageAddress(),
        main: main?.scrollTop || 0, left: main?.scrollLeft || 0,
        y: window.scrollY, x: window.scrollX, time: Date.now() }));
    } catch (_) { /* Saving still works when browser storage is unavailable. */ }
  };
  document.addEventListener("submit", (event) => {
    if (event.target instanceof HTMLFormElement && event.target.method.toLowerCase() === "post") rememberScroll();
  }, true);
  try {
    const saved = JSON.parse(sessionStorage.getItem(scrollKey) || "null");
    sessionStorage.removeItem(scrollKey);
    if (saved && saved.path === pageAddress() && Date.now() - saved.time < 86400000) {
      const restore = () => {
        const main = document.querySelector(".admin-main");
        if (main) { main.scrollTop = saved.main; main.scrollLeft = saved.left; }
        window.scrollTo(saved.x, saved.y);
      };
      requestAnimationFrame(() => requestAnimationFrame(restore));
      window.addEventListener("load", restore, { once: true });
    }
  } catch (_) { /* Ignore stale or disabled browser storage. */ }

  const sidebar = document.getElementById("admin-sidebar");
  const toggle = document.querySelector("[data-admin-toggle]");
  const setSidebarOpen = (open) => {
    sidebar?.classList.toggle("open", open);
    toggle?.setAttribute("aria-expanded", String(open));
  };
  toggle?.addEventListener("click", () => setSidebarOpen(!sidebar?.classList.contains("open")));
  document.addEventListener("click", (event) => {
    if (
      sidebar?.classList.contains("open") &&
      !sidebar.contains(event.target) &&
      !toggle?.contains(event.target)
    ) {
      setSidebarOpen(false);
    }
  });

  /* Bulk metadata apply --------------------------------------------------- */
  const bulkForm = document.querySelector("[data-bulk-form]");
  if (bulkForm) {
    const selectedInput = bulkForm.querySelector("#bulk-episode-ids");
    const checkboxes = Array.from(bulkForm.querySelectorAll("[data-episode-select]"));
    const countLabel = bulkForm.querySelector("[data-selected-count]");
    const selectAll = bulkForm.querySelector("#bulk-select-all");
    const targetRadios = Array.from(bulkForm.querySelectorAll('input[name="target"]'));
    const episodeList = bulkForm.querySelector(".bulk-episode-select-list");

    const targetValue = () =>
      targetRadios.find((radio) => radio.checked)?.value || "all";

    const update = () => {
      const selected = checkboxes.filter((box) => box.checked).length;
      if (countLabel) countLabel.textContent = `${selected} episode${selected === 1 ? "" : "s"} selected`;
      if (selectAll) {
        selectAll.checked = selected > 0 && selected === checkboxes.length;
        selectAll.indeterminate = selected > 0 && selected < checkboxes.length;
      }
      if (episodeList) {
        episodeList.style.display = targetValue() === "selected" ? "" : "none";
      }
    };

    checkboxes.forEach((box) => box.addEventListener("change", update));
    selectAll?.addEventListener("change", () => {
      checkboxes.forEach((box) => {
        box.checked = selectAll.checked;
      });
      update();
    });
    targetRadios.forEach((radio) => radio.addEventListener("change", update));

    bulkForm.addEventListener("submit", (event) => {
      if (targetValue() === "selected") {
        const ids = checkboxes.filter((box) => box.checked).map((box) => box.value);
        if (!ids.length) {
          event.preventDefault();
          window.alert("Select at least one episode, or choose another target.");
          return;
        }
        if (selectedInput) selectedInput.value = ids.join(",");
      } else if (selectedInput) {
        selectedInput.value = "";
      }
    });
    update();
  }

  /* XHR upload progress --------------------------------------------------- */
  const episodeUpload = document.querySelector("[data-episode-upload]");
  if (episodeUpload) {
    const rows = episodeUpload.querySelector("[data-episode-rows]");
    const add = episodeUpload.querySelector("[data-add-episode]");
    const renumber = () => {
      const items = Array.from(rows.children);
      items.forEach((row, index) => {
        row.querySelector("[data-row-number]").textContent = String(index + 1);
        row.querySelector('input[type="file"]').name = `video_${index}`;
        row.querySelector("[data-remove-episode]").disabled = items.length === 1;
      });
      add.disabled = items.length >= 20;
    };
    add.addEventListener("click", () => {
      if (rows.children.length >= 20) return;
      const last = rows.lastElementChild;
      const row = last.cloneNode(true);
      row.querySelector('[name="number"]').value = Math.min(999, Number(last.querySelector('[name="number"]').value) + 1);
      row.querySelector('[name="title"]').value = "";
      row.querySelector('input[type="file"]').value = "";
      row.querySelectorAll("input").forEach((input) => { input.disabled = false; });
      row.querySelector("[data-episode-status]").textContent = "";
      delete row.dataset.complete;
      delete row.dataset.uploadId;
      rows.appendChild(row);
      renumber();
      row.querySelector('[name="title"]').focus();
    });
    rows.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-remove-episode]");
      if (button && rows.children.length > 1) {
        const row = button.closest(".bulk-upload-row");
        if (row.dataset.uploadId) {
          button.disabled = true;
          try {
            await jsonRequest(`${episodeUpload.dataset.uploadApi}/${row.dataset.uploadId}`, { method: "DELETE",
              headers: { "X-CSRFToken": episodeUpload.querySelector('[name="csrf_token"]').value } });
          } catch (error) {
            button.disabled = false;
            showError(error.message);
            return;
          }
        }
        row.remove();
        renumber();
      }
    });
    renumber();
  }

  const overlay = document.getElementById("upload-overlay");
  const bar = document.getElementById("upload-bar");
  const percentLabel = document.getElementById("upload-percent");
  const statusLabel = document.getElementById("upload-status");
  const titleLabel = document.getElementById("upload-title");
  const noteLabel = document.getElementById("upload-note");
  const processingBox = document.getElementById("processing-progress");
  const processingTrack = document.getElementById("processing-track");
  const processingBar = document.getElementById("processing-bar");
  const resetProcessing = () => { if (processingBox) processingBox.hidden = true; };
  const renderProcessing = (state) => {
    if (!processingBox) return;
    const view = window.DodoTVProcessing.describe(state);
    processingBox.hidden = false;
    document.getElementById("processing-status").textContent = view.label;
    document.getElementById("processing-detail").textContent = view.detail;
    document.getElementById("processing-percent").textContent = view.percent === null ? "Working…" : `${Math.floor(view.percent)}%`;
    processingTrack.classList.toggle("indeterminate", view.percent === null);
    if (view.percent === null) processingTrack.removeAttribute("aria-valuenow");
    else processingTrack.setAttribute("aria-valuenow", String(view.percent));
    processingTrack.setAttribute("aria-valuetext", view.label);
    processingBar.style.width = `${view.percent ?? 35}%`;
  };

  const openOverlay = () => {
    resetProcessing();
    if (!overlay) return;
    overlay.classList.add("open");
    overlay.setAttribute("aria-hidden", "false");
    if (bar) bar.style.width = "0%";
    if (percentLabel) percentLabel.textContent = "0%";
    if (statusLabel) statusLabel.textContent = "Preparing upload…";
    if (titleLabel) titleLabel.textContent = "Uploading media…";
    if (noteLabel) {
      noteLabel.textContent =
        "Please keep this tab open. Videos are validated and preview frames are generated after the upload completes.";
    }
  };
  const closeOverlay = () => {
    if (!overlay) return;
    overlay.classList.remove("open");
    overlay.setAttribute("aria-hidden", "true");
  };

  const showError = (message) => {
    const stack = document.querySelector(".toast-stack") || (() => {
      const div = document.createElement("div");
      div.className = "toast-stack";
      document.body.appendChild(div);
      return div;
    })();
    const toast = document.createElement("div");
    toast.className = "toast toast-error";
    toast.setAttribute("role", "status");
    const dot = document.createElement("span");
    dot.className = "toast-dot";
    const text = document.createElement("p");
    text.textContent = message;
    toast.append(dot, text);
    stack.appendChild(toast);
    window.setTimeout(() => toast.remove(), 9000);
  };

  const humanSize = (bytes) => {
    if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };

  /* Resumable bulk uploads: one transfer and one processing job at a time. */
  const pause = (ms) => new Promise((resolve) => window.setTimeout(resolve, ms));
  const jsonRequest = async (url, options = {}) => {
    let response;
    try {
      response = await fetch(url, { credentials: "same-origin", ...options,
        headers: { Accept: "application/json", ...options.headers } });
    } catch (_) {
      throw new Error("Connection interrupted. Keep the files selected and click Upload episodes to resume.");
    }
    let data;
    const reference = response.headers.get("X-Request-ID");
    const detail = reference ? ` Reference: ${reference}` : "";
    try { data = await response.json(); } catch (_) {
      throw Object.assign(new Error(`The server returned HTTP ${response.status}. Check your sign-in and retry.${detail}`), { status: response.status });
    }
    if (!response.ok) throw Object.assign(new Error((data.error || `Upload failed (HTTP ${response.status}).`) + detail), { status: response.status });
    return data;
  };
  const sendChunk = (url, blob, offset, csrf, progress) => new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    xhr.timeout = 60000;
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-CSRFToken", csrf);
    xhr.setRequestHeader("Upload-Offset", String(offset));
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.addEventListener("progress", (event) => progress(event.loaded));
    xhr.addEventListener("load", () => {
      let data;
      try { data = JSON.parse(xhr.responseText); } catch (_) { data = {}; }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else {
        const reference = xhr.getResponseHeader("X-Request-ID");
        reject(new Error((data.error || `Chunk upload failed (HTTP ${xhr.status}).`) + (reference ? ` Reference: ${reference}` : "")));
      }
    });
    ["error", "timeout", "abort"].forEach((name) => xhr.addEventListener(name, () => reject(new Error("Video transfer interrupted. Retry to resume."))));
    xhr.send(blob);
  });
  const uploadEpisodes = async (form) => {
    if (form.dataset.uploading === "true") return;
    if (!form.reportValidity()) return;
    form.dataset.uploading = "true";
    const rows = Array.from(form.querySelector("[data-episode-rows]").children);
    const csrf = form.querySelector('[name="csrf_token"]').value;
    const publish = form.querySelector('[name="publish"]').checked;
    const controls = Array.from(form.querySelectorAll("input, button"));
    controls.forEach((element) => { element.disabled = true; });
    openOverlay();
    let failures = 0;
    const stored = (key) => { try { return sessionStorage.getItem(key); } catch (_) { return null; } };
    const store = (key, value) => { try { sessionStorage.setItem(key, value); } catch (_) { /* Continue without reload recovery. */ } };
    try {
      for (let index = 0; index < rows.length; index += 1) {
        const row = rows[index];
        if (row.dataset.complete === "true") continue;
        resetProcessing();
        const label = row.querySelector("[data-episode-status]");
        const file = row.querySelector('input[type="file"]').files[0];
        const details = {
          season: row.querySelector('[name="season"]').value,
          number: row.querySelector('[name="number"]').value,
          title: row.querySelector('[name="title"]').value.trim(),
          filename: file.name, size: file.size, publish,
        };
        const key = `dodo-episode-upload:${form.dataset.uploadAccount}:${form.dataset.uploadApi}:${JSON.stringify(details)}:${file.lastModified}`;
        let id = stored(key);
        if (!id) {
          id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
          store(key, id);
        }
        const jobUrl = `${form.dataset.uploadApi}/${id}`;
        if (titleLabel) titleLabel.textContent = `Episode ${index + 1} of ${rows.length}: ${details.title}`;
        try {
          if (row.dataset.uploadId && row.dataset.uploadId !== id) {
            try {
              await jsonRequest(`${form.dataset.uploadApi}/${row.dataset.uploadId}`, { method: "DELETE", headers: { "X-CSRFToken": csrf } });
            } catch (error) {
              if (error.status !== 404) throw error;
            }
          }
          row.dataset.uploadId = id;
          label.textContent = "Connecting…";
          let state = await jsonRequest(form.dataset.uploadApi, { method: "POST",
            headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
            body: JSON.stringify({ ...details, id }) });
          let retries = 0;
          while (state.state === "receiving" && state.offset < file.size) {
            const offset = state.offset;
            const chunk = file.slice(offset, offset + state.chunk_size);
            const progress = (sent) => {
              const bytes = Math.min(file.size, offset + sent);
              const percent = Math.floor(bytes / file.size * 100);
              label.textContent = `Uploading: ${humanSize(bytes)} / ${humanSize(file.size)}`;
              if (statusLabel) statusLabel.textContent = label.textContent;
              if (percentLabel) percentLabel.textContent = `${percent}%`;
              if (bar) bar.style.width = `${percent}%`;
            };
            try {
              state = await sendChunk(jobUrl, chunk, offset, csrf, progress);
              retries = 0;
            } catch (error) {
              if (++retries > 4) throw error;
              label.textContent = "Connection interrupted. Reconnecting…";
              await pause(1000 * retries);
              // The response may have been lost after the chunk was saved.
              try { state = await jsonRequest(jobUrl); }
              catch (_) { /* Retry the chunk; an offset conflict will reconcile it. */ }
            }
          }
          if (state.state === "receiving" || state.state === "failed") {
            state = await jsonRequest(`${jobUrl}/process`, { method: "POST", headers: { "X-CSRFToken": csrf } });
          }
          retries = 0;
          while (state.state === "queued" || state.state === "processing") {
            const processing = state.state === "queued" ? { stage: "preparing" } : state.processing;
            const view = window.DodoTVProcessing.describe(processing);
            label.textContent = state.state === "queued" ? "Waiting for video processing…" : view.label;
            renderProcessing(processing);
            if (statusLabel) statusLabel.textContent = "Upload complete";
            if (percentLabel) percentLabel.textContent = "100%";
            if (bar) bar.style.width = "100%";
            if (noteLabel) noteLabel.textContent = "Video processing continues on the server. Video conversion can take a long time. Keep this tab open for the next episode.";
            await pause(2000);
            try { state = await jsonRequest(jobUrl); retries = 0; }
            catch (error) { if (++retries > 4) throw error; }
          }
          if (state.state !== "complete") throw new Error(state.error || "Video processing failed. Retry to process the saved file again.");
          if (state.embedded_subtitles) {
            const embedded = state.embedded_subtitles;
            const tracks = embedded.tracks.filter((track) => track.supported);
            if (tracks.length) {
              const names = tracks.map((track) => `${track.label} (${track.language})`).join(", ");
              const use = window.confirm(`${details.title}: embedded subtitles found: ${names}. Extract and use them?`);
              label.textContent = use ? "Extracting embedded subtitles…" : "Skipping embedded subtitles…";
              await jsonRequest(embedded.url, { method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
                body: JSON.stringify({ action: use ? "extract" : "skip", tracks: tracks.map((track) => track.index) }) });
            }
          }
          row.dataset.complete = "true";
          label.textContent = state.warning ? `Saved. ${state.warning}` : "Saved successfully.";
        } catch (error) {
          failures += 1;
          label.textContent = error.message;
        }
      }
    } finally {
      form.dataset.uploading = "false";
      controls.forEach((element) => { element.disabled = false; });
      rows.filter((row) => row.dataset.complete === "true").forEach((row) => {
        row.querySelectorAll("input").forEach((input) => { input.disabled = true; });
      });
      const add = form.querySelector("[data-add-episode]");
      if (add) add.disabled = rows.length >= 20;
      if (rows.length === 1) rows[0].querySelector("[data-remove-episode]").disabled = true;
      closeOverlay();
    }
    if (failures) showError(`${failures} episode(s) need attention. Completed episodes are saved. Fix the rows and click Upload episodes to continue.`);
    else window.location.href = form.dataset.showUrl;
  };

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (!form.matches("[data-upload-form]")) return;
    if (event.defaultPrevented) return;
    if (form.matches("[data-episode-upload]")) {
      event.preventDefault();
      uploadEpisodes(form).catch((error) => showError(error.message));
      return;
    }

    const fileInputs = Array.from(form.querySelectorAll('input[type="file"]'));
    const files = fileInputs.flatMap((input) => Array.from(input.files || []));
    const youtubeImport = Boolean(form.querySelector('[name="youtube_url"]')?.value.trim());
    const torrentImport = Boolean(form.querySelector('[name="torrent_job"]')?.value);
    if (!files.length && !youtubeImport && !torrentImport) return;

    event.preventDefault();
    if (form.dataset.uploading === "true") return;
    form.dataset.uploading = "true";
    const totalBytes = files.reduce((sum, file) => sum + file.size, 0);
    openOverlay();
    const showDownloadStatus = () => {
      const subtitlesOnly = form.matches("[data-subtitle-import]");
      if (titleLabel) titleLabel.textContent = subtitlesOnly ? "Downloading subtitles…" : "Downloading from YouTube…";
      if (statusLabel) statusLabel.textContent = subtitlesOnly ? "Downloading selected subtitle tracks from YouTube" : "Downloading video and selected media, then generating preview frames";
      if (percentLabel) percentLabel.textContent = "Please wait";
      if (noteLabel) noteLabel.textContent = "Keep this tab open. Long videos can take several minutes.";
    };
    if (youtubeImport) showDownloadStatus();

    let progressId;
    try {
      const state = await jsonRequest(overlay.dataset.processingApi, { method: "POST",
        headers: { "X-CSRFToken": form.querySelector('[name="csrf_token"]').value } });
      progressId = state.id;
    } catch (error) {
      form.dataset.uploading = "false";
      closeOverlay();
      showError(error.message);
      return;
    }
    let finished = false;
    let pollTimer;
    const pollProcessing = async () => {
      if (finished) return;
      try {
        const state = await jsonRequest(`${overlay.dataset.processingApi}/${progressId}`);
        if (!finished) renderProcessing(state);
      } catch (_) {
        if (!finished) document.getElementById("processing-detail").textContent = "Reconnecting to processing updates…";
      }
      if (!finished) pollTimer = setTimeout(pollProcessing, 1500);
    };
    const xhr = new XMLHttpRequest();
    xhr.open("POST", form.action || window.location.href, true);
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
    xhr.setRequestHeader("Accept", "text/html, application/json");
    xhr.setRequestHeader("X-Upload-ID", progressId);
    xhr.upload.addEventListener("load", () => {
      renderProcessing({ stage: "preparing" });
      pollProcessing();
    });
    xhr.addEventListener("loadend", () => {
      finished = true;
      clearTimeout(pollTimer);
      form.dataset.uploading = "false";
    });
    xhr.upload.addEventListener("progress", (progressEvent) => {
      if (!progressEvent.lengthComputable) return;
      const percent = Math.min(100, Math.round((progressEvent.loaded / progressEvent.total) * 100));
      if (bar) bar.style.width = `${percent}%`;
      if (percentLabel) percentLabel.textContent = `${percent}%`;
      if (statusLabel) {
        statusLabel.textContent = `${humanSize(progressEvent.loaded)} of ${humanSize(progressEvent.total)} uploaded`;
      }
      if (percent >= 100) {
        if (youtubeImport) {
          showDownloadStatus();
          return;
        }
        if (titleLabel) titleLabel.textContent = "Processing media…";
        if (statusLabel) statusLabel.textContent = "Upload complete";
        if (noteLabel) {
          noteLabel.textContent =
            "Videos are being checked, converted for playback when needed, and preview frames generated. Large files can take several minutes. Keep this tab open.";
        }
      }
    });

    xhr.addEventListener("load", () => {
      const contentType = xhr.getResponseHeader("Content-Type") || "";
      const isJson = contentType.includes("application/json");
      if (isJson) {
        let data = {};
        try {
          data = JSON.parse(xhr.responseText);
        } catch (error) {
          data = {};
        }
        closeOverlay();
        showError(data.error || `Upload failed (HTTP ${xhr.status}).`);
        return;
      }

      if (xhr.status === 0 || xhr.status >= 500) {
        closeOverlay();
        showError(`The server could not finish the upload (HTTP ${xhr.status || "network error"}).`);
        return;
      }

      const finalUrl = xhr.responseURL || window.location.href;
      let samePath = false;
      try {
        samePath = new URL(finalUrl).pathname === window.location.pathname;
      } catch (error) {
        samePath = false;
      }

      const doc = new DOMParser().parseFromString(xhr.responseText, "text/html");
      const hasSuccess = Boolean(doc.querySelector(".toast-success"));
      const hasError = Boolean(doc.querySelector(".toast-error, .toast-warning"));

      if (!samePath) {
        window.location.href = finalUrl;
        return;
      }
      if (hasSuccess && !hasError) {
        window.location.reload();
        return;
      }
      // Validation or media errors re-rendered the form. Replace the document so
      // inline field errors and flash messages stay visible.
      closeOverlay();
      document.open();
      document.write(xhr.responseText);
      document.close();
    });

    xhr.addEventListener("error", () => {
      closeOverlay();
      showError("The upload failed because the connection was interrupted.");
    });
    xhr.addEventListener("abort", () => {
      closeOverlay();
      showError("The upload was cancelled.");
    });

    xhr.send(new FormData(form));
  });

  /* Image preview for thumbnails ----------------------------------------- */
  document.querySelectorAll("[data-image-input]").forEach((input) => {
    input.addEventListener("change", () => {
      const target = document.querySelector(input.dataset.imageInput);
      const file = input.files?.[0];
      if (!target || !file) return;
      const url = URL.createObjectURL(file);
      if (target.tagName === "IMG") {
        target.src = url;
      }
    });
  });
})();
