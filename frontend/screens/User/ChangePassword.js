import { useRef, useState } from "react";
import { Text } from "react-native";
import { Button, TextInput } from "react-native-paper";
import PasswordRules, { passwordRules } from "../../components/PasswordRules";
import AccountScreen from "../../components/AccountScreen";
import { authorized, saveChanges } from "../../configs/Auth";
import styles from "../../styles/Styles";

const fields = [
    { key: "old_password", label: "Mật khẩu hiện tại" },
    { key: "new_password", label: "Mật khẩu mới" },
    { key: "confirm", label: "Xác nhận mật khẩu mới" }
];

const ChangePassword = ({ navigation, end, user }) => {
    const [values, setValues] = useState({});
    const [error, setError] = useState("");
    const [loading, setLoading] = useState(false);
    const sending = useRef(false);
    const inputs = useRef({});
    const [visible, setVisible] = useState({});

    const rules = passwordRules(values.new_password, user.username);

    const submit = async () => {
        if (sending.current) return;
        const { old_password, new_password, confirm } = values;
        for (const { key, label } of fields) {
            if (!values[key]?.trim()) {
                inputs.current[key].focus();
                return setError(label + " không được để trống.");
            }
        }
        if (rules.some(([, ok]) => !ok)) return setError("Hãy kiểm tra các điều kiện mật khẩu.");
        if (new_password !== confirm) return setError("Xác nhận mật khẩu chưa khớp.");
        if (old_password === new_password) return setError("Vui lòng chọn mật khẩu khác mật khẩu hiện tại.");
        if (!authorized("password.change")) return setError("Quyền đã hết hạn. Hãy quay lại hồ sơ.");
        sending.current = true;
        setLoading(true);
        setError("");
        try {
            const common = await saveChanges("password.change", { old_password, new_password, confirm });
            await end(false, common ? "common" : true);
        } catch (e) {
            const status = e.response?.status;
            if (status === 401) return end();
            if (status === 403) return setError("Bạn không có quyền thực hiện thao tác này.");
            if (status === 400) setError("Kiểm tra mật khẩu hiện tại và chọn mật khẩu mới đủ mạnh.");
            else if (status === 429) setError("Quá nhiều yêu cầu. Vui lòng thử lại sau.");
            else await end(false, "unknown");
        } finally {
            sending.current = false;
            setLoading(false);
        }
    };

    return (
        <AccountScreen>
            <Text accessibilityRole="header" aria-level={2} style={styles.heading}>Đổi mật khẩu</Text>
            {fields.map(({ key, label }) => (
                <TextInput key={key} ref={input => { inputs.current[key] = input; }}
                    mode="outlined" label={label} accessibilityLabel={label} activeOutlineColor="#061454"
                    style={styles.input} secureTextEntry={!visible[key]}
                    autoComplete={key === "old_password" ? "current-password" : "new-password"}
                    right={<TextInput.Affix text={visible[key] ? "Ẩn" : "Hiện"}
                        onPress={() => setVisible({ ...visible, [key]: !visible[key] })} />}
                    autoCapitalize="none" autoCorrect={false}
                    value={values[key] || ""} disabled={loading}
                    onChangeText={text => setValues({ ...values, [key]: text })}
                    onSubmitEditing={key === "confirm" ? submit : undefined} />
            ))}
            <PasswordRules rules={rules} />
            {!!error && <Text accessibilityRole="alert" style={styles.error}>{error}</Text>}
            <Button mode="contained" buttonColor="#061454" style={styles.action} labelStyle={styles.label}
                loading={loading} disabled={loading} onPress={submit}>Đổi mật khẩu</Button>
            <Button textColor="#061454" disabled={loading} onPress={() => navigation.goBack()}>Quay lại hồ sơ</Button>
        </AccountScreen>
    );
};

export default ChangePassword;
