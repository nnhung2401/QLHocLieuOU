if (window.Chart) {
    const data = JSON.parse(document.getElementById("series").textContent);
    const color = () => getComputedStyle(document.body).color;
    const chart = new Chart(document.getElementById("trend"), {
        type: "bar",
        data: {
            labels: data.labels,
            datasets: [{ label: data.title + " (lượt)", data: data.values, backgroundColor: "#3786bd" }]
        },
        options: {
            maintainAspectRatio: false,
            animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 250 },
            plugins: { legend: { display: false } },
            scales: {
                x: { ticks: { color, maxRotation: 35 } },
                y: { beginAtZero: true, ticks: { color, precision: 0 } }
            }
        }
    });
    new MutationObserver(() => chart.update("none")).observe(document.documentElement, {
        attributes: true, attributeFilter: ["data-theme"]
    });
} else {
    document.querySelector("#stats .plot").hidden = true;
}
