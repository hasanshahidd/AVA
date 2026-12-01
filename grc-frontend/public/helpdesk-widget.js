/* CAIVA Help Desk website widget (r18). Paste the snippet from Help Desk Settings → Portal → Website widget.
   Adds a "Get help" button that opens the portal's virtual agent in a frame. The portal only lets the origins
   listed in that setting frame it (CSP frame-ancestors). */
(function () {
  var me = document.currentScript;
  if (!me || window.__caivaHelpWidget) return;
  window.__caivaHelpWidget = true;
  var base = new URL(me.src).origin;
  var btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = me.getAttribute("data-label") || "Get help";
  btn.setAttribute("aria-expanded", "false");
  btn.style.cssText = "position:fixed;right:20px;bottom:20px;z-index:2147483646;border:0;border-radius:999px;" +
    "padding:10px 18px;background:#005B96;color:#fff;font:600 14px system-ui,sans-serif;cursor:pointer;" +
    "box-shadow:0 4px 14px rgba(0,0,0,.2)";
  var frame = null;
  btn.onclick = function () {
    if (!frame) {
      frame = document.createElement("iframe");
      frame.src = base + "/helpdesk-widget";
      frame.title = "Get help";
      frame.style.cssText = "position:fixed;right:20px;bottom:70px;z-index:2147483647;width:380px;max-width:calc(100vw - 40px);" +
        "height:520px;max-height:calc(100vh - 90px);border:1px solid #E2E5EC;border-radius:14px;background:#fff;" +
        "box-shadow:0 10px 30px rgba(0,0,0,.2)";
      document.body.appendChild(frame);
    } else {
      frame.style.display = frame.style.display === "none" ? "" : "none";
    }
    btn.setAttribute("aria-expanded", frame.style.display === "none" ? "false" : "true");
  };
  document.body.appendChild(btn);
})();
