import { useState } from "react";
import { Image, Linking, Platform, ScrollView, StatusBar, Text, View, useWindowDimensions } from "react-native";
import { Button } from "react-native-paper";
import { SafeAreaView } from "react-native-safe-area-context";
import styles from "../styles/Styles";

const library = "https://thuvien.ou.edu.vn/";

const AccountScreen = ({ children, scroll, widePanel }) => {
    const { width } = useWindowDimensions();
    const [linkError, setLinkError] = useState(false);
    const openLibrary = async () => {
        try {
            await Linking.openURL(library);
            setLinkError(false);
        } catch {
            setLinkError(true);
        }
    };
    const wide = width >= 860;

    return (
        <SafeAreaView style={styles.screen}>
            {Platform.OS === "android" && <StatusBar barStyle="light-content" />}
            <ScrollView ref={scroll} contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
                <View style={styles.header}>
                    <View style={[styles.container, wide && styles.row]}>
                        <Image source={require("../assets/ou-logo-white.png")}
                            accessibilityLabel="Trường Đại học Mở Thành phố Hồ Chí Minh"
                            resizeMode="contain" style={styles.logo} />
                        <Text accessibilityRole="header" style={[styles.title, wide && styles.titleWide]}>
                            Hệ thống quản lý học liệu số
                        </Text>
                    </View>
                </View>

                <View style={styles.main}>
                    <View style={[styles.panel, widePanel && { maxWidth: 800 }]}>{children}</View>
                </View>

                <View style={styles.footer}>
                    <View style={[styles.container, wide && styles.row]}>
                        <Text style={styles.school}>Trường Đại học Mở Thành phố Hồ Chí Minh</Text>
                        <Text accessibilityRole="link" style={styles.link}
                            href={library}
                            onPress={Platform.OS === "web" ? undefined : openLibrary}>
                            Thư viện OU
                        </Text>
                    </View>
                    {linkError && <Text accessibilityRole="alert" style={styles.link}>Không mở được Thư viện OU.</Text>}
                </View>
            </ScrollView>
        </SafeAreaView>
    );
};

export default AccountScreen;
