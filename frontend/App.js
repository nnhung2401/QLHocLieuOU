import { NavigationContainer } from "@react-navigation/native";
import { createNativeStackNavigator } from "@react-navigation/native-stack";
import Login from "./screens/User/Login";

const Stack = createNativeStackNavigator();

const App = () => {
    return (
        <NavigationContainer>
            <Stack.Navigator>
                <Stack.Screen name="Login" component={Login}
                    options={{ headerShown: false, title: "Đăng nhập | Học liệu số" }} />
            </Stack.Navigator>
        </NavigationContainer>
    );
};

export default App;
