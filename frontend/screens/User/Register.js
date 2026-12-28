import { useRef, useState } from "react";
import { Text, View } from "react-native";
import { Button, HelperText, TextInput } from "react-native-paper";
import AvatarPicker, { avatarFile } from "../../components/AvatarPicker";
import Apis, { connected, endpoints } from "../../configs/Apis";
import styles from "../../styles/Styles";
import PasswordRules, { passwordRules } from "../../components/PasswordRules";
import AccountScreen from "../../components/AccountScreen";

const info = [
    { field: "last_name", label: "Họ" },
    { field: "first_name", label: "Tên" },
    { field: "email", label: "Email", keyboardType: "email-address" },
    { field: "username", label: "Tên đăng nhập *" },
    { field: "password", label: "Mật khẩu *", secureTextEntry: true },
    { field: "confirm", label: "Xác nhận mật khẩu *", secureTextEntry: true }
];

const Register = ({ navigation }) => {
    const [user, setUser] = useState({});
    const [avatar, setAvatar] = useState(null);
    const [errors, setErrors] = useState({});
    const [loading, setLoading] = useState(false);
    const sending = useRef(false);
    const [imageError, setImageError] = useState(null);
    const scroll = useRef(null);
    const inputs = useRef({});
    const [visible, setVisible] = useState({});

    const rules = passwordRules(user.password, user.username);

    const changeImage = (image, error = null) => {
        if (sending.current) return;
        setAvatar(image);
        setImageError(error);
    };

    const register = async () => {
        if (!connected || sending.current) return;

        const data = {};
        for (const { field } of info) {
            const value = field === "password" || field === "confirm" ? user[field] : user[field]?.trim();
            if (value) data[field] = value;
        }

        const invalid = {};
        if (!data.username) invalid.username = "Vui lòng nhập tên đăng nhập.";
        else if (data.username.length > 150 || /\s/.test(data.username))
            invalid.username = "Tên đăng nhập tối đa 150 ký tự và không có khoảng trắng.";
        if (!data.password?.trim()) invalid.password = "Vui lòng nhập mật khẩu.";
        else if (rules.some(([, ok]) => !ok)) invalid.password = "Hãy kiểm tra các điều kiện mật khẩu.";
        if (!user.confirm || user.confirm !== user.password)
            invalid.confirm = "Xác nhận mật khẩu phải khớp với mật khẩu.";
        if (data.email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(data.email))
            invalid.email = "Địa chỉ email không hợp lệ.";
        setErrors(invalid);
        if (imageError) {
            scroll.current?.scrollTo({ y: 0 });
            return;
        }
        const firstError = info.find(i => invalid[i.field]);
        if (firstError) {
            inputs.current[firstError.field]?.focus();
            return;
        }

        sending.current = true;
        setLoading(true);
        try {
            let body = data;
            if (avatar) {
                body = new FormData();
                for (const field in data) body.append(field, data[field]);
                body.append("avatar", avatarFile(avatar));
            }

            const response = await Apis.post(endpoints.register, body);
            if (!navigation.isFocused()) return;
            if (response.status === 201 && response.data?.id && response.data.username === data.username)
                navigation.popTo("Login", { registered: true, common: response.headers["x-password-warning"] === "common" });
            else
                setErrors({ message: "Chưa xác nhận được kết quả đăng ký." });
        } catch (error) {
            if (!navigation.isFocused()) return;
            const status = error.response?.status;
            const result = error.response?.data;
            if (status === 400) {
                const messages = {};
                for (const key of [...info.map(i => i.field), "avatar", "detail", "non_field_errors"]) {
                    const value = Array.isArray(result?.[key]) ? result[key][0] : result?.[key];
                    if (typeof value === "string" && value)
                        messages[key === "detail" || key === "non_field_errors" ? "message" : key] = value;
                }
                if (messages.avatar) {
                    setImageError(messages.avatar);
                    scroll.current?.scrollTo({ y: 0 });
                } else {
                    const first = info.find(i => messages[i.field]);
                    if (first) requestAnimationFrame(() => inputs.current[first.field]?.focus());
                }
                setErrors(Object.keys(messages).length ? messages : { message: "Thông tin đăng ký không hợp lệ." });
            } else if (status === 415)
                setErrors({ message: "Định dạng dữ liệu không được hỗ trợ." });
            else if (status === 429)
                setErrors({ message: "Quá nhiều yêu cầu. Vui lòng thử lại sau." });
            else if (status === 503)
                setErrors({ message: avatar ? "Chưa thể tải ảnh. Vui lòng thử lại." : "Dịch vụ tạm thời không khả dụng." });
            else
                setErrors({ message: "Chưa xác nhận được kết quả đăng ký. Vui lòng kiểm tra lại trước khi gửi." });
        } finally {
            sending.current = false;
            setLoading(false);
        }
    };

    if (!connected) return (
        <AccountScreen>
            <Text style={styles.heading}>Đăng ký sinh viên</Text>
            <Text style={styles.notice}>Cần kết nối an toàn để đăng ký.</Text>
            <Button onPress={() => navigation.goBack()}>Quay lại</Button>
        </AccountScreen>
    );

    return (
        <AccountScreen scroll={scroll}>
            <Text accessibilityRole="header" aria-level={2} style={styles.heading}>Đăng ký sinh viên</Text>
            <AvatarPicker image={avatar} change={changeImage} error={imageError} disabled={loading} setLoading={setLoading} />
            <View style={styles.fields}>
                {info.map(({ field, label, ...props }) => (
                    <View key={field} style={field.endsWith("_name") ? styles.nameField : styles.field}>
                        <TextInput ref={input => { inputs.current[field] = input; }} {...props} mode="outlined" label={label} accessibilityLabel={label}
                            activeOutlineColor="#061454" style={styles.input} disabled={loading}
                            autoComplete={props.secureTextEntry ? "new-password" : field === "username" ? "username" : undefined}
                            secureTextEntry={props.secureTextEntry && !visible[field]}
                            right={props.secureTextEntry && <TextInput.Affix text={visible[field] ? "Ẩn" : "Hiện"}
                                onPress={() => setVisible({ ...visible, [field]: !visible[field] })} />}
                            maxLength={field.endsWith("_name") ? 150 : undefined}
                            autoCapitalize="none" autoCorrect={false} value={user[field] || ""}
                            error={!!errors[field]} onChangeText={text => {
                                setUser({ ...user, [field]: text });
                                setErrors({ ...errors, [field]: null, message: null });
                            }}
                            onSubmitEditing={field === "confirm" ? register : undefined} />
                        {field === "password" && <PasswordRules rules={rules} />}
                        {errors[field] && <HelperText type="error">{errors[field]}</HelperText>}
                    </View>
                ))}
            </View>
            {errors.message && <Text accessibilityRole="alert" style={styles.error}>{errors.message}</Text>}
            <Button mode="contained" buttonColor="#061454" textColor="#FFFFFF" style={styles.action} labelStyle={styles.label}
                disabled={loading} loading={loading} onPress={register}>Đăng ký</Button>
            <Button textColor="#061454" style={styles.action} onPress={() => navigation.goBack()}>
                Đã có tài khoản? Đăng nhập
            </Button>
        </AccountScreen>
    );
};

export default Register;
