import { AuthRequest } from "expo-auth-session";
import * as Crypto from "expo-crypto";
import * as SecureStore from "expo-secure-store";
import { Linking } from "react-native";
import Apis, { connected, payment, plan, study, quiz, discussion, endpoints, origin, web } from "./Apis";

const clientId = web ? process.env.EXPO_PUBLIC_WEB_CLIENT_ID : process.env.EXPO_PUBLIC_ANDROID_CLIENT_ID;
const callback = web ? "/app/callback/" : "/android/callback/";
const redirectUri = origin + callback;
export const ready = connected && !!clientId && (web || process.env.EXPO_PUBLIC_APP_LINK === redirectUri);
const pendingKey = "qlhs.pending";
const refreshKey = "qlhs.refresh";
const marker = "qlhs.session";

const savePending = async value => {
    if (web) {
        if (value) sessionStorage.setItem(pendingKey, JSON.stringify(value));
        else sessionStorage.removeItem(pendingKey);
    } else if (value) await SecureStore.setItemAsync(pendingKey, JSON.stringify(value));
    else await SecureStore.deleteItemAsync(pendingKey);
};

export const authorize = async (permission, owner, label, target) => {
    if (refreshing) await refreshing;
    const version = generation;
    if (!ready) throw new Error("Chưa có kết nối đăng nhập.");
    const previous = web ? localStorage.getItem(marker) : null;
    const scopes = ["profile.read"];
    if (permission?.startsWith("payment.")) {
        scopes.push("class.read", "material.read");
        if (permission === "payment.write") scopes.push("payment.read");
    }
    if (permission?.startsWith("study.")) {
        scopes.push("material.read", "class.read");
        if (permission === "study.write") scopes.push("study.read");
    }
    if (permission === "feedback.write") scopes.push("progress.read");
    if (permission === "feedback.write" || permission === "progress.read") scopes.push("class.read", "material.read");
    if (permission?.startsWith("quiz.")) {
        scopes.push("class.read");
        if (permission === "quiz.write") scopes.push("quiz.read", "material.read");
    }
    if (permission?.startsWith("discussion.")) {
        scopes.push("class.read", "material.read");
        if (permission === "discussion.write") scopes.push("discussion.read");
    }
    if (permission?.startsWith("class.")) {
        scopes.push("material.read");
        if (permission !== "class.read") scopes.push("class.read");
    }
    if (permission?.startsWith("plan.") || permission?.startsWith("notification.")) {
        scopes.push("study.read", "material.read", "class.read", "plan.read", "notification.read");
        if (permission === "plan.sync") scopes.push("plan.sync");
        if (permission === "notification.write") scopes.push("notification.write");
    }
    if (permission === "material.write") scopes.push("material.read");
    if (permission) scopes.push(permission);
    const uniqueScopes = Array.from(new Set(scopes));
    const request = new AuthRequest({ clientId, redirectUri, scopes: uniqueScopes, state: Crypto.randomUUID() });
    const url = await request.makeAuthUrlAsync({ authorizationEndpoint: origin + endpoints.authorize });
    if (version !== generation) throw new Error("Phiên đã kết thúc.");
    await savePending({
        clientId, redirectUri, state: request.state, verifier: request.codeVerifier,
        time: Date.now(), permission, owner, label, previous, target
    });
    if (web) {
        sessionStorage.setItem("qlhs.attempt", "1");
        window.location.assign(url);
    }
    else await Linking.openURL(url);
};

const postForm = (url, data) => Apis.post(url, new URLSearchParams({ client_id: clientId, ...data }).toString(),
    { headers: { "Content-Type": "application/x-www-form-urlencoded" } });

export const callbackUrl = url => url && url.split(/[?#]/)[0] === redirectUri;

const exchange = async url => {
    if (web) window.history.replaceState(null, "", "/app/");
    if (!ready || !callbackUrl(url)) throw new Error("Đường dẫn không hợp lệ.");
    const stored = web ? sessionStorage.getItem(pendingKey) : await SecureStore.getItemAsync(pendingKey);
    await savePending(null);
    const request = JSON.parse(stored);
    const params = new URL(url).searchParams;
    const age = Date.now() - request?.time;
    if (url.includes("#") || !request?.state || !/^[A-Za-z0-9._~-]{43,128}$/.test(request.verifier || "") || request.clientId !== clientId || request.redirectUri !== redirectUri ||
        !(age >= 0 && age < 300000) || params.get("state") !== request.state)
        throw new Error("Lượt đăng nhập không hợp lệ.");
    if (web && localStorage.getItem(marker) !== request.previous)
        throw new Error("Phiên đã kết thúc.");
    if (params.has("error") || !params.get("code") ||
        Array.from(params.keys()).some(key => params.getAll(key).length !== 1 || !["code", "state"].includes(key)))
        throw new Error("Không được cấp quyền.");
    const response = await postForm(endpoints.token, {
        grant_type: "authorization_code", code: params.get("code"),
        redirect_uri: redirectUri, code_verifier: request.verifier
    });
    if (response.status !== 200) throw new Error("Không thể đăng nhập.");
    return { token: response.data, request };
};

let session = null;
let refreshing = null;
let generation = 0;

export const authorized = scope => session?.scopes.includes(scope) && Date.now() < session.expires;
export const hasSession = () => !!session;
export const sessionChanged = () => web && session && localStorage.getItem(marker) !== session.label;

const revoke = token => postForm(endpoints.revoke, {
    token: token.refresh || token.access,
    token_type_hint: token.refresh ? "refresh_token" : "access_token"
});

export const clearSession = async () => {
    generation++;
    const previous = session;
    session = null;
    if (web && previous && localStorage.getItem(marker) === previous.label)
        localStorage.removeItem(marker);
    if (!web) await SecureStore.deleteItemAsync(refreshKey);
    await savePending(null);
    if (web) sessionStorage.setItem("qlhs.attempt", "1");
};

export const logout = async () => {
    const previous = session;
    await clearSession();
    if (!previous) return;
    const url = origin + endpoints.logout + "#" + previous.label;
    if (web) window.location.replace(url);
    else {
        try {
            await revoke(previous);
        } finally {
            await Linking.openURL(url);
        }
    }
};

const headers = access => ({ Authorization: "Bearer " + access });

const accept = async (token, request, version) => {
    const scopes = (token.scope || "").split(" ");
    const next = {
        access: token.access_token, label: token.session_label,
        refresh: token.refresh_token, scopes, expires: Date.now() + token.expires_in * 1000
    };
    if (!next.access || !/^[A-Za-z0-9_-]{43}$/.test(next.label) || token.token_type?.toLowerCase() !== "bearer" ||
        !(token.expires_in > 0 && token.expires_in <= 1800) ||
        (web ? "refresh_token" in token : !next.refresh) ||
        !scopes.includes("profile.read") || (request.permission && !scopes.includes(request.permission)))
        throw new Error("Quyền không hợp lệ.");

    const { data } = await Apis.get(endpoints.profile, { headers: headers(next.access) });
    if (version !== generation || (web && localStorage.getItem(marker) !== request.previous) ||
        !data?.id || !["STUDENT", "LECTURER"].includes(data.role) ||
        (request.owner && request.owner !== data.id) || (request.label && request.label !== next.label)) {
        await revoke(next);
        throw new Error("Phiên đã thay đổi.");
    }
    next.owner = data.id;
    if (web) {
        localStorage.setItem(marker, next.label);
        sessionStorage.removeItem("qlhs.attempt");
    } else {
        const old = JSON.parse(await SecureStore.getItemAsync(refreshKey));
        await SecureStore.setItemAsync(refreshKey, JSON.stringify({
            refresh: next.refresh, label: next.label, owner: next.owner
        }));
        if (old) {
            try {
                await revoke(old);
            } catch (error) {
                await clearSession();
                throw error;
            }
        }
        if (version !== generation) {
            await SecureStore.deleteItemAsync(refreshKey);
            await revoke(next);
            throw new Error("Phiên đã kết thúc.");
        }
    }
    session = next;
    return data;
};

export const finishLogin = async url => {
    const version = generation;
    if (refreshing) await refreshing;
    const { token, request } = await exchange(url);
    const user = await accept(token, request, version);
    return { user, permission: request.permission, target: request.target };
};

const rotate = async () => {
    const version = generation;
    const old = JSON.parse(await SecureStore.getItemAsync(refreshKey));
    if (version !== generation) return null;
    if (!old?.refresh) {
        if (session) throw new Error("Phiên đã hết hạn.", { cause: "reauth" });
        return null;
    }
    if (globalThis.navigator?.onLine === false)
        throw new Error("Chưa có mạng.", { cause: "offline" });
    // Xóa trước khi gửi để không dùng lại refresh cũ nếu mất phản hồi.
    await SecureStore.deleteItemAsync(refreshKey);
    try {
        const { data } = await postForm(endpoints.token, { grant_type: "refresh_token", refresh_token: old.refresh });
        return await accept(data, old, version);
    } catch (error) {
        if (version !== generation) return null;
        await clearSession();
        const invalid = error.response?.data?.error === "invalid_grant" || error.response?.status === 401;
        throw new Error(invalid ? "Phiên đã hết hạn hoặc bị thu hồi." :
            "Không xác nhận được kết quả làm mới phiên.", { cause: "reauth" });
    }
};

export const renew = async () => {
    if (web) return authorize(null, session?.owner, session?.label || localStorage.getItem(marker));
    if (!refreshing) refreshing = rotate().finally(() => { refreshing = null; });
    return refreshing;
};

export const restore = async () => {
    if (!ready) return null;
    if (!web) return renew();
    await savePending(null);
    if (localStorage.getItem(marker) && !sessionStorage.getItem("qlhs.attempt")) {
        if (window.location.search === "?payment=check")
            await authorize("payment.read", null, localStorage.getItem(marker));
        else await renew();
    }
    return null;
};

export const askPermission = (permission, target) => authorize(permission, session.owner, session.label, target);

export const readProfile = async () => {
    if (!session || sessionChanged()) throw new Error("Phiên đã thay đổi.");
    if (Date.now() >= session.expires) return renew();
    const current = session;
    try {
        const { data } = await Apis.get(endpoints.profile, { headers: headers(current.access) });
        if (current !== session) return null;
        if (sessionChanged() || data?.id !== current.owner || !["STUDENT", "LECTURER"].includes(data.role))
            throw new Error("Tài khoản đã thay đổi.", { cause: "reauth" });
        return data;
    } catch (error) {
        if (current !== session) return null;
        if (error.response?.status === 401) return renew();
        throw error;
    }
};

export const saveChanges = async (permission, data) => {
    if (!authorized(permission) || sessionChanged())
        throw new Error("Hết quyền ghi.");
    const current = session;
    const config = { headers: headers(current.access) };
    const response = permission === "profile.edit" ?
        await Apis.patch(endpoints.profile, data, config) :
        await Apis.post(endpoints.password, data, config);
    if (current !== session || sessionChanged() || response.status !== 204) throw new Error("Chưa xác nhận được thay đổi.");
    return response.headers["x-password-warning"] === "common";
};

export const libraryRequest = async (url, method = "get", data, params, options = {}) => {
    const course = url.startsWith(endpoints.classes);
    const taking = url.startsWith("/attempts/") || url.endsWith("/attempts/") ||
        (course && method === "get" && session?.scopes.includes("quiz.attempt"));
    const scope = plan(url) ? (url === "/plans/current/" ? "plan.read" :
        url.endsWith("/sync/") ? "plan.sync" :
        url === "/notifications/" ? "notification.read" : "notification.write") :
        payment(url) ? (method === "get" ? "payment.read" : "payment.write") :
        study(url) ? (url.endsWith("/feedback/") ? "feedback.write" : method !== "get" ?
        "study.write" : url === "/users/dashboard/" ? "study.read" : "progress.read") :
        quiz(url) ? (taking ? "quiz.attempt" : method === "get" ? "quiz.read" : "quiz.write") :
        url.endsWith("/enroll/") ? "class.enroll" :
        (discussion(url) ? "discussion." : course ? "class." : "material.") + (method === "get" ? "read" : "write");
    if (!session || sessionChanged()) throw new Error("Phiên đã đổi.", { cause: "reauth" });
    if (!web && (!authorized(scope) || refreshing)) await renew();
    if (!authorized(scope)) throw new Error("Hết quyền.", { cause: "scope" });
    const current = session;
    const auth = headers(current.access);
    if (data instanceof FormData) auth["Content-Type"] = "multipart/form-data";
    if (options.tag) auth["If-Match"] = options.tag;
    if (options.range) auth.Range = options.range;
    let result;
    try {
        result = await Apis({ url, method, data, params, responseType: options.responseType,
            headers: auth, signal: options.signal, timeout: 90000 });
    } catch (error) {
        if (error.response?.status === 401 && !web && current === session) {
            await renew();
            throw new Error("Đã làm mới phiên. Kiểm tra trước khi thử lại.", { cause: "renewed" });
        }
        throw error;
    }
    if (current !== session || sessionChanged()) throw new Error("Phiên đã đổi.", { cause: "reauth" });
    return result;
};

export const cleanDownloads = async () => {
    const files = require("expo-file-system/legacy");
    for (const name of await files.readDirectoryAsync(files.cacheDirectory)) {
        if (/^qlhs-[0-9a-f-]{36}$/i.test(name))
            await files.deleteAsync(files.cacheDirectory + name, { idempotent: true });
    }
};

export const openPrivate = async (url, course, signal) => {
    if (!/^\/(materials|classes)\/[1-9]\d*\/(cover|content)\/$/.test(url)) throw new Error();
    const params = course ? { course_id: course } : {};
    if (web) {
        const { data } = await libraryRequest(url, "get", null, params, { responseType: "blob", signal });
        const link = document.createElement("a");
        link.href = URL.createObjectURL(data);
        link.rel = "noopener noreferrer";
        link.target = "_blank";
        if (!/^(image\/|application\/pdf)/.test(data.type)) link.download =
            data.type.includes("presentation") ? "hoc-lieu.pptx" : "hoc-lieu.docx";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
        return;
    }
    const files = require("expo-file-system/legacy");
    const intent = require("expo-intent-launcher");
    const scope = url.startsWith("/classes/") ? "class.read" : "material.read";
    if (!authorized(scope)) await renew();
    if (!authorized(scope) || !connected) throw new Error("Phiên đã đổi.", { cause: "reauth" });
    const current = session;
    const target = files.cacheDirectory + "qlhs-" + Crypto.randomUUID();
    const source = origin + url + (course ? "?course_id=" + encodeURIComponent(course) : "");
    const download = files.createDownloadResumable(source, target, { headers: headers(current.access) });
    const cancel = () => download.cancelAsync().catch(() => {});
    signal.addEventListener("abort", cancel);
    const timer = setTimeout(cancel, 90000);
    try {
        const result = await download.downloadAsync();
        if (signal.aborted || !result) return;
        if (result.status !== 200 || current !== session) throw new Error();
        const uri = await files.getContentUriAsync(target);
        await intent.startActivityAsync("android.intent.action.VIEW", {
            data: uri, flags: 1, type: result.mimeType || result.headers["Content-Type"]
        });
    } finally {
        clearTimeout(timer);
        signal.removeEventListener("abort", cancel);
        await files.deleteAsync(target, { idempotent: true });
    }
};
