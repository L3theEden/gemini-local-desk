"use strict";

function createEventStream({getToken, onEvent, onStatusChange}) {
  let connected = false, stopped = true, controller = null, retryTimer = null, refreshTimer = null;
  let generation = 0, resumeOnPageShow = false;

  function trigger(serial) {
    if (refreshTimer) return;
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      if (serial === generation && !stopped) onEvent();
    }, 100);
  }

  async function start(backoff = 3000) {
    stopped = false;
    resumeOnPageShow = false;
    clearTimeout(retryTimer); retryTimer = null;
    const token = getToken();
    if (!token || controller) return;
    const serial = ++generation;
    const current = controller = new AbortController();
    let unauthorized = false;
    try {
      const response = await fetch("/api/events", {
        method: "GET",
        headers: {"X-Desk-Token": token},
        cache: "no-store",
        signal: current.signal
      });
      if (serial !== generation || stopped) return;
      if (response.status === 401 || response.status === 403) {
        unauthorized = true;
        stopped = true;
        return;
      }
      if (!response.ok || !response.body) throw new Error("SSE unavailable");
      connected = true;
      backoff = 3000;
      onStatusChange(true);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (serial === generation && !stopped) {
        const {done, value} = await reader.read();
        if (done || serial !== generation || stopped) break;
        buffer += decoder.decode(value, {stream: true});
        if (buffer.includes("\n\n")) {
          const chunks = buffer.split("\n\n");
          buffer = chunks.pop() || "";
          if (chunks.some(chunk => chunk.includes("data:"))) trigger(serial);
        }
      }
    } catch { /* Adaptive polling continues seamlessly while SSE reconnects. */ }
    finally {
      // An aborted request may finish after a replacement stream has started.
      // Only the current owner can change connection state or schedule a retry.
      if (serial !== generation || controller !== current) return;
      controller = null;
      if (connected) {
        connected = false;
        onStatusChange(false);
      }
      if (!stopped && !unauthorized && getToken() && !retryTimer) {
        retryTimer = setTimeout(() => {
          retryTimer = null;
          if (serial === generation && !stopped) void start(Math.min(backoff * 2, 15000));
        }, backoff);
      }
    }
  }

  function stop() {
    stopped = true;
    resumeOnPageShow = false;
    ++generation;
    clearTimeout(retryTimer); retryTimer = null;
    clearTimeout(refreshTimer); refreshTimer = null;
    controller?.abort();
    controller = null;
    if (connected) {
      connected = false;
      onStatusChange(false);
    }
  }

  window.addEventListener("pagehide", () => {
    const resume = !stopped;
    stop();
    resumeOnPageShow = resume;
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted && resumeOnPageShow) void start();
  });
  return {start, stop, isConnected: () => connected};
}
