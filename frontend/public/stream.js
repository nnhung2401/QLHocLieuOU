self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

async function segment(event) {
    const client = await self.clients.get(event.clientId);
    if (!client) return new Response(null, { status: 403 });
    const channel = new MessageChannel();
    const answer = new Promise(resolve => {
        let timer = setTimeout(() => resolve({ status: 403 }), 2500);
        channel.port1.onmessage = message => {
            clearTimeout(timer);
            if (message.data.ready) timer = setTimeout(() => resolve({ status: 504 }), 30000);
            else resolve(message.data);
        };
    });
    client.postMessage({ video: event.request.url, range: event.request.headers.get("Range") }, [channel.port2]);
    const { status, buffer, range } = await answer;
    channel.port1.close();
    const headers = { "Content-Type": "video/mp4", "Accept-Ranges": "bytes", "Cache-Control": "no-store" };
    if (buffer) headers["Content-Length"] = String(buffer.byteLength);
    if (range) headers["Content-Range"] = range;
    return new Response(buffer, { status, headers });
}

self.addEventListener("fetch", event => {
    const url = new URL(event.request.url);
    if (url.origin === self.location.origin && /^\/app\/video\/[0-9a-f-]{36}$/i.test(url.pathname) && !url.search && event.request.method === "GET")
        event.respondWith(segment(event));
});

