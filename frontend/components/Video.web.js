import { useEffect, useState } from "react";
import { Text } from "react-native";
import { libraryRequest } from "../configs/Auth";

const Video = ({ url, course }) => {
    const [src, setSrc] = useState("");
    const [error, setError] = useState(false);
    useEffect(() => {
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
    return src ? <video style={{ width: "100%" }} src={src} controls playsInline onError={() => setError(true)} /> :
        <Text>Đang mở video…</Text>;
};

export default Video;

