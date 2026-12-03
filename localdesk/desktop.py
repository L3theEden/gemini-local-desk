"""Route completed native chat turns through the same approval queue as the web bridge."""

import sys
import threading
import uuid

from .protocol import parse_bridge_request


def open_mac_chat():
    if sys.platform != "darwin":
        raise ValueError("Gemini Mac App 自动连接需要 macOS。")
    from .mac_chat import MacChat
    return MacChat()


class DesktopBridge:
    def __init__(self, server, factory=open_mac_chat, interval=0.65):
        self.server = server
        self.factory = factory
        self.interval = interval
        self.lock = threading.Lock()
        self.active = None
        server.on_bridge_start = self.start
        server.on_bridge_stop = self.stop

    def start(self, kind, bridge, prompt):
        if kind != "mac":
            return
        # Startup is synchronous so an empty-chat or OS permission error is shown immediately.
        chat = self.factory()
        stopped = threading.Event()
        try:
            chat.start(prompt)
            with self.lock:
                self.active = (bridge, stopped)
            thread = threading.Thread(target=self.follow, args=(bridge, chat, stopped),
                                      name="localdesk-mac-chat", daemon=True)
            thread.start()
        except Exception:
            stopped.set()
            with self.lock:
                if self.active and self.active[0] == bridge:
                    self.active = None
            chat.stop()
            raise

    def stop(self, kind, bridge):
        if kind != "mac":
            return
        with self.lock:
            if self.active and self.active[0] == bridge:
                self.active[1].set()
                self.active = None

    def close(self):
        with self.lock:
            if self.active:
                self.active[1].set()
                self.active = None

    def follow(self, bridge, chat, stopped):
        def call(action, **body):
            return self.server.dispatch("/api/bridge/" + action, {"bridge": bridge, **body})

        try:
            while not stopped.wait(self.interval):
                state = call("status")
                if state["state"] == "stopped":
                    return
                if state["state"] == "done":
                    # Synchronize with stop: once it returns, no native send can begin.
                    with self.lock:
                        if stopped.is_set():
                            return
                        chat.send(state["reply"])
                    call("ack", id=state["id"])
                elif state["state"] == "idle":
                    text = chat.poll()
                    if not text or stopped.is_set():
                        continue
                    # Natural-language answers, quoted prose and unrelated JSON stay in the chat.
                    try:
                        parse_bridge_request(text)
                    except ValueError:
                        continue
                    call("request", id=uuid.uuid4().hex, text=text)
        except Exception as error:
            if not stopped.is_set():
                self.server.fail_bridge(bridge, str(error) or "与 Gemini Mac App 的连接已中断。")
        finally:
            chat.stop()
