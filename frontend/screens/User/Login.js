import { Image, Linking, Platform, ScrollView, StatusBar, Text, View, useWindowDimensions } from "react-native";
import { Button } from "react-native-paper";
import { SafeAreaView } from "react-native-safe-area-context";
import styles from "../../styles/Styles";

const library = "https://thuvien.ou.edu.vn/";

const Login = () => {
    const { width } = useWindowDimensions();
    const wide = width >= 860;

    return (
        <SafeAreaView style={styles.screen}>
            {Platform.OS === "android" && <StatusBar barStyle="light-content" />}
            <ScrollView contentContainerStyle={styles.content}>
                <View style={styles.header}>
                    <View style={[styles.container, wide && styles.row]}>
                        <Image source={require("../../assets/ou-logo-white.png")}
                            accessibilityLabel="Trường Đại học Mở Thành phố Hồ Chí Minh"
                            resizeMode="contain" style={styles.logo} />
                        <Text accessibilityRole="header" style={[styles.title, wide && styles.titleWide]}>
                            Hệ thống quản lý học liệu số
                        </Text>
                    </View>
                </View>

                <View style={styles.main}>
                    <View style={styles.panel}>
                        <Text accessibilityRole="header" aria-level={2} style={styles.heading}>
                            Đăng nhập
                        </Text>
                        <Button mode="contained" disabled style={styles.button} labelStyle={styles.label}>
                            Đăng nhập
                        </Button>
                        <Text style={styles.notice}>Đăng nhập chưa khả dụng</Text>
                    </View>
                </View>

                <View style={styles.footer}>
                    <View style={[styles.container, wide && styles.row]}>
                        <Text style={styles.school}>Trường Đại học Mở Thành phố Hồ Chí Minh</Text>
                        <Text accessibilityRole="link" style={styles.link}
                            href={library}
                            onPress={Platform.OS === "web" ? undefined : () => Linking.openURL(library)}>
                            Thư viện OU
                        </Text>
                    </View>
                </View>
            </ScrollView>
        </SafeAreaView>
    );
};

export default Login;
