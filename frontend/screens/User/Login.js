import { Text } from "react-native";
import { Button } from "react-native-paper";
import AccountScreen from "../../components/AccountScreen";
import styles from "../../styles/Styles";
import { connected } from "../../configs/Apis";
import { ready } from "../../configs/Auth";

const Login = ({ navigation, route, login, retry, busy, common, message }) => (
    <AccountScreen>
        <Text accessibilityRole="header" aria-level={2} style={styles.heading}>Đăng nhập</Text>
        {route.params?.registered && (
            <Text accessibilityRole="alert" style={styles.success}>Đăng ký thành công.</Text>
        )}
        {(route.params?.registered ? route.params.common : common) && (
            <Text accessibilityRole="alert" style={{ backgroundColor: "#fff3be", color: "#684900", padding: 10 }}>
                Mật khẩu này khá phổ biến, bạn nên chọn mật khẩu khó đoán hơn.
            </Text>
        )}
        <Button mode="contained" disabled={!ready || busy} loading={busy} onPress={() => login()}
            buttonColor="#061454" textColor="#FFFFFF" style={!ready ? styles.button : styles.action}
            labelStyle={[styles.label, !ready && styles.disabledLabel]}>
            Đăng nhập
        </Button>
        {retry && <Button disabled={busy} onPress={retry}>Thử lại</Button>}
        {!!message && <Text accessibilityRole="alert" style={styles.error}>{message}</Text>}
        {!ready && <Text style={styles.notice}>{connected ? "Chưa có kết nối đăng nhập." :
            "Chỉ xem giao diện. Cần kết nối an toàn để nhập thông tin."}</Text>}
        <Button textColor="#061454" style={styles.action} onPress={() => {
            navigation.setParams({ registered: false });
            navigation.navigate("Register");
        }}>Đăng ký sinh viên</Button>
    </AccountScreen>
);

export default Login;
