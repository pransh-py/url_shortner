// Independent of the hero: the sky keeps moving through every native page and section.
(() => {
  const canvas = document.querySelector('.starfield');
  const field = canvas?.closest('.sky');
  const context = canvas?.getContext('2d');
  if (!context || !field) return;

  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const palette = ['#eef8ff', '#aaceff', '#8faee3', '#b4dafa'];
  const stars = [];
  let width = 0;
  let height = 0;
  let frame = 0;
  let resizeFrame = 0;
  let lastTick = 0;
  let elapsed = 0;
  let seed = 87643;
  const random = () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  };

  // Cache the small glows; no per-frame gradients, filters, DOM writes or large blur passes.
  const glows = palette.map(color => {
    const sprite = document.createElement('canvas');
    sprite.width = sprite.height = 48;
    const paint = sprite.getContext('2d');
    if (!paint) return null;
    const halo = paint.createRadialGradient(24, 24, 0, 24, 24, 24);
    halo.addColorStop(0, '#ffffff');
    halo.addColorStop(0.08, color);
    halo.addColorStop(0.22, `${color}88`);
    halo.addColorStop(0.5, `${color}22`);
    halo.addColorStop(1, `${color}00`);
    paint.fillStyle = halo;
    paint.fillRect(0, 0, 48, 48);
    return sprite;
  });

  const addStar = () => {
    // Place distant points in a loose diagonal arm; keep the foreground scattered.
    // This distribution is computed at creation only, never during the draw loop.
    const clustered = random() < 0.3;
    const along = random();
    const depth = random() ** (clustered ? 3 : 2);
    const glintPeriod = 4 + random() * 5;
    return {
      x: clustered ? along * width : random() * (width + 32) - 16,
      y: clustered ? (0.88 - 0.76 * along + (random() + random() + random() - 1.5) * 0.15) * height : random() * (height + 32) - 16,
      depth,
      size: 0.55 + depth * 0.85,
      speed: 0.6 + depth * 7.5,
      alpha: clustered ? 0.22 + depth * 0.32 : 0.28 + depth * 0.5,
      phase: random() * Math.PI * 2,
      frequency: 0.4 + random() * 0.8,
      color: Math.floor(random() * palette.length),
      glint: random() < 0.04 && depth > 0.45,
      glintPeriod,
      glintPhase: random() * glintPeriod
    };
  };

  const draw = delta => {
    elapsed += delta;
    const animateGlints = delta > 0 && !reducedMotion.matches;
    context.clearRect(0, 0, width, height);
    for (const star of stars) {
      star.x -= star.speed * delta * 0.5;
      star.y += star.speed * delta * 0.22;
      if (star.x < -16) star.x += width + 32;
      if (star.y > height + 16) star.y -= height + 32;
      const wave = Math.sin(elapsed * star.frequency + star.phase);
      const shimmer = star.depth > 0.4 ? 0.72 + wave * 0.28 : 0.8 + wave * 0.2;
      let glint = 0;
      if (animateGlints && star.glint) {
        const phase = ((elapsed + star.glintPhase) % star.glintPeriod) / star.glintPeriod;
        if (phase < 0.12) glint = Math.sin(Math.PI * phase / 0.12) ** 2;
      }
      context.globalAlpha = Math.min(1, star.alpha * shimmer + 0.55 * glint);
      context.fillStyle = palette[star.color];
      if ((star.depth > 0.65 || glint > 0) && glows[star.color]) {
        const diameter = (4 + star.depth * 4.5) * (1 + 0.9 * glint);
        context.drawImage(glows[star.color], star.x - diameter / 2, star.y - diameter / 2, diameter, diameter);
        context.fillRect(star.x - star.size / 2, star.y - star.size / 2, star.size, star.size);
        if (glint > 0) {
          const arm = 3 + 6 * glint;
          context.globalAlpha = 0.5 * glint;
          context.fillRect(star.x - arm, star.y - 0.3, arm * 2, 0.6);
          context.fillRect(star.x - 0.3, star.y - arm, 0.6, arm * 2);
        } else if (star.depth > 0.96) {
          context.globalAlpha *= 0.3;
          context.fillRect(star.x - 3, star.y - 0.3, 6, 0.6);
          context.fillRect(star.x - 0.3, star.y - 3, 0.6, 6);
        }
      } else {
        context.fillRect(star.x, star.y, star.size, star.size);
      }
    }
    context.globalAlpha = 1;
  };

  const fit = () => {
    const nextWidth = canvas.clientWidth;
    const nextHeight = canvas.clientHeight;
    if (!nextWidth || !nextHeight) return;
    if (width === nextWidth && height === nextHeight) return;
    for (const star of stars) {
      star.x *= nextWidth / width;
      star.y *= nextHeight / height;
    }
    width = nextWidth;
    height = nextHeight;
    const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    const count = Math.min(1800, Math.max(160, Math.round(width * height / 780)));
    stars.length = Math.min(stars.length, count);
    while (stars.length < count) stars.push(addStar());
    draw(0);
    field.classList.add('has-starfield');
  };

  const tick = now => {
    if (document.hidden || reducedMotion.matches || !canvas.isConnected) {
      frame = 0;
      return;
    }
    // The slow drift stays smooth at 30 fps and leaves time for link creation and scrolling.
    if (!lastTick || now - lastTick >= 32) {
      draw(lastTick ? Math.min((now - lastTick) / 1000, 0.1) : 0);
      lastTick = now;
    }
    frame = window.requestAnimationFrame(tick);
  };
  const stop = () => {
    window.cancelAnimationFrame(frame);
    frame = 0;
    lastTick = 0;
  };
  const sync = () => {
    stop();
    field.classList.toggle('paused', document.hidden);
    if (!document.hidden) {
      fit();
      draw(0);
      if (!reducedMotion.matches) frame = window.requestAnimationFrame(tick);
    }
  };
  const queueFit = () => {
    window.cancelAnimationFrame(resizeFrame);
    resizeFrame = window.requestAnimationFrame(fit);
  };
  if ('ResizeObserver' in window) new ResizeObserver(queueFit).observe(field);
  else window.addEventListener('resize', queueFit, { passive: true });
  reducedMotion.addEventListener('change', sync);
  document.addEventListener('visibilitychange', sync);
  window.addEventListener('pagehide', stop);
  window.addEventListener('pageshow', sync);
  sync();
})();
