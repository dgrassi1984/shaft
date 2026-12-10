const script = `const fragment = location.hash.slice(1);
const button = document.querySelector('button');
if (/^[A-Za-z0-9_-]+$/.test(fragment)) {
  button.disabled = false;
  button.addEventListener('click', () => { location.href = 'shaft://invite#' + fragment; });
}`

const page = `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SHAFT invitation</title>
<h1>SHAFT invitation</h1>
<button type="button" disabled>Open in SHAFT</button>
<script>${script}</script>
</html>`

export async function invitePage() {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(script))
  const hash = btoa(String.fromCharCode(...new Uint8Array(digest)))
  return new Response(page, {
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Security-Policy': `default-src 'none'; script-src 'sha256-${hash}'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'`,
      'Cache-Control': 'no-store',
      'Referrer-Policy': 'no-referrer',
      'X-Content-Type-Options': 'nosniff',
    },
  })
}
