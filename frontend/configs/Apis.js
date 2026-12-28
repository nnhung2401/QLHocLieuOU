import axios from "axios";
import { Platform } from "react-native";

export const web = Platform.OS === "web";
export const paymentUrl = process.env.EXPO_PUBLIC_VNPAY_PAYMENT_URL;
const url = process.env.EXPO_PUBLIC_API_URL;
const local = web && (__DEV__ || process.env.EXPO_PUBLIC_LOOPBACK === "1") &&
    window.location.protocol === "http:" &&
    ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);

export const origin = web ? window.location.origin : url;
export const connected = local || (!!origin && /^https:\/\/[a-z0-9.-]+(:\d+)?$/i.test(origin) &&
    (!web || !url || url === origin));

export const endpoints = {
    classes: "/classes/",
    subjects: "/subjects/",
    topics: "/topics/",
    levels: "/levels/",
    materials: "/materials/",
    register: "/users/",
    profile: "/users/current-user/",
    password: "/users/change-password/",
    authorize: "/o/authorize/",
    token: "/o/token/",
    revoke: "/o/revoke_token/",
    logout: "/accounts/logout/confirm/"
};

export const discussion = url => /^\/((classes\/[1-9]\d*\/(conversations|forum)|materials\/[1-9]\d*\/posts|conversations\/[1-9]\d*\/messages)|(messages|forum|posts)\/[1-9]\d*)\/$/.test(url);

export const payment = url => /^\/(payments\/[1-9]\d*|enrollments\/[1-9]\d*\/payments)\/$/.test(url);
export const study = url => /^\/(users\/dashboard|materials\/[1-9]\d*\/sessions|sessions\/[1-9]\d*(\/complete)?|classes\/[1-9]\d*\/students|enrollments\/[1-9]\d*(\/feedback)?)\/$/.test(url);
export const quiz = url => /^\/(classes\/[1-9]\d*\/quizzes|quizzes\/[1-9]\d*(\/attempts)?|attempts\/[1-9]\d*(\/(draft|submit))?)\/$/.test(url);
export const plan = url => /^\/(plans\/(current|[1-9]\d*\/sync)|notifications(\/[1-9]\d*)?)\/$/.test(url);

const Apis = axios.create({ baseURL: connected ? origin : null, timeout: 30000 });
Apis.interceptors.request.use(config => {
    const material = /^\/materials\/[1-9]\d*\/(content\/|cover\/|related\/)?$/.test(config.url) ||
        /^\/classes\/[1-9]\d*\/(cover\/|materials\/|enroll\/)?$/.test(config.url);
    if (!connected || config.baseURL !== origin || (!material && !plan(config.url) && !payment(config.url) && !study(config.url) && !quiz(config.url) && !discussion(config.url) && !Object.values(endpoints).includes(config.url)))
        throw new Error("Kết nối không được phép.");
    return config;
});

export default Apis;
