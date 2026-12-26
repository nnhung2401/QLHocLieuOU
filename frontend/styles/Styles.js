import { StyleSheet } from "react-native";

export default StyleSheet.create({
    screen: {
        flex: 1,
        backgroundColor: "#061454"
    },
    content: {
        flexGrow: 1,
        backgroundColor: "#F5F7FA"
    },
    header: {
        backgroundColor: "#061454",
        borderBottomWidth: 3,
        borderBottomColor: "#FFD42A",
        paddingVertical: 24
    },
    container: {
        width: "100%",
        maxWidth: 1160,
        alignSelf: "center",
        alignItems: "center",
        paddingHorizontal: 20,
        gap: 12
    },
    row: {
        flexDirection: "row",
        justifyContent: "space-between"
    },
    logo: {
        width: "100%",
        maxWidth: 300,
        aspectRatio: 499 / 90
    },
    title: {
        fontSize: 20,
        lineHeight: 28,
        fontWeight: "600",
        color: "#FFFFFF",
        textAlign: "center"
    },
    titleWide: {
        fontSize: 26,
        lineHeight: 36
    },
    main: {
        flexGrow: 1,
        alignItems: "center",
        justifyContent: "center",
        paddingHorizontal: 20,
        paddingVertical: 44
    },
    panel: {
        width: "100%",
        maxWidth: 440,
        paddingHorizontal: 32,
        paddingVertical: 40,
        backgroundColor: "#FFFFFF",
        borderWidth: 1,
        borderColor: "#DCE3ED",
        borderRadius: 12
    },
    heading: {
        color: "#061454",
        fontSize: 28,
        lineHeight: 38,
        fontWeight: "700",
        textAlign: "center",
        marginBottom: 28
    },
    button: {
        backgroundColor: "#E1E7EF",
        borderRadius: 6
    },
    label: {
        color: "#49596D",
        fontSize: 16,
        lineHeight: 24,
        marginVertical: 13
    },
    notice: {
        marginTop: 14,
        color: "#546174",
        fontSize: 15,
        lineHeight: 22,
        textAlign: "center"
    },
    footer: {
        backgroundColor: "#061454",
        paddingVertical: 18
    },
    school: {
        color: "#FFFFFF",
        fontSize: 14,
        lineHeight: 22,
        textAlign: "center"
    },
    link: {
        color: "#FFD42A",
        fontSize: 15,
        fontWeight: "600",
        lineHeight: 24,
        textDecorationLine: "underline"
    }
});
