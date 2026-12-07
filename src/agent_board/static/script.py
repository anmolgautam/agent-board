"""The page's one inline script (allowed by its CSP hash): theme, phone tabs, live refresh, keys.

It only reads: it fetches the current page again, never posts, and changes nothing on the board.
"""

SCRIPT = r"""
(() => {
  const root = document.documentElement;
  const saved = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) {
      try { if (value) localStorage.setItem(key, value); else localStorage.removeItem(key); } catch { /* private mode */ }
    },
  };

  // Theme: follow the system (CSS media query, live) unless the owner picked light or dark.
  const themes = [null, "light", "dark"];
  let theme = saved.get("ab-theme");
  if (!themes.includes(theme)) theme = null;
  function applyTheme() {
    if (theme) root.setAttribute("data-theme", theme); else root.removeAttribute("data-theme");
    const button = document.getElementById("theme-btn");
    if (button) button.setAttribute("aria-label", "Theme: " + (theme || "system") + " (t)");
  }
  function cycleTheme() {
    theme = themes[(themes.indexOf(theme) + 1) % themes.length];
    saved.set("ab-theme", theme);
    applyTheme();
  }
  applyTheme();

  document.addEventListener("DOMContentLoaded", () => {
    const body = document.body;
    const phone = matchMedia("(max-width: 759px)");
    const served = new Map();
    for (const region of document.querySelectorAll("[data-live]")) served.set(region.id, region.innerHTML);
    const userOpen = new Map();
    let polling = false;

    // Phone: one pane at a time.
    function setTab(tab) {
      body.dataset.tab = tab;
      for (const button of document.querySelectorAll(".tabbar button")) {
        if (button.dataset.tab === tab) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
      }
    }
    document.addEventListener("click", event => {
      const tabButton = event.target.closest(".tabbar button");
      if (tabButton) {
        setTab(tabButton.dataset.tab);
        if (phone.matches) window.scrollTo(0, tabButton.dataset.tab === "feed" ? document.body.scrollHeight : 0);
        return;
      }
      if (event.target.closest("#theme-btn")) { cycleTheme(); return; }
      if (event.target.closest("#menu-btn")) { setSide(!body.classList.contains("side-open")); return; }
      if (body.classList.contains("side-open") && !event.target.closest(".side")) setSide(false);
    });

    // Tablet: the sidebar is an overlay.
    function setSide(open) {
      body.classList.toggle("side-open", open);
      const button = document.getElementById("menu-btn");
      if (button) button.setAttribute("aria-expanded", String(open));
    }

    // Remember what the owner opened or closed, so a live refresh keeps it.
    document.addEventListener("toggle", event => {
      if (event.target.id) userOpen.set(event.target.id, event.target.open);
    }, true);

    // Local times, with the date when not today.
    const hm = new Intl.DateTimeFormat(undefined, {hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
    const day = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric"});
    const full = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "short"});
    function formatTimes(scope) {
      const today = new Date().toDateString();
      for (const node of scope.querySelectorAll("time[datetime]")) {
        const date = new Date(node.getAttribute("datetime"));
        if (Number.isNaN(date.getTime())) continue;
        node.textContent = (date.toDateString() === today ? "" : day.format(date) + " ") + hm.format(date);
        node.title = full.format(date);
      }
    }

    // Channel links filter the overview list and feed: /#channel=<name>.
    function selectedChannel() {
      const match = /^#channel=(.*)$/.exec(location.hash);
      if (!match) return null;
      try { return decodeURIComponent(match[1]); } catch { return null; }
    }
    function applyChannel() {
      if (body.dataset.view !== "overview") return;
      const channel = selectedChannel();
      for (const node of document.querySelectorAll("#tasks [data-channel], #feed [data-channel]")) {
        node.hidden = channel !== null && node.dataset.channel !== channel;
      }
      for (const group of document.querySelectorAll("#tasks .grp")) {
        const shown = [...group.querySelectorAll("li[data-channel]")].filter(row => !row.hidden).length;
        group.hidden = shown === 0;
        const count = group.querySelector(".n");
        if (count) count.textContent = String(shown);
      }
      for (const link of document.querySelectorAll(".channel-link")) {
        link.classList.toggle("on", link.dataset.channel === channel);
      }
      const title = document.getElementById("ch-title");
      if (title) title.textContent = channel === null ? title.dataset.all : channel;
      const count = document.getElementById("ch-count");
      if (count) {
        const shown = [...document.querySelectorAll("#tasks li[data-channel]")].filter(row => !row.hidden).length;
        count.textContent = shown + (shown === 1 ? " task" : " tasks");
      }
    }
    function onChannelChange() {
      applyChannel();
      // Only overview channel links change the view; a local #e-N link keeps the pane it targets.
      if (body.dataset.view !== "overview" || selectedChannel() === null) return;
      setSide(false);
      if (phone.matches) { setTab("tasks"); window.scrollTo(0, 0); }
    }
    window.addEventListener("hashchange", onChannelChange);

    function pinFeed(feed) { if (feed) feed.scrollTop = feed.scrollHeight; }
    function feedAtBottom() {
      const feed = document.getElementById("feed");
      return !feed || feed.scrollHeight - feed.scrollTop - feed.clientHeight < 24;
    }

    // Keys: j/k move between tasks, Enter opens (native link), t theme, Esc closes the overlay.
    document.addEventListener("keydown", event => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.key === "j" || event.key === "k") {
        const rows = [...document.querySelectorAll("a.row")].filter(row => row.offsetParent !== null);
        if (!rows.length) return;
        let index = rows.indexOf(document.activeElement);
        if (index < 0) index = rows.findIndex(row => row.getAttribute("aria-current") === "page");
        const step = event.key === "j" ? 1 : -1;
        const next = rows[index < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, index + step))];
        next.focus();
        next.scrollIntoView({block: "nearest"});
        event.preventDefault();
      } else if (event.key === "t") {
        cycleTheme();
      } else if (event.key === "Escape") {
        setSide(false);
      }
    });

    const notice = document.getElementById("refresh-status");

    function endSession() {
      clearInterval(refreshTimer);
      notice.textContent = "Session ended. Run board open in your terminal.";
    }

    function focusedLink(region) {
      const active = document.activeElement;
      if (!active || !region.contains(active)) return null;
      const disclosure = active.tagName === "SUMMARY" ? active.closest("details[id]") : null;
      return {id: active.id, href: active.getAttribute("href"), summaryOf: disclosure ? disclosure.id : null};
    }
    function refocus(region, previous) {
      if (!previous) return;
      if (previous.summaryOf) {
        for (const details of region.querySelectorAll("details[id]")) {
          if (details.id === previous.summaryOf && details.querySelector("summary")) {
            details.querySelector("summary").focus({preventScroll: true});
            return;
          }
        }
      }
      for (const node of region.querySelectorAll("[id], [href]")) {
        if ((previous.id && node.id === previous.id) || (!previous.id && previous.href && node.getAttribute("href") === previous.href)) {
          node.focus({preventScroll: true});
          return;
        }
      }
    }

    async function updatePage(response) {
      const html = await response.text();
      const next = new DOMParser().parseFromString(html, "text/html");
      const pinned = feedAtBottom();
      for (const region of document.querySelectorAll("[data-live]")) {
        const replacement = next.getElementById(region.id);
        if (!replacement || replacement.innerHTML === served.get(region.id)) continue;
        served.set(region.id, replacement.innerHTML);
        const previous = focusedLink(region);
        region.replaceChildren(...replacement.childNodes);
        for (const details of region.querySelectorAll("details[id]")) {
          if (userOpen.has(details.id)) details.open = userOpen.get(details.id);
        }
        formatTimes(region);
        refocus(region, previous);
        if (region.id === "feed" && pinned) pinFeed(region);
      }
      applyChannel();
      setTab(body.dataset.tab);
    }

    const refreshTimer = setInterval(async () => {
      if (polling) return;
      polling = true;
      try {
        const response = await fetch(window.location.href, {signal: AbortSignal.timeout(8000)});
        if (response.redirected) {
          endSession();
        } else if (response.ok) {
          await updatePage(response);
        }
      } catch {
        // A later poll can recover from a temporary disconnect.
      } finally {
        polling = false;
      }
    }, 3000);

    setTab(body.dataset.defaultTab || "tasks");
    formatTimes(document);
    applyChannel();
    applyTheme();
    pinFeed(document.getElementById("feed"));
  });
})();
"""
