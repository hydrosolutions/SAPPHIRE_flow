const stage = document.querySelector(".water-stage");
const canvas = stage?.querySelector("canvas");
const context = canvas?.getContext("2d");
const toggle = document.querySelector(".water-toggle");

if (context && toggle) {
  const wetTitle = stage.querySelector(".water-title-surface");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const segments = 72;
  let width = 0;
  let height = 0;
  let scale = 1;
  let elapsed = 0;
  let lastFrame = null;
  let frame = null;
  let visible = false;
  let paused = false;

  function surface(x, level, phase) {
    const amplitude = Math.min(15, height * 0.055);
    const swell = Math.sin(x / 112 + elapsed * 0.9 + phase);
    const ripple = Math.sin(x / 39 - elapsed * 1.65 + phase);
    const crest = Math.sin(x / 17 + elapsed * 2.6);
    return level + amplitude * (0.68 * swell + 0.25 * ripple + 0.1 * crest);
  }

  function waterPath(level, phase, trackSurface = false) {
    context.beginPath();
    const points = [];
    for (let index = 0; index <= segments; index += 1) {
      const x = width * index / segments;
      const y = surface(x, level, phase);
      if (index === 0) context.moveTo(x, y);
      else context.lineTo(x, y);
      if (trackSurface) {
        points.push(`${(100 * x / width).toFixed(2)}% ${(100 * y / height).toFixed(2)}%`);
      }
    }
    return points;
  }

  function finishWater(fill) {
    context.lineTo(width, height);
    context.lineTo(0, height);
    context.closePath();
    context.fillStyle = fill;
    context.fill();
  }

  function draw() {
    if (width === 0 || height === 0) return;
    context.setTransform(scale, 0, 0, scale, 0, 0);
    const sky = context.createLinearGradient(0, 0, 0, height);
    sky.addColorStop(0, "#eef3f6");
    sky.addColorStop(1, "#dce8f0");
    context.fillStyle = sky;
    context.fillRect(0, 0, width, height);

    const level = height * (0.49 + 0.18 * Math.sin(elapsed * 0.31)
      + 0.028 * Math.sin(elapsed * 1.13));
    waterPath(level - 16, 2.8);
    finishWater("#92c4e5");
    waterPath(level - 8, -1.4);
    finishWater("#4b99cf");

    const water = context.createLinearGradient(0, level, 0, height);
    water.addColorStop(0, "#1968a8");
    water.addColorStop(0.55, "#145e9f");
    water.addColorStop(1, "#125c9c");
    const front = waterPath(level, 0, true);
    context.strokeStyle = "#c0e4f6";
    context.lineWidth = 1.5;
    context.stroke();
    finishWater(water);

    wetTitle.style.clipPath = `polygon(${front.join(", ")}, 100% 100%, 0% 100%)`;
    wetTitle.hidden = false;
  }

  function resize() {
    width = stage.clientWidth;
    height = stage.clientHeight;
    scale = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    draw();
  }

  function animate(now) {
    if (lastFrame !== null) elapsed += Math.min((now - lastFrame) / 1000, 0.05);
    lastFrame = now;
    draw();
    frame = window.requestAnimationFrame(animate);
  }

  function updateMotion() {
    const shouldPlay = visible && !document.hidden && !paused && !reducedMotion.matches;
    toggle.hidden = reducedMotion.matches;
    const label = paused ? toggle.dataset.play : toggle.dataset.pause;
    toggle.setAttribute("aria-label", label);
    toggle.title = label;
    toggle.dataset.paused = String(paused);
    if (shouldPlay && frame === null) {
      lastFrame = null;
      frame = window.requestAnimationFrame(animate);
    } else if (!shouldPlay && frame !== null) {
      window.cancelAnimationFrame(frame);
      frame = null;
    }
  }

  const intersection = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    updateMotion();
  });
  intersection.observe(stage);
  new ResizeObserver(resize).observe(stage);
  document.addEventListener("visibilitychange", updateMotion);
  reducedMotion.addEventListener("change", updateMotion);
  toggle.addEventListener("click", () => {
    paused = !paused;
    updateMotion();
  });

  resize();
  updateMotion();
}
