self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

async function segment(event) {
    const client = await self.clients.get(event.clientId);
    if (!client) return new Response(null, { status: 403 });
    const channel = new MessageChannel();
    const answer = new Promise(resolve => {
        const timer = setTimeout(() => resolve({ status: 504 }), 30000);
        channel.port1.onmessage = message => {
            clearTimeout(timer);
            resolve(message.data);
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
    if (url.origin === self.location.origin && url.pathname.startsWith("/app/video/") && event.request.method === "GET")
        event.respondWith(segment(event));
});

