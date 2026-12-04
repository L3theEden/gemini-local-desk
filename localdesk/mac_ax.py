"""Small, read-only-by-default wrapper for the macOS accessibility APIs."""
import ctypes as C
from ctypes.util import find_library
from functools import lru_cache
from pathlib import Path
import plistlib
import re


class _Range(C.Structure):
    _fields_ = [("location", C.c_long), ("length", C.c_long)]


def _footer_labels(strings):
    # Build the plain-text form of links in the app's resources only.
    # Conversation rows must match a complete label without interpreting markup.
    def label(key):
        value = strings.get(key)
        if not isinstance(value, str):
            return ""
        visible = re.sub(r"\[([^\]\r\n]+)\]\((?:%@|https://[^)\s]+)\)", r"\1", value)
        return " ".join(visible.split())

    prefix = label("GENERAL_DISCLAIMER_MESSAGE_VIEW_ENTERPRISE_DISCLAIMER_PREFIX")
    labels = {label("ENTERPRISE_TOS_V15_FOOTER")}
    for audience in ("O18", "U18"):
        for region in ("DEFAULT", "EEA_CH_GB_AFFLICATED"):
            body = label(f"GENERAL_DISCLAIMER_MESSAGE_VIEW_MESSAGE_{audience}_{region}")
            if body:
                labels.add(body)
                if prefix:
                    labels.update((prefix + " " + body, prefix + body))
    labels.discard("")
    return labels


@lru_cache(maxsize=2)
def _localized_labels(bundle, languages):
    """Read labels from the running app's own language resources, with older-app defaults."""
    attachments = {"Remove attachment", "移除附件", "移除附件項目"}
    footers = {
        "Gemini 是一款 AI 工具，其回答未必正确无误。", "Gemini 并非真人，其回答未必正确无误，请注意核查。",
        "Gemini 是 AI，答覆可能會出錯。", "Gemini 並非真人，並可能會出錯，因此請查核答覆。",
        "Gemini 是 AI，有時可能會出錯。", "Gemini 不是真人，難免會出錯，請查證回覆內容。",
        "Gemini is AI and can make mistakes.", "Gemini isn’t human and can make mistakes, so double-check it.",
    }
    stops = {"停止回答", "停止答覆", "停止回覆", "stop response", "stop generating"}
    groups = (
        (attachments, ("ATTACHMENT_CHIP_REMOVE", "CHAT_INPUT_REMOVE_ATTACHMENT", "FILE_ATTACHMENT_CHIP_RETRY",
                       "FILE_ATTACHMENT_CHIP_RETRY_TOOLTIP", "FILE_ATTACHMENT_CHIP_UPLOADING", "USER_SELECTION_CHIP_REMOVE")),
        (stops, ("CHAT_INPUT_STOP_RESPONSE",)),
    )
    bases = {lang.replace("_", "-").split("-")[0].lower() for lang in (*languages, "en")}
    for path in (Path(bundle) / "Contents/Resources").glob("*.lproj/App.strings"):
        if path.parent.stem.replace("_", "-").split("-")[0].lower() not in bases:
            continue
        try:
            with path.open("rb") as source:
                strings = plistlib.load(source)
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if isinstance(strings, dict):
            footers.update(_footer_labels(strings))
            for labels, keys in groups:
                labels.update(strings[key] for key in keys if isinstance(strings.get(key), str) and strings[key].strip())
    return frozenset(attachments), frozenset(footers), frozenset(label.casefold() for label in stops)


class MacBridgeError(ValueError):
    """A native failure with a fixed code safe to include in a diagnostic report."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Element:
    def __init__(self, api, address):
        self.api = api
        self.address = address

    def __del__(self):
        self.api.release(self.address)

    def get(self, key):
        output = C.c_void_p()
        if self.api.copy_attr(self.address, self.api.key(key), C.byref(output)) != 0:
            return None
        try:
            return self.api.decode(output.value)
        finally:
            self.api.release(output.value)

    def text(self, key):
        value = self.get(key)
        return value if isinstance(value, str) else ""

    @property
    def children(self):
        return self.get("AXChildren") or []

    def same(self, other):
        return isinstance(other, Element) and bool(self.api.equal(self.address, other.address))

    def set_text(self, text):
        value = self.api.string(text)
        try:
            rc = self.api.set_attr(self.address, self.api.key("AXValue"), value)
        finally:
            self.api.release(value)
        if rc != 0:
            raise MacBridgeError("send_failed", f"Gemini 输入框未接受文本（AX {rc}）。")

    def press(self):
        if self.api.action(self.address, self.api.key("AXPress")) != 0:
            raise MacBridgeError("send_failed", "Gemini 发送按钮未响应。请检查聊天，再重新连接。")


class MacAX:
    """Load system frameworks lazily so other platforms can import the adapter."""
    def __init__(self):
        cf = C.CDLL(find_library("CoreFoundation"))
        ax = C.CDLL(find_library("ApplicationServices"))
        C.CDLL(find_library("AppKit"))
        objc = C.CDLL(find_library("objc"))
        p, n, string = C.c_void_p, C.c_long, C.c_char_p

        def bind(lib, name, result, *args):
            func = getattr(lib, name)
            func.argtypes, func.restype = args, result
            return func

        self.release = bind(cf, "CFRelease", None, p)
        retain = bind(cf, "CFRetain", p, p)
        self.equal = bind(cf, "CFEqual", C.c_bool, p, p)
        cf_type = bind(cf, "CFGetTypeID", C.c_ulong, p)
        cf_string = bind(cf, "CFStringCreateWithBytes", p, p, string, n, C.c_uint, C.c_bool)
        cf_len = bind(cf, "CFStringGetLength", n, p)
        cf_get = bind(cf, "CFStringGetCharacters", None, p, _Range, p)
        count = bind(cf, "CFArrayGetCount", n, p)
        item = bind(cf, "CFArrayGetValueAtIndex", p, p, n)
        boolean = bind(cf, "CFBooleanGetValue", C.c_bool, p)
        number = bind(cf, "CFNumberGetValue", C.c_bool, p, C.c_int, p)
        types = {name: bind(lib, name + "GetTypeID", C.c_ulong)()
                 for lib, name in [(cf, "CFString"), (cf, "CFArray"), (cf, "CFBoolean"),
                                   (cf, "CFNumber"), (ax, "AXUIElement")]}
        utf8 = 0x08000100

        def make_string(text):
            data = text.encode("utf-8")
            return cf_string(None, data, len(data), utf8, False)

        def decode(ref):
            tag = cf_type(ref)
            if tag == types["CFString"]:
                # CF counts UTF-16 code units. A C string would silently discard
                # text after an embedded NUL and could make a draft look empty.
                length = cf_len(ref)
                buffer = (C.c_uint16 * length)()
                cf_get(ref, _Range(0, length), buffer)
                return bytes(buffer).decode("utf-16-le")
            if tag == types["CFArray"]:
                return [decode(item(ref, i)) for i in range(count(ref))]
            if tag == types["CFBoolean"]:
                return bool(boolean(ref))
            if tag == types["CFNumber"]:
                result = C.c_longlong()
                return result.value if number(ref, 4, C.byref(result)) else None
            if tag == types["AXUIElement"]:
                return Element(self, retain(ref))
            return None

        self.string, self.decode = make_string, decode
        self._keys = {}
        self.copy_attr = bind(ax, "AXUIElementCopyAttributeValue", C.c_int, p, p, C.POINTER(p))
        self.set_attr = bind(ax, "AXUIElementSetAttributeValue", C.c_int, p, p, p)
        self.action = bind(ax, "AXUIElementPerformAction", C.c_int, p, p)
        if not bind(ax, "AXIsProcessTrusted", C.c_bool)():
            raise MacBridgeError("accessibility_denied",
                                 "请在系统设置 → 隐私与安全性 → 辅助功能中允许启动工作台的终端或应用，再重新连接。")

        # NSRunningApplication returns all processes having this exact bundle ID.
        cls = bind(objc, "objc_getClass", p, string)
        selector = bind(objc, "sel_registerName", p, string)
        msg = C.cast(objc.objc_msgSend, p).value
        apps_msg = C.CFUNCTYPE(p, p, p, p)(msg)
        pid_msg = C.CFUNCTYPE(C.c_int, p, p)(msg)
        getter = C.CFUNCTYPE(p, p, p)(msg)
        apps = apps_msg(cls(b"NSRunningApplication"), selector(b"runningApplicationsWithBundleIdentifier:"),
                        self.key("com.google.GeminiMacOS"))
        if not apps or count(apps) != 1:
            raise MacBridgeError("app_unavailable", "请打开官方 Gemini Mac App，在主窗口新建空白聊天。")
        instance = item(apps, 0)
        pid = pid_msg(instance, selector(b"processIdentifier"))
        bundle_url = getter(instance, selector(b"bundleURL"))
        bundle_path = decode(getter(bundle_url, selector(b"path")))
        languages = decode(getter(cls(b"NSLocale"), selector(b"preferredLanguages")))
        prefs = bind(cf, "CFPreferencesCopyAppValue", p, p, p)
        override = prefs(self.key("AppleLanguages"), self.key("com.google.GeminiMacOS"))
        if override:
            try:
                languages += list(decode(override) or [])
            finally:
                self.release(override)
        self.attachment_labels, self.footer_labels, self.stop_labels = _localized_labels(bundle_path, tuple(languages))
        self.app = Element(self, bind(ax, "AXUIElementCreateApplication", p, C.c_int)(pid))
        bind(ax, "AXUIElementSetMessagingTimeout", C.c_int, p, C.c_float)(self.app.address, 2.0)

    def key(self, key):
        if key not in self._keys:
            self._keys[key] = self.string(key)
        return self._keys[key]

    def __del__(self):
        for ref in getattr(self, "_keys", {}).values():
            self.release(ref)
