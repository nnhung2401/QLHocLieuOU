import { useEffect, useRef } from "react";
import { AccessibilityInfo, Animated, View } from "react-native";
import { web } from "../configs/Apis";

const useMotion = target => {
    const value = useRef(new Animated.Value(0)).current;
    useEffect(() => {
        let active = true;
        const reduce = enabled => {
            if (!active) return;
            value.stopAnimation();
            if (enabled) value.setValue(target);
            else Animated.timing(value, { toValue: target, duration: 160, useNativeDriver: false }).start();
        };
        const query = web && window.matchMedia("(prefers-reduced-motion: reduce)");
        const change = () => reduce(query.matches);
        if (web) {
            change();
            query.addEventListener("change", change);
        } else AccessibilityInfo.isReduceMotionEnabled().then(reduce, () => reduce(true));
        const subscription = !web && AccessibilityInfo.addEventListener("reduceMotionChanged", reduce);
        return () => {
            active = false;
            value.stopAnimation();
            if (web) query.removeEventListener("change", change);
            else subscription.remove();
        };
    }, [target, value]);
    return value;
};

export const Fade = ({ children }) => {
    const opacity = useMotion(1);
    return <Animated.View style={{ opacity }}>{children}</Animated.View>;
};

export const Meter = ({ value, label }) => {
    const width = useMotion(value).interpolate({ inputRange: [0, 100], outputRange: ["0%", "100%"] });
    return <View accessibilityRole="progressbar" accessibilityLabel={label}
        accessibilityValue={{ min: 0, max: 100, now: Math.round(value) }}
        style={{ backgroundColor: "#DCE3ED", borderRadius: 4, marginVertical: 8 }}>
        <Animated.View style={{ width, backgroundColor: "#00679B", height: 7, borderRadius: 4 }} />
    </View>;
};
