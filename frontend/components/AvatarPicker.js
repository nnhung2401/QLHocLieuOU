import { useEffect } from "react";
import { ImageManipulator, SaveFormat } from "expo-image-manipulator";
import { Image, Platform, Text, View } from "react-native";
import { Button } from "react-native-paper";
import * as ImagePicker from "expo-image-picker";
import styles from "../styles/Styles";

export const avatarFile = image => Platform.OS === "web" ? image.file : {
    uri: image.uri,
    name: image.mimeType === "image/png" ? "avatar.png" : "avatar.jpg",
    type: image.mimeType
};

const prepareAvatar = async asset => {
    const context = ImageManipulator.manipulate(asset.uri, { maxWidth: 1024, maxHeight: 1024 });
    let photo;
    try {
        photo = await context.renderAsync();
        let format = asset.mimeType === "image/png" ? SaveFormat.PNG : SaveFormat.JPEG;
        // Ảnh quá nặng dễ hết thời gian khi VPS gửi sang Cloudinary.
        for (const [limit, compress] of [[1024, 0.92], [1024, 0.82], [720, 0.8], [512, 0.75]]) {
            if (Math.max(photo.width, photo.height) > limit) {
                context.resize(photo.width > photo.height ? { width: limit } : { height: limit });
                photo.release();
                photo = await context.renderAsync();
            }
            const result = await photo.saveAsync({ format, compress });
            const response = await fetch(result.uri);
            const blob = await response.blob();
            const size = blob.size;
            if (Platform.OS !== "web") blob.close();
            if (size > 0 && size <= 2097152 && (size <= 160 * 1024 || limit === 512)) {
                const mimeType = "image/" + format;
                const file = Platform.OS === "web" ?
                    new File([blob], "avatar." + format, { type: mimeType }) : null;
                return { uri: result.uri, mimeType, file };
            }
            if (Platform.OS === "web") URL.revokeObjectURL(result.uri);
            format = SaveFormat.JPEG;
        }
    } finally {
        photo?.release();
        context.release();
    }
};

const AvatarPicker = ({ image, error, change, disabled, setLoading }) => {
    useEffect(() => () => {
        if (Platform.OS === "web" && image) URL.revokeObjectURL(image.uri);
    }, [image]);

    const pickImage = async () => {
        let asset;
        try {
            const result = await ImagePicker.launchImageLibraryAsync({ mediaTypes: ["images"], quality: 1 });
            if (result.canceled) return;
            asset = result.assets[0];
            if (asset.width * asset.height > 64000000)
                return change(null, "Ảnh vượt 64 triệu điểm ảnh. Hãy chọn ảnh khác.");

            setLoading(true);
            const avatar = await prepareAvatar(asset);
            if (avatar) change(avatar);
            else change(null, "Không thể nén ảnh này. Hãy chọn ảnh khác.");
        } catch {
            change(null, "Thiết bị không xử lý được ảnh này. Hãy chọn ảnh khác hoặc bỏ qua.");
        } finally {
            if (asset) {
                if (Platform.OS === "web") URL.revokeObjectURL(asset.uri);
                setLoading(false);
            }
        }
    };

    return (
        <>
            <View style={styles.photos}>
                {image && <Image source={{ uri: image.uri }} style={styles.avatar} accessibilityLabel="Ảnh đại diện" />}
                <Button mode="outlined" textColor="#061454" disabled={disabled} onPress={pickImage}>
                    {error ? "Chọn lại" : image ? "Đổi ảnh" : "Chọn ảnh đại diện"}
                </Button>
                {(image || error) && <Button disabled={disabled} textColor="#A01524" onPress={() => change(null)}>
                    Bỏ ảnh
                </Button>}
            </View>
            {error && <Text accessibilityRole="alert" style={styles.error}>{error}</Text>}
        </>
    );
};

export default AvatarPicker;
