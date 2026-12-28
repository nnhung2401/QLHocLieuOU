import { useRef, useState } from "react";
import { Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import AccountScreen from "../components/AccountScreen";
import { local, Pager, useLibrary, useList } from "../components/Library";
import Chat from "../components/Chat";
import { authorized, libraryRequest } from "../configs/Auth";
import styles from "../styles/Styles";

const labels = { ROOM: "Tin nhắn", FORUM: "Diễn đàn", NOTE: "Ghi chú", COMMENT: "Bình luận", QUESTION: "Hỏi đáp" };

const Rooms = ({ url, open, lecturer, write, end }) => {
    const [page, change] = useState(1);
    const [group, setGroup] = useState(false);
    const [choose, setChoose] = useState(false);
    const [title, setTitle] = useState("");
    const [ids, setIds] = useState([]);
    const { run, busy, error } = useLibrary(end);
    const list = useList(url, { page, members: choose ? 1 : undefined }, true);
    const create = data => run(async () => open((await libraryRequest(url, "post", data)).data));
    const members = isGroup => {
        change(1);
        setChoose(true);
        setGroup(isGroup);
        setIds([]);
    };
    return <>
        {!!error && <Text style={styles.error}>{error}</Text>}
        {write && !choose && (lecturer ? <View style={local.row}>
            <Button onPress={() => members(false)}>Nhắn sinh viên</Button>
            <Button onPress={() => members(true)}>Tạo nhóm</Button>
        </View> : <Button disabled={busy} onPress={() => create({ kind: "DIRECT" })}>Nhắn giảng viên</Button>)}
        {choose && group && <>
            <Text>Chọn thành viên cố định. Khi đổi thành viên hãy lập nhóm mới.</Text>
            <TextInput label="Tên nhóm" accessibilityLabel="Tên nhóm" mode="outlined" value={title}
                maxLength={150} onChangeText={setTitle} />
        </>}
        {list.page?.results.map(r => choose ?
            <Button key={r.id} mode={ids.includes(r.id) ? "contained" : "outlined"} disabled={busy}
                onPress={() => group ? setIds(ids.includes(r.id) ? ids.filter(i => i !== r.id) : [...ids, r.id]) :
                    create({ kind: "DIRECT", enrollment_id: r.id })}>{r.name} · {r.id}</Button> :
            <Button key={r.id} mode="outlined" onPress={() => open(r)}>
                {r.kind === "GROUP" ? "Nhóm" : "Trực tiếp"} · {r.title}</Button>)}
        <Pager list={list} number={page} change={change} />
        {choose && group && <Button disabled={!title.trim() || !ids.length || busy} loading={busy}
            onPress={() => create({ kind: "GROUP", title, enrollment_ids: ids })}>Tạo nhóm đã chọn</Button>}
        {choose && <Button onPress={() => { setChoose(false); change(1); }}>Hủy chọn</Button>}
    </>;
};

const Posts = ({ kind, course, material, lecturer, write, end, parent, thread }) => {
    const [number, change] = useState(1);
    const [editing, edit] = useState(null);
    const [text, setText] = useState("");
    const [title, setTitle] = useState("");
    const [anchor, setAnchor] = useState("");
    const [share, setShare] = useState(null);
    const { run, busy, error } = useLibrary(end);
    const forum = kind === "FORUM";
    const question = kind === "QUESTION";
    const note = kind === "NOTE";
    const heading = forum && !parent;
    const url = forum ? "/classes/" + course + "/forum/" : "/materials/" + material.id + "/posts/";
    const path = id => (forum ? "/forum/" : "/posts/") + id + "/";
    const params = { page: number, parent_id: parent?.id };
    if (!forum) {
        params.course_id = course;
        if (!parent) params.kind = kind;
    }
    const list = useList(url, params, true);
    const current = list.page?.parent;
    const start = row => {
        edit(row);
        setText(row?.content || "");
        setTitle(row?.title || "");
        setAnchor(row?.anchor || "");
    };
    const update = (id, method, data) => run(async () => {
        await libraryRequest(id ? path(id) : url, method, data);
        if (method === "post" || editing) start(null);
        setShare(null);
        change(1);
        list.reload();
    });
    const save = () => {
        const data = { content: text };
        if (heading) data.title = title;
        if (anchor.trim() && anchor !== editing?.anchor) data.anchor = anchor;
        if (!editing) {
            if (parent) data.parent_id = parent.id;
            if (!forum) {
                data.kind = parent ? "ANSWER" : kind;
                if (course) data.course_id = course;
            }
        }
        update(editing?.id, editing ? "patch" : "post", data);
    };
    const canWrite = forum || kind === "COMMENT" || (parent ? lecturer && (!!course || material.editable) : !lecturer);
    const target = material?.type === "VIDEO" ? "Giây" : material?.has_link ? "Nhãn mục" : "Trang";
    return <>
        {parent && <>
            <Button onPress={() => thread(null)}>Về danh sách bài</Button>
            {current && <Text style={local.label}>{current.active ? current.title || current.content : "Đã thu hồi"}</Text>}
            {current?.active && current.title && <Text style={local.text}>{current.content}</Text>}
        </>}
        <Text style={styles.notice}>{note ? "Ghi chú mới chỉ mình bạn xem được." :
            course ? "Chỉ trong lớp này" : "Mọi người đăng nhập có quyền đọc học liệu đều xem được."}</Text>
        {!!error && <Text style={styles.error}>{error}</Text>}
        {write && (editing || canWrite && (!parent || current?.active)) && <>
            {heading && <TextInput label="Tiêu đề" accessibilityLabel="Tiêu đề" mode="outlined"
                editable={!busy} value={title} maxLength={180} onChangeText={setTitle} />}
            {(note || question && !parent) && <TextInput label={target} accessibilityLabel={target} mode="outlined"
                editable={!busy} value={anchor} maxLength={100} onChangeText={setAnchor} />}
            <TextInput label="Nội dung" accessibilityLabel="Nội dung" multiline mode="outlined"
                maxLength={4000} editable={!busy} value={text} onChangeText={setText} />
            <Button mode="contained" buttonColor="#061454" onPress={save} loading={busy}
                disabled={busy || !text.trim() || heading && !title.trim() || (note || question && !parent) && !anchor.trim()}>
                {editing ? "Lưu thay đổi" : parent ? "Gửi trả lời" : note ? "Lưu ghi chú" : "Đăng bài"}</Button>
            {editing && <Button onPress={() => start(null)}>Hủy sửa</Button>}
        </>}
        {list.page?.results.map(row => <View key={row.id} style={local.entry}>
            {row.active ? <>
                <Text style={local.label}>{row.author} · {row.role}</Text>
                <Text>{new Date(row.created_at).toLocaleString("vi-VN")}</Text>
                {!!row.title && <Text style={local.label}>{row.title}</Text>}
                {!!row.anchor && <Text>{target} {row.anchor}</Text>}
                {note && <Text>{row.visibility === "PRIVATE" ? "Riêng tư" : "Đã chia sẻ trong lớp"}</Text>}
                <Text style={local.text}>{row.content}</Text>
                {write && row.mine && !editing && <View style={local.row}>
                    <Button onPress={() => start(row)}>Sửa</Button>
                    <Button disabled={busy} onPress={() => update(row.id, "delete")}>Gỡ</Button>
                    {note && (row.visibility === "CLASS" ?
                        <Button onPress={() => update(row.id, "patch", { visibility: "PRIVATE" })}>Thu hồi chia sẻ</Button> :
                        (course || material.courses.length > 0) &&
                        <Button onPress={() => setShare(row.id)}>Chia sẻ</Button>)}
                </View>}
                {share === row.id && <>
                    <Text>Ghi chú sẽ thuộc lớp đã chọn, kể cả khi thu hồi chia sẻ.</Text>
                    {material.courses.filter(c => !course || course === c.id).map(c =>
                        <Button key={c.id} disabled={busy} onPress={() => update(row.id, "patch",
                            course ? { visibility: "CLASS" } : { visibility: "CLASS", course_id: c.id })}>
                            Xác nhận chia sẻ · {c.title}</Button>)}
                    <Button onPress={() => setShare(null)}>Hủy</Button>
                </>}
            </> : <Text>Đã thu hồi</Text>}
            {!parent && (forum || question) && <Button onPress={() => thread({ id: row.id })}>Xem phản hồi</Button>}
        </View>)}
        <Pager list={list} number={number} change={change} />
    </>;
};

const Discussion = ({ user, route, navigation, end, login }) => {
    const { course, material, title } = route.params;
    const kinds = material ? ["NOTE", "COMMENT", "QUESTION"] : ["ROOM", "FORUM"];
    const [kind, setKind] = useState(kinds.includes(route.params.kind) ? route.params.kind : kinds[0]);
    const drafts = useRef({});
    const [room, open] = useState(null);
    const [parent, thread] = useState(null);
    const request = () => login("discussion.write", { course, material: material?.id, kind });
    const props = { lecturer: user.role === "LECTURER", write: authorized("discussion.write"), end };
    return <AccountScreen widePanel>
        <View style={local.body}>
            <Text accessibilityRole="header" style={local.heading}>{title || material.title}</Text>
            {material && course && <Text>{material.courses.find(c => c.id === course)?.title}</Text>}
            {room ? <>
                <Button onPress={() => open(null)}>Về danh sách phòng</Button>
                <Chat drafts={drafts.current} room={room} end={end} login={request} />
            </> : <>
                <View style={local.row}>
                    {kinds.map(k => <Button key={k} mode={kind === k ? "contained" : "outlined"} buttonColor={kind === k ? "#061454" : undefined}
                        onPress={() => { setKind(k); thread(null); }}>{labels[k]}</Button>)}
                </View>
                {!props.write && <Button onPress={request}>Xin quyền viết trao đổi</Button>}
                {kind === "ROOM" ? <Rooms {...props} url={"/classes/" + course + "/conversations/"} open={open} /> :
                    <Posts {...props} key={kind + (parent?.id || "")} kind={kind} parent={parent} thread={thread}
                        material={material} course={course} />}
            </>}
            <Button onPress={() => navigation.goBack()}>Quay lại</Button>
        </View>
    </AccountScreen>;
};

export default Discussion;
