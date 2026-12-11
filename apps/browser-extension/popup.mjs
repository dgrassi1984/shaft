const link = document.querySelector("#link");
const sites = document.querySelector("#sites");
const allow = document.querySelector("#allow");
const pause = document.querySelector("#paused");

async function update() {
  const [{ linkState }, { paused }, allSites] = await Promise.all([
    chrome.storage.session.get("linkState"),
    chrome.storage.local.get("paused"),
    chrome.permissions.contains({ origins: ["<all_urls>"] }),
  ]);
  link.textContent = linkState === "linked" ? "Linked" :
    linkState === "unpaired" ? "Not linked. Pair the SHAFT app first." : "Not linked";
  sites.textContent = allSites ? "All tabs allowed" : "All tabs access is off";
  allow.hidden = allSites;
  pause.checked = Boolean(paused);
  pause.disabled = false;
}

pause.addEventListener("change", () => chrome.storage.local.set({ paused: pause.checked }));
chrome.storage.onChanged.addListener(update);
chrome.permissions.onAdded.addListener(update);
chrome.permissions.onRemoved.addListener(update);
void update();
