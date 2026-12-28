import { useEffect, useRef, useState } from "react";
import { Linking, Pressable, Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import AccountScreen from "../components/AccountScreen";
import MaterialForm from "../components/MaterialForm";
import { access, Choices, loadCatalog, local, Pager, types, useLibrary, useList } from "../components/Library";
import { Fade } from "../components/Progress";
import { endpoints, web } from "../configs/Apis";
import { authorized, libraryRequest, openPrivate } from "../configs/Auth";
import styles from "../styles/Styles";

const Video = web ? require("../components/Video.web").default : null;
const path = id => endpoints.materials + id + "/";

const Materials = ({ route, user, navigation, login, end, message }) => {
    const state = useLibrary(end);
    const { run, busy, scroll, error, setError, setFields } = state;
    const lecturer = user.role === "LECTURER";
    const [mine, setMine] = useState(lecturer);
    const [filters, setFilters] = useState({});
    const [catalog, setCatalog] = useState(null);
    const [form, setForm] = useState(null);
    const [item, setItem] = useState(null);
    const [course, setCourse] = useState(null);
    const [choice, setChoice] = useState(null);
    const [confirm, setConfirm] = useState(false);
    const [video, setVideo] = useState(false);
    const [loadingFile, setLoadingFile] = useState(false);
    const [related, setRelated] = useState({ items: [], loading: false, error: "" });
    const download = useRef();
    const relatedReq = useRef({ seq: 0, ctrl: null });
    const list = useList(endpoints.materials, mine ? { mine: 1, page: filters.page } : filters, !item && !form);

    const loadRelated = async (id, courseId) => {
        if (user.role !== "STUDENT" || !id) return;
        relatedReq.current.ctrl?.abort();
        const ctrl = new AbortController();
        const seq = ++relatedReq.current.seq;
        relatedReq.current.ctrl = ctrl;
        setRelated({ items: [], loading: true, error: "" });
        try {
            const params = courseId ? { course_id: courseId } : {};
            const { data } = await libraryRequest(path(id) + "related/", "get", null, params, { signal: ctrl.signal });
            if (seq !== relatedReq.current.seq) return;
            setRelated({ items: Array.isArray(data) ? data.slice(0, 5) : [], loading: false, error: "" });
        } catch (e) {
            if (ctrl.signal.aborted || seq !== relatedReq.current.seq) return;
            if (e.cause === "reauth" || e.response?.status === 401) return end();
            setRelated({ items: [], loading: false, error: "Chưa tải được học liệu liên quan." });
        }
    };

    const filter = changes => setFilters(current => ({ ...current, page: 1, ...changes }));
    const reset = () => {
        setFilters({});
        setChoice(null);
        setCatalog(null);
    };
    const back = () => {
        relatedReq.current.ctrl?.abort();
        setRelated({ items: [], loading: false, error: "" });
        setItem(null);
        setChoice(null);
        setConfirm(false);
        setVideo(false);
        setError("");
        setCourse(null);
        filter({});
    };
    const request = scope => login(scope, { material: item?.id, course, filters, mine });
    const detail = (id, courseId, target) => run(async () => {
        const result = await libraryRequest(path(id), "get", null, { course_id: courseId });
        setItem(result.data);
        setCourse(courseId);
        if (user.role === "STUDENT") loadRelated(result.data.id, courseId);
        if (target?.scope?.startsWith("discussion.") && (courseId || result.data.access === "OPEN"))
            navigation.push("Discussion", { course: courseId, material: result.data, kind: target.kind });
        setChoice(null);
    });
    useEffect(() => {
        if (route.params?.filters) {
            setFilters(route.params.filters);
            setMine(route.params.mine);
        }
        if (route.params?.id) detail(route.params.id, route.params.course, route.params);
        return () => {
            download.current?.abort();
            relatedReq.current.ctrl?.abort();
        };
    }, [route.params]);

    const courseOptions = data => data.results.filter(c => c.active && (c.editable || c.status === "ACTIVE"))
        .map(c => ({ id: c.id, name: c.title }));

    const showFilters = () => run(async () => {
        if (catalog) return setCatalog(null);
        const values = await loadCatalog(filters.subject_id);
        const courses = [];
        if (authorized("class.read")) {
            const { data } = await libraryRequest(endpoints.classes, "get", null, { mine: 1 });
            values.next = data.next;
            values.page = 1;
            courses.push(...courseOptions(data));
        }
        setCatalog({ ...values, courses });
    });

    const loadMore = () => run(async () => {
        const page = catalog.page + 1;
        const { data } = await libraryRequest(endpoints.classes, "get", null, { mine: 1, page });
        const more = courseOptions(data);
        setCatalog({ ...catalog, page, next: data.next, courses: [...catalog.courses, ...more] });
    });

    const subject = id => run(async () => {
        filter({ subject_id: id, topic_id: undefined });
        setCatalog({ ...catalog, topics: [] });
        const { data } = await libraryRequest(endpoints.topics, "get", null, { subject_id: id });
        setCatalog({ ...catalog, topics: data });
    });

    const edit = () => run(async () => setForm(await loadCatalog(item?.subject_id)));
    const open = cover => run(async () => {
        const url = path(item.id) + (cover ? "cover/" : "content/");
        if (!cover && item.has_link) {
            const result = await libraryRequest(url, "get", null, { course_id: course });
            return Linking.openURL(result.data.url);
        }
        if (!cover && web && item.type === "VIDEO") return setVideo(true);
        download.current = new AbortController();
        setLoadingFile(true);
        try {
            await openPrivate(url, course, download.current.signal);
        } catch {
            if (!download.current.signal.aborted) setError("Không mở được tệp. Kiểm tra kết nối, quyền và ứng dụng đọc tệp.");
        } finally {
            setLoadingFile(false);
        }
    });

    return <AccountScreen scroll={scroll} widePanel>
        <Text accessibilityRole="header" style={local.heading}>
            {form ? item ? "Sửa học liệu" : "Tải học liệu lên" : item ? "Thông tin học liệu" :
                mine ? "Học liệu của tôi" : "Khám phá học liệu"}
        </Text>
        {!!(error || message) && <Text accessibilityRole="alert" style={styles.error}>{error || message}</Text>}
        {loadingFile ? <Button onPress={() => download.current.abort()}>Hủy tải tệp</Button> :
            busy && <Text style={styles.notice}>Đang xử lý…</Text>}
        <View pointerEvents={busy ? "none" : "auto"} style={local.body}>
            {form ? <MaterialForm item={item} initial={form} state={state}
                done={data => { setItem(data); setForm(null); }}
                cancel={() => { setForm(null); setError(""); setFields({}); }} /> :
                item ? <>
                    <Text style={local.label}>{item.title}</Text>
                    <Text style={local.text}>{[item.subject, item.topic, item.level].filter(Boolean).join(" · ")}</Text>
                    <Text style={local.text}>{types[item.type]} · {access[item.access]}</Text>
                    {item.source === "OU" && <Text style={local.text}>Thông tin thư mục · {item.record_id} ·
                        {[item.author, item.year_as_listed, item.collection, item.subject_as_listed].filter(Boolean).join(" · ")}</Text>}
                    {!!(course || item.access === "OPEN") &&
                        <Button mode="outlined" onPress={() => authorized("discussion.read") ?
                            navigation.push("Discussion", { course, material: item }) : request("discussion.read")}>
                            {authorized("discussion.read") ? "Trao đổi học liệu" : "Xin quyền đọc trao đổi"}</Button>}
                    {!!item.description && <Text style={local.text}>{item.description}</Text>}
                    {item.has_cover ? <Button onPress={() => open(true)}>Xem bìa</Button> : <Text>Chưa có ảnh bìa</Text>}
                    {web && item.has_file && item.type === "VIDEO" && user.role === "STUDENT" &&
                        !authorized("study.write") && <Button onPress={() => request("study.write")}>Xin quyền ghi nhận học tập</Button>}
                    {video ? <Video url={path(item.id) + "content/"} course={course} /> :
                        (item.has_file || item.has_link) && <Button mode="outlined" onPress={() => open(false)}>
                            {item.has_file ? "Mở tệp" : "Mở trang nguồn"}</Button>}
                    {item.editable && !authorized("material.write") &&
                        <Button onPress={() => request("material.write")}>Xin quyền chỉnh sửa</Button>}
                    {item.editable && authorized("material.write") && <>
                        {item.source !== "OU" && <Button onPress={edit}>Sửa học liệu</Button>}
                        {confirm ? <>
                            <Text>Gỡ học liệu này khỏi danh sách và ngừng cho phép truy cập?</Text>
                            <Button textColor="#A01524" disabled={busy} onPress={() => run(async () => {
                                await libraryRequest(path(item.id), "delete");
                                back();
                            })}>Xác nhận gỡ</Button>
                            <Button onPress={() => setConfirm(false)}>Giữ lại</Button>
                        </> : <Button textColor="#A01524" onPress={() => setConfirm(true)}>Gỡ học liệu</Button>}
                    </>}
                    {user.role === "STUDENT" && <View style={local.entry}>
                        <Text accessibilityRole="header" style={local.label}>Học liệu liên quan</Text>
                        {related.loading ? <Text style={styles.notice}>Đang tải học liệu liên quan…</Text> :
                            related.error ? <>
                                <Text style={styles.error}>{related.error}</Text>
                                <Button mode="outlined" onPress={() => loadRelated(item.id, course)}>Thử tải lại</Button>
                            </> : !related.items.length ? <Text style={local.text}>Chưa có học liệu liên quan phù hợp.</Text> :
                                <Fade>{related.items.map(row => {
                                    const nextCourse = row.access === "OPEN"
                                        ? (row.courses.some(c => c.id === course) ? course : undefined)
                                        : (row.courses.find(c => c.id === course)?.id || row.courses[0]?.id);
                                    return <Pressable key={row.id} accessibilityRole="button" style={local.entry}
                                        onPress={() => navigation.push("Materials", { id: row.id, course: nextCourse })}>
                                        <Text numberOfLines={2} style={local.label}>{row.title}</Text>
                                        <Text numberOfLines={2} style={local.text}>
                                            {[types[row.type], row.subject, row.topic, row.level,
                                                row.has_cover ? "Có bìa" : "Chưa có bìa"].filter(Boolean).join(" · ")}
                                        </Text>
                                    </Pressable>;
                                })}</Fade>}
                    </View>}
                    <Button onPress={back}>Về danh sách</Button>
                </> : <>
                    {lecturer && <Button mode="outlined" onPress={() => { reset(); setMine(!mine); }}>
                        {mine ? "Khám phá học liệu" : "Học liệu của tôi"}</Button>}
                    {mine ? <Button mode="contained" buttonColor="#061454" disabled={busy}
                        onPress={() => authorized("material.write") ? edit() : request("material.write")}>
                        {authorized("material.write") ? "Thêm học liệu" : "Xin quyền quản lý"}</Button> : <>
                        <TextInput mode="outlined" accessibilityLabel="Tìm học liệu" label="Tìm học liệu"
                            value={filters.q || ""} onChangeText={q => { setChoice(null); filter({ q }); }} />
                        <View style={local.row}>
                            <Button onPress={showFilters}>{catalog ? "Thu gọn" : "Bộ lọc"}</Button>
                            <Button onPress={reset}>Xóa bộ lọc</Button>
                        </View>
                        {catalog && <>
                            <Choices label="Môn học" items={catalog.subjects} value={filters.subject_id} choose={subject} />
                            {filters.subject_id && <Choices label="Chủ đề" items={catalog.topics} value={filters.topic_id}
                                choose={topic_id => filter({ topic_id })} />}
                            <Choices label="Cấp độ" items={catalog.levels} value={filters.level_id}
                                choose={level_id => filter({ level_id })} />
                            <Choices label="Nguồn" items={[{ id: "OU", name: "Thư mục OU" }, { id: "DEMO", name: "Demo" }]}
                                value={filters.source} choose={source => filter({ source })} />
                            {catalog.next && <Button onPress={loadMore}>Tải thêm lớp</Button>}
                            {authorized("class.read") ? <Choices label="Lớp" items={catalog.courses} value={filters.course_id}
                                choose={course_id => { setChoice(null); filter({ course_id }); }} /> :
                                <Button onPress={() => request("class.read")}>Cấp quyền xem lớp</Button>}
                        </>}
                    </>}
                    {list.page?.results.map(row => <View key={row.id} style={local.entry}>
                        <Pressable accessibilityRole="button" onPress={() => {
                            if (row.access !== "OPEN" && !filters.course_id && row.courses.length && (!row.editable || !mine)) setChoice(row.id);
                            else detail(row.id, filters.course_id);
                        }}>
                            <Text style={local.label}>{row.title}</Text>
                            <Text style={local.text}>{[row.author, row.subject, row.topic, row.level, types[row.type],
                                row.has_cover ? "Có bìa" : "Chưa có bìa"].filter(Boolean).join(" · ")}</Text>
                        </Pressable>
                        {choice === row.id && <>
                            {row.courses.map(c => <Button key={c.id} onPress={() => detail(row.id, c.id)}>{c.title}</Button>)}
                        </>}
                    </View>)}
                    <Pager list={list} number={filters.page || 1} change={page => filter({ page })} />
                </>}
            <Button disabled={busy} onPress={() => navigation.goBack()}>{route.params?.course ? "Về lớp" : "Về hồ sơ"}</Button>
        </View>
    </AccountScreen>;
};

export default Materials;

