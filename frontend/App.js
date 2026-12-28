import { useEffect, useRef, useState } from "react";
import { AppState, Linking } from "react-native";
import { NavigationContainer } from "@react-navigation/native";
import { createNativeStackNavigator } from "@react-navigation/native-stack";
import { web } from "./configs/Apis";
import * as Auth from "./configs/Auth";
import Startup from "./components/Startup";
import Dashboard from "./screens/Dashboard";
import Quizzes from "./screens/Quizzes";
import Discussion from "./screens/Discussion";
import Classes from "./screens/Classes";
import Materials from "./screens/Materials";
import Login from "./screens/User/Login";
import Register from "./screens/User/Register";
import Profile from "./screens/User/Profile";
import ChangePassword from "./screens/User/ChangePassword";

const Stack = createNativeStackNavigator();

const App = () => {
    const [user, setUser] = useState(null);
    const [permission, setPermission] = useState(null);
    const [common, setCommon] = useState(false);
    const [message, setMessage] = useState("");
    const [busy, setBusy] = useState(false);
    const [starting, setStarting] = useState(true);
    const [retry, setRetry] = useState(false);
    const checking = useRef(false);
    const processing = useRef(false);
    const opening = useRef(false);

    const end = async (logout = false, changed = false) => {
        setCommon(changed === "common");
        setUser(null);
        setPermission(null);
        setRetry(false);
        setMessage(logout ? "Cần xác nhận đăng xuất trong trình duyệt." :
            changed === "unknown" ? "Chưa xác nhận được thay đổi. Hãy đăng nhập lại để kiểm tra." :
            changed ? "Đã đổi mật khẩu. Vui lòng đăng nhập lại." : "Vui lòng đăng nhập lại.");
        try {
            if (logout) await Auth.logout();
            else await Auth.clearSession();
        } catch {
            setMessage("Chưa xác nhận được đăng xuất. Vui lòng kiểm tra lại kết nối.");
        }
    };

    const login = async (scope, target) => {
        if (busy || processing.current || opening.current) return;
        opening.current = true;
        setBusy(true);
        setMessage("");
        try {
            if (scope) await Auth.askPermission(scope, target);
            else await Auth.authorize();
        } catch {
            setMessage("Không thể mở trang đăng nhập. Vui lòng thử lại.");
        } finally {
            opening.current = false;
            setBusy(false);
        }
    };

    const verify = async () => {
        if (checking.current || processing.current) return;
        checking.current = true;
        setBusy(true);
        try {
            const profile = Auth.hasSession() ? await Auth.readProfile() : await Auth.restore();
            if (profile && Auth.hasSession() && !Auth.sessionChanged()) {
                setRetry(false);
                setUser(profile);
                setMessage("");
            }
        } catch (error) {
            setUser(null);
            setPermission(null);
            if (error.cause === "reauth" || Auth.sessionChanged()) {
                if (Auth.hasSession()) await end();
                setRetry(false);
                setMessage(error.message + " Vui lòng đăng nhập lại.");
            } else {
                setRetry(true);
                const status = error.response?.status;
                setMessage(status === 403 ? "Bạn chưa có quyền xem hồ sơ." :
                    status >= 500 ? "Máy chủ đang bận. Vui lòng thử lại." :
                    "Chưa kiểm tra được phiên. Hãy kiểm tra kết nối.");
            }
        } finally {
            checking.current = false;
            setBusy(false);
        }
    };

    useEffect(() => {
        const start = async url => {
            if (processing.current) return;
            processing.current = true;
            setBusy(true);
            try {
                if (Auth.callbackUrl(url)) {
                    const result = await Auth.finishLogin(url);
                    setRetry(false);
                    setUser(result.user);
                    setPermission(result.permission ? { scope: result.permission, target: result.target } : null);
                    setMessage("");
                } else {
                    const profile = await Auth.restore();
                    if (profile) setUser(profile);
                }
            } catch (error) {
                if (!Auth.hasSession()) setUser(null);
                setRetry(error.cause === "offline");
                setMessage(error.cause === "reauth" ? error.message + " Vui lòng đăng nhập lại." :
                    error.cause === "offline" ? "Chưa có mạng. Hãy kiểm tra kết nối." :
                    "Không thể hoàn tất xác thực. Hãy kiểm tra tài khoản và đăng nhập lại.");
            } finally {
                processing.current = false;
                setStarting(false);
                setBusy(false);
            }
        };
        const check = event => {
            if (!Auth.hasSession() || processing.current) return;
            if (Auth.sessionChanged()) return end();
            if (event?.type !== "storage") verify();
        };
        if (web) {
            start(window.location.href);
            const back = event => {
                if (event.persisted) window.location.reload();
            };
            window.addEventListener("pageshow", back);
            window.addEventListener("storage", check);
            window.addEventListener("focus", check);
            return () => {
                window.removeEventListener("pageshow", back);
                window.removeEventListener("storage", check);
                window.removeEventListener("focus", check);
            };
        }
        Auth.cleanDownloads().catch(() => setMessage("Chưa dọn được tệp tạm trên thiết bị."));
        const links = Linking.addEventListener("url", ({ url }) => {
            if (Auth.callbackUrl(url)) start(url);
        });
        const states = AppState.addEventListener("change", state => {
            if (state === "active") check();
        });
        Linking.getInitialURL().then(start, () => start(null));
        return () => {
            links.remove();
            states.remove();
        };
    }, []);

    if (starting) return <Startup />;

    return (
        <NavigationContainer>
            <Stack.Navigator screenOptions={{ headerShown: false }}>
                {user ? <>
                    <Stack.Screen name="Profile" options={{ title: "Hồ sơ | Quản Lý Học Liệu Số" }}>
                        {props => <Profile {...props} user={user} update={setUser} login={login} end={end}
                            permission={permission} clear={() => setPermission(null)} message={message} busy={busy} />}
                    </Stack.Screen>
                    <Stack.Screen name="Dashboard" options={{ title: "Tiến độ | Quản Lý Học Liệu Số" }}>
                        {props => <Dashboard {...props} login={login} end={end} />}
                    </Stack.Screen>
                    <Stack.Screen name="Quizzes" options={{ title: "Kiểm tra | Quản Lý Học Liệu Số" }}>
                        {props => <Quizzes {...props} user={user} login={login} end={end} />}
                    </Stack.Screen>
                    <Stack.Screen name="Discussion" options={{ title: "Trao đổi | Quản Lý Học Liệu Số" }}>
                        {props => <Discussion {...props} user={user} login={login} end={end} />}
                    </Stack.Screen>
                    <Stack.Screen name="Classes" options={{ title: "Lớp học | Quản Lý Học Liệu Số" }}>
                        {props => <Classes {...props} user={user} login={login} end={end} message={message} />}
                    </Stack.Screen>
                    <Stack.Screen name="Materials" options={{ title: "Quản lý học liệu | Quản Lý Học Liệu Số" }}>
                        {props => <Materials {...props} user={user} login={login} end={end} message={message} />}
                    </Stack.Screen>
                    <Stack.Screen name="ChangePassword" options={{ title: "Đổi mật khẩu | Quản Lý Học Liệu Số" }}>
                        {props => <ChangePassword {...props} user={user} end={end} />}
                    </Stack.Screen>
                </> : <>
                    <Stack.Screen name="Login" options={{ title: "Đăng nhập | Quản Lý Học Liệu Số" }}>
                        {props => <Login {...props} common={common} login={login} retry={retry ? verify : null} busy={busy} message={message} />}
                    </Stack.Screen>
                    <Stack.Screen name="Register" component={Register}
                        options={{ title: "Đăng ký sinh viên | Quản Lý Học Liệu Số" }} />
                </>}
            </Stack.Navigator>
        </NavigationContainer>
    );
};

export default App;
