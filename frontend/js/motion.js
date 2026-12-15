/**
 * NTU EduBot — Quiet, Tactile GSAP Motion Helpers (ntu-gsap-motion)
 * Strictly uses damped curves (power2.out, power3.out, power2.inOut)
 * and honors prefers-reduced-motion. Never uses bounce or elastic eases.
 */

(function (global) {
  "use strict";

  if (typeof window !== "undefined" && typeof window.gsap !== "undefined" && typeof window.Flip !== "undefined") {
    try {
      window.gsap.registerPlugin(window.Flip);
    } catch {
      // Ignore duplicate plugin registration
    }
  }

  function prefersReducedMotion() {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

/**
 * FLIP sliding pill transition for navigation mode switches and segmented tabs.
 * @param {HTMLElement|null} pillEl
 * @param {HTMLElement|null} targetBtn
 * @param {boolean} immediate
 */
function slidePill(pillEl, targetBtn, immediate = false) {
  if (!pillEl || !targetBtn) return;

  const newX = targetBtn.offsetLeft;
  const newY = targetBtn.offsetTop;
  const newW = targetBtn.offsetWidth;
  const newH = targetBtn.offsetHeight;

  if (newW === 0 || newH === 0) return;

  const oldX = pillEl.offsetLeft;
  const oldY = pillEl.offsetTop;
  const oldW = pillEl.offsetWidth || newW;
  const oldH = pillEl.offsetHeight || newH;

  const hasGsap = typeof window.gsap !== "undefined";
  if (hasGsap) {
    window.gsap.killTweensOf(pillEl);
  }

  pillEl.style.left = `${newX}px`;
  pillEl.style.top = `${newY}px`;
  pillEl.style.width = `${newW}px`;
  pillEl.style.height = `${newH}px`;

  if (!hasGsap || immediate || prefersReducedMotion() || oldW === 0 || oldH === 0) {
    if (hasGsap) {
      window.gsap.set(pillEl, { clearProps: "transform" });
    }
    return;
  }

  const dx = oldX - newX;
  const dy = oldY - newY;
  const sx = oldW / newW;
  const sy = oldH / newH;

  window.gsap.set(pillEl, {
    transformOrigin: "0 0",
    x: dx,
    y: dy,
    scaleX: sx,
    scaleY: sy,
  });
  window.gsap.to(pillEl, {
    x: 0,
    y: 0,
    duration: 0.4,
    ease: "power3.out",
  });
  window.gsap.to(pillEl, {
    scaleX: 1,
    scaleY: 1,
    duration: 0.46,
    ease: "power2.inOut",
    onComplete: () => window.gsap.set(pillEl, { clearProps: "transform" }),
  });
}

/**
 * Masked vertical title swap without horizontal layout shift.
 * @param {HTMLElement|null} titleEl
 * @param {string} nextText
 */
function swapTitle(titleEl, nextText) {
  if (!titleEl) return;

  const hasGsap = typeof window.gsap !== "undefined";
  if (hasGsap) {
    window.gsap.killTweensOf(titleEl);
  }

  if (titleEl.textContent === nextText) {
    if (hasGsap) {
      window.gsap.set(titleEl, { opacity: 1, y: 0, yPercent: 0, clearProps: "opacity,transform" });
    }
    return;
  }

  titleEl.textContent = nextText;

  if (!hasGsap || prefersReducedMotion()) {
    return;
  }

  window.gsap.fromTo(
    titleEl,
    { opacity: 0.35, y: 4 },
    {
      opacity: 1,
      y: 0,
      duration: 0.18,
      ease: "power2.out",
      clearProps: "opacity,transform",
    }
  );
}

/**
 * Rolling numeric counter with tabular-nums stability.
 * @param {HTMLElement|null} el
 * @param {number} targetValue
 * @param {string} suffix
 * @param {number} decimals
 */
function animateCounter(el, targetValue, suffix = "", decimals = 0) {
  if (!el) return;

  const formatter = new Intl.NumberFormat("vi-VN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });

  const current = parseFloat(el.dataset.value || "0");
  el.dataset.value = String(targetValue);

  if (el._counterTween) {
    el._counterTween.kill();
    el._counterTween = null;
  }

  if (typeof window.gsap === "undefined" || prefersReducedMotion()) {
    el.textContent = `${formatter.format(targetValue)}${suffix}`;
    return;
  }

  const state = { val: Number.isFinite(current) ? current : 0 };
  el._counterTween = window.gsap.to(state, {
    val: targetValue,
    duration: 0.65,
    ease: "power2.out",
    onUpdate: () => {
      const displayVal =
        decimals > 0
          ? Number(state.val.toFixed(decimals))
          : Math.round(state.val);
      el.textContent = `${formatter.format(displayVal)}${suffix}`;
    },
    onComplete: () => {
      el.textContent = `${formatter.format(targetValue)}${suffix}`;
      el._counterTween = null;
    },
  });
}

/**
 * Subtle staggered reveal for suggestion cards and source citations.
 * Never call this on SSE streaming tokens.
 * @param {NodeList|HTMLElement[]|HTMLElement|null} targets
 */
function staggerReveal(targets) {
  if (!targets || typeof window.gsap === "undefined" || prefersReducedMotion()) return;
  if (typeof targets.length === "number" && targets.length === 0) return;

  window.gsap.killTweensOf(targets);
  window.gsap.fromTo(
    targets,
    { y: 10, opacity: 0 },
    {
      y: 0,
      opacity: 1,
      duration: 0.32,
      stagger: 0.045,
      ease: "power2.out",
      clearProps: "transform",
    }
  );
  }

  global.NTUMotion = {
    prefersReducedMotion,
    slidePill,
    swapTitle,
    animateCounter,
    staggerReveal,
  };
})(window);
