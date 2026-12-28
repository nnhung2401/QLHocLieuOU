import { useEffect, useRef, useState } from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import * as DocumentPicker from "expo-document-picker";
import { endpoints, web } from "../configs/Apis";
import { libraryRequest } from "../configs/Auth";
import styles from "../styles/Styles";

export const types = {
    TEXTBOOK: "Giáo trình", LECTURE: "Bài giảng", SLIDES: "Slide",
    VIDEO: "Video", REFERENCE: "Tài liệu tham khảo"
};
export const access = { CLASS: "Theo lớp", OPEN: "Tự do cho người đăng nhập" };
export const options = values => Object.entries(values).map(([id, name]) => ({ id, name }));

export const Choices = ({ label, items, value, choose, error }) => {
    const [expanded, setExpanded] = useState(false);
    const [q, setQ] = useState("");
    const [limit, setLimit] = useState(8);
    const large = items.length > 8;
    const matches = large ? items.filter(item => item.name.toLowerCase().includes(q.trim().toLowerCase())) : items;
    return <View>
        <Text style={local.label}>{label}</Text>
        {large && <Button mode="outlined" onPress={() => setExpanded(!expanded)}>
            {items.find(item => item.id === value)?.name || "Chọn " + label.toLowerCase()}</Button>}
        {(!large || expanded) && <>
            {large && <TextInput label={"Tìm " + label.toLowerCase()} accessibilityLabel={"Tìm " + label.toLowerCase()} value={q}
                onChangeText={text => { setQ(text); setLimit(8); }} />}
            <View style={local.row}>
                {matches.slice(0, limit).map(item => <Pressable key={item.id} accessibilityRole="radio"
                    accessibilityState={{ checked: value === item.id }}
                    onPress={() => { choose(item.id); setExpanded(false); setQ(""); setLimit(8); }}
                    style={[local.choice, value === item.id && local.selected]}>
                    <Text style={value === item.id ? local.white : local.text}>{item.name}</Text>
                </Pressable>)}
            </View>
            {!matches.length && <Text>Chưa có lựa chọn.</Text>}
            {matches.length > limit && <Button onPress={() => setLimit(limit + 8)}>Xem thêm</Button>}
        </>}
        {!!error && <Text style={styles.error}>{error}</Text>}
    </View>;
};

export const useLibrary = end => {
    const [error, setError] = useState("");
    const [fields, setFields] = useState({});
    const [busy, setBusy] = useState(false);
    const sending = useRef(false);
    const scroll = useRef();
    const run = async task => {
        if (sending.current) return;
        sending.current = true;
        setBusy(true);
        setError("");
        setFields({});
        try {
            await task();
        } catch (e) {
            const status = e.response?.status;
            if (e.cause === "reauth") return end();
            const data = e.response?.data;
            if (status === 400 && data && !Array.isArray(data)) setFields(data);
            setError(e.cause === "renewed" ? e.message :
                status === 401 || e.cause === "scope" ? "Phiên hết hạn. Hãy sao chép nội dung cần giữ rồi về hồ sơ để cấp quyền lại." :
                status === 400 ? Object.values(data).flat().map(v => typeof v === "string" ? v : "Kiểm tra lại dữ liệu.").join(" ") :
                status === 403 ? "Bạn không có quyền này." :
                status === 404 ? "Nội dung không còn khả dụng. Hãy tải lại danh sách." :
                status === 409 ? [data.detail, ...(data.classes || [])].join(" ") :
                status === 412 || status === 428 ? data.detail + " Tải lại sẽ bỏ các thay đổi chưa lưu." :
                status === 413 ? "Tệp vượt giới hạn tải lên." :
                status >= 500 ? "Máy chủ gặp lỗi. Kiểm tra danh sách trước khi gửi lại." :
                e.code === "ECONNABORTED" ? "Quá thời gian chờ. Kiểm tra danh sách trước khi gửi lại." :
                "Chưa xác nhận được kết quả. Kiểm tra kết nối và tải lại danh sách trước khi gửi lại.");
        } finally {
            sending.current = false;
            setBusy(false);
            scroll.current?.scrollTo({ y: 0, animated: false });
        }
    };
    return { error, setError, fields, setFields, busy, scroll, run };
};

export const useList = (url, params, enabled) => {
    const [page, setPage] = useState(null);
    const [failed, setFailed] = useState(false);
    const [retry, setRetry] = useState(0);
    const key = JSON.stringify(params);
    useEffect(() => {
        if (!enabled) return;
        const controller = new AbortController();
        const { signal } = controller;
        setFailed(false);
        setPage(null);
        const timer = setTimeout(async () => {
            try {
                const result = await libraryRequest(url, "get", null, JSON.parse(key), { signal });
                if (!signal.aborted) setPage(result.data);
            } catch {
                if (!signal.aborted) setFailed(true);
            }
        }, params.q ? 500 : 0);
        return () => { clearTimeout(timer); controller.abort(); };
    }, [url, key, enabled, retry]);
    return { page, failed, reload: () => setRetry(n => n + 1) };
};

export const Pager = ({ list, number, change }) => <View style={local.row}>
    {list.failed ? <Text style={styles.error}>Không tải được danh sách. Kiểm tra mạng và quyền truy cập.</Text> :
        !list.page ? <Text>Đang tải…</Text> : list.page.count === 0 ? <Text>Không có kết quả.</Text> : null}
    {list.page?.previous && <Button onPress={() => change(number - 1)}>Trang trước</Button>}
    {list.page?.next && <Button onPress={() => change(number + 1)}>Trang sau</Button>}
    <Button onPress={list.reload}>Tải lại danh sách</Button>
</View>;

export const pickFile = async (cover, report) => {
    try {
        const result = await DocumentPicker.getDocumentAsync({ base64: false, copyToCacheDirectory: true });
        const file = result.assets?.[0];
        if (result.canceled || !file) return report("Đã hủy chọn tệp. Dữ liệu nhập được giữ nguyên.");
        if (web) URL.revokeObjectURL(file.uri);
        const allowed = cover ? { png: 2, jpg: 2, jpeg: 2 } : { pdf: 10, docx: 10, pptx: 15, mp4: 30 };
        const extension = file.name.split(".").pop().toLowerCase();
        const limit = Object.hasOwn(allowed, extension) ? allowed[extension] : null;
        if (!limit || file.name.length > 200 || !file.uri || (web && !file.file))
            return report("Kiểm tra định dạng và tên tệp tối đa 200 ký tự.");
        if (!file.size || file.size > limit * 1048576)
            return report("Tệp trống, không đọc được hoặc vượt " + limit + " MiB.");
        return file;
    } catch {
        report("Không đọc được tệp. Hãy chọn lại từ thiết bị.");
    }
};

export const formFile = file => web ? file.file : { uri: file.uri, name: file.name, type: file.mimeType };

export const loadCatalog = async subject => {
    const { data: subjects } = await libraryRequest(endpoints.subjects);
    const { data: levels } = await libraryRequest(endpoints.levels);
    const topics = subject ? (await libraryRequest(endpoints.topics, "get", null, { subject_id: subject })).data : [];
    return { subjects, levels, topics };
};

export const local = StyleSheet.create({
    heading: { fontSize: 24, fontWeight: "700", color: "#061454", marginBottom: 18 },
    body: { gap: 14 },
    label: { fontSize: 17, color: "#061454", fontWeight: "600", marginBottom: 6, overflowWrap: "anywhere" },
    text: { fontSize: 15, color: "#344864", lineHeight: 22, overflowWrap: "anywhere" },
    entry: { paddingVertical: 14, borderBottomWidth: 1, borderColor: "#DCE3ED" },
    row: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
    choice: { padding: 10, maxWidth: "100%", borderWidth: 1, borderColor: "#BAC9DD", borderRadius: 6 },
    selected: { backgroundColor: "#061454" },
    white: { color: "white", fontSize: 15 }
});

