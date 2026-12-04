// Service worker minimal : permet l'installation comme application.
// Aucune mise en cache : le site est toujours chargé à jour depuis le réseau.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => {});
