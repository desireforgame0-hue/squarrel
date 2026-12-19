/* Lightweight Web Audio synthesizer (no external mp3 files needed) */
window.SquarrelAudio = (function () {
  let ctx = null;
  let enabled = true;

  function ensureCtx() {
    if (!enabled) return null;
    if (!ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      ctx = new AC();
    }
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    return ctx;
  }

  function tone(freq, dur, type = "sine", gainVal = 0.08, delay = 0) {
    const c = ensureCtx();
    if (!c) return;
    const osc = c.createOscillator();
    const gain = c.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, c.currentTime + delay);
    gain.gain.setValueAtTime(gainVal, c.currentTime + delay);
    gain.gain.exponentialRampToValueAtTime(0.001, c.currentTime + delay + dur);
    osc.connect(gain);
    gain.connect(c.destination);
    osc.start(c.currentTime + delay);
    osc.stop(c.currentTime + delay + dur + 0.01);
  }

  return {
    setEnabled(v) { enabled = !!v; },
    click() { tone(580, 0.06, "triangle", 0.05); },
    select() { tone(660, 0.07, "sine", 0.06); tone(880, 0.06, "sine", 0.04, 0.03); },
    bet() { tone(523.25, 0.09, "triangle", 0.07); tone(659.25, 0.09, "triangle", 0.07, 0.06); tone(783.99, 0.14, "sine", 0.08, 0.12); },
    tick(urgent) { tone(urgent ? 940 : 420, 0.05, "square", urgent ? 0.045 : 0.02); },
    win() {
      [523.25, 659.25, 783.99, 1046.5].forEach((f, i) => tone(f, 0.22, "triangle", 0.09, i * 0.08));
    },
    reveal() { tone(440, 0.12, "sine", 0.06); tone(587.33, 0.18, "triangle", 0.07, 0.08); },
    error() { tone(210, 0.18, "sawtooth", 0.05); }
  };
})();
