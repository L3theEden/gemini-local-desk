"use strict";

function createEventStream({getToken, onEvent, onStatusChange}) {
  let connected = false, controller = null, retryTimer = null, refreshTimer = null;

  function trigger() {
    if (refreshTimer) return;
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      onEvent();
    }, 100);
  }

  async function start(backoff = 3000) {
    const token = getToken();
    if (!token || controller) return;
    const current = controller = new AbortController();
    try {
      const response = await fetch("/api/events", {
        method: "GET",
        headers: {"X-Desk-Token": token},
        cache: "no-store",
        signal: current.signal
      });
      if (!response.ok || !response.body) throw new Error("SSE unavailable");
      connected = true;
      backoff = 3000;
      onStatusChange(true);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, {stream: true});
        if (buffer.includes("\n\n")) {
          const chunks = buffer.split("\n\n");
          buffer = chunks.pop() || "";
          if (chunks.some(chunk => chunk.includes("data:"))) trigger();
        }
      }
    } catch { /* Adaptive polling continues seamlessly while SSE reconnects. */ }
    finally {
      if (controller === current) controller = null;
      if (connected) {
        connected = false;
        onStatusChange(false);
      }
      if (getToken() && !retryTimer) {
        retryTimer = setTimeout(() => {
          retryTimer = null;
          void start(Math.min(backoff * 2, 15000));
        }, backoff);
      }
    }
  }

  function stop() {
    clearTimeout(retryTimer); retryTimer = null;
    clearTimeout(refreshTimer); refreshTimer = null;
    controller?.abort();
    controller = null;
    connected = false;
  }

  window.addEventListener("pagehide", stop);
  return {start, stop, isConnected: () => connected};
}
