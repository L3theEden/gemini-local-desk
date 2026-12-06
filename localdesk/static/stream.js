"use strict";

function createEventStream({getToken, onEvent, onStatusChange}) {
  let connected = false, stopped = false, controller = null, retryTimer = null, refreshTimer = null;

  function trigger() {
    if (refreshTimer) return;
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      onEvent();
    }, 100);
  }

  async function start(backoff = 3000) {
    stopped = false;
    clearTimeout(retryTimer); retryTimer = null;
    const token = getToken();
    if (!token || controller) return;
    const current = controller = new AbortController();
    let unauthorized = false;
    try {
      const response = await fetch("/api/events", {
        method: "GET",
        headers: {"X-Desk-Token": token},
        cache: "no-store",
        signal: current.signal
      });
      if (response.status === 401 || response.status === 403) {
        unauthorized = true;
        return;
      }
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
      if (!stopped && !unauthorized && getToken() && !retryTimer) {
        retryTimer = setTimeout(() => {
          retryTimer = null;
          void start(Math.min(backoff * 2, 15000));
        }, backoff);
      }
    }
  }

  function stop() {
    stopped = true;
    clearTimeout(retryTimer); retryTimer = null;
    clearTimeout(refreshTimer); refreshTimer = null;
    controller?.abort();
    controller = null;
    if (connected) {
      connected = false;
      onStatusChange(false);
    }
  }

  window.addEventListener("pagehide", stop);
  return {start, stop, isConnected: () => connected};
}
