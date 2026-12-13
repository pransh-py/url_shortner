// Refresh starts a new shortening task. A shared fragment still opens its
// section on a direct visit, and link detail pages keep their own URL.
const refreshHome = location.pathname === "/" &&
  performance.getEntriesByType("navigation")[0]?.type === "reload";
if (refreshHome) {
  const previousRestoration = history.scrollRestoration;
  history.scrollRestoration = "manual";
  if (location.hash) history.replaceState(history.state, "", location.pathname + location.search);
  window.scrollTo(0, 0);
  window.addEventListener("pageshow", () => {
    requestAnimationFrame(() => {
      if (!location.hash) window.scrollTo(0, 0);
      history.scrollRestoration = previousRestoration;
    });
  }, { once: true });
}

// Keep optional motion independent of link creation and of the site's security policy.
document.documentElement.classList.add("m-enter");
setTimeout(() => document.documentElement.classList.add("m-enter-done"), 700);
void import("./motion/motion.js");

const toggle = document.getElementById("menu-toggle");
const navigation = document.getElementById("navigation");
function setMenu(open) {
  toggle.setAttribute("aria-expanded", String(open));
  toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
  navigation.classList.toggle("open", open);
}
toggle.addEventListener("click", () => setMenu(!navigation.classList.contains("open")));
document.addEventListener("click", event => {
  if (!toggle.contains(event.target)) setMenu(false);
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && navigation.classList.contains("open")) {
    setMenu(false);
    toggle.focus();
  }
});
document.addEventListener("focusin", event => {
  if (!event.target.closest(".nav")) setMenu(false);
});

const dialog = document.getElementById("diagram-view");
const diagrams = document.querySelectorAll("[data-diagram]");
const download = document.getElementById("download-drawing");
const picture = document.getElementById("map-image");
const phone = picture.querySelector("source");
const map = picture.querySelector("img");
const applicationAlt = map.alt;
const awsAlt = "GitHub Actions uses AWS IAM, ECR and Systems Manager to deploy to EC2. " +
  "Caddy, FastAPI, PostgreSQL, Redis and the worker share one host. SQS queues events and S3 stores backups.";

for (const button of diagrams) {
  button.addEventListener("click", () => {
    const name = button.dataset.diagram;
    const aws = name === "aws";
    for (const option of diagrams) option.setAttribute("aria-pressed", String(option === button));
    phone.width = aws ? 739 : 638;
    phone.height = aws ? 1294 : 780;
    phone.srcset = "/assets/" + name + "-mobile.svg";
    map.width = aws ? 1636 : 1252;
    map.height = aws ? 902 : 633;
    map.alt = aws ? awsAlt : applicationAlt;
    map.src = "/assets/" + name + ".svg";
    download.href = "/assets/" + name + ".excalidraw";
    download.download = aws ? "url-ly-aws.excalidraw" : "url-ly-application.excalidraw";
    download.setAttribute("aria-label", aws ? "Download AWS Excalidraw" : "Download application Excalidraw");
  });
}

document.getElementById("zoom-diagram").addEventListener("click", () => {
  const full = dialog.querySelector("img");
  full.src = map.src;
  full.alt = map.alt;
  full.width = map.width;
  full.height = map.height;
  dialog.showModal();
  dialog.querySelector(".zoom-scroll").scrollTo(0, 0);
});
dialog.querySelector("button").addEventListener("click", () => dialog.close());
dialog.addEventListener("click", event => {
  if (event.target === dialog) dialog.close();
});

// Each topic is an ordinary fragment link so back, forward and deep links work.
const topics = [...document.querySelectorAll(".topics a")];
const docs = document.getElementById("docs");
function showChapter() {
  const requested = topics.find(link => link.hash === location.hash);
  const chosen = requested || topics[0];
  for (const link of topics) {
    const panel = document.getElementById(link.hash.slice(1));
    panel.hidden = link !== chosen;
    if (link === chosen) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
  if (requested) docs.scrollIntoView();
}

for (const link of topics) {
  link.addEventListener("click", event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (link.hash !== location.hash) history.pushState(null, "", link.hash);
    showChapter();
    document.getElementById(link.hash.slice(1)).focus({ preventScroll: true });
  });
}
window.addEventListener("hashchange", showChapter);
showChapter();

// On a cold visit, the session lookup and the browser's own scroll restoration
// may finish after the chapter opens. Restore only the original deep link.
const initialHash = location.hash;
if (initialHash) {
  window.addEventListener("pageshow", () => {
    requestAnimationFrame(() => {
      if (initialHash !== location.hash) return;
      if (topics.some(link => link.hash === initialHash)) docs.scrollIntoView();
      else if (["#docs", "#architecture", "#contribute"].includes(initialHash)) {
        document.getElementById(initialHash.slice(1)).scrollIntoView();
      }
    });
  }, { once: true });
}
