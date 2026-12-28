import { Text, View } from "react-native";

export const passwordRules = (password = "", username = "") => [
    ["Ít nhất 8 ký tự", [...password].length >= 8],
    ["Có chữ hoa", /\p{Uppercase}/u.test(password)],
    ["Có chữ thường", /\p{Lowercase}/u.test(password)],
    ["Có chữ số", /\p{Nd}/u.test(password)],
    ["Có ký tự đặc biệt, không tính khoảng trắng", /[^\p{L}\p{N}\s]/u.test(password)],
    ["Khác tên đăng nhập", !!password && password !== username.trim()]
];

const PasswordRules = ({ rules }) => {
    if (rules.every(([, ok]) => ok))
        return <Text style={{ color: "#14643a" }}>✓ Đủ điều kiện mật khẩu</Text>;

    return (
        <View style={{ marginVertical: 6 }}>
            {rules.map(([label, ok]) => (
                <Text key={label} style={{ color: ok ? "#14643a" : "#525d70", lineHeight: 21 }}>
                    {ok ? "✓ " : "• "}{label}
                </Text>
            ))}
        </View>
    );
};

export default PasswordRules;

