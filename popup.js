const $ = (id) => document.getElementById(id);
async function activeTab() {
  const tabs = await chrome.tabs.query({active: true, currentWindow: true});
  if (!tabs[0]?.id) throw new Error("No active tab found.");
  return tabs[0];
}
async function runPage(action, config = {}) {
  const tab = await activeTab();
  const results = await chrome.scripting.executeScript({
    target: {tabId: tab.id},
    func: (action, config) => {
      if (window.__clickPilotTimer) {
        clearInterval(window.__clickPilotTimer);
        window.__clickPilotTimer = null;
      }
      if (action === "stop") return "Stopped";
      const x = Math.max(0, Number(config.x) || 0);
      const y = Math.max(0, Number(config.y) || 0);
      const interval = Math.max(100, Math.min(60000, Number(config.interval) || 1000));
      const count = Math.max(1, Math.min(10000, Number(config.count) || 1));
      let done = 0;
      const clickOnce = () => {
        const el = document.elementFromPoint(x, y);
        if (el) {
          for (const type of ["mousedown", "mouseup", "click"]) {
            el.dispatchEvent(new MouseEvent(type, {
              bubbles: true, cancelable: true, view: window, clientX: x, clientY: y
            }));
          }
        }
        done++;
        if (done >= count) {
          clearInterval(window.__clickPilotTimer);
          window.__clickPilotTimer = null;
        }
      };
      clickOnce();
      if (count > 1) window.__clickPilotTimer = setInterval(clickOnce, interval);
      return `Started (${count} max clicks)`;
    },
    args: [action, config]
  });
  return results?.[0]?.result || "Command sent";
}
$("start").addEventListener("click", async () => {
  $("status").textContent = "Starting…";
  try {
    const msg = await runPage("start", {
      x: $("x").value, y: $("y").value,
      interval: $("interval").value, count: $("count").value
    });
    $("status").textContent = msg;
  } catch (e) {
    $("status").textContent = "Could not start on this page. Try a normal website.";
  }
});
$("stop").addEventListener("click", async () => {
  try { $("status").textContent = await runPage("stop"); }
  catch (e) { $("status").textContent = "Could not stop on this page."; }
});
