/* Tiny zero-dependency Canvas chart for SQUARREL winning number frequency (01-25) */
window.SquarrelCharts = {
  renderFrequencyChart(canvasId, freqMap) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = canvas.clientWidth || 460;
    const height = 160;
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    ctx.scale(dpr, dpr);

    ctx.clearRect(0, 0, width, height);

    const nums = [];
    let maxVal = 1;
    for (let i = 1; i <= 25; i++) {
      const key = String(i).padStart(2, "0");
      const val = Number((freqMap && freqMap[key]) || 0);
      if (val > maxVal) maxVal = val;
      nums.push({ key, val, num: i });
    }

    const reds = new Set([1,2,6,7,11,12,13,16,17,21,22]);
    const greens = new Set([5,10,15,20,25]);

    const padX = 12;
    const padTop = 18;
    const padBottom = 26;
    const chartW = width - padX * 2;
    const chartH = height - padTop - padBottom;
    const slotW = chartW / 25;
    const barW = Math.max(5, slotW - 4);

    // Subtle baseline
    ctx.strokeStyle = "#d1d5db";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padX, padTop + chartH);
    ctx.lineTo(width - padX, padTop + chartH);
    ctx.stroke();

    nums.forEach((item, idx) => {
      const x = padX + idx * slotW + (slotW - barW) / 2;
      const barH = item.val === 0 ? 3 : Math.max(8, (item.val / maxVal) * chartH);
      const y = padTop + chartH - barH;

      const color = reds.has(item.num)
        ? "#e53935"
        : greens.has(item.num)
          ? "#2e7d32"
          : "#0288d1";

      ctx.fillStyle = item.val === 0 ? "#cbd5e1" : color;
      ctx.beginPath();
      const r = 3;
      ctx.moveTo(x + r, y);
      ctx.lineTo(x + barW - r, y);
      ctx.quadraticCurveTo(x + barW, y, x + barW, y + r);
      ctx.lineTo(x + barW, padTop + chartH);
      ctx.lineTo(x, padTop + chartH);
      ctx.lineTo(x, y + r);
      ctx.quadraticCurveTo(x, y, x + r, y);
      ctx.fill();

      if (item.val > 0) {
        ctx.fillStyle = "#334155";
        ctx.font = "bold 9px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(String(item.val), x + barW / 2, y - 4);
      }

      ctx.fillStyle = "#475569";
      ctx.font = "bold 9px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(item.key, x + barW / 2, padTop + chartH + 14);
    });
  }
};
