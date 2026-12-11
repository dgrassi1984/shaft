const button = document.querySelector("#allow");
const status = document.querySelector("#status");
const access = { origins: ["<all_urls>"] };

function granted() {
  button.disabled = true;
  status.textContent = "Access to all tabs is allowed.";
}

button.addEventListener("click", async () => {
  try {
    if (await chrome.permissions.request(access)) {
      granted();
    } else {
      status.textContent = "Access is off. You can try again here.";
    }
  } catch {
    status.textContent = "The browser could not grant access.";
  }
});
if (await chrome.permissions.contains(access)) granted();
