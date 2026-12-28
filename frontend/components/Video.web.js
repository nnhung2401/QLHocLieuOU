import { useIsFocused } from "@react-navigation/native";
import { useEffect, useRef, useState } from "react";
import { Text } from "react-native";
import { authorized, libraryRequest } from "../configs/Auth";

const Video = ({ url, course }) => {
    const [src, setSrc] = useState("");
    const [error, setError] = useState(false);
    const player = useRef(null);
    const proof = useRef("");
    const focused = useIsFocused();
    const [notice, inform] = useState("");
    useEffect(() => {
        const video = player.current;
        if (!video || !focused || error || !authorized("study.write")) return;
        let current, disposed, playing = false, visible = false;
        const update = async (session, action) => {
            const { data } = await libraryRequest("/sessions/" + session.id + "/", "patch",
                { sequence: ++session.sequence, action });
            return data;
        };
        const stop = (send = true) => {
            const session = current;
            if (!session) return;
            current = null;
            clearTimeout(session.timer);
            if (send && session.id && navigator.onLine) update(session, "stop").catch(() => {});
            if (!disposed) inform("Đã ngừng ghi nhận.");
        };
        const track = async session => {
            try {
                if (!session.id) {
                    const result = await libraryRequest(url.replace(/content\/$/, "sessions/"), "post",
                        { open_ref: session.ref, course_id: course, proof: proof.current });
                    session.id = result.data.id;
                    if (session !== current) return;
                } else {
                    const result = await update(session, "beat");
                    if (session !== current) return;
                    if (result.ended_at) {
                        stop(false);
                        if (result.expired) sync();
                        else inform("Phiên đã dừng. Tạm dừng rồi phát lại để học tại đây.");
                        return;
                    }
                }
                inform("Đang ghi nhận thời gian học.");
                session.timer = setTimeout(() => track(session), 30000);
            } catch {
                if (session !== current) return;
                stop(false);
                inform("Chưa thể ghi nhận. Kiểm tra mạng, quyền và mở lại video.");
            }
        };
        const sync = () => {
            if (disposed) return;
            if (!playing || video.paused || video.ended || video.seeking || !visible ||
                document.hidden || !navigator.onLine) return stop(navigator.onLine);
            if (!current && proof.current) {
                current = { ref: crypto.randomUUID(), sequence: 0 };
                track(current);
            }
        };
        const play = () => { playing = true; sync(); };
        const pause = () => { playing = false; stop(); };
        const observer = new IntersectionObserver(([entry]) => {
            visible = entry.isIntersecting;
            sync();
        });
        observer.observe(video);
        const events = ["pause", "ended", "waiting", "seeking", "error"];
        events.forEach(event => video.addEventListener(event, pause));
        video.addEventListener("playing", play);
        document.addEventListener("visibilitychange", sync);
        window.addEventListener("offline", sync);
        window.addEventListener("online", sync);
        return () => {
            disposed = true;
            observer.disconnect();
            events.forEach(event => video.removeEventListener(event, pause));
            video.removeEventListener("playing", play);
            document.removeEventListener("visibilitychange", sync);
            window.removeEventListener("offline", sync);
            window.removeEventListener("online", sync);
            video.pause();
            stop();
        };
    }, [url, course, focused, src, error]);
    useEffect(() => {
        proof.current = "";
        const worker = navigator.serviceWorker;
        if (!worker) {
            setError(true);
            return;
        }
        const address = location.origin + "/app/video/" + crypto.randomUUID();
        const controller = new AbortController();
        const { signal } = controller;
        const receive = async event => {
            if (event.data?.video !== address || !event.ports[0]) return;
            const port = event.ports[0];
            port.postMessage({ ready: true });
            const match = /^bytes=(\d+)-(\d*)$/.exec(event.data.range || "bytes=0-");
            if (!match) return port.postMessage({ status: 416 });
            const start = Number(match[1]);
            const end = Math.min(start + 1048575, match[2] ? Number(match[2]) : Infinity);
            try {
                const result = await libraryRequest(url, "get", null, { course_id: course },
                    { range: "bytes=" + start + "-" + end, responseType: "arraybuffer", signal });
                if (!signal.aborted) proof.current = result.headers["x-study-proof"] || "";
                port.postMessage({ status: result.status, buffer: result.data,
                    range: result.headers["content-range"] }, [result.data]);
            } catch (e) {
                port.postMessage({ status: e.response?.status || 503, range: e.response?.headers["content-range"] });
            }
        };
        const ready = () => { if (!signal.aborted && worker.controller) setSrc(address); };
        worker.addEventListener("message", receive);
        worker.addEventListener("controllerchange", ready);
        worker.register("/app/stream.js", { scope: "/app/" }).then(() => worker.ready).then(ready)
            .catch(() => setError(true));
        return () => {
            controller.abort();
            worker.removeEventListener("message", receive);
            worker.removeEventListener("controllerchange", ready);
        };
    }, [url, course]);
    if (error) return <Text>Chưa thể phát video. Hãy kiểm tra quyền, kết nối và định dạng.</Text>;
    return src ? <><video ref={player} style={{ width: "100%" }} src={src} controls playsInline onError={() => setError(true)} />
        {!!notice && <Text accessibilityLiveRegion="polite">{notice}</Text>}</> :
        <Text>Đang mở video…</Text>;
};

export default Video;

