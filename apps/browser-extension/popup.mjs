const link = document.querySelector("#link");
const sites = document.querySelector("#sites");
const allow = document.querySelector("#allow");
const pause = document.querySelector("#paused");

const italian = chrome.i18n.getUILanguage().startsWith("it");
const acting = document.querySelector("#acting");
const stop = document.querySelector("#stop");
if (italian) {
  document.documentElement.lang = "it";
  document.title = "SHAFT · Schede del browser";
  document.querySelector("h1").textContent = document.title;
  link.textContent = "Verifica del collegamento…";
  sites.textContent = "Verifica dell’accesso alle schede…";
  allow.textContent = "Consenti l’accesso a tutte le schede";
  document.querySelector("#pause-label").textContent = "Pausa";
  stop.textContent = "Ferma";
}
stop.addEventListener("click", event => {
  if (event.isTrusted) void chrome.runtime.sendMessage({ shaftStop: true });
});

async function update() {
  const [{ linkState, acting: tabs }, { paused }, allSites] = await Promise.all([
    chrome.storage.session.get(["linkState", "acting"]),
    chrome.storage.local.get("paused"),
    chrome.permissions.contains({ origins: ["<all_urls>"] }),
  ]);
  link.textContent = italian ? (linkState === "linked" ? "Collegata" :
    linkState === "unpaired" ? "Non collegata. Abbina prima l’app SHAFT." : "Non collegata") : linkState === "linked" ? "Linked" :
    linkState === "unpaired" ? "Not linked. Pair the SHAFT app first." : "Not linked";
  sites.textContent = italian ? (allSites ? "Accesso a tutte le schede consentito" : "Accesso alle schede disattivato") :
    allSites ? "All tabs allowed" : "All tabs access is off";
  acting.hidden = !tabs?.length;
  document.querySelector("#acting-tab").textContent = (tabs ?? []).map(tab => italian ?
    `${tab.who} sta usando ${tab.title || tab.tab}` : `${tab.who} is using ${tab.title || tab.tab}`).join("\n");
  allow.hidden = allSites;
  pause.checked = Boolean(paused);
  pause.disabled = false;
}

pause.addEventListener("change", () => chrome.storage.local.set({ paused: pause.checked }));
chrome.storage.onChanged.addListener(update);
chrome.permissions.onAdded.addListener(update);
chrome.permissions.onRemoved.addListener(update);
void update();
