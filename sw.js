// Service worker : permet d'installer l'application et de l'ouvrir hors ligne.
// Fichiers du site : réseau d'abord (toujours à jour), copie de secours si pas de connexion.
// Les citations elles-mêmes sont gardées par la page (IndexedDB), pas ici.
const C = 'citations-v3';
const SHELL = ['./', 'index.html', 'config.js', 'lib/supabase.js', 'lib/591.supabase.js', 'lib/exceljs.min.js',
  'manifest.webmanifest', 'icone-192.png', 'icone-512.png', 'apple-touch-icon.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(C).then(c => Promise.all(SHELL.map(u => c.add(u).catch(() => {})))).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== C).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

const timeout = (p, ms) => new Promise((ok, ko) => { const t = setTimeout(() => ko(new Error('timeout')), ms); p.then(r => { clearTimeout(t); ok(r) }, e => { clearTimeout(t); ko(e) }) });

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin === location.origin) {
    if (url.pathname.endsWith('/sw.js')) return;
    const key = req.mode === 'navigate' && /\/(index\.html)?$/.test(url.pathname) ? './' : req;
    e.respondWith(
      timeout(fetch(req, { cache: 'no-cache' }), req.mode === 'navigate' ? 6000 : 10000).then(r => {
        if (r.ok) { const cp = r.clone(); caches.open(C).then(c => c.put(key, cp)) }
        return r;
      }).catch(async () => (await caches.match(key, { ignoreSearch: true })) || (await caches.match(req, { ignoreSearch: true })) || Response.error())
    );
  } else if (/^fonts\.(googleapis|gstatic)\.com$/.test(url.hostname)) {
    e.respondWith(caches.match(req).then(hit => hit || fetch(req).then(r => {
      if (r.ok || r.type === 'opaque') { const cp = r.clone(); caches.open(C).then(c => c.put(req, cp)) }
      return r;
    })));
  }
});
