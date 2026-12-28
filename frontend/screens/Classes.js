import { useEffect, useRef, useState } from "react";
import { Linking, Pressable, Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import AccountScreen from "../components/AccountScreen";
import { Choices, formFile, local, Pager, pickFile, useLibrary, useList } from "../components/Library";
import { Fade } from "../components/Progress";
import { endpoints, paymentUrl, web } from "../configs/Apis";
import { authorized, libraryRequest, openPrivate } from "../configs/Auth";
import styles from "../styles/Styles";

const SANDBOX_VNPAY = "https://sandbox.vnpaytest.vn/paymentv2/vpcpay.html";
const canPay = item => item.payment_available && paymentUrl === SANDBOX_VNPAY;
const path = id => endpoints.classes + id + "/";
const price = fee => Number(fee) ? Number(fee).toLocaleString("vi-VN") + " VNĐ" : "Miễn phí";
const status = row => !row.active ? "Đã ngừng" : row.status === "PENDING" ? "Chờ thanh toán" :
    row.status === "ACTIVE" ? "Đã tham gia" : "";

const Classes = ({ user, route: screen, navigation, login, end, message }) => {
    const lecturer = user.role === "LECTURER";
    const quizScope = lecturer ? "quiz.read" : "quiz.attempt";
    const [mine, setMine] = useState(lecturer || authorized("payment.read"));
    const [number, setNumber] = useState(1);
    const [item, setItem] = useState(null);
    const [draft, setDraft] = useState(null);
    const [subjects, setSubjects] = useState([]);
    const [route, setRoute] = useState(null);
    const [search, setSearch] = useState("");
    const [page, setPage] = useState(1);
    const [confirm, setConfirm] = useState("");
    const [order, setOrder] = useState(null);
    const [checking, check] = useState(false);
    const [notice, setNotice] = useState("");
    const tag = useRef();
    const { fields, setFields, busy, scroll, error, run, setError } = useLibrary(end);
    const list = useList(endpoints.classes, { page: number, mine: mine ? 1 : 0 }, !item && !draft);
    const documents = useList(endpoints.materials, { q: search, page, subject_id: item?.subject_id }, !!route);

    const request = scope => login(scope, { course: item?.id, mine, number });
    const detail = async (id, target) => {
        const response = await libraryRequest(path(id));
        const payment = response.data.payment_id;
        setOrder(payment ? (await libraryRequest("/payments/" + payment + "/")).data : null);
        check(false);
        tag.current = response.headers.etag;
        setItem(response.data);
        setRoute(null);
        setConfirm("");
        setDraft(null);
        const row = response.data;
        if (!target || !row.active || !(row.editable || row.status === "ACTIVE")) return;
        const params = { course: id, title: row.title };
        if (target.scope.startsWith("discussion."))
            navigation.push("Discussion", { ...params, kind: target.kind });
        else if (target.scope.startsWith("quiz."))
            navigation.push("Quizzes", { ...params, subject: row.subject_id });
        else if (row.editable && ["progress.read", "feedback.write"].includes(target.scope))
            navigation.push("Dashboard", { ...params, enrollment: target.enrollment });
    };
    useEffect(() => {
        const target = screen.params;
        if (!target?.course || !authorized(target.scope)) return;
        setMine(target.mine ?? lecturer);
        setNumber(target.number || 1);
        run(() => detail(target.course, target));
    }, [screen.params]);

    const pay = () => run(async () => {
        setConfirm("");
        setNotice("");
        check(true);
        const { data } = await libraryRequest("/enrollments/" + item.enrollment_id + "/payments/", "post", {});
        if (!data.url || data.needs_review) return detail(item.id);
        if (!paymentUrl || !data.url.startsWith(paymentUrl + "?"))
            throw new Error("Địa chỉ thanh toán không hợp lệ.");
        if (web) window.location.assign(data.url);
        else await Linking.openURL(data.url);
    });
    const edit = () => run(async () => {
        if (!authorized("class.write")) return request("class.write");
        setSubjects((await libraryRequest(endpoints.subjects)).data);
        setDraft(item || { title: "", description: "", fee: "0" });
        setNotice("");
    });
    const save = () => run(async () => {
        if (!draft.title.trim()) return setFields({ title: "Nhập tên lớp." });
        if (!draft.subject_id) return setFields({ subject_id: "Chọn môn học." });
        if (!/^\d{1,12}$/.test(draft.fee)) return setFields({ fee: "Nhập số nguyên không âm, tối đa 12 chữ số." });
        const data = new FormData();
        for (const key of ["title", "description", "fee", "subject_id"]) data.append(key, String(draft[key]).trim());
        if (draft.cover) data.append("cover", formFile(draft.cover));
        const result = draft.id ? await libraryRequest(path(draft.id), "patch", data) :
            await libraryRequest(endpoints.classes, "post", data);
        setDraft(null);
        setItem(result.data);
        await detail(result.data.id);
        setNotice("Đã lưu lớp học.");
    });
    const perform = () => run(async () => {
        if (confirm === "enroll") {
            const result = await libraryRequest(path(item.id) + "enroll/", "post", {});
            setNotice(result.data.status === "ACTIVE" ? "Ghi danh thành công." : "Đã ghi danh, chờ thanh toán.");
        } else if (confirm === "toggle") {
            await libraryRequest(path(item.id), "patch", { active: !item.active });
        }
        await detail(item.id);
    });
    const move = (index, step) => {
        const next = route.slice();
        next.splice(index + step, 0, next.splice(index, 1)[0]);
        setRoute(next);
    };
    const publish = () => run(async () => {
        const items = route.map(({ material_id, required }) => ({ material_id, required }));
        const response = await libraryRequest(path(item.id) + "materials/", "put", items, null, { tag: tag.current });
        tag.current = response.headers.etag;
        setItem({ ...item, materials: route });
        setRoute(null);
        setNotice("Đã lưu lộ trình.");
    });

    return <AccountScreen scroll={scroll} widePanel>
        <Text accessibilityRole="header" style={local.heading}>
            {draft ? item ? "Sửa lớp" : "Tạo lớp" : route ? "Sắp xếp lộ trình" : item ? item.title :
                lecturer ? "Lớp phụ trách" : mine ? "Lớp của tôi" : "Lớp học trực tuyến"}
        </Text>
        {!!(error || message) && <Text accessibilityRole="alert" style={styles.error}>{error || message}</Text>}
        {!!notice && !error && <Text style={styles.notice}>{notice}</Text>}
        {busy && <Text style={styles.notice}>Đang xử lý…</Text>}
        <View style={local.body} pointerEvents={busy ? "none" : "auto"}>
            {draft ? <>
                {Object.entries({ title: "Tên lớp", description: "Mô tả", fee: "Học phí (VNĐ)" }).map(([key, label]) =>
                    <View key={key}>
                        <TextInput label={label} accessibilityLabel={label} value={draft[key]} mode="outlined"
                            maxLength={key === "title" ? 250 : key === "fee" ? 12 : 10000}
                            multiline={key === "description"} keyboardType={key === "fee" ? "numeric" : "default"}
                            onChangeText={text => setDraft({ ...draft, [key]: text })} />
                        {!!fields[key] && <Text style={styles.error}>{fields[key]}</Text>}
                    </View>)}
                <Choices label="Môn học" items={subjects} value={draft.subject_id} error={fields.subject_id}
                    choose={subject_id => setDraft({ ...draft, subject_id })} />
                <Button onPress={() => run(async () => {
                    const cover = await pickFile(true, text => setFields({ cover: text }));
                    if (cover) setDraft({ ...draft, cover });
                })}>Chọn bìa lớp</Button>
                {!!fields.cover && <Text style={styles.error}>{fields.cover}</Text>}
                {draft.cover && <Text>{draft.cover.name}</Text>}
                <Button mode="contained" buttonColor="#061454" disabled={busy} onPress={save}>Lưu lớp</Button>
                <Button onPress={() => { setDraft(null); setError(""); }}>Hủy</Button>
            </> : route ? <>
                {route.length === 0 && <Text>Lộ trình đang trống.</Text>}
                {route.map((row, i) => <View key={row.material_id} style={local.entry}>
                    <Text style={local.label}>{i + 1}. {row.title}</Text>
                    <View style={local.row}>
                        <Button disabled={!i} onPress={() => move(i, -1)}>Lên</Button>
                        <Button disabled={i === route.length - 1} onPress={() => move(i, 1)}>Xuống</Button>
                        <Button disabled={row.source === "OU"} onPress={() => setRoute(route.map(r =>
                            r === row ? { ...r, required: !r.required } : r))}>{row.required ? "Bắt buộc" : "Tùy chọn"}</Button>
                        <Button textColor="#A01524" onPress={() => setRoute(route.filter(r => r !== row))}>Tháo</Button>
                    </View>
                </View>)}
                <Button mode="contained" buttonColor="#061454" disabled={busy} onPress={publish}>Lưu lộ trình</Button>
                <Button onPress={() => setConfirm("reload")}>Tải lại lộ trình</Button>
                <TextInput label="Tìm học liệu cùng môn" value={search} onChangeText={text => { setSearch(text); setPage(1); }} />
                {documents.page?.results.filter(doc => (doc.editable || doc.access === "OPEN") &&
                    !route.some(row => row.material_id === doc.id)).map(doc =>
                    <Pressable accessibilityRole="button" key={doc.id} style={local.entry}
                        onPress={() => setRoute([...route, { material_id: doc.id, title: doc.title,
                            source: doc.source, required: doc.source !== "OU" }])}>
                        <Text style={local.label}>Thêm · {doc.title}</Text>
                    </Pressable>)}
                <Pager list={documents} number={page} change={setPage} />
            </> : item ? <>
                <Text style={local.text}>{item.subject} · {item.teacher}</Text>
                <Text style={local.label}>{price(item.fee)} {status(item)}</Text>
                {!!item.description && <Text style={local.text}>{item.description}</Text>}
                {item.has_cover ? <Button onPress={() => run(() => openPrivate(path(item.id) + "cover/", null,
                    new AbortController().signal))}>Xem bìa lớp</Button> : <Text>Chưa có ảnh bìa</Text>}
                {item.editable ? authorized("class.write") ? <>
                    <Button onPress={edit}>Sửa lớp</Button>
                    <Button mode="outlined" onPress={() => {
                        setNotice(""); setRoute(item.materials); setSearch(""); setPage(1);
                    }}>Quản lý lộ trình</Button>
                    <Button textColor="#A01524" onPress={() => setConfirm("toggle")}>
                        {item.active ? "Ngừng lớp" : "Mở lại lớp"}</Button>
                </> : <Button onPress={() => request("class.write")}>Xin quyền quản lý lớp</Button> :
                    !item.status && <Button mode="contained" buttonColor="#061454" onPress={() =>
                        authorized("class.enroll") ? setConfirm("enroll") : request("class.enroll")}>
                        {authorized("class.enroll") ? "Ghi danh" : "Xin quyền ghi danh"}</Button>}
                {!!item.status && Number(item.fee) > 0 && !item.editable && <>
                    <Text style={local.label}>Thanh toán thử nghiệm – Không sử dụng tiền thật</Text>
                    {order && <Fade key={order.id + order.status + order.needs_review}>
                        <Text style={local.text}>Mã đơn · {order.order_ref}</Text>
                        <Text style={local.label} accessibilityLiveRegion="polite">
                            {order.needs_review || order.expired ? "Cần đối soát. Không thanh toán lại. Hãy kiểm tra lại trạng thái." :
                                order.status === "SUCCESS" ? "Thanh toán thành công" :
                                order.status === "CANCELLED" ? "Đã hủy giao dịch" :
                                order.status === "FAILED" ? "Thanh toán thất bại" : "Đang xác minh giao dịch"}
                        </Text>
                        <Text style={local.text}>Tổng thanh toán · {price(order.amount)}</Text>
                    </Fade>}
                    {checking && <Text accessibilityLiveRegion="polite">{busy ? "Đang chuyển đến VNPAY…" :
                        "Chưa xác nhận được kết quả. Vui lòng kiểm tra lại."}</Text>}
                    <Button mode="outlined" disabled={busy} onPress={() => authorized("payment.read") ?
                        run(() => detail(item.id)) : request("payment.read")}>
                        {authorized("payment.read") ? "Kiểm tra lại" : "Tra cứu thanh toán"}</Button>
                    {item.status === "PENDING" && !canPay(item) &&
                        <Text>Thanh toán thử nghiệm hiện chưa mở. Ghi danh vẫn đang chờ.</Text>}
                    {item.status === "PENDING" && canPay(item) && !checking && !order?.expired && !order?.needs_review &&
                        order?.status !== "SUCCESS" && (confirm === "pay" ? <>
                            <Text style={local.label}>Xác nhận học phí · {item.title}</Text>
                            <Text>Phương thức · VNPAY</Text>
                            <Text>Tổng thanh toán · {price(order?.status === "PENDING" ? order.amount : item.fee)}</Text>
                            <Button mode="contained" buttonColor="#061454" disabled={busy} onPress={pay}>Tiếp tục đến VNPAY</Button>
                            <Button disabled={busy} onPress={() => setConfirm("")}>Quay lại</Button>
                        </> : <Button mode="contained" buttonColor="#061454" disabled={busy}
                            onPress={() => authorized("payment.write") ? setConfirm("pay") : request("payment.write")}>
                            {!authorized("payment.write") ? "Xin quyền thanh toán" :
                                order?.status === "PENDING" ? "Tiếp tục đơn đang chờ" : "Thanh toán học phí"}</Button>)}
                </>}
                {item.active && (item.editable || item.status === "ACTIVE") &&
                    <Button mode="outlined" onPress={() => authorized("discussion.read") ?
                        navigation.push("Discussion", { course: item.id, title: item.title }) : request("discussion.read")}>
                        {authorized("discussion.read") ? "Trao đổi trong lớp" : "Xin quyền đọc trao đổi"}</Button>}
                {item.active && (item.editable || item.status === "ACTIVE") &&
                    <Button mode="outlined" onPress={() => authorized(quizScope) ?
                        navigation.push("Quizzes", { course: item.id, subject: item.subject_id, title: item.title }) :
                        request(quizScope)}>{authorized(quizScope) ? "Bài kiểm tra" : "Xin quyền kiểm tra"}</Button>}
                {item.active && item.editable && <Button mode="outlined" onPress={() => authorized("progress.read") ?
                    navigation.push("Dashboard", { course: item.id, title: item.title }) : request("progress.read")}>
                    {authorized("progress.read") ? "Tiến độ sinh viên" : "Xin quyền xem tiến độ"}</Button>}
                {item.active && item.materials?.map((row, index) =>
                    <Pressable key={row.material_id} style={local.entry} accessibilityRole="button"
                        onPress={() => navigation.push("Materials", { id: row.material_id, course: item.id })}>
                        <Text style={local.label}>{index + 1}. {row.title}</Text>
                        <Text>{row.required ? "Bắt buộc" : "Tùy chọn"}</Text>
                    </Pressable>)}
                <Button onPress={() => { setItem(null); setError(""); setNotice(""); setConfirm(""); }}>Về danh sách lớp</Button>
            </> : <>
                {lecturer ? <Button mode="contained" buttonColor="#061454" disabled={busy} onPress={edit}>
                    {authorized("class.write") ? "Tạo lớp" : "Xin quyền quản lý lớp"}</Button> :
                    <Button mode="outlined" onPress={() => { setNumber(1); setMine(!mine); }}>
                        {mine ? "Tất cả lớp" : "Lớp của tôi"}</Button>}
                {list.page?.results.map(row => <Pressable key={row.id} accessibilityRole="button" style={local.entry}
                    onPress={() => run(() => detail(row.id))}>
                    <Text style={local.label}>{row.title}</Text>
                    <Text style={local.text}>{row.subject} · {row.teacher} · {price(row.fee)} {status(row)}</Text>
                </Pressable>)}
                <Pager list={list} number={number} change={setNumber} />
            </>}
            {!!confirm && confirm !== "pay" && <>
                <Text>{confirm === "reload" ? "Tải lại sẽ bỏ các thay đổi chưa lưu. Tiếp tục?" :
                    confirm === "enroll" ? "Xác nhận ghi danh lớp " + item.title + " · " + price(item.fee) + "?" :
                        "Xác nhận thay đổi trạng thái lớp?"}</Text>
                <Button mode="contained" buttonColor="#061454" disabled={busy} onPress={perform}>Xác nhận</Button>
                <Button onPress={() => setConfirm("")}>Hủy</Button>
            </>}
            <Button disabled={busy} onPress={() => navigation.goBack()}>Về hồ sơ</Button>
        </View>
    </AccountScreen>;
};

export default Classes;

