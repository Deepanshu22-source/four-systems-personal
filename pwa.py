"""PWA manifest, privacy-safe service worker, offline shell, and static icon routes."""
import json
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent
STATIC_DIR = CODE_ROOT / 'static'
THEME_COLOR = '#f8fafc'
CACHE_VERSION = 'four-systems-shell-v1'

MANIFEST = {
    'id': '/today',
    'name': 'Four Systems · Personal AI OS',
    'short_name': 'Four Systems',
    'description': 'Personal AI Learning, Software Build, Content Creation, and Chief-of-Staff OS.',
    'start_url': '/today',
    'scope': '/',
    'display': 'standalone',
    'display_override': ['standalone', 'minimal-ui'],
    'orientation': 'any',
    'background_color': THEME_COLOR,
    'theme_color': THEME_COLOR,
    'categories': ['productivity', 'education', 'utilities'],
    'icons': [
        {'src': '/icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
        {'src': '/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
        {'src': '/icon-maskable-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
        {'src': '/icon.svg', 'sizes': 'any', 'type': 'image/svg+xml', 'purpose': 'any'},
    ],
    'shortcuts': [
        {
            'name': 'Today & Omnibox',
            'short_name': 'Today',
            'description': 'Open your daily Next Action and natural-language Omnibox',
            'url': '/today',
            'icons': [{'src': '/icon-192.png', 'sizes': '192x192', 'type': 'image/png'}],
        },
        {
            'name': 'Study & Flashcards',
            'short_name': 'Study',
            'description': 'Review due recall cards, quizzes, and study timer',
            'url': '/study',
            'icons': [{'src': '/icon-192.png', 'sizes': '192x192', 'type': 'image/png'}],
        },
        {
            'name': 'AI Drafts Queue',
            'short_name': 'Jobs',
            'description': 'Inspect and approve pending AI drafts',
            'url': '/jobs',
            'icons': [{'src': '/icon-192.png', 'sizes': '192x192', 'type': 'image/png'}],
        },
        {
            'name': 'Weekly Review',
            'short_name': 'Review',
            'description': 'Check top-3 weekly priorities and goals.ics',
            'url': '/review',
            'icons': [{'src': '/icon-192.png', 'sizes': '192x192', 'type': 'image/png'}],
        },
    ],
}

SHELL_ASSETS = (
    '/offline.html',
    '/manifest.webmanifest',
    '/icon.svg',
    '/favicon-32.png',
    '/apple-touch-icon.png',
    '/icon-192.png',
    '/icon-512.png',
    '/icon-maskable-512.png',
)

SW_JS = f"""'use strict';
const CACHE_NAME = '{CACHE_VERSION}';
const SHELL_ASSETS = {json.dumps(list(SHELL_ASSETS))};

self.addEventListener('install', (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting())
  );
}});

self.addEventListener('activate', (event) => {{
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
}});

self.addEventListener('fetch', (event) => {{
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Serve only public non-private PWA shell assets from CacheStorage (never cache private journal HTML or media).
  if (SHELL_ASSETS.includes(url.pathname)) {{
    event.respondWith(
      caches.match(req).then((cached) => {{
        const net = fetch(req).then((res) => {{
          if (res && res.ok) {{
            const clone = res.clone();
            caches.open(CACHE_NAME).then((c) => c.put(req, clone));
          }}
          return res;
        }}).catch(() => cached);
        return cached || net;
      }})
    );
    return;
  }}

  // Network-first for authenticated pages without storing private HTML; show clean offline card only if offline.
  if (req.mode === 'navigate') {{
    event.respondWith(
      fetch(req).catch(() => caches.match('/offline.html'))
    );
  }}
}});
"""

HEAD_TAGS = (
    f'<meta name="theme-color" content="{THEME_COLOR}">'
    '<meta name="apple-mobile-web-app-capable" content="yes">'
    '<meta name="mobile-web-app-capable" content="yes">'
    '<meta name="apple-mobile-web-app-status-bar-style" content="default">'
    '<meta name="apple-mobile-web-app-title" content="Four Systems">'
    '<link rel="manifest" href="/manifest.webmanifest">'
    '<link rel="icon" type="image/svg+xml" href="/icon.svg">'
    '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png">'
    '<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">'
)

CLIENT_SCRIPT = """
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
  });
}
let deferredPwaPrompt = null;
const pwaBtn = document.getElementById('pwa-install');
window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredPwaPrompt = e;
  if (pwaBtn) pwaBtn.hidden = false;
});
if (pwaBtn) {
  pwaBtn.addEventListener('click', async () => {
    if (!deferredPwaPrompt) return;
    deferredPwaPrompt.prompt();
    try { await deferredPwaPrompt.userChoice; } catch {}
    deferredPwaPrompt = null;
    pwaBtn.hidden = true;
  });
}
window.addEventListener('appinstalled', () => {
  deferredPwaPrompt = null;
  if (pwaBtn) pwaBtn.hidden = true;
});
"""


def offline_html():
    style_path = CODE_ROOT / 'style.css'
    css = style_path.read_text(encoding='utf-8') if style_path.exists() else ''
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Offline · Four Systems</title>{HEAD_TAGS}<style>{css}</style>
<main style="max-width:520px;padding-top:56px">
  <header><strong>Four Systems</strong><span class="tag warn">Offline</span></header>
  <section class="tinted">
    <h2>Connection unavailable</h2>
    <p>Your device is currently offline. For your privacy, personal notes, flashcards, and drafts stay encrypted in Supabase and are never stored in browser offline cache.</p>
    <div class="row"><a class="btn" href="/today">Retry connection</a></div>
  </section>
  <footer>Reconnect to Wi-Fi or mobile data to sync with your Supabase journal and Mac worker.</footer>
</main></html>"""


STATIC_ROUTES = {
    'icon.svg': ('icon.svg', 'image/svg+xml'),
    'favicon.ico': ('favicon-32.png', 'image/png'),
    'favicon-32.png': ('favicon-32.png', 'image/png'),
    'apple-touch-icon.png': ('apple-touch-icon.png', 'image/png'),
    'apple-touch-icon-precomposed.png': ('apple-touch-icon.png', 'image/png'),
    'icon-192.png': ('icon-192.png', 'image/png'),
    'icon-512.png': ('icon-512.png', 'image/png'),
    'icon-maskable-512.png': ('icon-maskable-512.png', 'image/png'),
}


def serve_asset(raw_path):
    """Return (content_type, payload_bytes, extra_headers) for public PWA shell assets, else None."""
    key = (raw_path or '').strip('/')
    if key == 'manifest.webmanifest':
        body = json.dumps(MANIFEST, ensure_ascii=False, indent=2).encode('utf-8')
        return 'application/manifest+json; charset=utf-8', body, [('Cache-Control', 'public, max-age=3600')]
    if key == 'sw.js':
        body = SW_JS.encode('utf-8')
        return 'application/javascript; charset=utf-8', body, [
            ('Service-Worker-Allowed', '/'),
            ('Cache-Control', 'no-cache'),
        ]
    if key == 'offline.html':
        body = offline_html().encode('utf-8')
        return 'text/html; charset=utf-8', body, [('Cache-Control', 'public, max-age=3600')]
    if key in STATIC_ROUTES:
        fname, ctype = STATIC_ROUTES[key]
        fpath = STATIC_DIR / fname
        if fpath.is_file():
            return ctype, fpath.read_bytes(), [('Cache-Control', 'public, max-age=86400')]
    return None
