const tableSelect = document.getElementById("id_table");
const methodInput = document.getElementById("id_method");
const syncMethodFilter = () => {
    if (!tableSelect || !methodInput) return;
    const enabled = tableSelect.value === "orders" || tableSelect.value === "receipts";
    methodInput.disabled = !enabled;
    if (!enabled) methodInput.value = "";
    const wrap = methodInput.closest("div");
    if (wrap) wrap.style.opacity = enabled ? "1" : "0.55";
};
if (tableSelect) {
    syncMethodFilter();
    tableSelect.addEventListener("change", syncMethodFilter);
}

const lookupUrl = document.getElementById("stats")?.dataset.lookup;
if (lookupUrl) {
    document.querySelectorAll("[data-lookup-kind]").forEach(box => {
        const kind = box.dataset.lookupKind;
        const target = document.getElementById("id_" + kind);
        const search = box.querySelector("input[type='search']");
        const list = box.querySelector(".lookup-list");
        const chosen = box.querySelector(".lookup-chosen");
        if (!target || !search || !list) return;
        let timer = null;
        let seq = 0;
        search.addEventListener("input", () => {
            clearTimeout(timer);
            const q = search.value.trim();
            if (!q) {
                list.innerHTML = "";
                return;
            }
            timer = setTimeout(async () => {
                const current = ++seq;
                try {
                    const res = await fetch(lookupUrl + "?kind=" + encodeURIComponent(kind) + "&q=" + encodeURIComponent(q));
                    if (!res.ok || current !== seq) return;
                    const payload = await res.json();
                    list.innerHTML = "";
                    (payload.results || []).forEach(item => {
                        const btn = document.createElement("button");
                        btn.type = "button";
                        btn.textContent = item.label;
                        btn.addEventListener("click", () => {
                            target.value = String(item.id);
                            if (chosen) chosen.textContent = item.label;
                            list.innerHTML = "";
                            search.value = "";
                        });
                        list.appendChild(btn);
                    });
                } catch {}
            }, 300);
        });
    });
}

const seriesEl = document.getElementById("series");
if (window.Chart && seriesEl) {
    const data = JSON.parse(seriesEl.textContent);
    const color = () => getComputedStyle(document.body).color;
    const fmt = n => Number(n).toLocaleString("vi-VN");
    const datasets = [{
        label: data.title + " (" + data.unit + ")",
        data: data.values,
        backgroundColor: "#3786bd"
    }];
    if (data.kind === "receipts" && Array.isArray(data.review) && data.review.some(v => v > 0)) {
        datasets.push({
            label: "Cần đối soát (VND)",
            data: data.review,
            backgroundColor: "#d97706"
        });
    }
    const chart = new Chart(document.getElementById("trend"), {
        type: "bar",
        data: { labels: data.labels, datasets },
        options: {
            maintainAspectRatio: false,
            animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 250 },
            plugins: {
                legend: { display: datasets.length > 1, labels: { color } },
                tooltip: {
                    callbacks: {
                        label: ctx => {
                            const v = fmt(ctx.parsed.y) + " " + data.unit;
                            if (data.kind === "receipts" && ctx.datasetIndex === 0 && data.hits) {
                                return ctx.dataset.label + ": " + v + " (" + data.hits[ctx.dataIndex] + " lượt)";
                            }
                            if (data.kind === "study" && data.hits) {
                                return ctx.dataset.label + ": " + v + " (" + data.hits[ctx.dataIndex] + " lượt mở)";
                            }
                            return ctx.dataset.label + ": " + v;
                        }
                    }
                }
            },
            scales: {
                x: { ticks: { color, maxRotation: 35 } },
                y: {
                    beginAtZero: true,
                    ticks: {
                        color,
                        precision: data.kind === "study" ? 2 : 0,
                        callback: v => fmt(v)
                    }
                }
            }
        }
    });
    new MutationObserver(() => chart.update("none")).observe(document.documentElement, {
        attributes: true, attributeFilter: ["data-theme"]
    });
} else if (document.querySelector("#stats .plot")) {
    document.querySelector("#stats .plot").hidden = true;
}
