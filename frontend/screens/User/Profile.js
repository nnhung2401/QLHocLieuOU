import { useEffect, useRef, useState } from "react";
import { Image, Text, View } from "react-native";
import { Button, TextInput } from "react-native-paper";
import AccountScreen from "../../components/AccountScreen";
import AvatarPicker, { avatarFile } from "../../components/AvatarPicker";
import { authorized, readProfile, saveChanges } from "../../configs/Auth";
import styles from "../../styles/Styles";

const fields = [{ key: "last_name", label: "Họ" }, { key: "first_name", label: "Tên" }];

const Profile = ({ navigation, user, update, login, end, permission, clear, message, busy }) => {
    const [draft, setDraft] = useState(null);
    const [image, setImage] = useState(null);
    const [imageError, setImageError] = useState(null);
    const [failedImage, setFailedImage] = useState(null);
    const [error, setError] = useState("");
    const [saved, setSaved] = useState(false);
    const [loading, setLoading] = useState(false);
    const sending = useRef(false);

    const changeImage = (value, warning = null) => {
        if (sending.current) return;
        setImage(value);
        setImageError(warning);
    };

    const open = scope => {
        setError("");
        setSaved(false);
        if (!authorized(scope)) return login(scope);
        if (scope.startsWith("study.") || scope.startsWith("plan.") || scope.startsWith("notification.")) navigation.navigate("Dashboard");
        else if (scope.startsWith("payment.") || scope === "progress.read" || scope === "feedback.write" || scope.startsWith("quiz.") || scope.startsWith("class.") || scope.startsWith("discussion.")) navigation.navigate("Classes");
        else if (scope.startsWith("material.")) navigation.navigate("Materials");
        else if (scope === "password.change") navigation.navigate("ChangePassword");
        else {
            changeImage(null);
            setDraft(user);
        }
    };

    useEffect(() => {
        if (permission) {
            clear();
            const { scope, target } = permission;
            if (!target || !authorized(scope)) open(scope);
            else if (target.material || target.filters)
                navigation.navigate("Materials", { ...target, id: target.material, scope });
            else if (target.dashboard || scope === "study.write" || scope.startsWith("plan.") || scope.startsWith("notification."))
                navigation.navigate("Dashboard", { enrollment: target.enrollment });
            else navigation.navigate("Classes", { ...target, scope });
        }
    }, [permission]);

    const save = async () => {
        if (sending.current || imageError) return;
        const changes = {};
        for (const { key, label } of fields) {
            const value = draft[key].trim();
            if (value === user[key]) continue;
            if (!value) return setError(label + " không được để trống.");
            changes[key] = value;
        }
        if (!image && !Object.keys(changes).length) return setError("Chưa có thay đổi.");
        let body = changes;
        if (image) {
            body = new FormData();
            for (const key in changes) body.append(key, changes[key]);
            body.append("avatar", avatarFile(image));
        }
        if (!authorized("profile.edit")) return setError("Quyền đã hết hạn. Hãy hủy và mở lại trình sửa.");
        sending.current = true;
        setLoading(true);
        setError("");
        try {
            await saveChanges("profile.edit", body);
            setDraft(null);
            setImage(null);
            setSaved(true);
            try {
                const profile = await readProfile();
                if (profile) update(profile);
            } catch {
                setError("Chưa tải lại được hồ sơ. Vui lòng mở lại trang.");
            }
        } catch (e) {
            const status = e.response?.status;
            if (status === 401) return end();
            if (status === 403) return setError("Bạn không có quyền thực hiện thao tác này.");
            if (status === 400) setError(e.response.data?.avatar?.[0] || "Vui lòng kiểm tra họ, tên và định dạng ảnh.");
            else if (status === 503 && image) setError("Chưa thể tải ảnh lên. Vui lòng thử lại.");
            else setError("Chưa xác nhận được kết quả. Hãy kiểm tra hồ sơ trước khi gửi lại.");
        } finally {
            sending.current = false;
            setLoading(false);
        }
    };

    return (
        <AccountScreen>
            <Text accessibilityRole="header" aria-level={2} style={styles.heading}>Hồ sơ cá nhân</Text>
            {!image && user.avatar?.startsWith("https://") && failedImage !== user.avatar ?
                <Image source={{ uri: user.avatar }} onError={() => setFailedImage(user.avatar)}
                    accessibilityLabel="Ảnh đại diện" style={[styles.avatar, styles.portrait]} /> :
                !image && <Text style={styles.initial}>{user.username[0].toUpperCase()}</Text>}
            <Text style={styles.identity}>{user.username}</Text>
            <Text style={styles.notice}>{user.role === "STUDENT" ? "Sinh viên" : "Giảng viên"}</Text>
            <Text style={styles.notice}>{user.email || "Chưa có email"}</Text>
            {draft ? <>
                <AvatarPicker image={image} error={imageError} change={changeImage} disabled={loading} setLoading={setLoading} />
                <View style={styles.fields}>
                    {fields.map(({ key, label }) => (
                        <TextInput key={key} mode="outlined" label={label} accessibilityLabel={label}
                            style={[styles.input, styles.nameField]} activeOutlineColor="#061454"
                            value={draft[key]} maxLength={150} disabled={loading}
                            onChangeText={value => setDraft({ ...draft, [key]: value })} />
                    ))}
                </View>
            </> : <Text style={styles.identity}>{[user.last_name, user.first_name].join(" ").trim() || "Chưa có họ tên"}</Text>}
            {saved && <Text accessibilityRole="alert" style={styles.success}>Đã lưu hồ sơ.</Text>}
            {!!(error || message) && <Text accessibilityRole="alert" style={styles.error}>{error || message}</Text>}
            <Button mode="contained" buttonColor="#061454" style={styles.action} labelStyle={styles.label}
                disabled={busy || loading} loading={busy || loading}
                onPress={draft ? save : () => open("profile.edit")}>{draft ? "Lưu thay đổi" : "Sửa hồ sơ"}</Button>
            {draft ? <Button disabled={loading} onPress={() => {
                changeImage(null);
                setDraft(null);
                setError("");
            }}>Hủy</Button> : <>
                <Button mode="outlined" textColor="#061454" disabled={busy || loading} style={styles.action}
                    onPress={() => open("material.read")}>Học liệu</Button>
                <Button mode="outlined" textColor="#061454" disabled={busy || loading} style={styles.action}
                    onPress={() => open("class.read")}>Lớp học</Button>
                {user.role === "STUDENT" && <Button mode="outlined" textColor="#061454" disabled={busy || loading}
                    style={styles.action} onPress={() => open("study.read")}>Tiến độ của tôi</Button>}
                <Button textColor="#061454" disabled={busy || loading} style={styles.action}
                    onPress={() => open("password.change")}>Đổi mật khẩu</Button>
                <Button textColor="#A01524" disabled={busy || loading} onPress={() => end(true)}>Đăng xuất</Button>
            </>}
        </AccountScreen>
    );
};

export default Profile;
