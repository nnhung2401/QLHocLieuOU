import { useEffect, useRef } from "react";
import { AccessibilityInfo, Animated, Easing, Platform, Text, View } from "react-native";

const Startup = () => {
    const value = useRef(new Animated.Value(1)).current;
    useEffect(() => {
        let closed = false;
        const web = Platform.OS === "web";
        const motion = web && window.matchMedia("(prefers-reduced-motion: reduce)");
        const stop = () => {
            value.stopAnimation();
            value.setValue(1);
        };
        const start = reduced => {
            if (closed || reduced) return;
            value.setValue(0);
            Animated.timing(value, {
                toValue: 1, duration: 580, easing: Easing.out(Easing.quad), useNativeDriver: !web
            }).start();
        };
        const listener = web ? null : AccessibilityInfo.addEventListener("reduceMotionChanged", stop);
        if (web) {
            motion.addEventListener("change", stop);
            start(motion.matches);
        } else AccessibilityInfo.isReduceMotionEnabled().then(start, stop);
        return () => {
            closed = true;
            listener?.remove();
            if (web) motion.removeEventListener("change", stop);
            value.stopAnimation();
        };
    }, [value]);

    return <View style={{ flex: 1, alignItems: "center", justifyContent: "center", backgroundColor: "#061454" }}>
        <Animated.View accessibilityLabel="Đang kiểm tra phiên" style={{ alignItems: "center", opacity: value,
            transform: [{ scale: value.interpolate({ inputRange: [0, 1], outputRange: [0.94, 1] }) }] }}>
            <Animated.Image source={require("../assets/ou-logo-white.png")} resizeMode="contain"
                style={{ width: 220, height: 70 }} />
            <Text style={{ color: "white", fontSize: 22, marginTop: 14, fontWeight: "600" }}>Quản Lý Học Liệu Số</Text>
        </Animated.View>
    </View>;
};

export default Startup;

