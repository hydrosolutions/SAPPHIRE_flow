const opening = document.querySelector(".home-heading");
const toggle = opening.querySelector(".water-toggle");
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

let inView = false;
let pausedByReader = false;

function updateMotion() {
  const motionAllowed = !reducedMotion.matches;
  opening.classList.toggle("water-enabled", motionAllowed);
  opening.classList.toggle("water-playing", motionAllowed && inView && !document.hidden && !pausedByReader);
  toggle.hidden = !motionAllowed;
  toggle.textContent = pausedByReader ? "Play water animation" : "Pause water animation";
}

const observer = new IntersectionObserver(([entry]) => {
  inView = entry.isIntersecting;
  updateMotion();
});

observer.observe(opening);
reducedMotion.addEventListener("change", updateMotion);
document.addEventListener("visibilitychange", updateMotion);
toggle.addEventListener("click", () => {
  pausedByReader = !pausedByReader;
  updateMotion();
});

updateMotion();
