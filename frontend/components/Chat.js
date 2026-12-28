import { useEffect, useState } from "react";
import { AppState, Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import { useIsFocused } from "@react-navigation/native";
import * as Crypto from "expo-crypto";
import { authorized, libraryRequest, sessionChanged } from "../configs/Auth";
import { web } from "../configs/Apis";
import { local, useLibrary } from "./Library";
import styles from "../styles/Styles";

const Chat = ({ room, end, login, drafts }) => {
    const url = "/conversations/" + room.id + "/messages/";
    const [messages, setMessages] = useState([]);
    const [history, setHistory] = useState([]);
    const [older, setOlder] = useState(false);
    const [text, setText] = useState(drafts[room.id]?.text || "");
    const [denied, deny] = useState(false);
    const [notice, setNotice] = useState("Đang tải tin…");
    const [refresh, setRefresh] = useState(0);
    const [active, setActive] = useState(web ? !document.hidden : AppState.currentState === "active");
    const focused = useIsFocused();
    const { run, busy, error } = useLibrary(end);
    const before = history.at(-1);

    useEffect(() => {
        if (web) {
            const update = () => setActive(!document.hidden);
            document.addEventListener("visibilitychange", update);
            return () => document.removeEventListener("visibilitychange", update);
        }
        const listener = AppState.addEventListener("change", state => setActive(state === "active"));
        return () => listener.remove();
    }, []);

    useEffect(() => {
        if (denied) return;
        if (!focused || !active) {
            setMessages([]);
            setNotice("Đang chờ đồng bộ…");
            return;
        }
        const controller = new AbortController();
        const { signal } = controller;
        let timer, last, size = 0, failures = 0, round = 0;
        const poll = async () => {
            if (signal.aborted || sessionChanged()) return;
            // Đọc lại trang đang xem để nhận cả những tin đã thu hồi.
            const incremental = last && !before && round % 3 !== 0;
            const params = incremental ? { after_id: last } : { before_id: before };
            try {
                const { data } = await libraryRequest(url, "get", null, params, { signal });
                if (signal.aborted) return;
                const rows = data.results;
                if (incremental) {
                    if (rows.length) {
                        last = rows.at(-1).id;
                        setMessages(old => [...old, ...rows].slice(-20));
                        size += rows.length;
                        if (size > 20) setOlder(true);
                    }
                } else {
                    size = rows.length;
                    last = rows[0]?.id;
                    setOlder(!!data.next);
                    setMessages(rows.slice().reverse());
                }
                failures = 0;
                round++;
                setNotice("");
                if (incremental && data.next) {
                    round = 1;
                    timer = setTimeout(poll, 100);
                    return;
                }
            } catch (e) {
                if (signal.aborted) return;
                if (e.cause === "reauth") return end();
                if ([401, 403, 404].includes(e.response?.status) || e.cause === "scope") {
                    deny(true);
                    delete drafts[room.id];
                    setMessages([]);
                    setText("");
                    return;
                }
                failures++;
                setNotice("Chưa đồng bộ được. Đang chờ kết nối lại.");
            }
            timer = setTimeout(poll, Math.min(30000, 5000 * 2 ** failures));
        };
        poll();
        return () => {
            controller.abort();
            clearTimeout(timer);
        };
    }, [url, active, focused, before, refresh, denied]);

    const reload = () => setRefresh(n => n + 1);
    const send = () => run(async () => {
        const draft = drafts[room.id];
        if (!draft.send_ref) draft.send_ref = Crypto.randomUUID();
        try {
            await libraryRequest(url, "post", { content: text.trim(), send_ref: draft.send_ref });
        } catch (e) {
            if ([401, 403, 404].includes(e.response?.status) || e.cause === "scope") {
                deny(true);
                delete drafts[room.id];
                setText("");
                setMessages([]);
            }
            throw e;
        }
        if (drafts[room.id]?.send_ref === draft.send_ref) delete drafts[room.id];
        setText("");
        reload();
    });

    if (denied) return <Text style={styles.error}>Phiên hết hạn hoặc bạn không còn quyền đọc phòng này.</Text>;
    return <>
        <Text style={local.label}>{room.title}</Text>
        {!!notice && <Text style={styles.error}>{notice}</Text>}
        <View style={local.row}>
            {older && messages.length > 0 && <Button onPress={() => { setHistory([...history, messages[0].id]); setMessages([]); }}>Tin cũ hơn</Button>}
            {!!before && <Button onPress={() => setHistory(history.slice(0, -1))}>Quay lại trang sau</Button>}
            <Button onPress={reload}>Tải lại tin</Button>
        </View>
        {!messages.length && !notice && <Text>Chưa có tin nhắn.</Text>}
        {messages.map(m => <View key={m.id} style={{ alignSelf: m.mine ? "flex-end" : "flex-start",
            backgroundColor: m.mine ? "#E6EFFB" : "#F4F6F9", borderRadius: 10, padding: 12, maxWidth: "88%" }}>
            {m.active ? <>
                <Text style={local.label}>{m.mine ? "Bạn" : m.author} · {m.role}</Text>
                <Text style={local.text}>{m.content}</Text>
                <Text>{new Date(m.sent_at).toLocaleString("vi-VN")}</Text>
                {m.mine && <Button disabled={busy} onPress={() => run(async () => {
                    await libraryRequest("/messages/" + m.id + "/", "delete");
                    reload();
                })}>Gỡ tin</Button>}
            </> : <Text style={local.text}>Tin đã thu hồi</Text>}
        </View>)}
        {!!error && <Text style={styles.error}>{error}</Text>}
        {before ? <Button onPress={() => setHistory([])}>Về tin mới nhất</Button> :
            authorized("discussion.write") ? <>
                <TextInput mode="outlined" multiline label="Tin nhắn" accessibilityLabel="Tin nhắn"
                    editable={!busy} value={text} maxLength={2000} onChangeText={value => {
                        drafts[room.id] = { text: value,
                            send_ref: value.trim() === text.trim() ? drafts[room.id]?.send_ref : null };
                        setText(value);
                    }} />
                <Button mode="contained" buttonColor="#061454" loading={busy} disabled={busy || !text.trim()}
                    onPress={send}>Gửi tin</Button>
            </> : <Button onPress={() => login("discussion.write")}>Xin quyền gửi tin</Button>}
    </>;
};

export default Chat;
