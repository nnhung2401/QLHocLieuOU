import { useEffect, useRef, useState } from "react";
import { Linking, Pressable, StyleSheet, Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import * as DocumentPicker from "expo-document-picker";
import AccountScreen from "../components/AccountScreen";
import { endpoints, web } from "../configs/Apis";
import { authorized, materialRequest } from "../configs/Auth";
import styles from "../styles/Styles";

const types = {
    TEXTBOOK: "Giáo trình", LECTURE: "Bài giảng", SLIDES: "Slide",
    VIDEO: "Video", REFERENCE: "Tài liệu tham khảo"
};
const access = { CLASS: "Theo lớp", OPEN: "Tự do cho người đăng nhập" };
const options = values => Object.entries(values).map(([id, name]) => ({ id, name }));
const limits = { pdf: 10, docx: 10, pptx: 15, mp4: 30 };
const covers = { png: 2, jpg: 2, jpeg: 2 };
const path = id => endpoints.materials + id + "/";

const Choices = ({ label, items, value, choose }) => <View>
    <Text style={local.label}>{label}</Text>
    <View style={local.row}>
        {items.map(item => <Pressable key={item.id} accessibilityRole="radio"
            accessibilityState={{ checked: value === item.id }} onPress={() => choose(item.id)}
            style={[local.choice, value === item.id && local.selected]}>
            <Text style={value === item.id ? local.white : local.text}>{item.name}</Text>
        </Pressable>)}
    </View>
    {!items.length && <Text>Chưa có lựa chọn.</Text>}
</View>;

const Materials = ({ user, navigation, login, end, message }) => {
    const [page, setPage] = useState(null);
    const [item, setItem] = useState(null);
    const [draft, setDraft] = useState(null);
    const [catalog, setCatalog] = useState({});
    const [confirm, setConfirm] = useState(false);
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    const sending = useRef(false);
    const scroll = useRef();
    const lecturer = user.role === "LECTURER";
    const write = authorized("material.write");

    const run = async task => {
        if (sending.current) return;
        sending.current = true;
        setBusy(true);
        setError("");
        try {
            await task();
        } catch (e) {
            const status = e.response?.status;
            if (status === 401 || e.cause === "reauth") return end();
            const fields = e.response?.data;
            setError(status === 400 && fields && typeof fields === "object" ?
                Object.values(fields).flat().join(" ") :
                status === 403 ? "Bạn không có quyền này. Hãy kiểm tra lại phiên." :
                status === 404 ? "Học liệu không còn khả dụng. Hãy tải lại danh sách." :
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

    const list = async (number = 1) => {
        const { data } = await materialRequest(endpoints.materials, "get", null,
            { page: number, mine: lecturer ? 1 : undefined });
        setPage({ ...data, number });
        setItem(null);
        setDraft(null);
        setConfirm(false);
    };

    useEffect(() => { run(() => list()); }, [user.id, user.role, write]);

    const edit = async () => {
        const subjects = await materialRequest(endpoints.subjects);
        const levels = await materialRequest(endpoints.levels);
        const topics = item ? await materialRequest(endpoints.topics, "get", null, { subject_id: item.subject_id }) : null;
        setCatalog({ subjects: subjects.data, levels: levels.data, topics: topics?.data || [] });
        setDraft(item || { title: "", description: "", access: "CLASS", type: "LECTURE" });
        setConfirm(false);
    };

    const change = values => setDraft(current => ({ ...current, ...values }));
    const subject = id => run(async () => {
        change({ subject_id: id, topic_id: null });
        setCatalog({ ...catalog, topics: [] });
        const { data } = await materialRequest(endpoints.topics, "get", null, { subject_id: id });
        setCatalog({ ...catalog, topics: data });
    });

    const pick = async field => {
        const allowed = field === "file" ? limits : covers;
        let result;
        try {
            result = await DocumentPicker.getDocumentAsync({ base64: false, copyToCacheDirectory: true });
        } catch {
            return setError("Không đọc được tệp. Hãy chọn lại từ thiết bị.");
        }
        const file = result.assets?.[0];
        if (result.canceled || !file) return setError("Đã hủy chọn tệp. Dữ liệu nhập được giữ nguyên.");
        if (web) URL.revokeObjectURL(file.uri);
        const extension = file.name.split(".").pop().toLowerCase();
        const limit = Object.hasOwn(allowed, extension) ? allowed[extension] : null;
        if (!limit || file.name.length > 200 || !file.uri || (web && !file.file))
            return setError("Hãy chọn đúng định dạng và tên tệp tối đa 200 ký tự.");
        if (!file.size || file.size > limit * 1048576)
            return setError("Tệp trống, không đọc được hoặc vượt " + limit + " MiB.");
        change({ [field]: file });
    };

    const save = async () => {
        if (!draft.title.trim()) return setError("Nhập tiêu đề.");
        if (!draft.subject_id) return setError("Chọn môn học.");
        if (!draft.topic_id) return setError("Chọn chủ đề thuộc môn.");
        if (!draft.level_id) return setError("Chọn cấp độ.");
        if (draft.has_link && draft.access !== "OPEN") return setError("Liên kết chỉ dành cho học liệu tự do.");
        if (!draft.id && !draft.file && !draft.external_url?.trim()) return setError("Chọn tệp hoặc nhập liên kết.");
        if (draft.external_url && (!draft.external_url.startsWith("https://") || draft.file || draft.access !== "OPEN"))
            return setError("Liên kết HTTPS chỉ dùng cho học liệu tự do và không kèm tệp nội dung.");
        const body = new FormData();
        for (const key of ["title", "description", "access", "type", "topic_id", "level_id"])
            body.append(key, String(draft[key]).trim());
        if (draft.external_url) body.append("external_url", draft.external_url.trim());
        for (const key of ["file", "cover"]) {
            const file = draft[key];
            if (file) body.append(key, web ? file.file : { uri: file.uri, name: file.name, type: file.mimeType });
        }
        const result = draft.id ? await materialRequest(path(draft.id), "patch", body) :
            await materialRequest(endpoints.materials, "post", body);
        if (!result.data?.id) throw new Error();
        setItem(result.data);
        setDraft(null);
        setPage(null);
    };

    const open = async (cover = false) => {
        const binary = cover || item.has_file;
        if (binary && !web) return setError("Chưa có trình mở tệp riêng an toàn trên Android. Hãy dùng bản Web.");
        const { data } = await materialRequest(path(item.id) + (cover ? "cover/" : "content/"),
            "get", null, null, binary ? "blob" : "json");
        if (!binary) return Linking.openURL(data.url);
        const link = document.createElement("a");
        link.href = URL.createObjectURL(data);
        link.rel = "noopener noreferrer";
        link.target = "_blank";
        if (!/^(image\/|application\/pdf|video\/mp4)/.test(data.type)) link.download = item.title;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    };

    return <AccountScreen scroll={scroll} widePanel>
        <Text accessibilityRole="header" style={local.heading}>
            {draft ? draft.id ? "Sửa học liệu" : "Tải học liệu lên" : item ? "Thông tin học liệu" :
                lecturer ? "Học liệu của tôi" : "Học liệu tự do"}
        </Text>
        {!!(error || message) && <Text accessibilityRole="alert" style={styles.error}>{error || message}</Text>}
        {busy && <Text style={styles.notice}>Đang xử lý…</Text>}
        <View pointerEvents={busy ? "none" : "auto"} style={local.body}>
            {draft ? <>
                {["title", "description"].map(key => <TextInput key={key} mode="outlined"
                    label={key === "title" ? "Tiêu đề" : "Mô tả"} accessibilityLabel={key === "title" ? "Tiêu đề" : "Mô tả"}
                    maxLength={key === "title" ? 500 : 10000} multiline={key === "description"}
                    value={draft[key]} onChangeText={text => change({ [key]: text })} disabled={busy} />)}
                <Choices label="Môn học" items={catalog.subjects} value={draft.subject_id} choose={subject} />
                {draft.subject_id && <Choices label="Chủ đề" items={catalog.topics} value={draft.topic_id}
                    choose={topic_id => change({ topic_id })} />}
                <Choices label="Cấp độ" items={catalog.levels} value={draft.level_id} choose={level_id => change({ level_id })} />
                <Choices label="Loại học liệu" items={options(types)} value={draft.type} choose={type => change({ type })} />
                <Choices label="Phạm vi" items={options(access)} value={draft.access} choose={value => change({ access: value, external_url: value === "OPEN" ? draft.external_url : "" })} />
                {!draft.has_link && <Text style={local.text}>PDF, DOCX ≤ 10 MiB · PPTX ≤ 15 MiB · MP4 ≤ 30 MiB</Text>}
                {["file", "cover"].map(key => key === "file" && draft.has_link ? null : <View key={key}>
                    <Button mode="outlined" disabled={busy} onPress={() => run(() => pick(key))}>
                        {key === "file" ? draft.id ? "Thay tệp" : "Chọn tệp" : "Bìa JPG, PNG ≤ 2 MiB"}
                    </Button>
                    {draft[key] && <><Text style={local.text}>{draft[key].name} · {Math.ceil(draft[key].size / 1024)} KiB</Text>
                        <Button onPress={() => change({ [key]: null })}>Bỏ chọn</Button></>}
                </View>)}
                {draft.access === "OPEN" && !draft.has_file && !draft.file &&
                    <TextInput label={draft.has_link ? "Liên kết mới (để trống nếu giữ nguyên)" : "Hoặc liên kết HTTPS"}
                        mode="outlined" value={draft.external_url || ""} onChangeText={external_url => change({ external_url })} />}
                <Button mode="contained" buttonColor="#061454" disabled={busy} onPress={() => run(save)}>Lưu học liệu</Button>
                <Button disabled={busy} onPress={() => { setDraft(null); setError(""); }}>Hủy</Button>
            </> : item ? <>
                <Text style={local.label}>{item.title}</Text>
                <Text style={local.text}>{[item.subject, item.topic, item.level].join(" · ")}</Text>
                <Text style={local.text}>{types[item.type]} · {access[item.access]}</Text>
                {!!item.description && <Text style={local.text}>{item.description}</Text>}
                {item.has_cover && <Button onPress={() => run(() => open(true))}>Xem bìa</Button>}
                {(item.has_file || item.has_link) && <Button mode="outlined" onPress={() => run(() => open())}>
                    {item.has_file ? "Mở tệp" : "Mở trang nguồn"}</Button>}
                {item.editable && !write && <Button onPress={() => login("material.write")}>Xin quyền chỉnh sửa</Button>}
                {item.editable && write && <>
                    {item.source !== "OU" && <Button onPress={() => run(edit)}>Sửa học liệu</Button>}
                    {confirm ? <>
                        <Text>Gỡ học liệu này khỏi danh sách và ngừng cho phép truy cập?</Text>
                        <Button textColor="#A01524" disabled={busy} onPress={() => run(async () => {
                            await materialRequest(path(item.id), "delete");
                            setItem(null);
                            setPage(null);
                            await list();
                        })}>Xác nhận gỡ</Button>
                        <Button onPress={() => setConfirm(false)}>Giữ lại</Button>
                    </> : <Button textColor="#A01524" onPress={() => setConfirm(true)}>Gỡ học liệu</Button>}
                </>}
            </> : <>
                {lecturer && <Button mode="contained" buttonColor="#061454" disabled={busy}
                    onPress={() => write ? run(edit) : login("material.write")}>
                    {write ? "Thêm học liệu" : "Xin quyền quản lý"}</Button>}
                {page?.count === 0 && <Text style={styles.notice}>Chưa có học liệu.</Text>}
                {page?.results.map(row => <Pressable key={row.id} accessibilityRole="button" style={local.entry}
                    onPress={() => run(async () => setItem((await materialRequest(path(row.id))).data))}>
                    <Text style={local.label}>{row.title}</Text>
                    <Text style={local.text}>{row.subject} · {row.topic} · {types[row.type]}</Text>
                </Pressable>)}
                <View style={local.row}>
                    {page?.previous && <Button onPress={() => run(() => list(page.number - 1))}>Trang trước</Button>}
                    {page?.next && <Button onPress={() => run(() => list(page.number + 1))}>Trang sau</Button>}
                </View>
            </>}
            {(!draft || !!error) && <Button disabled={busy} onPress={() => run(() => list())}>
                {item || draft ? "Về danh sách" : "Tải lại danh sách"}</Button>}
            <Button disabled={busy} onPress={() => navigation.goBack()}>Về hồ sơ</Button>
        </View>
    </AccountScreen>;
};

const local = StyleSheet.create({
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

export default Materials;

