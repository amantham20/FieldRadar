// Lets the dashboard open without a connection. The server fills in the version and the file list.

const CACHE = 'fieldradar-' + '%VERSION%'
const FILES = ['%FILES%']

const offline = new Set() // pages that were opened from the saved copy

self.addEventListener('install', event => {
  self.skipWaiting()
  event.waitUntil(caches.open(CACHE).then(cache =>
    cache.addAll(FILES.map(file => new Request(file, { cache: 'reload' })))))
})

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith('fieldradar-') && name !== CACHE) await caches.delete(name)
    }
    await self.clients.claim()
  })())
})

const saved = path => caches.open(CACHE).then(cache => cache.match(path))

async function page(event) {
  try {
    return await fetch(event.request)
  } catch (error) {
    const copy = await saved('/')
    if (!copy) throw error
    offline.add(event.resultingClientId)
    return copy
  }
}

// A page and its files come from the same place, the network or the saved copy, never some of each.
async function file(event, path) {
  return offline.has(event.clientId) && await saved(path) || fetch(event.request)
}

self.addEventListener('fetch', event => {
  const { origin, pathname } = new URL(event.request.url)
  if (event.request.method !== 'GET' || origin !== location.origin) return
  if (pathname === '/') event.respondWith(page(event))
  else if (FILES.includes(pathname)) event.respondWith(file(event, pathname))
  // Everything else, such as /api, goes straight to the network.
})
