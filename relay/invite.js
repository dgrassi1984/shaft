const script = `const fragment = location.hash.slice(1);
const button = document.querySelector('button');
if (/^[A-Za-z0-9_-]+$/.test(fragment)) {
  button.disabled = false;
  button.addEventListener('click', () => { location.href = 'shaft://invite#' + fragment; });
} else {
  document.querySelector('#incomplete').hidden = false;
  document.querySelector('#handoff').hidden = true;
}`

const style = `:root {
  color-scheme: light dark;
  font: 100%/1.6 system-ui, sans-serif;
  background: Canvas;
  color: CanvasText;
}
main {
  max-width: 34rem;
  margin: clamp(2rem, 10vh, 6rem) auto;
  padding-inline: 1.25rem;
}
h1 { line-height: 1.15; }
button {
  font: inherit;
  font-weight: 650;
  min-height: 3rem;
  padding: .65rem 1.25rem;
  border: 0;
  border-radius: .5rem;
  background: #2453be;
  color: #fff;
  cursor: pointer;
}
button:focus-visible { outline: 2px solid CanvasText; outline-offset: 3px; }
button:disabled { opacity: .6; cursor: default; }`

const page = `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SHAFT invitation</title>
<style>${style}</style>
<main>
  <h1>SHAFT invitation</h1>
  <p>This is an invitation to connect two SHAFT instances. It can be used once and is valid for 24 hours.</p>
  <p id="incomplete" hidden>This invitation link is incomplete.</p>
  <div id="handoff">
    <p>Open this link on the device where you use SHAFT. Nothing happens until you accept in the app.</p>
    <button type="button" disabled>Open in SHAFT</button>
    <p>If the button does nothing, copy this page's address and go to <b>Settings → Contacts → Paste Invitation Link</b>.</p>
  </div>
</main>
<script>${script}</script>
</html>`

async function cspHash(source) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(source))
  return btoa(String.fromCharCode(...new Uint8Array(digest)))
}

export async function invitePage() {
  const [scriptHash, styleHash] = await Promise.all([cspHash(script), cspHash(style)])
  return new Response(page, {
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Security-Policy': `default-src 'none'; script-src 'sha256-${scriptHash}'; style-src 'sha256-${styleHash}'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'`,
      'Cache-Control': 'no-store',
      'Referrer-Policy': 'no-referrer',
      'X-Content-Type-Options': 'nosniff',
    },
  })
}
