import { useEffect, useRef, useState } from "react";
import { Pressable, Text, View } from "react-native";
import { Button } from "react-native-paper";
import { usePreventRemove } from "@react-navigation/native";
import { libraryRequest } from "../configs/Auth";
import { web } from "../configs/Apis";
import { local } from "./Library";
import { Fade, Meter } from "./Progress";
import styles from "../styles/Styles";

const TakeQuiz = ({ attempt, scroll, close, show, end }) => {
    const { id, questions } = attempt;
    const url = "/attempts/" + id + "/";
    const [index, setIndex] = useState(0);
    const [grid, expand] = useState(false);
    const move = value => {
        setIndex(value);
        expand(false);
        ask("");
        scroll.current?.scrollTo({ y: 0, animated: false });
    };
    const [answers, setAnswers] = useState(() =>
        Object.fromEntries(attempt.answers.map(a => [a.question_id, a.choice_id])));
    const [status, setStatus] = useState(attempt.version ? "Đã lưu" : "");
    const [confirm, ask] = useState("");
    const [busy, setBusy] = useState(false);
    const [conflict, setConflict] = useState(false);
    const [error, setError] = useState("");
    const state = useRef({ version: attempt.version, answers, saved: answers, uncertain: [], dirty: false, retries: 0 }).current;
    const question = questions[index];
    const count = Object.values(answers).filter(Boolean).length;

    const payload = (values, rows = questions) => ({
        version: state.version,
        answers: rows.map(q => ({ question_id: q.id, choice_id: values[q.id] ?? null }))
    });

    const failed = e => {
        if (e.cause === "reauth") return end();
        const code = e.response?.status;
        if (code === 403 || code === 404) return close();
        if (code === 409) {
            clearTimeout(state.timer);
            setConflict(true);
            setError("Bài đã thay đổi ở phiên khác. Tải lại sẽ bỏ lựa chọn chưa lưu trên máy này.");
        } else if (code === 401 || e.cause === "scope") {
            setError("Phiên đã hết hạn. Đăng nhập lại để tiếp tục từ bản đã lưu.");
        } else {
            setError("Chưa xác nhận được kết quả. Kiểm tra kết nối rồi thử lại.");
        }
    };

    const save = async () => {
        clearTimeout(state.timer);
        if (state.closed || state.saving || state.submitting || !state.dirty) return;
        const values = state.answers;
        // Khi mất phản hồi, cả câu vừa đổi về giá trị cũ cũng cần kiểm tra phiên bản.
        const changed = questions.filter(q => state.uncertain.includes(q.id) ||
            (state.saved[q.id] ?? null) !== (values[q.id] ?? null));
        if (!changed.length) {
            state.dirty = false;
            setStatus(state.version ? "Đã lưu" : "Chưa chọn");
            return;
        }
        state.uncertain = changed.map(q => q.id);
        setStatus("Đang lưu…");
        setError("");
        state.saving = libraryRequest(url + "draft/", "patch", payload(values, changed));
        try {
            const { data } = await state.saving;
            if (state.closed) return;
            state.version = data.version;
            state.saved = values;
            state.uncertain = [];
            state.dirty = state.answers !== values;
            state.retries = 0;
            setStatus(state.dirty ? "Chưa lưu" : "Đã lưu");
            if (state.dirty && !state.submitting) state.timer = setTimeout(save, 650);
        } catch (e) {
            if (state.closed) return;
            setStatus("Chưa lưu");
            failed(e);
            if (!e.response && !e.cause && !state.submitting && state.retries < 2)
                state.timer = setTimeout(save, 2000 * ++state.retries);
        } finally {
            state.saving = null;
        }
    };

    const choose = value => {
        if (state.submitting || conflict) return;
        state.answers = { ...state.answers, [question.id]: value };
        state.dirty = true;
        state.retries = 0;
        setAnswers(state.answers);
        ask("");
        setStatus("Chưa lưu");
        clearTimeout(state.timer);
        state.timer = setTimeout(save, 650);
    };

    const submit = async () => {
        if (state.submitting || conflict) return;
        state.submitting = true;
        clearTimeout(state.timer);
        setBusy(true);
        ask("");
        setError("");
        try {
            // Đợi phiên bản đang lưu, sau đó gửi toàn bộ lựa chọn đã xác nhận.
            if (state.saving) await state.saving;
            if (state.closed) return;
            const result = await libraryRequest(url + "submit/", "post", payload(state.answers));
            if (!state.closed) show(result.data);
        } catch (e) {
            if (!state.closed) failed(e);
        } finally {
            state.submitting = false;
            if (!state.closed) setBusy(false);
        }
    };

    useEffect(() => {
        state.closed = false;
        const warn = e => {
            if (state.dirty || state.submitting) {
                e.preventDefault();
                e.returnValue = true;
            }
        };
        if (web) window.addEventListener("beforeunload", warn);
        return () => {
            state.closed = true;
            clearTimeout(state.timer);
            if (web) window.removeEventListener("beforeunload", warn);
        };
    }, [state]);

    const leave = () => {
        if (!state.dirty) return close();
        ask("leave");
        if (!conflict) save();
    };
    usePreventRemove(state.dirty || busy, () => { if (!busy) leave(); });

    return <>
        <Text style={local.label}>{attempt.title}</Text>
        <Text accessibilityLiveRegion="polite">Đã chọn {count}/{questions.length} câu · {status || "Chưa chọn"}</Text>
        <Meter value={100 * count / questions.length} label="Tỷ lệ đã chọn" />
        <Button mode="outlined" onPress={() => expand(!grid)}>{grid ? "Ẩn số câu" : "Chọn số câu"}</Button>
        {grid && <View style={local.row}>{questions.map((q, i) =>
            <Pressable key={q.id} accessibilityRole="button" accessibilityState={{ selected: i === index }}
                accessibilityLabel={"Câu " + (i + 1) + (answers[q.id] ? ", đã chọn" : ", chưa chọn")}
                onPress={() => move(i)} style={[local.choice, { minWidth: 44, minHeight: 44 }, i === index && local.selected]}>
                <Text style={i === index ? local.white : local.text}>{i === index ? "Đang làm " : ""}{i + 1}{answers[q.id] ? " ✓" : ""}</Text>
            </Pressable>)}</View>}
        {!!error && <Text style={styles.error}>{error}</Text>}
        {conflict ? <Button disabled={busy} onPress={async () => {
            setBusy(true);
            try {
                const result = await libraryRequest(url);
                if (!state.closed) show(result.data);
            } catch (e) { failed(e); }
            finally { setBusy(false); }
        }}>Tải lại bài</Button> :
            error && state.dirty ? <Button disabled={busy} onPress={save}>Thử lại</Button> : null}
        <Fade key={question.id}><Text accessibilityRole="header" accessibilityLiveRegion="polite" style={local.label}>
            Câu {index + 1}. {question.prompt}</Text></Fade>
        {question.choices.map(c => {
            const selected = answers[question.id] === c.id;
            return <Pressable key={c.id} accessibilityRole="radio" disabled={busy || conflict}
                aria-checked={selected} accessibilityState={{ checked: selected }} style={[local.choice, { minHeight: 44 }, selected && local.selected]}
                onPress={() => choose(c.id)}>
                <Text style={[local.text, selected && local.white]}>{selected ? "✓ " : ""}{c.text}</Text>
            </Pressable>;
        })}
        <View style={local.row}>
            <Button disabled={!index} onPress={() => move(index - 1)}>Câu trước</Button>
            <Button disabled={busy || conflict || !answers[question.id]} onPress={() => choose(null)}>Bỏ chọn</Button>
            <Button disabled={index + 1 === questions.length} onPress={() => move(index + 1)}>Câu sau</Button>
        </View>
        <Button disabled={count === questions.length} onPress={() => move(questions.findIndex(q => !answers[q.id]))}>
            Đến câu chưa chọn</Button>
        {confirm === "submit" && !conflict ? <>
            <Text>Còn {questions.length - count} câu bỏ trống. Sau khi nộp, bạn không thể sửa bài.</Text>
            <Button mode="contained" buttonColor="#061454" onPress={submit}>Xác nhận nộp</Button>
            <Button onPress={() => ask("")}>Tiếp tục làm</Button>
        </> : <Button mode="contained" buttonColor="#061454" disabled={busy || conflict} loading={busy} onPress={() => ask("submit")}>
            Nộp bài</Button>}
        {confirm === "leave" && state.dirty ? <>
            <Text style={styles.error}>Lựa chọn chưa lưu có thể mất khi rời bài.</Text>
            <Button disabled={busy} onPress={close}>Vẫn rời bài</Button>
            <Button onPress={() => ask("")}>Ở lại</Button>
        </> : <Button disabled={busy} onPress={leave}>Về danh sách đề</Button>}
    </>;
};

export default TakeQuiz;
