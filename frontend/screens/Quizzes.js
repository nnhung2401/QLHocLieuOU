import { useState } from "react";
import { Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import AccountScreen from "../components/AccountScreen";
import { Choices, local, Pager, useLibrary, useList } from "../components/Library";
import { Fade, Meter } from "../components/Progress";
import TakeQuiz from "../components/TakeQuiz";
import { authorized, libraryRequest } from "../configs/Auth";
import { endpoints } from "../configs/Apis";
import styles from "../styles/Styles";

const blank = () => ({ prompt: "", choices: ["", ""].map(text => ({ text, is_correct: false })) });

const QuizForm = ({ quiz, topics, save, busy, close }) => {
    const [title, rename] = useState(quiz.title);
    const [description, describe] = useState(quiz.description);
    const [questions, setQuestions] = useState(quiz.questions);
    const [replace, setReplace] = useState(!quiz.id);
    const [confirm, ask] = useState(false);
    const [check, validate] = useState(false);
    const update = (index, values) => setQuestions(questions.map((q, i) => i === index ? { ...q, ...values } : q));
    const errors = questions.map(q => {
        const texts = q.choices.map(c => c.text.trim().replace(/\s+/g, " ").toLowerCase());
        if (!q.topic_id || !q.prompt.trim()) return "Chọn chủ đề và nhập câu hỏi.";
        if (texts.includes("") || new Set(texts).size !== texts.length) return "Nhập các lựa chọn khác nhau.";
        if (!q.choices.some(c => c.is_correct)) return "Chọn đáp án đúng.";
        return "";
    });
    const submit = () => {
        validate(true);
        if (!title.trim() || (replace && errors.some(Boolean))) return;
        if (!confirm) return ask(true);
        const data = { title, description };
        if (replace) data.questions = questions.map((q, i) => ({
            position: i + 1, prompt: q.prompt, topic_id: q.topic_id,
            choices: q.choices.map(c => ({ text: c.text, is_correct: !!c.is_correct }))
        }));
        save(data, quiz.id, replace ? "put" : "patch");
        ask(false);
    };
    return <>
        <TextInput mode="outlined" label="Tên đề" accessibilityLabel="Tên đề" maxLength={250}
            value={title} onChangeText={rename} error={check && !title.trim()} />
        {check && !title.trim() && <Text style={styles.error}>Nhập tên đề.</Text>}
        <TextInput mode="outlined" label="Mô tả" accessibilityLabel="Mô tả" multiline value={description} onChangeText={describe} />
        {quiz.id && <Button mode="outlined" onPress={() => { setReplace(!replace); ask(false); }}>
            {replace ? "Chỉ sửa thông tin chung" : "Thay câu hỏi và chọn lại đáp án"}</Button>}
        {replace && questions.map((q, i) => <View key={i} style={local.entry}>
            <Text style={local.label}>Câu {i + 1}</Text>
            <Choices label="Chủ đề" items={topics} value={q.topic_id} choose={topic_id => update(i, { topic_id })} />
            <TextInput label="Câu hỏi" accessibilityLabel={"Câu hỏi " + (i + 1)} mode="outlined" multiline
                value={q.prompt} onChangeText={prompt => update(i, { prompt })} />
            {q.choices.map((c, j) => <View key={j}>
                <TextInput label={"Lựa chọn " + (j + 1)} accessibilityLabel={"Lựa chọn " + (j + 1)}
                    mode="outlined" multiline value={c.text}
                    onChangeText={text => update(i, { choices: q.choices.map(x => x === c ? { ...c, text } : x) })} />
                <View style={local.row}>
                    <Button mode={c.is_correct ? "contained" : "text"} buttonColor={c.is_correct ? "#061454" : undefined}
                        onPress={() => update(i, { choices: q.choices.map(x => ({ ...x, is_correct: x === c })) })}>
                        {c.is_correct ? "Đáp án đúng" : "Chọn đúng"}</Button>
                    {q.choices.length > 2 && <Button onPress={() => update(i, {
                        choices: q.choices.filter(x => x !== c)
                    })}>Xóa lựa chọn</Button>}
                </View>
            </View>)}
            {check && !!errors[i] && <Text style={styles.error}>{errors[i]}</Text>}
            <View style={local.row}>
                <Button onPress={() => update(i, { choices: [...q.choices, { text: "", is_correct: false }] })}>
                    Thêm lựa chọn</Button>
                {questions.length > 1 && <Button onPress={() => setQuestions(questions.filter(x => x !== q))}>
                    Xóa câu</Button>}
            </View>
        </View>)}
        {replace && <Button onPress={() => setQuestions([...questions, blank()])}>Thêm câu hỏi</Button>}
        {confirm && <Text>{replace ? "Lưu toàn bộ đề với các đáp án vừa chọn?" : "Lưu thông tin chung của đề?"}</Text>}
        <Button mode="contained" buttonColor="#061454" loading={busy} disabled={busy} onPress={submit}>{confirm ? "Xác nhận lưu" : "Lưu đề"}</Button>
        <Button disabled={busy} onPress={close}>Hủy</Button>
    </>;
};

const Quizzes = ({ route, user, navigation, end, login }) => {
    const { title, course, subject } = route.params;
    const teacher = user.role === "LECTURER";
    const write = teacher && authorized("quiz.write");
    const url = "/classes/" + course + "/quizzes/";
    const [number, change] = useState(1);
    const [form, edit] = useState(null);
    const [attempt, show] = useState(null);
    const [confirm, ask] = useState(null);
    const [notice, inform] = useState("");
    const { busy, run, error, scroll } = useLibrary(end);
    const list = useList(url, { page: number }, !form && !attempt);
    const close = () => {
        edit(null);
        show(null);
        ask(null);
        scroll.current?.scrollTo({ y: 0, animated: false });
    };
    const prepare = id => run(async () => {
        inform("");
        const topics = (await libraryRequest(endpoints.topics, "get", null, { subject_id: subject })).data;
        if (!topics.length) return inform("Môn chưa có chủ đề đang dùng.");
        const quiz = id ? (await libraryRequest("/quizzes/" + id + "/")).data :
            { title: "", description: "", questions: [blank()] };
        if (quiz.locked) return list.reload();
        edit({ quiz, topics });
    });
    const save = (data, id, method) => run(async () => {
        await libraryRequest(id ? "/quizzes/" + id + "/" : url, id ? method : "post", data);
        close();
        inform(id ? "Đã cập nhật đề." : "Đã tạo đề ở trạng thái ngừng.");
        change(1);
        list.reload();
    });
    const open = row => run(async () => {
        const response = row.attempt_id ? await libraryRequest("/attempts/" + row.attempt_id + "/") :
            await libraryRequest("/quizzes/" + row.id + "/attempts/", "post", {});
        show(response.data);
    });
    return <AccountScreen widePanel scroll={scroll}>
        <View style={local.body}>
            <Text accessibilityRole="header" style={local.heading}>{title}</Text>
            {!!error && <Text style={styles.error}>{error}</Text>}
            {!!notice && <Text style={styles.notice}>{notice}</Text>}
            {form ? <QuizForm {...form} save={save} busy={busy} close={close} /> :
                attempt ? attempt.submitted_at ? <>
                    <Text style={local.label}>{attempt.title}</Text>
                    <Fade><Text style={local.heading}>{attempt.total_score}/10</Text></Fade>
                    <Text>Đúng {attempt.correct}/{attempt.total} câu</Text>
                    {attempt.topics.map(t => <View key={t.topic_id} style={local.entry}>
                        <Text style={local.label}>{t.name}</Text>
                        <Text>{t.correct}/{t.total} câu đúng · {t.percent}% · {t.level}</Text>
                        <Meter label={t.name} value={Number(t.percent)} />
                    </View>)}
                    <Button onPress={close}>Về danh sách đề</Button>
                </> : <TakeQuiz scroll={scroll} key={attempt.id + "-" + attempt.version} attempt={attempt} end={end} close={close}
                    show={value => { show(value); scroll.current?.scrollTo({ y: 0, animated: false }); }} /> :
                <>
                    {teacher && <Button mode="contained" buttonColor="#061454" disabled={busy}
                        onPress={() => write ? prepare() : login("quiz.write", { course })}>
                        {write ? "Tạo đề" : "Xin quyền quản lý đề"}</Button>}
                    {list.page?.results.map(q => <View key={q.id} style={local.entry}>
                        <Text style={local.label}>{q.title}</Text>
                        {!!q.description && <Text style={local.text}>{q.description}</Text>}
                        {teacher ? <>
                            <Text>{q.active ? "Đang mở" : "Đã ngừng"}{q.locked ? " · Đã khóa vì có lượt làm" : ""}</Text>
                            {write && !q.locked && <Button disabled={busy} onPress={() => prepare(q.id)}>Sửa đề</Button>}
                            {write && (!q.locked || q.active) && (confirm === q.id ? <>
                                <Button disabled={busy} onPress={() => save({ active: !q.active }, q.id, "patch")}>
                                    {q.active ? "Xác nhận ngừng" : "Xác nhận mở"}</Button>
                                <Button onPress={() => ask(null)}>Hủy</Button>
                            </> : <Button disabled={busy} onPress={() => ask(q.id)}>{q.active ? "Ngừng đề" : "Mở đề"}</Button>)}
                        </> : <>
                            <Text>{q.submitted ? "Đã nộp" : q.attempt_id ? "Đang làm" : "Chưa làm"}</Text>
                            <Button mode="outlined" disabled={busy} onPress={() => open(q)}>
                                {q.submitted ? "Xem kết quả" : q.attempt_id ? "Tiếp tục" : "Bắt đầu"}</Button>
                        </>}
                    </View>)}
                    <Pager list={list} number={number} change={change} />
                    <Button onPress={() => navigation.goBack()}>Về lớp</Button>
                </>}
        </View>
    </AccountScreen>;
};

export default Quizzes;

