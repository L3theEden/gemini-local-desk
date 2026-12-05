// This isolated script sees only the Desk's readiness marker, never its token.
(() => {
  if (location.protocol !== "http:" || location.hostname !== "127.0.0.1" || location.pathname !== "/" || location.search || document.documentElement.dataset.localdesk !== "1") return;
  let registered = false;
  const register = async () => {
    if (registered || !document.getElementById("desk-prompt")?.textContent.trim()) return;
    registered = true;
    try {const result = await chrome.runtime.sendMessage({command:"register-desk"}); if (result?.error) registered = false;} catch {registered = false;}
  };
  const prompt = document.getElementById("desk-prompt"); if (!prompt) return;
  new MutationObserver(register).observe(prompt,{childList:true,subtree:true,characterData:true});
  void register();
})();
