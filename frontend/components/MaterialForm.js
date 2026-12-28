import { useState } from "react";
import { Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import { endpoints } from "../configs/Apis";
import { libraryRequest } from "../configs/Auth";
import { access, Choices, formFile, local, options, pickFile, types } from "./Library";
import styles from "../styles/Styles";

const path = id => endpoints.materials + id + "/";

const MaterialForm = ({ item, initial, done, cancel, state }) => {
    const { run, fields, setFields, busy } = state;
    const [draft, setDraft] = useState(item || { title: "", description: "", access: "CLASS", type: "LECTURE" });
    const [catalog, setCatalog] = useState(initial);
    const change = values => setDraft(current => ({ ...current, ...values }));
    const subject = id => run(async () => {
        change({ subject_id: id, topic_id: null });
        setCatalog({ ...catalog, topics: [] });
        const { data } = await libraryRequest(endpoints.topics, "get", null, { subject_id: id });
        setCatalog({ ...catalog, topics: data });
    });

    const pick = async key => {
        const file = await pickFile(key === "cover", text => setFields({ [key]: text }));
        if (file) change(key === "file" ? { file, external_url: "" } : { cover: file });
    };

    const save = async () => {
        if (!draft.title.trim()) return setFields({ title: "Nhập tiêu đề." });
        if (!draft.subject_id) return setFields({ subject_id: "Chọn môn học." });
        if (!draft.topic_id) return setFields({ topic_id: "Chọn chủ đề thuộc môn." });
        if (!draft.level_id) return setFields({ level_id: "Chọn cấp độ." });
        if (draft.has_link && draft.access !== "OPEN") return setFields({ external_url: "Liên kết chỉ dành cho học liệu tự do." });
        if (!draft.id && !draft.file && !draft.external_url?.trim()) return setFields({ file: "Chọn tệp hoặc nhập liên kết." });
        if (draft.external_url && (!draft.external_url.startsWith("https://") || draft.file || draft.access !== "OPEN"))
            return setFields({ external_url: "Liên kết HTTPS chỉ dùng cho học liệu tự do và không kèm tệp nội dung." });
        const body = new FormData();
        for (const key of ["title", "description", "access", "type", "topic_id", "level_id"])
            body.append(key, String(draft[key]).trim());
        if (draft.external_url) body.append("external_url", draft.external_url.trim());
        for (const key of ["file", "cover"]) {
            const file = draft[key];
            if (file) body.append(key, formFile(file));
        }
        const result = draft.id ? await libraryRequest(path(draft.id), "patch", body) :
            await libraryRequest(endpoints.materials, "post", body);
        if (!result.data?.id) throw new Error();
        done(result.data);
    };

    return <>
        {["title", "description"].map(key => <View key={key}><TextInput mode="outlined"
            label={key === "title" ? "Tiêu đề" : "Mô tả"} accessibilityLabel={key === "title" ? "Tiêu đề" : "Mô tả"}
            maxLength={key === "title" ? 500 : 10000} multiline={key === "description"}
            value={draft[key]} onChangeText={text => change({ [key]: text })} disabled={busy} />
            {!!fields[key] && <Text style={styles.error}>{fields[key]}</Text>}</View>)}
        <Choices label="Môn học" items={catalog.subjects} error={fields.subject_id} value={draft.subject_id} choose={subject} />
        {draft.subject_id && <Choices label="Chủ đề" items={catalog.topics} error={fields.topic_id} value={draft.topic_id}
            choose={topic_id => change({ topic_id })} />}
        <Choices label="Cấp độ" items={catalog.levels} error={fields.level_id} value={draft.level_id} choose={level_id => change({ level_id })} />
        <Choices label="Loại học liệu" items={options(types)} error={fields.type} value={draft.type} choose={type => change({ type })} />
        <Choices label="Phạm vi" items={options(access)} error={fields.access} value={draft.access} choose={value => change({ access: value, external_url: value === "OPEN" ? draft.external_url : "" })} />
        {!draft.has_link && <Text style={local.text}>PDF, DOCX ≤ 10 MiB · PPTX ≤ 15 MiB · MP4 ≤ 30 MiB</Text>}
        {["file", "cover"].map(key => key === "file" && draft.has_link ? null : <View key={key}>
            <Button mode="outlined" disabled={busy} onPress={() => run(() => pick(key))}>
                {key === "file" ? draft.id ? "Thay tệp" : "Chọn tệp" : "Bìa JPG, PNG ≤ 2 MiB"}
            </Button>
            {!!fields[key] && <Text style={styles.error}>{fields[key]}</Text>}
            {draft[key] && <><Text style={local.text}>{draft[key].name} · {Math.ceil(draft[key].size / 1024)} KiB</Text>
                <Button onPress={() => change({ [key]: null })}>Bỏ chọn</Button></>}
        </View>)}
        {draft.access === "OPEN" && !draft.has_file && !draft.file &&
            <TextInput label={draft.has_link ? "Liên kết mới (để trống nếu giữ nguyên)" : "Hoặc liên kết HTTPS"}
                mode="outlined" value={draft.external_url || ""} onChangeText={external_url => change({ external_url })} />}
        {!!fields.external_url && <Text style={styles.error}>{fields.external_url}</Text>}
        <Button mode="contained" buttonColor="#061454" disabled={busy} onPress={() => run(save)}>Lưu học liệu</Button>
        <Button disabled={busy} onPress={cancel}>Hủy</Button>
    </>;
};

export default MaterialForm;
