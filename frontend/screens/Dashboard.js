import { useEffect, useRef, useState } from "react";
import { Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import { useIsFocused } from "@react-navigation/native";
import { randomUUID } from "expo-crypto";
import AccountScreen from "../components/AccountScreen";
import { local, Pager, useLibrary, useList } from "../components/Library";
import { Fade, Meter } from "../components/Progress";
import { authorized, libraryRequest } from "../configs/Auth";
import styles from "../styles/Styles";

const duration = seconds => Math.floor(seconds / 3600) + " giờ " + Math.floor(seconds % 3600 / 60) +
    " phút " + seconds % 60 + " giây";

const Summary = ({ row }) => <>
    {row.active ? <>
        <Text>{duration(row.seconds)}</Text>
        {row.required ? <>
            <Text>Đã hoàn thành {row.done}/{row.required} học liệu bắt buộc · {row.percent}%</Text>
            <Meter value={row.percent} label="Hoàn thành lộ trình" />
        </> : <Text>Chưa có tiêu chí.</Text>}
    </> : <Text>Lớp đã ngừng · Lịch sử điểm</Text>}
    {!row.scores.length && <Text>Chưa có điểm đã chốt.</Text>}
    {row.scores.map((q, i) => <Text key={i} style={local.text}>{q.title} · {q.score == null ? "Chưa nộp" : q.score + "/10"}</Text>)}
</>;

const Dashboard = ({ route, navigation, login, end }) => {
    const course = route.params?.course;
    const [number, page] = useState(1);
    const [home, setHome] = useState(null);
    const [row, select] = useState(null);
    const [evaluation, evaluate] = useState("");
    const [suggestion, suggest] = useState("");
    const [notice, inform] = useState("");
    const pending = useRef(null);
    const { run, busy, error, setError, scroll } = useLibrary(end);
    const focused = useIsFocused();
    const list = useList("/classes/" + course + "/students/", { page: number }, !!course && !row && focused);
    const load = async id => {
        const { data } = await libraryRequest(course ? "/enrollments/" + id + "/" : "/users/dashboard/");
        if (!course) setHome(data);
        select(course ? data : data.courses.find(item => item.id === id));
    };
    const refresh = () => run(async () => {
        const id = row?.id;
        select(null);
        setHome(null);
        await load(id);
    });
    useEffect(() => {
        if (focused && route.params?.enrollment && !row) run(() => load(route.params.enrollment));
        else if (focused && !course) refresh();
    }, [focused, route.params]);

    const material = (id, title, session, done) => <View key={id} style={local.entry}>
        <Text style={local.label}>{title}</Text>
        <Text>{done ? "Đã hoàn thành" : session ? "Đã mở" : "Chưa mở"}</Text>
        {!course && <>
            <Button disabled={busy} onPress={() => navigation.push("Materials", { id, course: row?.course_id })}>
                {session ? "Tiếp tục học" : "Xem học liệu"}</Button>
            {!!session && !done && <Button mode="outlined" disabled={busy} onPress={() =>
                authorized("study.write") ? run(async () => {
                    await libraryRequest("/sessions/" + session + "/complete/", "post", {});
                    inform("Đã xác nhận hoàn thành.");
                    await load(row?.id);
                }) : login("study.write", { enrollment: row?.id })}>Xác nhận hoàn thành</Button>}
        </>}
    </View>;

    const send = () => run(async () => {
        inform("");
        const body = { evaluation: evaluation.trim(), suggestion: suggestion.trim() };
        const key = JSON.stringify([row.id, body]);
        if (pending.current?.key !== key) pending.current = { key, ref: randomUUID() };
        const { data } = await libraryRequest("/enrollments/" + row.id + "/feedback/", "post",
            { ...body, send_ref: pending.current.ref });
        select({ ...row, feedback: [data, ...row.feedback.filter(f => f.id !== data.id)] });
        evaluate("");
        suggest("");
        pending.current = null;
        inform("Đã gửi nhận xét.");
    });
    const back = () => {
        select(null);
        evaluate("");
        suggest("");
        inform("");
        setError("");
        scroll.current?.scrollTo({ y: 0, animated: false });
    };

    return <AccountScreen widePanel scroll={scroll}>
        <View style={local.body}>
            <Text accessibilityRole="header" style={local.heading}>{course ? route.params.title : "Tiến độ của tôi"}</Text>
            {!!error && <Text style={styles.error}>{error}</Text>}
            {!!notice && <Fade><Text style={styles.notice}>{notice}</Text></Fade>}
            {row ? <>
                <Button disabled={busy} onPress={back}>Về danh sách</Button>
                <Text style={local.label}>{row.name || row.title}</Text>
                <Summary row={row} />
                {row.active && <>
                    <Text style={local.label}>Nhận xét và gợi ý</Text>
                    {!row.feedback.length && <Text>Chưa có nhận xét.</Text>}
                    {row.feedback.map(f => <View key={f.id} style={local.entry}>
                        <Text>{new Date(f.created_at).toLocaleString("vi-VN")}</Text>
                        <Text style={local.text}>{f.evaluation}</Text>
                        <Text style={local.text}>Gợi ý · {f.suggestion}</Text>
                    </View>)}
                    {!!course && (authorized("feedback.write") ? <>
                        <TextInput label="Đánh giá" accessibilityLabel="Đánh giá" multiline value={evaluation}
                            disabled={busy} maxLength={4000} onChangeText={evaluate} />
                        <TextInput label="Gợi ý" accessibilityLabel="Gợi ý" multiline value={suggestion}
                            disabled={busy} maxLength={4000} onChangeText={suggest} />
                        <Button mode="contained" buttonColor="#061454" loading={busy}
                            disabled={busy || !evaluation.trim() || !suggestion.trim()} onPress={send}>
                            {error ? "Thử gửi lại" : "Gửi nhận xét"}</Button>
                    </> : <Button onPress={() => login("feedback.write", { course, enrollment: row.id })}>Xin quyền gửi nhận xét</Button>)}
                    <Text style={local.label}>Lộ trình lớp</Text>
                    {!row.materials.length && <Text>Chưa có học liệu.</Text>}
                    {row.materials.map(m => material(m.id, m.position + ". " + m.title +
                        (m.required ? " · Bắt buộc" : " · Tùy chọn"), m.session_id, m.completed))}
                </>}
            </> : course ? <>
                {list.page?.results.map(item => <View style={local.entry} key={item.id}>
                    <Text style={local.label}>{item.name}</Text>
                    <Summary row={item} />
                    <Button mode="outlined" disabled={busy} onPress={() => run(() => load(item.id))}>Xem chi tiết</Button>
                </View>)}
                <Pager list={list} number={number} change={page} />
            </> : home && <>
                <Text style={local.label}>Đã mở {home.opened} học liệu khác nhau · Đã hoàn thành {home.completed} học liệu</Text>
                <Text>Thời gian hoạt động đã ghi nhận · {duration(home.seconds)}</Text>
                <Text style={local.label}>Lớp của tôi</Text>
                {!home.courses.length && <Text>Chưa có lớp học.</Text>}
                {home.courses.map(item => <View key={item.id} style={local.entry}>
                    <Text style={local.label}>{item.title}</Text>
                    <Summary row={item} />
                    {item.active && <Button mode="outlined" onPress={() => {
                        select(item);
                        inform("");
                        scroll.current?.scrollTo({ y: 0, animated: false });
                    }}>Lộ trình và nhận xét ({item.feedback.length})</Button>}
                </View>)}
                <Text style={local.label}>Học liệu mở ngoài lớp</Text>
                {!home.personal.length && <Text>Chưa có lượt mở riêng.</Text>}
                {home.personal.map(m => material(m.material_id, m.material__title, m.session_id, m.completed_at))}
            </>}
            {!course && <Button disabled={busy} loading={busy} onPress={refresh}>Tải lại tiến độ</Button>}
        </View>
    </AccountScreen>;
};

export default Dashboard;
