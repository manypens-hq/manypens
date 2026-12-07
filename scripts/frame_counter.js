// Frame counter and arrival measurement for the load test.
//
// Runs in the measuring browser in the open board: either injected by scripts/load_test.py (Playwright) or copied
// by hand into the console of the developer tools. It only uses the measuring interface of the editor
// (window.__manypensMeasure, window.__manypensProbe) and changes nothing on the board. Only the test build of the web
// interface has that interface (npm run build:test, which scripts/dev.sh runs; web/draw/board/testHooks.ts), not the
// build of a package.
//
//   manypensProbeStart()        collect arrival times of changed properties (latency in the measuring browser)
//   manypensProbeStop()         the collected arrivals as a list {id, field, value, t} (t = Date.now() in ms)
//   await manypensFrames()      30 s of panning and zooming along the fixed sequence; the result holds the
//                               average frames per second and the frames for each second
//
// By hand: copy the result to the clipboard with copy(JSON.stringify(await manypensFrames())) and the arrivals
// with copy(JSON.stringify(manypensProbeStop())); load_test.py --browser-log <file> evaluates them.

(function () {
  const W = 20000; // board area 0 to 20,000 × 0 to 10,000
  const H = 10000;
  const CX = W / 2;
  const CY = H / 2;
  const DURATION = 30000;

  function measure() {
    const m = window.__manypensMeasure;
    if (!m) throw new Error("No board open, or not the test build of the web interface (window.__manypensMeasure is missing)");
    return m;
  }

  /** View whose center is (x, y) at zoom z. */
  function centered(m, x, y, z) {
    const { width, height } = m.size();
    return { x: x - width / (2 * z), y: y - height / (2 * z), zoom: z };
  }

  /** The sequence: time t in ms → center and zoom. */
  function at(t) {
    if (t < 10000) {
      // circle with radius 800, one revolution in 10 s, at 100 %
      const a = (2 * Math.PI * t) / 10000;
      return { x: CX + 800 * Math.cos(a), y: CY + 800 * Math.sin(a), z: 1 };
    }
    if (t < 20000) {
      // continuous 100 % → 25 % → 100 %, two passes, around the center; geometric, so that it looks even
      const u = ((t - 10000) % 5000) / 5000; // one pass takes 5 s
      const f = u < 0.5 ? u * 2 : (1 - u) * 2; // 0 → 1 → 0
      return { x: CX + 800, y: CY, z: Math.pow(0.25, f) };
    }
    // straight line across 8,000 units and back, at 50 %
    const u = (t - 20000) / 10000;
    const f = u < 0.5 ? u * 2 : (1 - u) * 2;
    return { x: CX - 4000 + 8000 * f, y: CY, z: 0.5 };
  }

  let arrivals = null;
  window.manypensProbeStart = function () {
    arrivals = [];
    window.__manypensProbe = (c) => arrivals.push(c);
  };
  window.manypensProbeStop = function () {
    delete window.__manypensProbe;
    const out = arrivals || [];
    arrivals = null;
    return out;
  };

  window.manypensFrames = function () {
    const m = measure();
    return new Promise((resolve) => {
      const start = performance.now();
      const drawsAtStart = m.draws();
      const perSecond = [];
      let second = 0;
      let drawsAtSecond = drawsAtStart;
      let longest = 0;
      let last = start;
      function step(now) {
        const t = now - start;
        longest = Math.max(longest, now - last);
        last = now;
        while (t >= (second + 1) * 1000 && second < 30) {
          const d = m.draws();
          perSecond.push(d - drawsAtSecond);
          drawsAtSecond = d;
          second++;
        }
        if (t >= DURATION) {
          const draws = m.draws() - drawsAtStart;
          const seconds = t / 1000;
          resolve({
            fps: Math.round((draws / seconds) * 10) / 10,
            frames: draws,
            seconds: Math.round(seconds * 100) / 100,
            perSecond,
            longestFrameMs: Math.round(longest),
            viewport: m.size(),
            devicePixelRatio: window.devicePixelRatio,
            userAgent: navigator.userAgent,
          });
          return;
        }
        const p = at(t);
        m.setView(centered(m, p.x, p.y, p.z));
        requestAnimationFrame(step);
      }
      m.setView(centered(m, at(0).x, at(0).y, 1));
      requestAnimationFrame(step);
    });
  };
})();
