/* Music Play web player - UI, routing and views.
   Playback itself lives in player.js, downloads in offline.js. */

(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const TOKEN_KEY = "music_play_token";
  const AUTH_DB = "music-play-auth";

  function persistToken(token) {
    if (!token) return;
    try {
      localStorage.setItem(TOKEN_KEY, token);
    } catch (error) {
      /* private mode */
    }
    try {
      const request = indexedDB.open(AUTH_DB, 1);
      request.onupgradeneeded = () => request.result.createObjectStore("kv");
      request.onsuccess = () => {
        const tx = request.result.transaction("kv", "readwrite");
        tx.objectStore("kv").put(token, "token");
      };
    } catch (error) {
      /* ignore */
    }
  }

  function clearToken() {
    try {
      localStorage.removeItem(TOKEN_KEY);
    } catch (error) {
      /* ignore */
    }
    return new Promise((resolve) => {
      let finished = false;
      const done = () => {
        if (finished) return;
        finished = true;
        resolve();
      };
      try {
        const request = indexedDB.open(AUTH_DB, 1);
        request.onerror = () => done();
        request.onupgradeneeded = () => request.result.createObjectStore("kv");
        request.onsuccess = () => {
          try {
            const tx = request.result.transaction("kv", "readwrite");
            tx.objectStore("kv").delete("token");
            tx.oncomplete = () => done();
            tx.onerror = () => done();
          } catch (error) {
            done();
          }
        };
      } catch (error) {
        done();
      }
      setTimeout(done, 400);
    });
  }

  function readStoredToken() {
    try {
      return localStorage.getItem(TOKEN_KEY);
    } catch (error) {
      return null;
    }
  }

  function restoreTokenFromIdb() {
    return new Promise((resolve) => {
      if (readStoredToken()) {
        resolve(readStoredToken());
        return;
      }
      let finished = false;
      const done = (value) => {
        if (finished) return;
        finished = true;
        resolve(value || null);
      };
      try {
        const request = indexedDB.open(AUTH_DB, 1);
        request.onerror = () => done(null);
        request.onupgradeneeded = () => request.result.createObjectStore("kv");
        request.onsuccess = () => {
          try {
            const tx = request.result.transaction("kv", "readonly");
            const get = tx.objectStore("kv").get("token");
            get.onsuccess = () => {
              const token = get.result;
              if (token) persistToken(token);
              done(token || null);
            };
            get.onerror = () => done(null);
          } catch (error) {
            done(null);
          }
        };
      } catch (error) {
        done(null);
      }
      setTimeout(() => done(readStoredToken()), 400);
    });
  }

  const state = {
    user: null,
    isAdmin: false,
    passwordRequired: false,
    stack: [],
    route: null,
    playlists: [],
    lyrics: null,
    translation: null,
    lyricsTranslated: false,
    status: null,
    navidrome: null,
    mediasync: null,
    musikat: null,
    online: navigator.onLine,
    home: null,
    homeEditing: false,
    coverEpoch: 0,
  };

  const PLACEHOLDER =
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120"><rect width="120" height="120" fill="#282828"/><text x="60" y="72" font-size="42" text-anchor="middle" fill="#b3b3b3">&#9835;</text></svg>'
    );

  const PLAY_ICON =
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.2v13.6L19.2 12 8 5.2z"/></svg>';

  // ---------------------------------------------------------------- helpers

  function errorDetail(payload, fallback) {
    const detail = payload && payload.detail;
    if (typeof detail === "string" && detail.trim()) return detail.trim();
    if (Array.isArray(detail) && detail.length) {
      const first = detail[0];
      if (typeof first === "string") return first;
      if (first && first.msg) return String(first.msg);
    }
    return fallback;
  }

  function friendlyHttpError(status, message) {
    const raw = String(message || "");
    if (status === 403 || /forbidden/i.test(raw)) {
      return "Zugriff blockiert. Bitte neu anmelden oder die App vollständig schließen und erneut öffnen.";
    }
    return raw || `Fehler ${status}`;
  }

  function networkErrorMessage(error) {
    const raw = String((error && error.message) || error || "");
    if (/load failed|failed to fetch|networkerror|aborted|the operation was aborted|network request failed|timeout|timed out/i.test(raw)) {
      return "Verbindung unterbrochen. Bitte erneut versuchen.";
    }
    return raw || "Netzwerkfehler";
  }

  function isAuthPath(path) {
    const clean = (path || "").split("?")[0];
    return /(?:login-hint|\/login|\/logout|\/auth\/hint|\/me|\/api\/session)$/.test(clean);
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    const token = readStoredToken();
    const skipAuth = isAuthPath(path) && /login|logout|hint/.test(path);
    const method = options.method || "GET";
    const retrying = Boolean(options._retried);
    const useTokenHeader = Boolean(options._tokenHeader);
    if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    // Cookie first. Never send Authorization — proxies answer 403 Forbidden.
    if (token && !skipAuth && useTokenHeader) headers["X-Music-Play-Token"] = token;
    let response;
    const controller = options.signal ? null : new AbortController();
    const timeoutMs = Number(options.timeout) || 0;
    const abortTimer = timeoutMs && controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      response = await fetch(path, {
        credentials: "include",
        headers,
        method,
        body: options.body ? JSON.stringify(options.body) : undefined,
        signal: options.signal || (controller && controller.signal),
      });
    } catch (error) {
      throw new Error(networkErrorMessage(error));
    } finally {
      if (abortTimer) clearTimeout(abortTimer);
    }
    if (response.status === 403 && !retrying && useTokenHeader) {
      return api(path, { ...options, _retried: true, _tokenHeader: false });
    }
    if (response.status === 403) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(friendlyHttpError(403, errorDetail(payload, "Forbidden")));
    }
    if (response.status === 401) {
      const payload = await response.json().catch(() => ({}));
      const message = errorDetail(payload, "Nicht angemeldet");
      const skip = isAuthPath(path) || path === "/api/account";
      if (!skip && !retrying && token && !useTokenHeader) {
        return api(path, { ...options, _retried: true, _tokenHeader: true });
      }
      if (!skip && !retrying) {
        const retryToken = await restoreTokenFromIdb();
        if (retryToken && retryToken !== token) {
          return api(path, { ...options, _retried: true, _tokenHeader: true });
        }
      }
      if (!skip) {
        clearToken();
        showAuthScreen(message === "Zugang einrichten" ? "setup" : "login", friendlyHttpError(401, message));
      }
      throw new Error(friendlyHttpError(401, message));
    }
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(friendlyHttpError(response.status, errorDetail(payload, `Fehler ${response.status}`)));
    }
    const data = await response.json();
    if (data && data.token) persistToken(data.token);
    return data;
  }

  function formatTime(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
    const total = Math.floor(seconds);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const rest = String(total % 60).padStart(2, "0");
    return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
  }

  function formatDuration(seconds) {
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.round((seconds % 3600) / 60);
    if (hours) return `${hours} h ${minutes} min`;
    return `${minutes} min`;
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 MB";
    const gigabytes = bytes / 1024 ** 3;
    return gigabytes >= 1 ? `${gigabytes.toFixed(2)} GB` : `${Math.round(bytes / 1024 ** 2)} MB`;
  }

  function formatBitrate(kbps) {
    const value = Number(kbps) || 0;
    return value > 0 ? `${Math.round(value)} kbit/s` : "—";
  }

  function formatQualityLabel(option) {
    const codec = String(option?.codec || "Audio");
    const bitrate = Number(option?.bitrate) || 0;
    if (["FLAC", "ALAC", "WAV"].includes(codec.toUpperCase()) || bitrate >= 1000) {
      return `${codec.toUpperCase()} · verlustfrei`;
    }
    return `${formatBitrate(bitrate)} · ${codec}`;
  }

  function qualityIdentity(item) {
    const title = item?.title || "Unbekannter Titel";
    const artist = item?.artist || "";
    return artist ? `${artist} – ${title}` : title;
  }

  function qualityAlbumStatus(option) {
    if (option?.albumStatus) return option.albumStatus;
    if (option?.sameAlbum) return "same";
    if (option?.album) return "other";
    return "unknown";
  }

  function qualityMatchKind(option) {
    if (option.sameTitle === false) return "warn";
    if (qualityAlbumStatus(option) === "other") return "other";
    if (option.sameTitle && qualityAlbumStatus(option) === "same") return "same";
    return "";
  }

  function qualityMatchLabel(option) {
    const bits = [];
    if (option.sameTitle === false) bits.push("anderer Titel");
    else if (option.sameTitle) bits.push("gleicher Titel");
    const album = qualityAlbumStatus(option);
    if (album === "same") bits.push("gleiches Album");
    else if (album === "other") bits.push("anderes Album");
    if (option.sameArtist === false) bits.push("anderer Interpret");
    if (option.sameDuration === false) bits.push("andere Länge");
    return bits.join(" · ");
  }

  function qualityCurrentCard(data, track, bitrate) {
    const current = {
      title: data?.title || track.title || "",
      artist: data?.artist || track.artist || "",
      album: data?.album || track.album || "",
      duration: data?.duration || track.duration || 0,
    };
    return element("div", { class: "quality-current" }, [
      element("strong", { text: qualityIdentity(current) }),
      element("span", {
        text: [
          current.album ? `Album: ${current.album}` : null,
          current.duration ? formatTime(current.duration) : null,
          `aktuell ${formatBitrate(bitrate)}`,
        ]
          .filter(Boolean)
          .join(" · "),
      }),
    ]);
  }

  function navidromeTrackId(track) {
    return String(track?.navidromeId || "").trim() || (String(track?.id || "").startsWith("nd:") ? String(track.id).slice(3) : "");
  }

  function toast(message, durationMs = 2800) {
    const node = $("toast");
    node.textContent = message;
    node.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => (node.hidden = true), Math.max(1200, Number(durationMs) || 2800));
  }

  function showNotice(title, message, options = {}) {
    const tone = options.tone || "ok";
    openSheet(title, [
      element("p", {
        class: `notice-message${tone === "error" ? " is-error" : ""}`,
        text: message,
      }),
      element("div", { class: "sheet-footer" }, [
        element("button", {
          type: "button",
          class: "action primary",
          text: options.okLabel || "OK",
          onclick: (event) => {
            event.preventDefault();
            event.stopPropagation();
            closeSheet();
            if (typeof options.onOk === "function") options.onOk();
          },
        }),
      ]),
    ]);
  }

  function setJobBanner(text, kind) {
    const node = $("job-banner");
    if (!node) return;
    if (!text) {
      node.hidden = true;
      node.textContent = "";
      node.className = "job-banner";
      return;
    }
    node.hidden = false;
    node.className = `job-banner${kind ? ` is-${kind}` : ""}`;
    node.textContent = text;
  }

  function element(tag, attributes = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attributes)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key === "html") node.innerHTML = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value);
    }
    for (const child of [].concat(children)) if (child) node.append(child);
    return node;
  }

  function navidromeReady() {
    return Boolean(state.navidrome && state.navidrome.configured);
  }

  function mediasyncReady() {
    return Boolean(state.mediasync && state.mediasync.configured);
  }

  function isLocalTrack(track) {
    return Boolean(track && (track.inLibrary || track.navidromeId || String(track.id || "").startsWith("nd:")));
  }

  function coverUrl(url, size = 320) {
    if (!url) return PLACEHOLDER;
    if (url.startsWith("/")) {
      const join = url.includes("?") ? "&" : "?";
      const bust =
        url.startsWith("/api/navidrome/cover/") && state.coverEpoch ? `&v=${state.coverEpoch}` : "";
      return `${url}${join}size=${size}${bust}`;
    }
    return `/api/cover?u=${encodeURIComponent(url)}&size=${size}`;
  }

  function cover(url, size, fallbackUrl) {
    const image = element("img", { src: coverUrl(url, size ? size * 2 : 320), alt: "", loading: "lazy" });
    image.addEventListener("error", () => {
      if (fallbackUrl && image.dataset.fallback !== "1") {
        image.dataset.fallback = "1";
        image.src = coverUrl(fallbackUrl, size ? size * 2 : 320);
        return;
      }
      image.src = PLACEHOLDER;
    });
    if (size) {
      image.width = size;
      image.height = size;
    }
    return image;
  }

  function closeSheet() {
    $("sheet").hidden = true;
  }

  function openSheet(title, nodes) {
    $("sheet-body").replaceChildren(
      element("p", { class: "sheet-title", text: title }),
      ...[].concat(nodes).filter(Boolean)
    );
    $("sheet").hidden = false;
  }

  $("sheet").addEventListener("click", (event) => {
    if (event.target === $("sheet")) closeSheet();
  });
  $("sheet-body")?.addEventListener("click", (event) => event.stopPropagation());

  const { Player, Offline, EQ } = window.SM;

  // ------------------------------------------------------------- navigation

  function setTitle(title) {
    $("topbar-title").textContent = title;
    $("back-button").hidden = state.stack.length === 0;
    document.title = title === "Start" ? "Music Play" : `${title} · Music Play`;
  }

  const NAV_ROUTES = ["home", "search", "playlists", "explore", "library", "sync", "hub", "settings", "config"];

  function setActiveNav(routeName) {
    const playlistRoutes = ["playlists", "playlist", "nplaylist", "ytplaylist", "liked"];
    let mapped = playlistRoutes.includes(routeName) ? "playlists" : routeName;
    if (mapped === "hub") mapped = "sync";
    if (mapped === "config" && window.matchMedia("(max-width: 899px)").matches) mapped = "settings";
    const top = NAV_ROUTES.includes(mapped)
      ? mapped
      : state.stack.find((item) => NAV_ROUTES.includes(item.name))?.name;
    document.querySelectorAll("#nav button").forEach((button) => {
      button.classList.toggle("active", button.dataset.route === (top || mapped));
    });
  }

  function playlistDeletable(playlist) {
    const source = playlist.source || "local";
    const routeName = (playlist.route && playlist.route.name) || "playlist";
    return source === "local" || source === "navidrome" || routeName === "playlist" || routeName === "nplaylist";
  }

  async function deletePlaylistEntry(playlist) {
    if (!confirm(`Playlist „${playlist.name}“ löschen?`)) return;
    const routeName = (playlist.route && playlist.route.name) || (playlist.source === "navidrome" ? "nplaylist" : "playlist");
    const playlistId = (playlist.route && playlist.route.id) || playlist.id;
    try {
      if (playlist.source === "navidrome" || routeName === "nplaylist") {
        await api(`/api/navidrome/playlist/${encodeURIComponent(playlistId)}`, { method: "DELETE" });
      } else {
        await api(`/api/playlist/${playlistId}`, { method: "DELETE" });
      }
      toast(`„${playlist.name}“ gelöscht`);
      state.playlists = (state.playlists || []).filter((item) => String(item.id) !== String(playlist.id));
      state.sidebarPlaylists = (state.sidebarPlaylists || []).filter((item) => String(item.id) !== String(playlist.id));
      fillSidebarPlaylists(state.sidebarPlaylists);
      const current = state.route || {};
      const viewing =
        (current.name === "playlist" || current.name === "nplaylist") &&
        String(current.id) === String(playlistId);
      if (current.name === "playlists" || viewing) {
        state.stack = viewing ? [] : state.stack;
        state.route = { name: "playlists" };
        render(state.route, true);
      }
    } catch (error) {
      toast(error.message || "Löschen fehlgeschlagen");
    }
  }

  function fillSidebarPlaylists(playlists) {
    const box = $("sidebar-playlist-list");
    if (!box) return;
    const items = sortPlaylistEntries(playlists || [], (state.home && state.home.playlistSort) || "recent");
    state.sidebarPlaylists = items;
    box.replaceChildren(
      ...items.map((playlist) =>
        element("div", { class: "sidebar-playlist-row" }, [
          element("button", {
            class: "sidebar-link",
            text: playlist.name,
            onclick: () => {
              state.stack = [];
              navigate(playlist.route || { name: "playlist", id: playlist.id }, { replace: true });
            },
          }),
          playlistDeletable(playlist)
            ? element("button", {
                class: "sidebar-delete",
                "aria-label": `„${playlist.name}“ löschen`,
                html: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3h6l1 2h5v2H3V5h5l1-2zm1 6h2v9h-2V9zm4 0h2v9h-2V9zM7 9h2v9H7V9z"/></svg>',
                onclick: (event) => {
                  event.stopPropagation();
                  deletePlaylistEntry(playlist);
                },
              })
            : null,
        ])
      )
    );
  }

  async function createPlaylist() {
    const name = prompt("Name der Playlist");
    if (!name) return null;
    const created = await api("/api/playlists", { method: "POST", body: { name, tracks: [] } });
    const data = await api("/api/playlists").catch(() => ({ playlists: [] }));
    state.playlists = data.playlists || [];
    fillSidebarPlaylists((data.playlists || []).map(localPlaylistEntry));
    toast(`„${name}“ erstellt`);
    return created;
  }

  function greeting() {
    const hour = new Date().getHours();
    if (hour < 5) return "Gute Nacht";
    if (hour < 11) return "Guten Morgen";
    if (hour < 18) return "Guten Tag";
    return "Guten Abend";
  }

  const HOME_BLOCK_DEFS = [
    { id: "greeting", title: "Begrüßung", hint: "Guten Morgen / Guten Tag" },
    { id: "recent", title: "Zuletzt gehört" },
    { id: "frequent", title: "Am häufigsten gehört" },
  ];

  function slugTitle(title) {
    const slug = String(title || "empfehlung")
      .trim()
      .toLowerCase()
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "");
    return slug || "empfehlung";
  }

  function ytmHomeBlocks(sections) {
    const used = new Set();
    return (sections || []).map((section, index) => {
      let id = "ytm:" + slugTitle(section.title);
      if (used.has(id)) id = `${id}-${index}`;
      used.add(id);
      return { id, title: section.title || "Empfehlung", items: section.items || [] };
    });
  }

  function normalizeHome(raw, extras = null) {
    const data = raw && typeof raw === "object" ? raw : {};
    const saved = Array.isArray(data.layout) ? data.layout : [];
    const extraList =
      extras == null
        ? saved
            .filter((item) => String(item.id).startsWith("ytm:"))
            .map((item) => ({
              id: item.id,
              title: (data.titles && data.titles[item.id]) || String(item.id).replace(/^ytm:/, ""),
            }))
        : extras.map((item) => ({ id: item.id, title: item.title }));
    const defs = [...HOME_BLOCK_DEFS, ...extraList];
    const known = new Set(defs.map((item) => item.id));
    const titles = Object.fromEntries(defs.map((item) => [item.id, item.title]));
    const ordered = [];
    for (const item of saved) {
      if (item.id === "foryou") {
        for (const extra of extraList) {
          if (ordered.some((entry) => entry.id === extra.id)) continue;
          ordered.push({ id: extra.id, enabled: true });
        }
        continue;
      }
      if (!known.has(item.id) || ordered.some((entry) => entry.id === item.id)) continue;
      ordered.push({ id: item.id, enabled: item.enabled !== false });
    }
    for (const def of defs) {
      if (ordered.some((entry) => entry.id === def.id)) continue;
      ordered.push({ id: def.id, enabled: true });
    }
    const played = data.playlistLastPlayed && typeof data.playlistLastPlayed === "object" ? data.playlistLastPlayed : {};
    return {
      layout: ordered,
      titles,
      playlistSort: data.playlistSort === "name" ? "name" : "recent",
      playlistLastPlayed: played,
    };
  }

  function homeDef(id) {
    const core = HOME_BLOCK_DEFS.find((item) => item.id === id);
    if (core) return core;
    const title = state.home && state.home.titles && state.home.titles[id];
    if (title) return { id, title };
    if (String(id).startsWith("ytm:")) {
      return { id, title: String(id).slice(4).replace(/-/g, " ") };
    }
    return { id, title: id };
  }

  function persistHome(immediate) {
    clearTimeout(persistHome.timer);
    const save = () => api("/api/settings/home", { method: "PUT", body: state.home }).catch(() => {});
    if (immediate) save();
    else persistHome.timer = setTimeout(save, 250);
  }

  function setHomeBlockEnabled(id, enabled) {
    state.home = normalizeHome(state.home);
    state.home.layout = state.home.layout.map((item) =>
      item.id === id ? { ...item, enabled: Boolean(enabled) } : item
    );
    persistHome(true);
  }

  function playlistMemoryKey(entry) {
    if (!entry) return "";
    if (entry.source === "liked" || entry.cover === "liked" || entry.route?.name === "liked") return "liked";
    const source = entry.source || entry.route?.name || "local";
    const mapped =
      source === "playlist" || source === "local"
        ? "local"
        : source === "nplaylist" || source === "navidrome"
          ? "navidrome"
          : source === "ytplaylist" || source === "youtube"
            ? "youtube"
            : source;
    const id = entry.id || entry.route?.id;
    if (!id) return mapped === "liked" ? "liked" : "";
    return `${mapped}:${id}`;
  }

  function rememberPlaylistPlay(entry) {
    const key = typeof entry === "string" ? entry : playlistMemoryKey(entry);
    if (!key) return;
    state.home = normalizeHome(state.home);
    state.home.playlistLastPlayed[key] = Date.now();
    persistHome();
  }

  function sortPlaylistEntries(items, mode) {
    const copy = (items || []).slice();
    if (mode === "name") {
      return copy.sort((a, b) => String(a.name || "").localeCompare(String(b.name || ""), "de", { sensitivity: "base" }));
    }
    const played = (state.home && state.home.playlistLastPlayed) || {};
    return copy.sort((a, b) => {
      const delta = (played[playlistMemoryKey(b)] || 0) - (played[playlistMemoryKey(a)] || 0);
      if (delta) return delta;
      return String(a.name || "").localeCompare(String(b.name || ""), "de", { sensitivity: "base" });
    });
  }

  function appVersion() {
    return (document.body && document.body.dataset.version) || "";
  }

  function pageHead(title, subtitle, extra) {
    const version = appVersion();
    return element("div", { class: "page-head" }, [
      element("div", { class: "page-head-main" }, [
        element("h1", { text: title }),
        version ? element("p", { class: "page-head-version", text: version }) : null,
        subtitle ? element("p", { text: subtitle }) : null,
      ]),
      extra || null,
    ]);
  }

  let renderGen = 0;

  function stale(gen) {
    return gen !== renderGen;
  }

  function showView(gen, ...nodes) {
    if (stale(gen)) return false;
    $("view").replaceChildren(...nodes.filter((node) => node != null && node !== false));
    return true;
  }

  function loading(gen) {
    if (gen !== undefined && stale(gen)) return;
    $("view").replaceChildren(element("div", { class: "spinner", text: "Lädt …" }));
  }

  function navigate(route, options = {}) {
    if (state.route && !options.replace) state.stack.push(state.route);
    state.route = route;
    render(route);
  }

  $("back-button").addEventListener("click", () => {
    const previous = state.stack.pop();
    if (previous) {
      state.route = previous;
      render(previous);
    }
  });

  $("reload-button").addEventListener("click", () => state.route && render(state.route, true));
  $("logout-button")?.addEventListener("click", () => signOut());
  $("sidebar-playlists-open")?.addEventListener("click", () => {
    state.stack = [];
    state.route = { name: "playlists" };
    render(state.route);
  });

  document.querySelectorAll("#nav button").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll("#nav button").forEach((other) => other.classList.remove("active"));
      button.classList.add("active");
      state.stack = [];
      state.route = { name: button.dataset.route };
      render(state.route);
    });
  });

  const VIEWS = {
    home: renderHome,
    search: renderSearch,
    explore: renderExplore,
    library: renderLibrary,
    sync: renderSync,
    hub: renderSync,
    playlists: renderPlaylistsHub,
    liked: renderLiked,
    settings: renderSettings,
    config: renderConfig,
    album: (route) => renderAlbum(route.id),
    artist: (route) => renderArtist(route.id),
    playlist: (route) => renderPlaylist(route.id),
    nplaylist: (route) => renderNavidromePlaylist(route.id),
    jplaylist: (route) => renderJellyfinPlaylist(route.id),
    ytplaylist: (route) => renderYtPlaylist(route.id, route.title),
    mood: (route) => renderMood(route.params, route.title),
    podcast: (route) => renderPodcast(route.id),
    offline: renderOffline,
    stats: renderStats,
    wrapped: (route) => renderWrapped(route.year),
  };

  async function render(route, forceReload) {
    const gen = ++renderGen;
    const view = VIEWS[route.name] || renderHome;
    setActiveNav(route.name);
    try {
      await view(route, forceReload);
    } catch (exception) {
      if (stale(gen)) return;
      const message = friendlyHttpError(0, exception.message);
      if (/blockiert|forbidden|403/i.test(String(exception.message || "") + message)) {
        showAuthScreen("login", message);
        return;
      }
      showView(
        gen,
        element("div", { class: "empty" }, [
          element("p", { text: message }),
          element("button", { class: "chip", text: "Erneut versuchen", onclick: () => render(route, true) }),
          element("button", { class: "chip", text: "Neu anmelden", onclick: () => signOut() }),
        ])
      );
    }
  }

  // ------------------------------------------------------------- components

  function trackRow(track, list, position, options = {}) {
    const row = element("button", {
      class: "track",
      onclick: () => {
        if (options.playlist) rememberPlaylistPlay(options.playlist);
        Player.play(list, position);
      },
    }, [
      element("span", { class: "track-index", text: String(position + 1) }),
      cover(track.thumbnail, 40),
      element("div", { class: "track-text" }, [
        element("strong", { text: track.title }),
        element("span", {
          text: options.subtitle || `${track.artist}${track.album ? " · " + track.album : ""}`,
        }),
      ]),
    ]);

    if (isLocalTrack(track)) row.append(element("span", { class: "pill", text: "Navidrome" }));
    else if (Offline.has(track.id)) row.append(element("span", { class: "pill", text: "Offline" }));
    if (track.duration) row.append(element("span", { class: "track-time", text: formatTime(track.duration) }));
    if (options.showBitrate) {
      const canReplace = Boolean(navidromeReady() && navidromeTrackId(track));
      const bitrate = element("span", {
        class: canReplace ? "track-bitrate is-action" : "track-bitrate",
        text: formatBitrate(track.bitrate),
        title: canReplace ? "Andere Qualität wählen" : "Bitrate",
      });
      bitrate.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        openQualitySheet(track);
      });
      row.append(bitrate);
    }

    const more = element("span", { class: "track-more", text: "⋯" });
    more.addEventListener("click", (event) => {
      event.stopPropagation();
      openTrackSheet(track, { playlist: options.playlist, position });
    });
    row.append(more);

    row.dataset.videoId = track.id;
    if ((Player.current() || {}).id === track.id) row.classList.add("playing");
    return row;
  }

  function trackList(tracks, options = {}) {
    const head = [
      element("span", { class: "track-index", text: "#" }),
      element("span", { class: "track-text", text: "Titel" }),
      element("span", { class: "track-time", text: "Dauer" }),
    ];
    if (options.showBitrate) {
      head.push(element("span", { class: "track-bitrate", text: "Bitrate" }));
      head.push(element("span", { class: "track-more", "aria-hidden": "true" }));
    }
    return element("div", { class: "track-list" }, [
      element("div", { class: "track-head", "aria-hidden": "true" }, head),
      ...tracks.map((track, position) => trackRow(track, tracks, position, options)),
    ]);
  }

  function openItem(item) {
    const kind = item.kind || "song";
    if (kind === "album") return navigate({ name: "album", id: item.id });
    if (kind === "artist") return navigate({ name: "artist", id: item.id });
    if (kind === "podcast") return navigate({ name: "podcast", id: item.id });
    if (kind === "playlist") {
      if (item.source === "navidrome" || String(item.id || "").startsWith("nd:")) {
        navigate({ name: "nplaylist", id: String(item.id).replace(/^nd:/, "") });
      } else {
        navigate({ name: "ytplaylist", id: item.id, title: item.name || item.title });
      }
      return;
    }
    Player.play([item], 0);
  }

  async function playSearchCollection(item, shuffle = false) {
    if (!item) return;
    if (item.kind === "playlist") {
      toast("Lädt Playlist …");
      try {
        const playlist = await api(`/api/ytplaylist/${encodeURIComponent(item.id)}`);
        const tracks = playlist.tracks || [];
        if (!tracks.length) {
          toast("Playlist ist leer");
          return;
        }
        if (shuffle) {
          Player.shuffle = true;
          Player.play(tracks, Math.floor(Math.random() * tracks.length));
        } else {
          Player.play(tracks, 0);
        }
      } catch (error) {
        toast(error.message || "Playlist nicht ladbar");
      }
      return;
    }
    if (item.kind === "album") return navigate({ name: "album", id: item.id });
    if (item.kind === "artist") return navigate({ name: "artist", id: item.id });
    Player.play([item], 0);
  }

  function searchSubtitle(item) {
    const kind = item.kind || "song";
    if (kind === "playlist") {
      const bits = ["Playlist", item.owner || "YouTube Music"];
      if (item.song_count) bits.push(`${item.song_count} Songs`);
      return bits.join(" • ");
    }
    if (kind === "artist") {
      const bits = ["Künstler"];
      if (item.subscribers) {
        const text = String(item.subscribers);
        bits.push(/abonn/i.test(text) ? text : `${text} Abonnenten`);
      }
      return bits.join(" • ");
    }
    if (kind === "album") return ["Album", item.artist, item.year].filter(Boolean).join(" • ");
    if (kind === "podcast") return ["Podcast", item.author].filter(Boolean).join(" • ");
    if (item.isEpisode) return ["Folge", item.artist || item.album].filter(Boolean).join(" • ");
    if (item.isVideo) return ["Video", item.artist, item.views].filter(Boolean).join(" • ");
    return [item.artist, item.album].filter(Boolean).join(" • ");
  }

  function searchHitRow(item) {
    return element("button", { class: "list-card", onclick: () => openItem(item) }, [
      cover(item.thumbnail, 48),
      element("div", {}, [
        element("strong", { text: item.title || item.name }),
        element("span", { text: searchSubtitle(item) }),
      ]),
    ]);
  }

  function searchTopCard(item) {
    if (!item) return null;
    const playable = item.kind === "playlist" || item.kind === "song" || item.isVideo;
    return element("div", { class: "search-top", onclick: () => openItem(item) }, [
      cover(item.thumbnail, 72),
      element("div", { class: "search-top-meta" }, [
        element("strong", { text: item.title || item.name }),
        element("span", { text: searchSubtitle(item) }),
        playable
          ? element("div", { class: "search-top-actions" }, [
              item.kind === "playlist"
                ? element("button", {
                    class: "chip",
                    text: "Zufallsmix",
                    onclick: (event) => {
                      event.stopPropagation();
                      playSearchCollection(item, true);
                    },
                  })
                : null,
              element("button", {
                class: "chip solid",
                text: "Wiedergeben",
                onclick: (event) => {
                  event.stopPropagation();
                  playSearchCollection(item, false);
                },
              }),
            ])
          : null,
      ]),
      element("button", {
        class: "icon-button search-top-open",
        "aria-label": "Öffnen",
        text: "›",
        onclick: () => openItem(item),
      }),
    ]);
  }

  function itemCard(item) {
    return element(
      "div",
      {
        class: `card ${item.kind === "artist" ? "round" : ""}`,
        role: "button",
        tabindex: "0",
        onclick: () => openItem(item),
      },
      [
        element("div", { class: "card-art" }, [
          cover(item.thumbnail, 160),
          element("button", {
            class: "card-play",
            "aria-label": "Abspielen",
            html: PLAY_ICON,
            onclick: (event) => {
              event.stopPropagation();
              playSearchCollection(item, false);
            },
          }),
        ]),
        element("strong", { text: item.title || item.name }),
        element("span", { text: item.artist || item.author || item.owner || "" }),
      ]
    );
  }

  function sectionView(section) {
    const items = (section && section.items) || [];
    const songs = items.filter((item) => item.kind === "song");
    const body =
      !items.length
        ? element("div", { class: "empty", text: "Keine Titel in diesem Block." })
        : songs.length === items.length && songs.length > 3
          ? trackList(songs)
          : element("div", { class: "row" }, items.map(itemCard));
    return element("div", { class: "section" }, [
      element("div", { class: "section-head" }, [element("h2", { text: (section && section.title) || "Empfehlung" })]),
      body,
    ]);
  }

  function sectionsFragment(sections) {
    const fragment = document.createDocumentFragment();
    for (const section of sections || []) fragment.append(sectionView(section));
    return fragment;
  }

  function playAllHeader(title, subtitle, thumbnail, tracks, extras = [], kind = "Sammlung", playlistMeta = null) {
    function start(shuffle) {
      if (!tracks.length) return;
      if (playlistMeta) rememberPlaylistPlay(playlistMeta);
      if (shuffle) {
        Player.shuffle = true;
        Player.play(tracks, Math.floor(Math.random() * tracks.length));
        toast("Zufallswiedergabe an");
        return;
      }
      Player.play(tracks, 0);
    }
    return element("div", { class: "hero" }, [
      cover(thumbnail || (tracks[0] && tracks[0].thumbnail), 232, tracks[0] && tracks[0].thumbnail),
      element("div", { class: "hero-meta" }, [
        element("span", { class: "hero-kind", text: kind }),
        element("h1", { text: title }),
        element("p", { text: subtitle }),
        element("div", { class: "hero-actions" }, [
          element("button", {
            class: "btn-play",
            "aria-label": "Abspielen",
            html: PLAY_ICON,
            onclick: () => start(false),
          }),
          element("button", {
            class: "btn-ghost",
            text: "Mischen",
            onclick: () => start(true),
          }),
          element("button", {
            class: "btn-ghost",
            text: mediasyncReady() ? "Download" : navidromeReady() ? "Nach Navidrome" : "Offline speichern",
            onclick: (event) => {
              if (mediasyncReady()) {
                openDownloadSheet(tracks);
                return;
              }
              downloadAll(tracks, event.currentTarget);
            },
          }),
          ...extras,
        ]),
      ]),
    ]);
  }

  // ------------------------------------------------------------------ views

  function bindHomeReorder(container) {
    container.querySelectorAll(".home-block-handle").forEach((handle) => {
      handle.addEventListener("pointerdown", (event) => {
        const block = handle.closest(".home-block");
        if (!block || event.button) return;
        event.preventDefault();
        event.stopPropagation();
        block.classList.add("is-dragging");
        const onMove = (moveEvent) => {
          const prev = block.previousElementSibling;
          const next = block.nextElementSibling;
          if (prev && moveEvent.clientY < prev.getBoundingClientRect().top + prev.offsetHeight / 2) {
            container.insertBefore(block, prev);
          } else if (next && moveEvent.clientY > next.getBoundingClientRect().top + next.offsetHeight / 2) {
            container.insertBefore(next, block);
          }
        };
        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          window.removeEventListener("pointercancel", onUp);
          block.classList.remove("is-dragging");
          if (!container.isConnected) return;
          const previous = Object.fromEntries((state.home.layout || []).map((item) => [item.id, item]));
          state.home.layout = [...container.querySelectorAll(".home-block")].map((node) => ({
            id: node.dataset.id,
            enabled: previous[node.dataset.id] ? previous[node.dataset.id].enabled !== false : true,
          }));
          persistHome(true);
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
        window.addEventListener("pointercancel", onUp);
      });
    });
  }

  async function renderHome() {
    const gen = renderGen;
    setTitle("Start");
    loading(gen);
    const editing = Boolean(state.homeEditing);
    const [feed, library] = await Promise.all([
      api("/start").catch(() => api("/api/home")).catch(() => ({ sections: [] })),
      api("/api/favorites").catch(() => ({ recent: [], most: [] })),
    ]);
    if (stale(gen)) return;
    const recent = library.recent || [];
    const frequent = library.most || [];
    const ytm = ytmHomeBlocks(feed.sections || []);
    state.home = normalizeHome(state.home, ytm);

    function blockBody(id) {
      if (id === "greeting") {
        return pageHead(greeting(), "Für dich zusammengestellt");
      }
      if (id === "recent") {
        if (!recent.length && !editing) return null;
        return element("div", { class: "section" }, [
          element("div", { class: "section-head" }, [element("h2", { text: "Zuletzt gehört" })]),
          recent.length
            ? trackList(recent.slice(0, 12))
            : element("div", { class: "empty", text: "Noch nichts gehört – starte einen Titel." }),
        ]);
      }
      if (id === "frequent") {
        if (!frequent.length && !editing) return null;
        return element("div", { class: "section" }, [
          element("div", { class: "section-head" }, [element("h2", { text: "Am häufigsten gehört" })]),
          frequent.length
            ? trackList(frequent.slice(0, 12))
            : element("div", { class: "empty", text: "Sobald du öfter hörst, erscheinen hier deine Lieblingstitel." }),
        ]);
      }
      const ytmBlock = ytm.find((item) => item.id === id);
      if (ytmBlock) {
        if (!ytmBlock.items.length && !editing) return null;
        return sectionView({ title: ytmBlock.title, items: ytmBlock.items });
      }
      return null;
    }

    const editButton = element("button", {
      class: `chip${editing ? " solid" : ""}`,
      text: editing ? "Fertig" : "Bearbeiten",
      onclick: () => {
        state.homeEditing = !editing;
        persistHome(true);
        renderHome();
      },
    });

    const stack = element("div", { class: "home-stack" });
    for (const block of state.home.layout) {
      const enabled = block.enabled !== false;
      if (!editing && !enabled) continue;
      const body = blockBody(block.id);
      if (!editing && !body) continue;
      const shell = element("section", {
        class: `home-block${enabled ? "" : " is-off"}`,
        "data-id": block.id,
      });
      if (editing) {
        shell.append(
          element("div", { class: "home-block-toolbar" }, [
            element("button", {
              class: "home-block-handle",
              type: "button",
              "aria-label": "Verschieben",
              text: "↕",
            }),
            element("strong", { text: homeDef(block.id).title }),
            element("button", {
              class: `chip home-block-toggle${enabled ? "" : " is-inactive"}`,
              text: enabled ? "Ausblenden" : "Einblenden",
              onclick: () => {
                setHomeBlockEnabled(block.id, !enabled);
                renderHome();
              },
            }),
          ])
        );
      }
      const wrapped = element("div", { class: "home-block-body" }, [
        body || (editing ? element("div", { class: "empty", text: "Leerer Block" }) : null),
      ]);
      shell.append(wrapped);
      stack.append(shell);
    }

    if (
      !showView(
        gen,
        element("div", { class: "home-toolbar" }, [
          element("span", { class: "home-toolbar-label", text: editing ? "Blöcke ziehen und ein- oder ausblenden" : "" }),
          editButton,
        ]),
        stack
      )
    ) {
      return;
    }
    if (editing) bindHomeReorder(stack);
  }

  function renderSearch() {
    setTitle("Suche");

    const input = element("input", {
      type: "search",
      placeholder: "Titel, Album, Interpret oder Podcast",
      autocomplete: "off",
      enterkeyhint: "search",
      value: renderSearch.lastQuery || "",
    });
    const results = element("div", {});
    const form = element("form", { class: "search-bar" }, [input]);

    function uniqueById(items) {
      const seen = new Set();
      return (items || []).filter((item) => {
        const id = String(item.id || item.sid || "");
        if (!id || seen.has(id)) return false;
        seen.add(id);
        return true;
      });
    }

    function paintSearch(music, podcasts, filter) {
      const library = music.library || {};
      const extraPodcasts = uniqueById([...(music.podcasts || []), ...(podcasts.podcasts || [])]);
      const extraEpisodes = uniqueById([...(music.episodes || []), ...(podcasts.episodes || [])]);
      const buckets = {
        all: music.items || [],
        playlists: music.playlists || [],
        community: music.community_playlists || [],
        artists: music.artists || [],
        videos: music.videos || [],
        songs: music.songs || [],
        albums: music.albums || [],
        podcasts: extraPodcasts,
        episodes: extraEpisodes,
      };
      const chips = [
        ["all", "Alle"],
        ["playlists", "Angesagte Playlists"],
        ["community", "Community-Playlists"],
        ["artists", "Künstler"],
        ["videos", "Videos"],
        ["songs", "Titel"],
        ["albums", "Alben"],
        ["podcasts", "Podcasts"],
        ["episodes", "Folgen"],
      ].filter(([key]) => key === "all" || (buckets[key] && buckets[key].length));

      const active = chips.some(([key]) => key === filter) ? filter : "all";
      renderSearch.lastFilter = active;

      const fragment = document.createDocumentFragment();
      fragment.append(
        element(
          "div",
          { class: "search-filters" },
          chips.map(([key, label]) =>
            element("button", {
              class: `chip${key === active ? " active" : ""}`,
              text: label,
              onclick: () => paintSearch(music, podcasts, key),
            })
          )
        )
      );

      if ((library.songs || []).length) {
        fragment.append(
          element("div", { class: "section" }, [element("h2", { text: "In Navidrome" }), trackList(library.songs)])
        );
      }

      if (active === "all") {
        const top = music.top;
        if (top) fragment.append(searchTopCard(top));
        const rest = (buckets.all || []).filter((item) => !top || item.id !== top.id);
        rest.forEach((item) => {
          if (item.kind === "song" && !item.isVideo && !item.isEpisode) {
            const queue = buckets.songs.length ? buckets.songs : [item];
            const index = Math.max(0, queue.findIndex((song) => song.id === item.id));
            fragment.append(trackRow(item, queue, index));
          } else fragment.append(searchHitRow(item));
        });
        if (!top && !rest.length && !extraPodcasts.length) {
          fragment.append(element("div", { class: "empty", text: "Nichts gefunden." }));
        } else if (!top && !rest.length && extraPodcasts.length) {
          extraPodcasts.forEach((item) => fragment.append(searchHitRow(item)));
        }
      } else if (active === "songs") {
        fragment.append(trackList(buckets.songs));
      } else if (active === "episodes") {
        fragment.append(trackList(buckets.episodes));
      } else if (active === "artists" || active === "albums") {
        fragment.append(element("div", { class: "row" }, buckets[active].map(itemCard)));
      } else {
        buckets[active].forEach((item) => fragment.append(searchHitRow(item)));
      }

      if (!fragment.querySelector(".search-top, .list-card, .track, .card, .empty")) {
        fragment.append(element("div", { class: "empty", text: "Nichts gefunden." }));
      }
      results.replaceChildren(fragment);
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      input.blur();
      const query = input.value.trim();
      if (!query) return;
      renderSearch.lastQuery = query;
      renderSearch.lastFilter = "all";
      results.replaceChildren(element("div", { class: "spinner", text: "Sucht …" }));

      const [music, podcasts] = await Promise.all([
        api(`/api/search?q=${encodeURIComponent(query)}`),
        api(`/api/podcasts/search?q=${encodeURIComponent(query)}&limit=8`).catch(() => ({
          podcasts: [],
          episodes: [],
        })),
      ]);
      paintSearch(music, podcasts, "all");
    });

    showView(renderGen, pageHead("Suche", "Titel, Alben, Künstler und Playlists"), form, results);
    if (renderSearch.lastQuery) form.requestSubmit();
  }

  async function renderExplore() {
    const gen = renderGen;
    setTitle("Entdecken");
    loading(gen);

    const [explore, charts, moods, podcasts] = await Promise.all([
      api("/api/explore").catch(() => ({ sections: [] })),
      api("/api/charts").catch(() => ({ sections: [] })),
      api("/api/moods").catch(() => ({ sections: [] })),
      api("/api/podcasts").catch(() => ({ subscribed: [], newEpisodes: [] })),
    ]);
    if (stale(gen)) return;

    const fragment = document.createDocumentFragment();
    fragment.append(pageHead("Entdecken", "Vorschläge von YouTube Music"));
    const exploreSections = explore.sections || [];
    const moodSections = moods.sections || [];
    const chartSections = charts.sections || [];

    fragment.append(sectionsFragment(exploreSections));

    for (const section of moodSections) {
      fragment.append(
        element("div", { class: "section" }, [
          element("h2", { text: section.title }),
          element(
            "div",
            { class: "chips" },
            (section.items || []).map((item) =>
              element("button", {
                class: "chip",
                text: item.title,
                onclick: () => navigate({ name: "mood", params: item.params, title: item.title }),
              })
            )
          ),
        ])
      );
    }

    if ((podcasts.subscribed || []).length) {
      fragment.append(
        element("div", { class: "section" }, [
          element("h2", { text: "Deine Podcasts" }),
          element("div", { class: "row" }, podcasts.subscribed.map(itemCard)),
        ])
      );
    }
    if ((podcasts.newEpisodes || []).length) {
      fragment.append(
        element("div", { class: "section" }, [
          element("h2", { text: "Neue Episoden" }),
          trackList(podcasts.newEpisodes),
        ])
      );
    }

    fragment.append(sectionsFragment(chartSections));

    if (
      !exploreSections.length &&
      !moodSections.length &&
      !chartSections.length &&
      !(podcasts.subscribed || []).length &&
      !(podcasts.newEpisodes || []).length
    ) {
      fragment.append(element("div", { class: "empty", text: "Nichts zu entdecken – prüfe die Verbindung." }));
    }
    showView(gen, fragment);
  }

  async function renderMood(params, title) {
    const gen = renderGen;
    setTitle(title || "Kategorie");
    loading(gen);
    const data = await api("/api/mood", {
      method: "POST",
      body: { params: params || "", title: title || "" },
    });
    if (stale(gen)) return;
    const items = data.playlists || [];
    showView(gen,
      pageHead(title || "Kategorie", "Playlists von YouTube Music"),
      items.length
        ? element("div", { class: "grid" }, items.map(itemCard))
        : element("div", { class: "empty", text: "Keine Playlists in dieser Kategorie." })
    );
  }

  async function renderAlbum(albumId) {
    const gen = renderGen;
    loading(gen);
    const album = await api(`/api/album/${encodeURIComponent(albumId)}`);
    if (stale(gen)) return;
    setTitle(album.name);
    const tracks = album.tracks || [];

    const favorite = element("button", {
      class: `chip ${album.starred ? "active" : ""}`,
      text: album.starred ? "♥ Favorit" : "♡ Favorit",
      onclick: (event) => toggleFavorite(album.sid, event.currentTarget),
    });

    showView(
      gen,
      playAllHeader(
        album.name,
        [album.artist, album.year, `${tracks.length} Titel`].filter(Boolean).join(" · "),
        album.thumbnail,
        tracks,
        [favorite],
        "Album"
      ),
      trackList(tracks, { showBitrate: true })
    );
  }

  async function renderArtist(artistId) {
    const gen = renderGen;
    loading(gen);
    const artist = await api(`/api/artist/${encodeURIComponent(artistId)}`);
    if (stale(gen)) return;
    setTitle(artist.name);

    const top = artist.top_songs || [];
    const fragment = document.createDocumentFragment();

    const favorite = element("button", {
      class: `chip ${artist.starred ? "active" : ""}`,
      text: artist.starred ? "♥ Favorit" : "♡ Favorit",
      onclick: (event) => toggleFavorite(artist.sid, event.currentTarget),
    });

    const header = playAllHeader(
      artist.name,
      artist.subscribers ? `${artist.subscribers} Abonnenten` : "",
      artist.thumbnail,
      top,
      [favorite],
      "Künstler"
    );
    header.classList.add("round");
    fragment.append(header);

    if (top.length) {
      fragment.append(
        element("div", { class: "section" }, [element("h2", { text: "Beliebte Titel" }), trackList(top)])
      );
    }
    for (const [title, items] of [
      ["Alben", artist.albums],
      ["Ähnliche Interpreten", artist.related],
    ]) {
      if (!items || !items.length) continue;
      fragment.append(
        element("div", { class: "section" }, [
          element("h2", { text: title }),
          element("div", { class: "row" }, items.map(itemCard)),
        ])
      );
    }

    showView(gen, fragment);
  }

  async function renderPlaylist(playlistId) {
    const gen = renderGen;
    loading(gen);
    const playlist = await api(`/api/playlist/${playlistId}`);
    if (stale(gen)) return;
    setTitle(playlist.name);
    const tracks = playlist.tracks || [];

    const remove = element("button", {
      class: "chip",
      text: "Löschen",
      onclick: async () => {
        if (!confirm(`Playlist "${playlist.name}" löschen?`)) return;
        await api(`/api/playlist/${playlistId}`, { method: "DELETE" });
        state.stack.pop();
        navigate({ name: "playlists" }, { replace: true });
      },
    });

    const extras = [remove];
    if (mediasyncReady() || navidromeReady()) {
      extras.unshift(
        element("button", {
          class: "chip",
          text: mediasyncReady() ? "↓ Download" : "Nach Navidrome",
          onclick: async (event) => {
            if (mediasyncReady()) {
              openDownloadSheet(tracks);
              return;
            }
            const button = event.currentTarget;
            button.disabled = true;
            button.textContent = "Speichert …";
            try {
              const result = await api(`/api/playlist/${playlistId}/navidrome`, { method: "POST" });
              if (result.jobs && result.jobs.length) await waitForJobs(result.jobs, button);
              toast("In Navidrome gespeichert");
              render(state.route, true);
            } catch (error) {
              toast(error.message);
              button.disabled = false;
              button.textContent = "Nach Navidrome";
            }
          },
        })
      );
    }

    showView(
      gen,
      playAllHeader(
        playlist.name,
        `${tracks.length} Titel · ${formatDuration(playlist.duration)}`,
        playlist.thumbnail,
        tracks,
        extras,
        "Playlist",
        { source: "local", id: playlistId, name: playlist.name }
      ),
      trackList(tracks, { playlist: { source: "local", id: playlistId, name: playlist.name }, showBitrate: true })
    );
  }

  async function renderNavidromePlaylist(playlistId) {
    const gen = renderGen;
    loading(gen);
    const playlist = await api(`/api/navidrome/playlist/${encodeURIComponent(playlistId)}`);
    if (stale(gen)) return;
    setTitle(playlist.name);
    const tracks = playlist.tracks || [];
    showView(
      gen,
      playAllHeader(
        playlist.name,
        `${tracks.length} Titel`,
        playlist.thumbnail,
        tracks,
        [],
        "Playlist",
        { source: "navidrome", id: playlistId, name: playlist.name }
      ),
      trackList(tracks, { playlist: { source: "navidrome", id: playlistId, name: playlist.name }, showBitrate: true })
    );
  }

  async function renderJellyfinPlaylist(playlistId) {
    const gen = renderGen;
    loading(gen);
    const playlist = await api(`/api/jellyfin/playlist/${encodeURIComponent(playlistId)}`);
    if (stale(gen)) return;
    setTitle(playlist.name || "Jellyfin");
    const tracks = playlist.tracks || [];
    showView(
      gen,
      playAllHeader(
        playlist.name || "Jellyfin",
        `${tracks.length} Titel · Jellyfin`,
        playlist.thumbnail,
        tracks,
        [],
        "Playlist",
        { source: "jellyfin", id: playlistId, name: playlist.name }
      ),
      tracks.length
        ? trackList(tracks, { playlist: { source: "jellyfin", id: playlistId, name: playlist.name } })
        : element("div", { class: "empty", text: "Playlist ist leer." })
    );
  }

  async function renderYtPlaylist(playlistId, title) {
    const gen = renderGen;
    loading(gen);
    let playlist;
    try {
      playlist = await api(`/api/ytplaylist/${encodeURIComponent(playlistId)}`);
    } catch (error) {
      try {
        await api(`/api/album/${encodeURIComponent(playlistId)}`);
        return renderAlbum(playlistId);
      } catch {
        throw error;
      }
    }
    if (stale(gen)) return;
    setTitle(playlist.name || title || "Playlist");
    const tracks = playlist.tracks || [];

    const copy = element("button", {
      class: "chip",
      text: "In eigene Playlist kopieren",
      onclick: async () => {
        await api("/api/playlists", {
          method: "POST",
          body: { name: playlist.name, tracks: tracks.map((track) => track.sid) },
        });
        toast("Kopiert");
      },
    });

    showView(
      gen,
      playAllHeader(
        playlist.name,
        `${tracks.length} Titel`,
        playlist.thumbnail,
        tracks,
        [copy],
        "Playlist",
        { source: "youtube", id: playlistId, name: playlist.name }
      ),
      tracks.length
        ? trackList(tracks, { playlist: { source: "youtube", id: playlistId, name: playlist.name }, showBitrate: true })
        : element("div", { class: "empty", text: "Keine Titel in dieser Playlist." })
    );
  }

  async function renderPodcast(podcastId) {
    const gen = renderGen;
    loading(gen);
    const show = await api(`/api/podcast/${encodeURIComponent(podcastId)}`);
    if (stale(gen)) return;
    setTitle(show.title);
    const episodes = show.episodes || [];

    const subscribe = element("button", {
      class: `chip ${show.subscribed ? "active" : ""}`,
      text: show.subscribed ? "✓ Abonniert" : "+ Abonnieren",
      onclick: async (event) => {
        const next = !event.currentTarget.classList.contains("active");
        await api(`/api/podcast/${encodeURIComponent(podcastId)}/subscribe`, {
          method: "POST",
          body: { subscribed: next },
        });
        event.currentTarget.classList.toggle("active", next);
        event.currentTarget.textContent = next ? "✓ Abonniert" : "+ Abonnieren";
        toast(next ? "Abonniert – auch in Amperfy sichtbar" : "Abo entfernt");
      },
    });

    showView(
      gen,
      playAllHeader(show.title, `${show.author} · ${episodes.length} Episoden`, show.thumbnail, episodes, [subscribe], "Podcast"),
      show.description ? element("p", { class: "description", text: show.description }) : null,
      trackList(episodes, { subtitle: null })
    );
  }

  function localPlaylistEntry(playlist) {
    return {
      id: playlist.id,
      name: playlist.name,
      thumbnail: playlist.thumbnail,
      song_count: playlist.song_count || 0,
      source: "local",
      sourceLabel: "Deine Playlist",
      route: { name: "playlist", id: playlist.id },
    };
  }

  function navidromePlaylistEntry(playlist) {
    const id = String(playlist.navidromeId || playlist.id || "").replace(/^nd:/, "");
    return {
      id,
      name: playlist.name,
      thumbnail: playlist.thumbnail,
      song_count: playlist.song_count || 0,
      source: "navidrome",
      sourceLabel: playlist.owner ? `Navidrome · ${playlist.owner}` : "Navidrome",
      route: { name: "nplaylist", id },
    };
  }

  function youtubePlaylistEntry(playlist) {
    return {
      id: playlist.id,
      name: playlist.name || playlist.title,
      thumbnail: playlist.thumbnail,
      song_count: playlist.song_count || 0,
      source: "youtube",
      sourceLabel: "YouTube Music",
      route: { name: "ytplaylist", id: playlist.id, title: playlist.name || playlist.title },
    };
  }

  function jellyfinPlaylistEntry(playlist) {
    const id = playlist.jellyfinId || playlist.id;
    return {
      id,
      name: playlist.name,
      thumbnail: playlist.thumbnail,
      song_count: playlist.song_count || 0,
      source: "jellyfin",
      sourceLabel: "Jellyfin",
      route: { name: "jplaylist", id },
    };
  }

  function playlistVisible(visibility, source, playlistId) {
    const show = (visibility && visibility.show) || {};
    if (show[source] === false) return false;
    const selected = ((visibility && visibility.playlists) || {})[source] || ["all"];
    if (!selected.length || selected.includes("all")) return true;
    return selected.map(String).includes(String(playlistId));
  }

  async function playPlaylistEntry(entry) {
    try {
      let tracks = entry.tracks;
      if (!tracks) {
        if (entry.route.name === "playlist") {
          tracks = (await api(`/api/playlist/${encodeURIComponent(entry.route.id)}`)).tracks;
        } else if (entry.route.name === "nplaylist") {
          tracks = (await api(`/api/navidrome/playlist/${encodeURIComponent(entry.route.id)}`)).tracks;
        } else if (entry.route.name === "ytplaylist") {
          tracks = (await api(`/api/ytplaylist/${encodeURIComponent(entry.route.id)}`)).tracks;
        } else if (entry.route.name === "jplaylist") {
          tracks = (await api(`/api/jellyfin/playlist/${encodeURIComponent(entry.route.id)}`)).tracks;
        } else if (entry.route.name === "liked") {
          tracks = (await api("/api/favorites")).songs;
        }
      }
      if (!tracks || !tracks.length) {
        toast("Playlist ist leer");
        return;
      }
      rememberPlaylistPlay(entry);
      Player.play(tracks, 0);
    } catch (error) {
      toast(error.message || "Playlist nicht ladbar");
    }
  }

  function playlistCover(entry) {
    if (entry.cover === "liked") {
      return element("div", {
        class: "playlist-cover liked",
        html: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21 3.6 12.8A5.4 5.4 0 0 1 12 5.2a5.4 5.4 0 0 1 8.4 7.6z"/></svg>',
      });
    }
    if (entry.cover === "create") {
      return element("div", {
        class: "playlist-cover create",
        html: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 5h2v6h6v2h-6v6h-2v-6H5v-2h6z"/></svg>',
      });
    }
    if (entry.thumbnail) return cover(entry.thumbnail, 200);
    return element("div", {
      class: "playlist-cover",
      html: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h18v2H3V5zm0 6h12v2H3v-2zm0 6h18v2H3v-2zm16.2-7.2 4.3 2.7-4.3 2.7v-5.4z"/></svg>',
    });
  }

  function playlistTile(entry) {
    return element(
      "div",
      {
        class: `card playlist-tile${entry.cover === "create" ? " create" : ""}`,
        role: "button",
        tabindex: "0",
        onclick: () => (entry.onclick ? entry.onclick() : navigate(entry.route)),
      },
      [
        element("div", { class: "card-art" }, [
          playlistCover(entry),
          entry.cover === "create"
            ? null
            : element("button", {
                class: "card-play",
                "aria-label": "Abspielen",
                html: PLAY_ICON,
                onclick: (event) => {
                  event.stopPropagation();
                  playPlaylistEntry(entry);
                },
              }),
        ]),
        element("strong", { text: entry.name }),
        element("span", {
          text: [entry.sourceLabel, entry.song_count != null ? `${entry.song_count} Titel` : null]
            .filter(Boolean)
            .join(" · "),
        }),
      ]
    );
  }

  async function renderLiked() {
    const gen = renderGen;
    setTitle("Lieblingstitel");
    loading(gen);
    const favorites = await api("/api/favorites");
    if (stale(gen)) return;
    const tracks = favorites.songs || [];
    if (
      !showView(
        gen,
        playAllHeader("Lieblingstitel", `${tracks.length} Titel`, null, tracks, [], "Playlist", { source: "liked" }),
        tracks.length ? trackList(tracks, { playlist: { source: "liked" }, showBitrate: true }) : element("div", { class: "empty", text: "Noch keine Favoriten." })
      )
    ) {
      return;
    }
    const heroImg = $("view").querySelector(".hero img");
    if (heroImg) {
      const placeholder = element("div", {
        class: "playlist-cover liked",
        html: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21 3.6 12.8A5.4 5.4 0 0 1 12 5.2a5.4 5.4 0 0 1 8.4 7.6z"/></svg>',
      });
      placeholder.style.width = "min(232px, 38vw)";
      placeholder.style.height = "min(232px, 38vw)";
      placeholder.style.flex = "0 0 auto";
      heroImg.replaceWith(placeholder);
    }
  }

  async function renderPlaylistsHub() {
    const gen = renderGen;
    setTitle("Playlists");
    loading(gen);

    const [favorites, playlists, navidromeLists, jellyfinLists, syncState] = await Promise.all([
      api("/api/favorites").catch(() => ({ songs: [] })),
      api("/api/playlists").catch(() => ({ playlists: [], account: [] })),
      api("/api/navidrome/playlists").catch(async () => {
        const status = await api("/api/navidrome").catch(() => state.navidrome || {});
        return { configured: Boolean(status && status.configured), playlists: [], error: "Navidrome-Playlists nicht ladbar" };
      }),
      api("/api/jellyfin/playlists").catch((error) => ({
        configured: true,
        playlists: [],
        error: error.message || "Jellyfin-Playlists nicht ladbar",
      })),
      api("/api/sync").catch(() => ({ visibility: { show: {}, playlists: {} } })),
    ]);
    if (stale(gen)) return;

    const visibility = (syncState && syncState.visibility) || { show: {}, playlists: {} };
    const ownAll = (playlists.playlists || []).map(localPlaylistEntry);
    const youtubeAll = (playlists.account || []).map(youtubePlaylistEntry);
    const ndConfigured = Boolean(navidromeLists.configured || navidromeReady() || (navidromeLists.playlists || []).length);
    const jfConfigured = Boolean(
      jellyfinLists.configured ||
        (syncState.jellyfin && syncState.jellyfin.configured) ||
        (jellyfinLists.playlists || []).length
    );
    const navidromeAll = (navidromeLists.playlists || []).map(navidromePlaylistEntry);
    const jellyfinAll = (jellyfinLists.playlists || []).map(jellyfinPlaylistEntry);
    const own = ownAll.filter((item) => playlistVisible(visibility, "local", item.id));
    const youtube = youtubeAll.filter((item) => playlistVisible(visibility, "youtube", item.id));
    const navidrome = navidromeAll.filter((item) => playlistVisible(visibility, "navidrome", item.id));
    const jellyfin = jellyfinAll.filter((item) => playlistVisible(visibility, "jellyfin", item.id));
    if (ndConfigured) state.navidrome = { ...(state.navidrome || {}), configured: true };
    state.playlists = playlists.playlists || [];
    fillSidebarPlaylists([...own, ...navidrome, ...jellyfin, ...youtube]);

    const liked = {
      name: "Lieblingstitel",
      song_count: (favorites.songs || []).length,
      source: "liked",
      sourceLabel: "Deine Playlist",
      cover: "liked",
      route: { name: "liked" },
      tracks: favorites.songs || [],
    };
    const createCard = {
      name: "Neue Playlist",
      sourceLabel: "Liste anlegen",
      cover: "create",
      onclick: async () => {
        try {
          const created = await createPlaylist();
          if (!created) return;
          const id = created && created.id;
          if (id) navigate({ name: "playlist", id });
          else render({ name: "playlists" }, true);
        } catch (error) {
          toast(error.message);
        }
      },
    };

    const catalog = { all: [...own, ...navidrome, ...jellyfin, ...youtube], local: own, navidrome, jellyfin, youtube };
    renderPlaylistsHub.filter = renderPlaylistsHub.filter || "all";
    renderPlaylistsHub.query = renderPlaylistsHub.query || "";

    const results = element("div", { class: "playlist-grid" });

    function paint() {
      const filter = renderPlaylistsHub.filter;
      const query = (renderPlaylistsHub.query || "").trim().toLowerCase();
      const sort = (state.home && state.home.playlistSort) || "recent";
      let items = sortPlaylistEntries(catalog[filter] || catalog.all, sort);
      if (query) items = items.filter((item) => String(item.name || "").toLowerCase().includes(query));

      const tiles = [];
      if (filter === "all" && !query) tiles.push(playlistTile(liked), playlistTile(createCard));
      items.forEach((item) => tiles.push(playlistTile(item)));

      if (!items.length && filter === "navidrome") {
        results.replaceChildren(
          element("div", {
            class: "empty",
            text:
              navidromeLists.error ||
              "In Navidrome sind keine Playlists sichtbar. Unter Sync wählen, welche Listen hier erscheinen.",
          })
        );
        return;
      }
      if (!items.length && filter === "jellyfin") {
        results.replaceChildren(
          element("div", {
            class: "empty",
            text:
              jellyfinLists.error ||
              "In Jellyfin sind keine Playlists sichtbar. Unter Sync die Anzeige prüfen oder Jellyfin erneut testen.",
          })
        );
        return;
      }
      if (!items.length && (query || filter !== "all")) {
        results.replaceChildren(element("div", { class: "empty", text: "Keine Playlists zu diesem Filter." }));
        return;
      }
      if (!items.length && filter === "all") {
        results.replaceChildren(playlistTile(liked), playlistTile(createCard));
        return;
      }
      results.replaceChildren(...tiles);
    }

    const search = element("input", {
      class: "playlist-search",
      type: "search",
      placeholder: "Playlists durchsuchen",
      value: renderPlaylistsHub.query || "",
      oninput: (event) => {
        renderPlaylistsHub.query = event.target.value;
        paint();
      },
    });

    const filters = [
      ["all", "Alle"],
      ["local", "Deine"],
      ndConfigured ? ["navidrome", navidrome.length ? `Navidrome · ${navidrome.length}` : "Navidrome"] : null,
      jfConfigured || jellyfin.length ? ["jellyfin", jellyfin.length ? `Jellyfin · ${jellyfin.length}` : "Jellyfin"] : null,
      youtube.length ? ["youtube", "YouTube Music"] : null,
    ].filter(Boolean);

    showView(
      gen,
      pageHead(
        "Playlists",
        ndConfigured
          ? `${catalog.all.length} Listen · ${navidrome.length} Navidrome${jellyfin.length ? ` · ${jellyfin.length} Jellyfin` : ""}`
          : `${catalog.all.length} Listen · Favoriten und eigene Playlists`
      ),
      navidromeLists.error
        ? element("div", { class: "connection-status bad" }, [
            element("strong", { text: "Navidrome-Playlists nicht geladen" }),
            element("span", { text: navidromeLists.error }),
          ])
        : null,
      jellyfinLists.error
        ? element("div", { class: "connection-status bad" }, [
            element("strong", { text: "Jellyfin-Playlists nicht geladen" }),
            element("span", { text: jellyfinLists.error }),
          ])
        : null,
      element("div", { class: "playlist-toolbar" }, [
        search,
        element("button", {
          class: "chip solid",
          text: "+ Neue Playlist",
          onclick: async () => {
            try {
              const created = await createPlaylist();
              if (!created) return;
              render({ name: "playlists" }, true);
            } catch (error) {
              toast(error.message);
            }
          },
        }),
      ]),
      element(
        "div",
        { class: "search-filters" },
        filters.map(([key, label]) =>
          element("button", {
            class: `chip${key === renderPlaylistsHub.filter ? " active" : ""}`,
            text: label,
            onclick: (event) => {
              renderPlaylistsHub.filter = key;
              event.currentTarget.parentElement.querySelectorAll(".chip").forEach((chip) => chip.classList.remove("active"));
              event.currentTarget.classList.add("active");
              paint();
            },
          })
        )
      ),
      element("div", { class: "search-filters playlist-sort" }, [
        element("span", { class: "sort-label", text: "Sortierung" }),
        ...[
          ["recent", "Zuletzt gehört"],
          ["name", "Name"],
        ].map(([key, label]) =>
          element("button", {
            class: `chip${((state.home && state.home.playlistSort) || "recent") === key ? " active" : ""}`,
            text: label,
            onclick: (event) => {
              state.home = normalizeHome(state.home);
              state.home.playlistSort = key;
              persistHome();
              event.currentTarget.parentElement.querySelectorAll(".chip").forEach((chip) => chip.classList.remove("active"));
              event.currentTarget.classList.add("active");
              fillSidebarPlaylists([...own, ...navidrome, ...jellyfin, ...youtube]);
              paint();
            },
          })
        ),
      ]),
      results
    );
    paint();
  }

  async function renderLibrary() {
    const gen = renderGen;
    setTitle("Bibliothek");
    loading(gen);

    const [favorites, playlists, navidromeLibrary] = await Promise.all([
      api("/api/favorites"),
      api("/api/playlists"),
      api("/api/navidrome/library").catch(() => ({ configured: false })),
    ]);
    if (stale(gen)) return;
    const libraryPlaylists = playlists.playlists || [];
    const likedSongs = favorites.songs || [];
    const recentSongs = favorites.recent || [];
    const frequentSongs = favorites.most || [];
    const likedAlbums = favorites.albums || [];
    const likedArtists = favorites.artists || [];
    state.playlists = libraryPlaylists;
    fillSidebarPlaylists(libraryPlaylists.map(localPlaylistEntry));

    const fragment = document.createDocumentFragment();

    fragment.append(
      pageHead("Mediathek", "Favoriten, Alben und deine Bibliothek"),
      element("div", { class: "chips" }, [
        element("button", {
          class: "chip solid",
          text: "Playlists",
          onclick: () => navigate({ name: "playlists" }),
        }),
        element("button", {
          class: "chip",
          text: `↓ Offline (${Offline.tracks().length})`,
          onclick: () => navigate({ name: "offline" }),
        }),
        element("button", { class: "chip", text: "Statistiken", onclick: () => navigate({ name: "stats" }) }),
      ])
    );

    if (navidromeLibrary.configured && (navidromeLibrary.albums || []).length) {
      fragment.append(
        element("div", { class: "section" }, [
          element("h2", { text: "Zuletzt in Navidrome" }),
          element("div", { class: "row" }, navidromeLibrary.albums.map(itemCard)),
        ])
      );
    }

    for (const [title, tracks] of [
      ["Lieblingstitel", likedSongs],
      ["Zuletzt gehört", recentSongs],
      ["Am häufigsten gehört", frequentSongs],
    ]) {
      if (!tracks.length) continue;
      fragment.append(element("div", { class: "section" }, [element("h2", { text: title }), trackList(tracks, { showBitrate: true })]));
    }

    for (const [title, items] of [
      ["Lieblingsalben", likedAlbums],
      ["Lieblingsinterpreten", likedArtists],
    ]) {
      if (!items.length) continue;
      fragment.append(
        element("div", { class: "section" }, [
          element("h2", { text: title }),
          element("div", { class: "row" }, items.map(itemCard)),
        ])
      );
    }

    showView(gen, fragment);
  }

  async function renderOffline() {
    const gen = renderGen;
    setTitle("Offline");
    const tracks = Offline.tracks();
    const usage = await Offline.usage();
    if (stale(gen)) return;

    const fragment = document.createDocumentFragment();
    fragment.append(
      element("div", { class: "section" }, [
        element("dl", { class: "info" }, [
          element("dt", { text: "Gespeicherte Titel" }),
          element("dd", { text: String(tracks.length) }),
          element("dt", { text: "Belegt" }),
          element("dd", { text: usage.supported ? formatBytes(usage.usage) : "unbekannt" }),
          element("dt", { text: "Verfügbar" }),
          element("dd", { text: usage.supported ? formatBytes(usage.quota) : "unbekannt" }),
        ]),
        element("button", {
          class: "chip",
          text: "Alle Downloads löschen",
          onclick: async () => {
            if (!confirm("Alle heruntergeladenen Titel löschen?")) return;
            await Offline.clear();
            render(state.route, true);
          },
        }),
      ])
    );

    if (!tracks.length) {
      fragment.append(
        element("div", {
          class: "empty",
          text: "Noch nichts heruntergeladen. Tippe bei einem Titel auf ⋯ → Offline speichern.",
        })
      );
    } else {
      fragment.append(trackList(tracks));
    }

    showView(gen, fragment);
  }

  function barChart(entries, valueKey = "plays") {
    const max = Math.max(1, ...entries.map((entry) => entry[valueKey]));
    return element(
      "div",
      { class: "chart" },
      entries.map((entry) =>
        element("div", { class: "chart-row" }, [
          element("span", { class: "chart-label", text: entry.label || entry.name }),
          element("span", { class: "chart-bar" }, [
            element("i", { style: `width:${Math.round((entry[valueKey] / max) * 100)}%` }),
          ]),
          element("span", { class: "chart-value", text: String(entry[valueKey]) }),
        ])
      )
    );
  }

  async function renderStats() {
    const gen = renderGen;
    setTitle("Statistiken");
    loading(gen);
    const data = await api("/api/stats?limit=10");
    if (stale(gen)) return;

    if (!data.totalPlays) {
      showView(gen, element("div", { class: "empty", text: "Noch keine Wiedergaben aufgezeichnet." }));
      return;
    }

    const fragment = document.createDocumentFragment();
    fragment.append(
      element("div", { class: "section" }, [
        element("div", { class: "stat-grid" }, [
          statTile(String(data.totalPlays), "Wiedergaben"),
          statTile(formatDuration(data.totalSeconds), "Hörzeit"),
          statTile(String(data.uniqueTracks), "Titel"),
          statTile(String(data.uniqueArtists), "Interpreten"),
        ]),
        element(
          "div",
          { class: "chips" },
          data.years.map((year) =>
            element("button", {
              class: "chip solid",
              text: `Rückblick ${year}`,
              onclick: () => navigate({ name: "wrapped", year }),
            })
          )
        ),
      ])
    );

    for (const [title, entries] of [
      ["Top-Interpreten", data.topArtists],
      ["Top-Titel", data.topTracks],
      ["Top-Alben", data.topAlbums],
      ["Nach Wochentag", data.byWeekday],
      ["Nach Uhrzeit", data.byHour],
      ["Nach Monat", data.byMonth],
    ]) {
      if (!entries || !entries.length) continue;
      fragment.append(
        element("div", { class: "section" }, [element("h2", { text: title }), barChart(entries)])
      );
    }

    showView(gen, fragment);
  }

  function statTile(value, label) {
    return element("div", { class: "stat-tile" }, [
      element("strong", { text: value }),
      element("span", { text: label }),
    ]);
  }

  async function renderWrapped(year) {
    const gen = renderGen;
    setTitle(`Rückblick ${year}`);
    loading(gen);
    const data = await api(`/api/wrapped/${year}`);
    if (stale(gen)) return;

    if (data.empty) {
      showView(gen, element("div", { class: "empty", text: `Keine Daten für ${year}.` }));
      return;
    }

    showView(gen,
      element("div", { class: "wrapped" }, [
        element("h1", { text: `Dein Jahr ${year}` }),
        element("p", { class: "wrapped-lead", text: `${data.totalHours} Stunden Musik in ${data.totalPlays} Wiedergaben.` }),
        element("div", { class: "stat-grid" }, [
          statTile(String(data.uniqueArtists), "Interpreten"),
          statTile(String(data.uniqueTracks), "Titel"),
          statTile(String(data.activeDays), "aktive Tage"),
          statTile(String(data.longestStreak), "Tage am Stück"),
        ]),
        data.topArtist
          ? element("p", { class: "wrapped-lead", text: `Am meisten gehört: ${data.topArtist}` })
          : null,
        element("div", { class: "section" }, [
          element("h2", { text: "Deine Top-Titel" }),
          element(
            "div",
            {},
            data.topTracks.map((entry, position) =>
              element("div", { class: "track" }, [
                element("span", { class: "rank", text: String(position + 1) }),
                cover(entry.thumbnail, 48),
                element("div", { class: "track-text" }, [
                  element("strong", { text: entry.name }),
                  element("span", { text: `${entry.plays}×` }),
                ]),
              ])
            )
          ),
        ]),
        element("div", { class: "section" }, [
          element("h2", { text: "Deine Top-Interpreten" }),
          barChart(data.topArtists),
        ]),
        element("p", {
          class: "muted",
          text: `Aktivster Tag: ${data.busiestDay.date} mit ${data.busiestDay.plays} Wiedergaben.`,
        }),
      ])
    );
  }

  const ICONS = {
    gear: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19.1 12.6a7.4 7.4 0 0 0 .1-1.2 7.4 7.4 0 0 0-.1-1.2l2-1.6-1.9-3.3-2.4 1a7.5 7.5 0 0 0-2.1-1.2L13.2 2h-3.8L9 3.1a7.5 7.5 0 0 0-2.1 1.2l-2.4-1-1.9 3.3 2 1.6a7.4 7.4 0 0 0-.1 1.2 7.4 7.4 0 0 0 .1 1.2l-2 1.6 1.9 3.3 2.4-1a7.5 7.5 0 0 0 2.1 1.2l.4 2.6h3.8l.5-2.6a7.5 7.5 0 0 0 2.1-1.2l2.4 1 1.9-3.3-2-1.6zM11.3 15a3 3 0 1 1 0-6 3 3 0 0 1 0 6z"/></svg>',
    lock: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17 9h-1V7a4 4 0 0 0-8 0v2H7a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-9a2 2 0 0 0-2-2zm-7-2a2 2 0 1 1 4 0v2h-4V7zm7 13H7v-9h10v9z"/></svg>',
    disc: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a10 10 0 1 0 .001 20.001A10 10 0 0 0 12 2zm0 14.5A4.5 4.5 0 1 1 16.5 12 4.5 4.5 0 0 1 12 16.5zm0-6A1.5 1.5 0 1 0 13.5 12 1.5 1.5 0 0 0 12 10.5z"/></svg>',
    sync: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 6V2L7 7l5 5V8a4 4 0 1 1-4 4H6a6 6 0 1 0 6-6z"/></svg>',
    phone: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16 2H8a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2zm-4 19a1.2 1.2 0 1 1 0-2.4A1.2 1.2 0 0 1 12 21z"/></svg>',
    hub: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 20h14v-2H5v2zM12 2v12.2l3.8-3.8 1.4 1.4L12 18l-5.2-6.2 1.4-1.4L11 14.2V2h1z"/></svg>',
    eq: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 20h2V10H6v10zm5 0h2V4h-2v16zm5 0h2v-7h-2v7z"/></svg>',
    info: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a10 10 0 1 0 .001 20.001A10 10 0 0 0 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/></svg>',
    logout: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10 17v-3h4v-4h-4V7l-5 5 5 5zm9-14H5a2 2 0 0 0-2 2v4h2V5h14v14H5v-4H3v4a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V5a2 2 0 0 0-2-2z"/></svg>',
    sleep: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4a8 8 0 1 0 8 8h-2a6 6 0 1 1-6-6V4zm7.6.7-1.4 1.4 1.8 1.8 1.4-1.4L19.6 4.7zM12 2h2v3h-2V2z"/></svg>',
    users: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 12a4 4 0 1 0-4-4 4 4 0 0 0 4 4zm-7 9v-1.2A5.8 5.8 0 0 1 10.8 14h2.4A5.8 5.8 0 0 1 19 19.8V21H5zm14.5-9a3.5 3.5 0 1 0-3.2-4.9 5.9 5.9 0 0 1 0 3.8A3.5 3.5 0 0 0 19.5 12zM16 21v-1.2a7.6 7.6 0 0 0-1.1-3.8H18a4.6 4.6 0 0 1 4 2.4V21h-6z"/></svg>',
    key: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12.7 11.3A4.5 4.5 0 1 0 11 12.7l6.6 6.6 1.4-1.4-1.3-1.3 1.8-1.8-1.4-1.4-1.8 1.8-1.2-1.2 1.5-1.5-1.4-1.4-1.5 1.5-1zM7.5 10A2.5 2.5 0 1 1 10 7.5 2.5 2.5 0 0 1 7.5 10z"/></svg>',
  };

  function moreRow(title, meta, icon, onclick, extraClass) {
    return element("button", { class: extraClass ? `more-row ${extraClass}` : "more-row", onclick }, [
      element("span", { class: "more-row-icon", html: icon }),
      element("span", { class: "more-row-text" }, [
        element("strong", { text: title }),
        meta ? element("span", { text: meta }) : null,
      ]),
      element("span", { class: "more-chevron", text: "›" }),
    ]);
  }

  function configCard(title, hint, icon, children, cardClass) {
    return element("section", { class: cardClass ? `config-card ${cardClass}` : "config-card" }, [
      element("div", { class: "config-card-head" }, [
        element("span", { class: "config-card-icon", html: icon }),
        element("div", { class: "config-card-titles" }, [
          element("h2", { text: title }),
          hint ? element("p", { class: "muted", text: hint }) : null,
        ]),
      ]),
      ...[].concat(children),
    ]);
  }

  function labeledInput(id, label, attrs) {
    const options = { ...(attrs || {}) };
    const hint = options.hint;
    const span = options.span;
    delete options.hint;
    delete options.span;
    return element("div", { class: span ? "field field-span" : "field" }, [
      element("label", { for: id, text: label }),
      element("input", { id, ...options }),
      hint ? element("p", { class: "muted", text: hint }) : null,
    ]);
  }

  function labeledSelect(id, label, choices, selected, attrs) {
    const options = { ...(attrs || {}) };
    const hint = options.hint;
    const span = options.span;
    delete options.hint;
    delete options.span;
    return element("div", { class: span ? "field field-span" : "field" }, [
      element("label", { for: id, text: label }),
      element(
        "select",
        { id, class: "select", ...options },
        (choices || []).map((choice) =>
          element("option", {
            value: choice.value,
            selected: selected === choice.value ? "selected" : null,
            text: choice.label,
            "data-name": choice.name || choice.label,
          })
        )
      ),
      hint ? element("p", { class: "muted", text: hint }) : null,
    ]);
  }

  function connectionPill(ok, label) {
    return element("span", { class: `config-pill ${ok ? "ok" : "off"}`, text: label });
  }

  function navidromeStatusBox(nd) {
    const reachable = Boolean(nd.reachable);
    const configured = Boolean(nd.configured);
    let title = "Nicht konfiguriert";
    let detail = "URL, Benutzer und Passwort eintragen, dann testen.";
    let kind = "idle";
    if (configured && reachable) {
      kind = "ok";
      title = "Verbindung steht";
      const bits = [];
      if (nd.version) bits.push(nd.version);
      if (nd.playlistCount != null) bits.push(`${nd.playlistCount} Playlists`);
      if ((nd.playlists || []).length) bits.push((nd.playlists || []).slice(0, 3).join(", "));
      detail = bits.length ? bits.join(" · ") : "Navidrome antwortet.";
    } else if (configured) {
      kind = "bad";
      title = "Keine Verbindung";
      detail = nd.error || "Navidrome antwortet nicht. URL und Zugangsdaten prüfen.";
    }
    return element("div", { class: `connection-status ${kind}`, id: "nd-status" }, [
      element("strong", { text: title }),
      element("span", { text: detail }),
    ]);
  }

  function importPathHint(nd, folder) {
    const raw = String(folder ?? "").trim().replace(/\\/g, "/");
    const root = !raw || raw === "." || raw === "./" || raw === "/";
    const container = (nd.musicDir || "/music").replace(/\/$/, "");
    const unraid = (nd.musicHostDir || "/mnt/user/music").replace(/\/$/, "");
    const tail = root ? "" : "/" + raw.replace(/^\/+|\/+$/g, "");
    return `Im Container: ${container}${tail}   ·   Auf Unraid: ${unraid}${tail}  (Share „Musikbibliothek“)`;
  }

  function updateImportPathHint(nd) {
    const node = $("nd-folder-path");
    if (node) node.textContent = importPathHint(nd, $("nd-folder")?.value);
  }

  function navidromeSettings(status) {
    const nd = status.navidrome || {};
    state.navidrome = nd;

    async function navidromePayload() {
      return {
        url: $("nd-url").value.trim(),
        username: $("nd-user").value.trim(),
        password: $("nd-pass").value,
        importFolder: $("nd-folder").value,
        musicDir: nd.musicDir,
      };
    }

    return configCard(
      "Navidrome",
      "Dein Navidrome-Konto. Playlists und Downloads laufen unter diesem Benutzer – andere Nutzer sehen nur ihre eigenen Listen.",
      ICONS.disc,
      [
      navidromeStatusBox(nd),
      element("div", { class: "settings-form" }, [
        labeledInput("nd-url", "Server-URL", {
          type: "url",
          value: nd.url || "",
          placeholder: "http://192.168.0.188:4533",
          autocomplete: "off",
        }),
        labeledInput("nd-user", "Benutzer", {
          type: "text",
          value: nd.username || "",
          placeholder: "Navidrome-Benutzer",
          autocomplete: "username",
        }),
        labeledInput("nd-pass", "Passwort", {
          type: "password",
          placeholder: nd.passwordSet ? "Unverändert lassen" : "Navidrome-Passwort",
          autocomplete: "new-password",
        }),
        element("div", { class: "field" }, [
          element("label", { for: "nd-folder", text: "Import-Ordner" }),
          element("input", {
            type: "text",
            id: "nd-folder",
            value: nd.importFolderIsRoot ? "." : nd.importFolder || ".",
            placeholder: ".  = direkt unter /music",
            oninput: () => updateImportPathHint(nd),
          }),
          element("p", {
            class: "muted",
            text: "Unterordner in der Musikbibliothek, z. B. YouTube. Für die Root-Bibliothek . oder / eintragen – dann landen die Titel direkt unter /music (Interpret/Album/…), nicht in einem YouTube-Ordner. Leeres Feld gilt ebenfalls als Root.",
          }),
          element("p", {
            class: "muted",
            id: "nd-folder-path",
            text: importPathHint(nd, nd.importFolderIsRoot ? "." : nd.importFolder),
          }),
        ]),
        nd.musicDirWritable
          ? null
          : element("p", {
              class: "muted",
              text: `Musikordner nicht beschreibbar (${nd.musicDir || "/music"}). In Unraid denselben Share wie Navidrome unter „Musikbibliothek“ einhängen.`,
            }),
        element("div", { class: "row-buttons" }, [
          element("button", {
            class: "chip",
            id: "nd-test",
            text: "Verbindung testen",
            onclick: async (event) => {
              const button = event.currentTarget;
              button.disabled = true;
              button.textContent = "Testet …";
              try {
                const data = await api("/api/navidrome/test", { method: "POST", body: await navidromePayload() });
                state.navidrome = { ...nd, ...data, configured: true, reachable: true };
                const box = $("nd-status");
                if (box) box.replaceWith(navidromeStatusBox(state.navidrome));
                toast(
                  data.playlistCount
                    ? `Verbunden · ${data.playlistCount} Playlists`
                    : "Verbunden, aber keine Playlists gefunden"
                );
              } catch (error) {
                const box = $("nd-status");
                if (box) {
                  box.replaceWith(
                    navidromeStatusBox({ configured: true, reachable: false, error: error.message })
                  );
                }
                toast(error.message);
              } finally {
                button.disabled = false;
                button.textContent = "Verbindung testen";
              }
            },
          }),
          element("button", {
            class: "chip solid",
            text: "Speichern",
            onclick: async () => {
              try {
                const data = await api("/api/navidrome", {
                  method: "PUT",
                  body: await navidromePayload(),
                });
                state.navidrome = data;
                toast(data.reachable ? "Navidrome gespeichert und verbunden" : "Gespeichert");
                render(state.route, true);
              } catch (error) {
                toast(error.message);
              }
            },
          }),
        ]),
      ]),
    ]
    );
  }

  function musikatSettings(status) {
    const mk = status.musikat || {};
    state.musikat = mk;
    return configCard(
      "MusiKat",
      mk.configured
        ? mk.reachable
          ? "MusiKat ist verbunden, wird für den Qualitäts-Tausch aber nicht mehr genutzt – dort kommt dieselbe YouTube-Qualität an."
          : "Gespeichert, aber MusiKat antwortet nicht. URL prüfen – im LAN z. B. http://192.168.0.219:8000."
        : "Optional. Für den Qualitäts-Tausch nicht nötig: MusiKat lädt keine echte höhere Bitrate als YouTube Music.",
      ICONS.disc,
      [
      element("div", { class: "settings-form" }, [
        labeledInput("mk-url", "Server-URL", {
          type: "url",
          value: mk.url || "",
          placeholder: "http://192.168.0.219:8000",
          autocomplete: "off",
        }),
        element("button", {
          class: "chip solid",
          text: "Verbinden",
          onclick: async () => {
            try {
              const data = await api("/api/musikat", {
                method: "PUT",
                body: { url: $("mk-url").value.trim() },
              });
              state.musikat = data;
              toast(data.reachable ? "MusiKat verbunden" : "Gespeichert");
              render(state.route, true);
            } catch (error) {
              toast(error.message);
            }
          },
        }),
      ]),
    ]);
  }

  function usenetSettings(status) {
    const usenet = status.usenet || {};
    const cats = Array.isArray(usenet.categories) ? usenet.categories : [];
    const categoryChoices = cats.length
      ? cats.map((name) => ({ value: name, label: name }))
      : [{ value: usenet.sabnzbdCategory || "", label: usenet.sabnzbdCategory || "Standard" }];
    return configCard(
      "Usenet · SABnzbd",
      usenet.configured
        ? usenet.reachable
          ? "Indexer und SABnzbd sind verbunden. Unter Bessere Qualität geht das NZB mit der gewählten Kategorie an SABnzbd."
          : "Gespeichert, aber Indexer oder SABnzbd antwortet nicht. URLs und API-Keys prüfen."
        : "Für bessere Qualität per Usenet: Newznab-Indexer, SABnzbd und die Kategorie eintragen. SABnzbd lädt damit, eine andere App importiert danach in Navidrome.",
      ICONS.hub,
      [
        element("div", { class: "settings-form" }, [
          labeledInput("usenet-url", "Indexer-URL", {
            type: "url",
            value: usenet.indexerUrl || "",
            placeholder: "https://indexer.example",
            autocomplete: "off",
          }),
          labeledInput("usenet-key", "Indexer-API-Key", {
            type: "password",
            placeholder: usenet.indexerKeySet ? "Unverändert lassen" : "API-Key",
            autocomplete: "new-password",
          }),
          labeledInput("sab-url", "SABnzbd-URL", {
            type: "url",
            value: usenet.sabnzbdUrl || "",
            placeholder: "http://192.168.0.188:8080",
            autocomplete: "off",
          }),
          labeledInput("sab-key", "SABnzbd-API-Key", {
            type: "password",
            placeholder: usenet.sabnzbdKeySet ? "Unverändert lassen" : "API-Key",
            autocomplete: "new-password",
          }),
          cats.length
            ? labeledSelect("sab-cat", "SABnzbd-Kategorie", categoryChoices, usenet.sabnzbdCategory || cats[0] || "", {
                hint: "SABnzbd lädt mit dieser Kategorie. Den Import in die Navidrome-Bibliothek übernimmt die andere App.",
              })
            : labeledInput("sab-cat", "SABnzbd-Kategorie", {
                type: "text",
                value: usenet.sabnzbdCategory || "",
                placeholder: "music",
                autocomplete: "off",
                hint: "SABnzbd lädt mit dieser Kategorie. Den Import in die Navidrome-Bibliothek übernimmt die andere App.",
              }),
          usenet.indexerError
            ? element("p", { class: "muted", text: `Indexer: ${usenet.indexerError}` })
            : null,
          usenet.sabnzbdError
            ? element("p", { class: "muted", text: `SABnzbd: ${usenet.sabnzbdError}` })
            : null,
          element("div", { class: "row-buttons" }, [
            element("button", {
              class: "chip solid",
              text: "Speichern",
              onclick: async () => {
                try {
                  const data = await api("/api/usenet", {
                    method: "PUT",
                    body: {
                      indexerUrl: $("usenet-url").value.trim(),
                      indexerApiKey: $("usenet-key").value,
                      sabnzbdUrl: $("sab-url").value.trim(),
                      sabnzbdApiKey: $("sab-key").value,
                      sabnzbdCategory: $("sab-cat").value.trim(),
                    },
                  });
                  toast(data.reachable ? "Usenet und SABnzbd verbunden" : "Gespeichert");
                  render(state.route, true);
                } catch (error) {
                  toast(error.message);
                }
              },
            }),
          ]),
        ]),
      ]
    );
  }

  function mediasyncSettings(status) {
    const ms = status.mediasync || {};
    state.mediasync = ms;
    return configCard(
      "MediaSync",
      ms.configured
        ? ms.reachable
          ? "Optional: alter MediaSync-Container. Shazam, CSV und iPhone-Kurzbefehl laufen jetzt unter Hub in dieser App."
          : "Gespeichert, aber MediaSync antwortet nicht. URL prüfen – im LAN z. B. http://192.168.0.188:PORT."
        : "Optional. Shazam/CSV/iPhone liegen unter Hub. Hier nur noch verbinden, wenn der alte MediaSync-Container weiter genutzt wird.",
      ICONS.sync,
      [
      element("div", { class: "settings-form" }, [
        labeledInput("ms-url", "Server-URL", {
          type: "url",
          value: ms.url || "",
          placeholder: "http://192.168.0.188:8090",
          autocomplete: "off",
        }),
        labeledInput("ms-user", "Benutzer (optional)", {
          type: "text",
          value: ms.username || "",
          placeholder: "Benutzer",
          autocomplete: "username",
        }),
        labeledInput("ms-pass", "Passwort (optional)", {
          type: "password",
          placeholder: ms.passwordSet ? "Unverändert lassen" : "Passwort",
          autocomplete: "new-password",
        }),
        element("button", {
          class: "chip solid",
          text: "Verbinden",
          onclick: async () => {
            try {
              const data = await api("/api/mediasync", {
                method: "PUT",
                body: {
                  url: $("ms-url").value.trim(),
                  username: $("ms-user").value.trim(),
                  password: $("ms-pass").value,
                },
              });
              state.mediasync = data;
              toast(data.reachable ? "MediaSync verbunden" : "Gespeichert");
              render(state.route, true);
            } catch (error) {
              toast(error.message);
            }
          },
        }),
      ]),
    ]);
  }

  function accountSettings(status) {
    return configCard(
      "Dein Zugang",
      "Benutzername und Passwort für Music Play und Amperfy (Subsonic). Jeder Nutzer hat eigene Daten.",
      ICONS.lock,
      [
        element("div", { class: "settings-form" }, [
          labeledInput("acct-user", "Benutzername", {
            type: "text",
            value: status.subsonicUser || "musicplay",
            autocomplete: "username",
            placeholder: "Benutzername für Amperfy",
          }),
          labeledInput("acct-pass", "Passwort", {
            type: "password",
            autocomplete: "new-password",
            placeholder: status.passwordRequired ? "Neues Passwort" : "Mindestens 8 Zeichen",
          }),
          labeledInput("acct-pass2", "Passwort wiederholen", {
            type: "password",
            autocomplete: "new-password",
            placeholder: "Passwort wiederholen",
          }),
          element("div", { class: "row-buttons" }, [
            element("button", {
              class: "chip",
              text: "Abmelden",
              onclick: () => signOut(),
            }),
            element("button", {
              class: "chip solid",
              text: "Speichern",
              onclick: async () => {
                const username = $("acct-user").value.trim();
                const password = $("acct-pass").value;
                const passwordConfirm = $("acct-pass2").value;
                if (!password) {
                  toast("Passwort eingeben");
                  return;
                }
                if (password.length < 8) {
                  toast("Passwort mindestens 8 Zeichen");
                  return;
                }
                try {
                  const data = await api("/api/account", {
                    method: "POST",
                    body: { username, password, passwordConfirm },
                  });
                  if (data.token) persistToken(data.token);
                  toast(data.passwordRequired ? "Passwort gespeichert" : "Bitte ein Passwort eingeben");
                  render(state.route, true);
                } catch (error) {
                  toast(error.message);
                }
              },
            }),
          ]),
        ]),
      ]
    );
  }

  function amperfySettings(status) {
    return configCard(
      "Amperfy / Subsonic",
      "In Amperfy denselben Benutzernamen und dasselbe Passwort wie hier unter Zugang verwenden.",
      ICONS.phone,
      [
        element("dl", { class: "info" }, [
          element("dt", { text: "Servertyp" }),
          element("dd", { text: "Subsonic" }),
          element("dt", { text: "URL" }),
          element("dd", { text: window.location.origin }),
          element("dt", { text: "Benutzer" }),
          element("dd", { text: status.subsonicUser }),
          element("dt", { text: "Passwort" }),
          element("dd", { text: status.passwordRequired ? "wie unter Zugang gesetzt" : "kein Passwort nötig" }),
        ]),
      ]
    );
  }

  const SHAZAM_SHORTCUT_NAME = "Add 2 MusikPlay";
  const SHAZAM_SHORTCUT_FILE = "Add 2 MusikPlay.shortcut";

  function hubPlaylistSelection() {
    const select = $("hub-playlist");
    const value = (select && select.value) || "";
    if (value === "__new__") {
      const name = (($("hub-playlist-new") && $("hub-playlist-new").value) || "").trim() || "Shazam";
      return { default_playlist_id: "", default_playlist_name: name };
    }
    const option = select && select.selectedOptions && select.selectedOptions[0];
    const name = ((option && (option.dataset.name || option.textContent)) || "").trim() || "Shazam";
    return { default_playlist_id: value, default_playlist_name: name };
  }

  function toggleHubPlaylistNew() {
    const wrap = $("hub-playlist-new-wrap");
    const select = $("hub-playlist");
    if (!wrap || !select) return;
    wrap.hidden = select.value !== "__new__";
  }

  async function saveShazamHubSettings() {
    await api("/api/hub", { method: "PUT", body: hubPlaylistSelection() });
  }

  async function fetchShortcutFile() {
    const headers = {};
    const sessionToken = readStoredToken();
    const request = (extra) =>
      fetch("/api/hub/shortcut", {
        credentials: "include",
        headers: extra,
      });
    let response = await request(headers);
    if (response.status === 401 && sessionToken) {
      response = await request({ "X-Music-Play-Token": sessionToken });
    }
    if (!response.ok) {
      const detail = (await response.text()).trim();
      throw new Error(detail || "Kurzbefehl konnte nicht erzeugt werden.");
    }
    const buffer = await response.arrayBuffer();
    if (!buffer || !buffer.byteLength) throw new Error("Kurzbefehl-Datei ist leer.");
    const magic = String.fromCharCode(...new Uint8Array(buffer.slice(0, 4)));
    if (magic !== "AEA1") throw new Error("Der Kurzbefehl wurde nicht signiert.");
    return new File([buffer], SHAZAM_SHORTCUT_FILE, { type: "application/x-apple-shortcut" });
  }

  function openShortcutSavedSheet() {
    openSheet("Add 2 MusikPlay", [
      element("p", {
        class: "muted",
        text: "Die signierte Datei liegt auf dem iPhone. Mit „In Kurzbefehle öffnen“ speichern — nicht über eine Kurzbefehl-URL.",
      }),
      element("ol", { class: "hub-steps" }, [
        element("li", { text: "Wenn iOS fragt: In Kurzbefehle öffnen und hinzufügen." }),
        element("li", { text: "Beim Hinzufügen das Token von dieser Seite einfügen." }),
        element("li", { text: "Danach in Shazam: Senden an → Add 2 MusikPlay." }),
      ]),
      element("button", {
        class: "chip solid",
        type: "button",
        text: "Fertig",
        onclick: closeSheet,
      }),
    ]);
  }

  async function installShazamShortcut() {
    const ios =
      /iPad|iPhone|iPod/.test(navigator.userAgent || "") ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    try {
      await saveShazamHubSettings();
      const file = await fetchShortcutFile();
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        try {
          await navigator.share({ files: [file], title: SHAZAM_SHORTCUT_NAME });
          openShortcutSavedSheet();
          return;
        } catch (error) {
          if (error && error.name === "AbortError") return;
        }
      }
      if (ios) {
        window.location.assign("/api/hub/shortcut");
        openShortcutSavedSheet();
        return;
      }
      const objectUrl = URL.createObjectURL(file);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = SHAZAM_SHORTCUT_FILE;
      link.rel = "noopener";
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 8000);
      openShortcutSavedSheet();
    } catch (error) {
      toast(error.message || "Kurzbefehl konnte nicht gespeichert werden.");
    }
  }

  function shazamSettings(hub) {
    const token = hub.shortcutToken || "";
    const shortcutUrl = hub.tracksUrl || `${location.origin}/api/tracks`;
    const playlists = hub.playlists || [];
    const savedId = hub.defaultPlaylistId || "";
    const savedName = hub.defaultPlaylistName || "Shazam";
    const choices = playlists.map((item) => ({
      value: item.id,
      label: item.source === "navidrome" ? `${item.name} · Navidrome` : item.name,
      name: item.name,
    }));
    let selected = choices.some((item) => item.value === savedId) ? savedId : "";
    if (!selected && savedName) {
      const byName = choices.find((item) => (item.name || "").toLowerCase() === savedName.toLowerCase());
      if (byName) selected = byName.value;
    }
    if (!selected) selected = "__new__";
    choices.push({ value: "__new__", label: "Neue Playlist…", name: savedName });
    return configCard(
      "iPhone · Shazam",
      "Auf dem iPhone speichert der Button den signierten Kurzbefehl „Add 2 MusikPlay“. In Kurzbefehle öffnen und beim Hinzufügen das Token einfügen — danach erscheint er in Shazam unter Senden an.",
      ICONS.phone,
      [
        element("div", { class: "settings-form" }, [
          labeledSelect("hub-playlist", "Ziel-Playlist", choices, selected, {
            hint: "Shazam-Treffer landen in dieser Playlist. Fehlende Titel kommen von Usenet: zuerst als Single, sonst das ganze Album. FLAC hat Vorrang.",
            onchange: toggleHubPlaylistNew,
          }),
          element("div", { id: "hub-playlist-new-wrap", hidden: selected === "__new__" ? null : "hidden" }, [
            labeledInput("hub-playlist-new", "Name der neuen Playlist", {
              type: "text",
              value: selected === "__new__" ? savedName : "",
              placeholder: "Shazam",
            }),
          ]),
          element("div", { class: "row-buttons" }, [
            element("button", {
              class: "chip solid",
              type: "button",
              text: "Signierten Kurzbefehl speichern",
              onclick: () => installShazamShortcut(),
            }),
            element("button", {
              class: "chip",
              type: "button",
              text: "Playlist speichern",
              onclick: async () => {
                try {
                  await saveShazamHubSettings();
                  toast("Playlist gespeichert");
                } catch (error) {
                  toast(error.message);
                }
              },
            }),
          ]),
          element("ol", { class: "hub-steps" }, [
            element("li", { text: "Button auf dem iPhone tippen und die signierte Datei in Kurzbefehle öffnen." }),
            element("li", { text: "Beim Hinzufügen das Token von unten einfügen." }),
            element("li", { text: "In Shazam einen Titel erkennen, dann Senden an → Add 2 MusikPlay." }),
          ]),
          element("div", { class: "field field-span" }, [
            element("label", { text: "Kurzbefehl-URL" }),
            element("div", { class: "hub-token" }, [
              element("input", { type: "text", value: shortcutUrl, readonly: "readonly" }),
              element("button", {
                class: "chip",
                type: "button",
                text: "Kopieren",
                onclick: async () => {
                  try {
                    await navigator.clipboard.writeText(shortcutUrl);
                    toast("URL kopiert");
                  } catch (error) {
                    toast(shortcutUrl);
                  }
                },
              }),
            ]),
          ]),
          element("div", { class: "field field-span" }, [
            element("label", { text: "Token (X-MediaSync-Token)" }),
            element("div", { class: "hub-token" }, [
              element("input", { id: "hub-token", type: "text", value: token, readonly: "readonly" }),
              element("button", {
                class: "chip",
                type: "button",
                text: "Kopieren",
                onclick: async () => {
                  try {
                    await navigator.clipboard.writeText($("hub-token").value);
                    toast("Token kopiert");
                  } catch (error) {
                    toast("Token nicht kopierbar");
                  }
                },
              }),
              element("button", {
                class: "chip",
                type: "button",
                text: "Neu erzeugen",
                onclick: async () => {
                  try {
                    await api("/api/hub/token", { method: "POST" });
                    toast("Neues Token — Kurzbefehl danach neu speichern.");
                    render(state.route, true);
                  } catch (error) {
                    toast(error.message);
                  }
                },
              }),
            ]),
          ]),
        ]),
      ]
    );
  }

  function loginGateSettings(status) {
    const loginOn = status.loginRequired !== false && !status.needsSetup;
    return configCard(
      "App-Anmeldung",
      "Wenn der Reverse-Proxy (Authelia, Authentik, NPM) schon schützt, kannst du das Music-Play-Login ausmachen. Dann kommt jeder durch, der den Proxy passiert – als Admin-Konto. Für Pocket ID / OIDC siehe die Karte darunter.",
      ICONS.lock,
      [
        element("label", { class: "switch" }, [
          element("input", {
            type: "checkbox",
            checked: loginOn ? "checked" : null,
            onchange: async (event) => {
              const enabled = event.target.checked;
              const ok = enabled
                ? confirm("App-Anmeldung wieder einschalten? Beim nächsten Öffnen ohne gespeicherte Session erscheint das Login.")
                : confirm("App-Anmeldung ausschalten? Der Reverse-Proxy muss den Zugriff schützen. Music Play lässt dann jeden durch, der die URL erreicht.");
              if (!ok) {
                event.target.checked = !enabled;
                return;
              }
              try {
                const data = await api("/api/auth/login-required", {
                  method: "PUT",
                  body: { enabled },
                });
                state.passwordRequired = !!data.loginRequired;
                toast(data.loginRequired ? "App-Anmeldung ist an" : "App-Anmeldung aus – Proxy schützt");
                render(state.route, true);
              } catch (error) {
                event.target.checked = !enabled;
                toast(error.message);
              }
            },
          }),
          element("span", { text: "Benutzer-Login in der App verlangen" }),
        ]),
        element("p", {
          class: "muted",
          text: loginOn
            ? "Aktuell: Login in Music Play (Passwort und/oder OIDC je nach Modus)."
            : "Aktuell: kein App-Login. Zugriff nur über den Proxy.",
        }),
      ]
    );
  }

  function oidcSettings(status) {
    const oidc = status.oidc || {};
    const mode = oidc.authMode || "password";
    const modeOptions = [
      { value: "password", label: "Nur Passwort" },
      { value: "oidc", label: "Nur OIDC" },
      { value: "both", label: "Beides (Passwort + OIDC)" },
      { value: "internal_both", label: "Intern beides, extern nur OIDC" },
    ];
    return configCard(
      "OIDC / Pocket ID",
      "OpenID Connect für die Web-Anmeldung (z. B. Pocket ID). Redirect-URI in Pocket ID eintragen. Subsonic/Amperfy bleibt beim Passwort.",
      ICONS.key,
      [
        element("div", { class: "settings-form" }, [
        status.loginRequired === false
          ? element("p", {
              class: "muted",
              text: "App-Anmeldung ist aus (Karte darüber). Ohne dieses Login kommt jeder direkt in die App – OIDC wird dann nicht gefragt. Beim Speichern mit „OIDC aktiv“ wird die App-Anmeldung eingeschaltet.",
            })
          : null,
        element("label", { class: "switch" }, [
          element("input", {
            type: "checkbox",
            id: "oidc-enabled",
            checked: oidc.enabled ? "checked" : null,
          }),
          element("span", { text: "OIDC aktiv" }),
        ]),
        element("div", { class: "settings-form-grid" }, [
        labeledInput("oidc-name", "Anzeigename auf dem Login", {
          type: "text",
          value: oidc.displayName || "Pocket ID",
          placeholder: "Pocket ID",
        }),
        labeledInput("oidc-issuer", "Issuer-URL", {
          type: "url",
          value: oidc.issuer || "",
          placeholder: "https://id.example.com",
          autocomplete: "off",
        }),
        labeledInput("oidc-client-id", "Client ID", {
          type: "text",
          value: oidc.clientId || "",
          autocomplete: "off",
        }),
        labeledInput("oidc-client-secret", "Client Secret", {
          type: "password",
          value: "",
          placeholder: oidc.clientSecretSet ? "Unverändert lassen" : "Secret",
          autocomplete: "new-password",
        }),
        labeledInput("oidc-redirect", "Redirect URI (optional)", {
          type: "url",
          value: oidc.redirectUri || "",
          placeholder: oidc.redirectUriSuggested || "https://music.example.com/auth/oidc/callback",
          autocomplete: "off",
          span: true,
          hint: `Empfohlen: ${(oidc.redirectUriSuggested || oidc.redirectUri || "/auth/oidc/callback").toString()}`,
        }),
        labeledSelect("oidc-mode", "Login-Modus", modeOptions, mode),
        labeledInput("oidc-internal", "Interne Netze", {
          type: "text",
          value: oidc.internalNetworks || "",
          placeholder: "10.0.0.0/8,192.168.0.0/16",
          autocomplete: "off",
          hint: "CIDR, kommagetrennt. Für „Intern beides“: aus dem LAN Passwort + OIDC, von extern nur OIDC.",
        }),
        ]),
        element("label", { class: "switch" }, [
          element("input", {
            type: "checkbox",
            id: "oidc-auto-create",
            checked: oidc.autoCreateUsers !== false ? "checked" : null,
          }),
          element("span", { text: "Benutzer beim ersten OIDC-Login automatisch anlegen" }),
        ]),
        element("div", { class: "row-buttons" }, [
          element("button", {
            class: "chip solid",
            text: "Speichern",
            onclick: async () => {
              try {
                const body = {
                  enabled: $("oidc-enabled").checked,
                  display_name: $("oidc-name").value.trim(),
                  issuer: $("oidc-issuer").value.trim(),
                  client_id: $("oidc-client-id").value.trim(),
                  redirect_uri: $("oidc-redirect").value.trim(),
                  auth_mode: $("oidc-mode").value,
                  internal_networks: $("oidc-internal").value.trim(),
                  auto_create_users: $("oidc-auto-create").checked,
                };
                const secret = $("oidc-client-secret").value;
                if (secret) body.client_secret = secret;
                const saved = await api("/api/oidc", { method: "PUT", body });
                if (saved.loginRequired !== false) state.passwordRequired = true;
                toast("OIDC gespeichert. Zum Testen oben rechts abmelden.");
                render(state.route, true);
              } catch (error) {
                toast(error.message);
              }
            },
          }),
          element("button", {
            class: "chip",
            text: "Discovery testen",
            onclick: async () => {
              try {
                await api("/api/oidc", {
                  method: "PUT",
                  body: {
                    enabled: $("oidc-enabled").checked,
                    display_name: $("oidc-name").value.trim(),
                    issuer: $("oidc-issuer").value.trim(),
                    client_id: $("oidc-client-id").value.trim(),
                    redirect_uri: $("oidc-redirect").value.trim(),
                    auth_mode: $("oidc-mode").value,
                    internal_networks: $("oidc-internal").value.trim(),
                    auto_create_users: $("oidc-auto-create").checked,
                    ...( $("oidc-client-secret").value ? { client_secret: $("oidc-client-secret").value } : {} ),
                  },
                });
                const result = await api("/api/oidc/test", { method: "POST" });
                if (!result.ok) throw new Error(result.error || "Discovery fehlgeschlagen");
                toast("OIDC Discovery ok");
              } catch (error) {
                toast(error.message);
              }
            },
          }),
        ]),
        ]),
      ],
      "config-card-wide"
    );
  }

  function usersAdminSettings(users) {
    const items = users || [];
    return configCard(
      "Benutzerverwaltung",
      "Konten anlegen, Passwort zurücksetzen, wenn jemand es vergessen hat. Navidrome-Daten setzt jeder selbst.",
      ICONS.users,
      [
        element(
          "div",
          { class: "user-list" },
          items.map((user) =>
            element("div", { class: "user-row" }, [
              element("div", { class: "user-row-text" }, [
                element("strong", { text: user.username + (user.role === "admin" ? " · Admin" : "") }),
                element("span", {
                  text: user.navidromeConfigured
                    ? `Navidrome: ${user.navidromeUser || "verbunden"}`
                    : "Navidrome noch nicht eingerichtet",
                }),
              ]),
              element("div", { class: "user-row-actions" }, [
                element("button", {
                  class: "chip",
                  text: "Passwort",
                  onclick: async () => {
                    const password = prompt(`Neues Passwort für „${user.username}“ (mindestens 8 Zeichen)`);
                    if (!password) return;
                    const passwordConfirm = prompt("Passwort wiederholen");
                    if (passwordConfirm == null) return;
                    try {
                      await api(`/api/users/${encodeURIComponent(user.username)}`, {
                        method: "PUT",
                        body: { password, passwordConfirm },
                      });
                      toast(`Passwort für „${user.username}“ gesetzt`);
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
                user.username === state.user
                  ? element("span", { class: "muted", text: "du" })
                  : element("button", {
                      class: "chip",
                      text: "Löschen",
                      onclick: async () => {
                        if (!confirm(`Benutzer „${user.username}“ löschen?`)) return;
                        try {
                          await api(`/api/users/${encodeURIComponent(user.username)}`, { method: "DELETE" });
                          toast("Benutzer gelöscht");
                          render(state.route, true);
                        } catch (error) {
                          toast(error.message);
                        }
                      },
                    }),
              ]),
            ])
          )
        ),
        element("div", { class: "settings-form" }, [
          labeledInput("new-user", "Neuer Benutzername", { type: "text", autocomplete: "off", placeholder: "z. B. anna" }),
          labeledInput("new-pass", "Passwort", { type: "password", autocomplete: "new-password", placeholder: "Mindestens 8 Zeichen" }),
          labeledInput("new-pass2", "Passwort wiederholen", { type: "password", autocomplete: "new-password" }),
          element("button", {
            class: "chip solid",
            text: "Benutzer anlegen",
            onclick: async () => {
              const username = $("new-user").value.trim();
              const password = $("new-pass").value;
              const passwordConfirm = $("new-pass2").value;
              if (!username || !password) {
                toast("Benutzername und Passwort eingeben");
                return;
              }
              try {
                await api("/api/users", { method: "POST", body: { username, password, passwordConfirm } });
                toast(`„${username}“ angelegt`);
                render(state.route, true);
              } catch (error) {
                toast(error.message);
              }
            },
          }),
        ]),
      ]
    );
  }

  function linkStatus(item) {
    if (!item || !item.configured) return "nicht konfiguriert";
    if (item.reachable) return item.version ? `verbunden · ${item.version}` : "verbunden";
    return "nicht erreichbar";
  }

  function hubJobRow(job) {
    const status = job.status || "";
    const label = [job.artist, job.title].filter(Boolean).join(" – ") || job.message || "Import";
    const stateLabel =
      status === "done" ? "fertig" : status === "error" ? "fehler" : status === "running" ? "läuft" : "wartet";
    return element("div", { class: "hub-job" }, [
      element("div", {}, [
        element("strong", { text: label }),
        element("p", { class: "muted", text: job.message || `${job.current || 0}/${job.total || 1}` }),
      ]),
      element("span", { class: status === "error" ? "hub-job-err" : status === "done" ? "hub-job-ok" : "muted", text: stateLabel }),
    ]);
  }

  function playlistCountLabel(items) {
    const count = (items || []).length;
    if (!count) return "Keine Playlists";
    return count === 1 ? "1 Playlist" : `${count} Playlists`;
  }

  function syncPickList(idPrefix, items, selected) {
    const chosen = new Set((selected || ["all"]).map(String));
    const allOn = !selected || !selected.length || chosen.has("all");
    const list = items || [];
    const rows = [
      element("label", { class: "sync-pick-row is-all" }, [
        element("input", { type: "checkbox", class: `${idPrefix}-all`, checked: allOn ? "checked" : null }),
        element("span", { class: "sync-pick-name", text: "Alle Playlists" }),
      ]),
      ...list.map((item) =>
        element("label", { class: "sync-pick-row" }, [
          element("input", {
            type: "checkbox",
            class: `${idPrefix}-item`,
            value: String(item.id),
            checked: allOn || chosen.has(String(item.id)) ? "checked" : null,
          }),
          element("span", { class: "sync-pick-name", text: item.name || "Playlist", title: item.name || "Playlist" }),
          item.song_count != null
            ? element("span", { class: "sync-count", text: String(item.song_count) })
            : null,
        ])
      ),
    ];
    if (!list.length) {
      rows.push(element("p", { class: "sync-pick-empty", text: "Keine Playlists auf diesem Server." }));
    }
    const box = element("div", { class: "sync-pick", id: `${idPrefix}-box` }, rows);
    const allBox = box.querySelector(`.${idPrefix}-all`);
    const itemBoxes = () => [...box.querySelectorAll(`.${idPrefix}-item`)];
    allBox?.addEventListener("change", () => {
      itemBoxes().forEach((input) => {
        input.checked = allBox.checked;
      });
    });
    itemBoxes().forEach((input) => {
      input.addEventListener("change", () => {
        if (!input.checked && allBox) allBox.checked = false;
        if (itemBoxes().every((node) => node.checked) && allBox) allBox.checked = true;
      });
    });
    return box;
  }

  function syncSelectedIds(idPrefix) {
    const box = $(`${idPrefix}-box`);
    if (!box) return ["all"];
    const allBox = box.querySelector(`.${idPrefix}-all`);
    if (allBox && allBox.checked) return ["all"];
    return [...box.querySelectorAll(`.${idPrefix}-item`)].filter((input) => input.checked).map((input) => input.value);
  }

  function lastMirrorLabel(ts) {
    const value = Number(ts) || 0;
    if (!value) return "Noch kein automatischer Abgleich.";
    return `Zuletzt abgeglichen: ${new Date(value * 1000).toLocaleString("de-CH")}`;
  }

  function lastRepairLabel(ts, result) {
    const value = Number(ts) || 0;
    const summary = result || {};
    const bits = [];
    if (value) bits.push(`Zuletzt geprüft: ${new Date(value * 1000).toLocaleString("de-CH")}`);
    if (summary.missing != null) {
      bits.push(`${summary.missing} fehlend, ${summary.restored || 0} verknüpft, ${summary.downloaded || 0} geladen`);
    }
    return bits.join(" · ") || "Noch keine Prüfung.";
  }

  function repairMissingRows(repair) {
    if (repair.error) return [element("p", { class: "muted", text: repair.error })];
    const items = repair.missing || [];
    if (!items.length) return [element("p", { class: "muted", text: "Keine fehlenden Playlist-Titel gefunden." })];
    return items.map((item) =>
      element("div", { class: "hub-job" }, [
        element("div", {}, [
          element("strong", { text: [item.artist, item.title].filter(Boolean).join(" – ") || "Titel" }),
          element("p", {
            class: "muted",
            text: `${item.playlist || "Playlist"} · Nr. ${item.position || "?"}`,
          }),
        ]),
        element("span", { class: "hub-job-err", text: "fehlt" }),
      ])
    );
  }

  function unionPlaylistNames(catalog) {
    const map = new Map();
    for (const key of ["musicplay", "navidrome", "jellyfin"]) {
      for (const item of catalog[key] || []) {
        const name = item.name || "";
        if (!name) continue;
        const slug = name.trim().toLowerCase();
        const prev = map.get(slug);
        if (!prev) map.set(slug, { id: name, name, song_count: item.song_count || 0 });
        else prev.song_count = Math.max(prev.song_count || 0, item.song_count || 0);
      }
    }
    return [...map.values()].sort((left, right) => left.name.localeCompare(right.name, "de"));
  }

  function selectedMirrorBackends() {
    return [...document.querySelectorAll("#sync-backends input:checked")].map((node) => node.value);
  }

  async function saveMirrorSettings() {
    await api("/api/sync/mirror", {
      method: "PUT",
      body: {
        backends: selectedMirrorBackends(),
        playlists: syncSelectedIds("sync-names"),
        interval_minutes: Number($("sync-interval")?.value || 0),
        propagate_removals: false,
      },
    });
  }

  function mirrorRunBody(removals) {
    return {
      mode: "mirror",
      backends: selectedMirrorBackends(),
      names: syncSelectedIds("sync-names"),
      propagate_removals: Boolean(removals),
    };
  }

  function openRemovalSheet(plan, onConfirm) {
    const rows = (plan.removals || []).map((item) =>
      element("div", { class: "sync-drop-row" }, [
        element("strong", { text: [item.artist, item.title].filter(Boolean).join(" – ") || "Titel" }),
        element("span", { text: `${item.playlist || ""} · ${item.backendLabel || item.backend || ""}`.trim() }),
      ])
    );
    const extra = Math.max(0, (plan.removeCount || 0) - rows.length);
    openSheet("Löschungen bestätigen", [
      element("p", {
        class: "muted",
        text: `${plan.addCount || 0} Titel würden ergänzt, ${plan.removeCount || 0} würden entfernt. Löschen nur, wenn du das wirklich willst.`,
      }),
      element("div", { class: "sheet-list" }, rows),
      extra ? element("p", { class: "muted", text: `und ${extra} weitere` }) : null,
      element("div", { class: "sheet-footer" }, [
        element("button", {
          class: "chip danger",
          type: "button",
          text: "Löschen bestätigen",
          onclick: () => onConfirm(true),
        }),
        element("button", {
          class: "chip solid",
          type: "button",
          text: "Nur ergänzen",
          onclick: () => onConfirm(false),
        }),
        element("button", { class: "chip", type: "button", text: "Abbrechen", onclick: closeSheet }),
      ]),
    ]);
  }

  function syncVisibilityGroup(id, title, icon, items, selected, shown, hint) {
    const group = element("section", { class: shown ? "sync-group" : "sync-group is-off" }, [
      element("div", { class: "sync-group-head" }, [
        element("span", { class: "sync-group-mark", html: icon }),
        element("div", { class: "sync-group-titles" }, [
          element("strong", { text: title }),
          element("span", { text: items.length ? playlistCountLabel(items) : hint ? "Nicht geladen" : "Keine Playlists" }),
        ]),
        element("label", { class: "sync-toggle", title: "In Playlists anzeigen" }, [
          element("input", {
            type: "checkbox",
            id,
            checked: shown ? "checked" : null,
            onchange: (event) => group.classList.toggle("is-off", !event.target.checked),
          }),
          element("i"),
        ]),
      ]),
      syncPickList(id, items, selected),
    ]);
    if (hint) {
      group.append(
        element("p", {
          class: "sync-pick-empty",
          text: hint,
        })
      );
    }
    return group;
  }

  async function renderSync() {
    const gen = renderGen;
    setTitle("Sync");
    loading(gen);
    const [status, data, repair] = await Promise.all([
      api("/api/status"),
      api("/api/sync"),
      api("/api/repair").catch(() => ({ missing: [], jobs: [] })),
    ]);
    if (stale(gen)) return;
    state.status = status;
    const vis = data.visibility || { show: {}, playlists: {} };
    const catalog = data.catalog || { musicplay: [], navidrome: [], jellyfin: [] };
    const catalogErrors = catalog.errors || {};
    const jf = data.jellyfin || {};
    const show = vis.show || {};
    const selected = vis.playlists || {};
    data.mirror = data.mirror || vis.mirror || {};
    const refreshJobs = async () => {
      if (stale(gen) || (state.route && state.route.name !== "sync" && state.route.name !== "hub")) return;
      try {
        const [latest, latestRepair] = await Promise.all([
          api("/api/sync"),
          api("/api/repair?scan=0").catch(() => ({ jobs: [] })),
        ]);
        const box = $("hub-jobs");
        if (box) {
          const jobs = latest.jobs || [];
          if (!jobs.length) box.replaceChildren(element("p", { class: "muted", text: "Noch kein Sync in dieser Sitzung." }));
          else box.replaceChildren(...jobs.map(hubJobRow));
        }
        const repairBox = $("repair-jobs");
        if (repairBox) {
          const repairJobs = latestRepair.jobs || [];
          if (!repairJobs.length) repairBox.replaceChildren(element("p", { class: "muted", text: "Noch keine Prüfung in dieser Sitzung." }));
          else repairBox.replaceChildren(...repairJobs.map(hubJobRow));
        }
        const jobs = [...(latest.jobs || []), ...(latestRepair.jobs || [])];
        const repairBusy = (latestRepair.jobs || []).some((job) => job.status === "queued" || job.status === "running");
        if (repairBusy) state.repairWasBusy = true;
        if (jobs.some((job) => job.status === "queued" || job.status === "running")) setTimeout(refreshJobs, 2000);
        else if (state.repairWasBusy) {
          state.repairWasBusy = false;
          render(state.route, true);
        }
      } catch (error) {
        /* ignore */
      }
    };

    const backendItems = (key) => catalog[key] || [];

    showView(
      gen,
      pageHead("Sync", "Playlists zwischen Music Play, Navidrome und Jellyfin. Downloads bleiben wie bisher im Player."),
      element("div", { class: "hub-page" }, [
        configCard(
          "Jellyfin",
          jf.configured
            ? jf.reachable
              ? "Verbunden. Playlists können hier angezeigt und synchronisiert werden."
              : "Gespeichert, aber Jellyfin antwortet nicht."
            : "URL und API-Key der Jellyfin-WebUI. Navidrome verbindest du weiter unter Konfig.",
          ICONS.disc,
          [
            element("div", { class: "settings-form" }, [
              labeledInput("jf-url", "Server-URL", { type: "url", value: jf.url || "", placeholder: "http://192.168.0.188:8096" }),
              labeledInput("jf-key", "API-Key", { type: "password", placeholder: jf.apiKeySet ? "Unverändert lassen" : "API-Key", autocomplete: "off" }),
              element("div", { class: "row-buttons" }, [
                element("button", {
                  class: "chip solid",
                  type: "button",
                  text: "Speichern",
                  onclick: async () => {
                    try {
                      const body = { url: $("jf-url").value.trim() };
                      if ($("jf-key").value) body.api_key = $("jf-key").value;
                      const result = await api("/api/jellyfin", { method: "PUT", body });
                      toast(result.reachable ? "Jellyfin verbunden" : result.error || "Gespeichert");
                      render(state.route, true);
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
                element("button", {
                  class: "chip",
                  type: "button",
                  text: "Testen",
                  onclick: async () => {
                    try {
                      const body = { url: $("jf-url").value.trim() };
                      if ($("jf-key").value) body.api_key = $("jf-key").value;
                      const result = await api("/api/jellyfin/test", { method: "POST", body });
                      toast(result.ok ? `Erreichbar · ${result.playlistCount || 0} Playlists` : "Keine Verbindung");
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
              ]),
            ]),
          ]
        ),
        configCard(
          "Anzeigen in Music Play",
          "Welche Playlists unter Playlists erscheinen. Downloads und die Mediathek ändern sich dadurch nicht.",
          ICONS.hub,
          [
            element("div", { class: "sync-visibility" }, [
              syncVisibilityGroup("vis-local", "Music Play", ICONS.disc, backendItems("musicplay"), selected.local, show.local !== false, catalogErrors.local),
              syncVisibilityGroup("vis-navidrome", "Navidrome", ICONS.sync, backendItems("navidrome"), selected.navidrome, show.navidrome !== false, catalogErrors.navidrome),
              syncVisibilityGroup(
                "vis-jellyfin",
                "Jellyfin",
                ICONS.eq,
                backendItems("jellyfin"),
                selected.jellyfin,
                show.jellyfin !== false,
                catalogErrors.jellyfin ||
                  (catalog.jellyfinConfigured && !(catalog.jellyfin || []).length
                    ? "Verbunden, aber keine Listen gefunden. Der API-Key muss dem Jellyfin-Benutzer gehören, dem die Playlists gehören."
                    : "")
              ),
              element("div", { class: "row-buttons" }, [
                element("button", {
                  class: "chip solid",
                  type: "button",
                  text: "Auswahl speichern",
                  onclick: async () => {
                    try {
                      await api("/api/sync/visibility", {
                        method: "PUT",
                        body: {
                          show: {
                            local: $("vis-local").checked,
                            navidrome: $("vis-navidrome").checked,
                            jellyfin: $("vis-jellyfin").checked,
                            youtube: true,
                          },
                          playlists: {
                            local: syncSelectedIds("vis-local"),
                            navidrome: syncSelectedIds("vis-navidrome"),
                            jellyfin: syncSelectedIds("vis-jellyfin"),
                            youtube: ["all"],
                          },
                        },
                      });
                      toast("Anzeige gespeichert");
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
              ]),
            ]),
          ]
        ),
        configCard(
          "Untereinander synchronisieren",
          "Music Play, Navidrome und Jellyfin gleichen sich gegenseitig ab — nicht nur von einem Server zum anderen. Es wird nichts neu heruntergeladen, nur Titel die schon in der jeweiligen Bibliothek liegen. Löschungen musst du extra bestätigen.",
          ICONS.sync,
          [
            element("div", { class: "settings-form" }, [
              element("p", { class: "sync-mesh", text: "Music Play  ↔  Navidrome  ↔  Jellyfin" }),
              element("div", { class: "sync-backends", id: "sync-backends" }),
              labeledSelect(
                "sync-interval",
                "Automatisch",
                [
                  { value: "0", label: "Nur manuell" },
                  { value: "15", label: "Alle 15 Minuten" },
                  { value: "60", label: "Jede Stunde" },
                  { value: "360", label: "Alle 6 Stunden" },
                ],
                String((data.mirror || {}).intervalMinutes || 0),
                { hint: lastMirrorLabel((data.mirror || {}).lastRun) }
              ),
              element("p", { class: "muted", text: "Playlists:" }),
              element("div", { id: "sync-source-picks" }),
              element("div", { class: "row-buttons" }, [
                element("button", {
                  class: "chip",
                  type: "button",
                  text: "Einstellungen speichern",
                  onclick: async () => {
                    try {
                      await saveMirrorSettings();
                      toast("Abgleich gespeichert");
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
                element("button", {
                  class: "chip solid",
                  type: "button",
                  text: "Jetzt abgleichen",
                  onclick: async () => {
                    try {
                      await saveMirrorSettings();
                      toast("Prüfe Änderungen …");
                      const plan = await api("/api/sync/plan", {
                        method: "POST",
                        body: {
                          backends: selectedMirrorBackends(),
                          names: syncSelectedIds("sync-names"),
                        },
                      });
                      const run = async (removals) => {
                        closeSheet();
                        const result = await api("/api/sync/run", { method: "POST", body: mirrorRunBody(removals) });
                        toast(result.message || "Abgleich gestartet");
                        refreshJobs();
                      };
                      if ((plan.removeCount || 0) > 0) {
                        openRemovalSheet(plan, run);
                        return;
                      }
                      await run(false);
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
              ]),
            ]),
          ]
        ),
        configCard(
          "Fehlende Playlist-Titel",
          "Prüft alle Playlists. Fehlt die Datei, nimmt Music Play eine vorhandene Kopie oder lädt den Titel über Usenet nach. Vorhandene Titel bleiben unangetastet.",
          ICONS.hub,
          [
            element("div", { class: "settings-form" }, [
              labeledSelect(
                "repair-interval",
                "Automatisch",
                [
                  { value: "0", label: "Nur manuell" },
                  { value: "1440", label: "Täglich" },
                  { value: "4320", label: "Alle 3 Tage" },
                  { value: "10080", label: "Wöchentlich" },
                  { value: "20160", label: "Alle 2 Wochen" },
                ],
                String(repair.intervalMinutes || 0),
                { hint: lastRepairLabel(repair.lastRun, repair.lastResult) }
              ),
              element("div", { id: "repair-missing", class: "hub-jobs" }, repairMissingRows(repair)),
              element("div", { class: "row-buttons" }, [
                element("button", {
                  class: "chip",
                  type: "button",
                  text: "Einstellungen speichern",
                  onclick: async () => {
                    try {
                      await api("/api/repair", {
                        method: "PUT",
                        body: { intervalMinutes: Number($("repair-interval").value || 0) },
                      });
                      toast("Prüfung gespeichert");
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
                element("button", {
                  class: "chip solid",
                  type: "button",
                  text: "Jetzt prüfen",
                  onclick: async () => {
                    try {
                      await api("/api/repair", {
                        method: "PUT",
                        body: { intervalMinutes: Number($("repair-interval").value || 0) },
                      });
                      const result = await api("/api/repair/run", { method: "POST", body: {} });
                      toast(result.message || "Prüfung gestartet");
                      state.repairWasBusy = true;
                      refreshJobs();
                    } catch (error) {
                      toast(error.message);
                    }
                  },
                }),
              ]),
              element("div", { id: "repair-jobs", class: "hub-jobs" }, [
                ...(repair.jobs || []).length
                  ? (repair.jobs || []).map(hubJobRow)
                  : [element("p", { class: "muted", text: "Noch keine Prüfung in dieser Sitzung." })],
              ]),
            ]),
          ]
        ),
        configCard("Letzte Syncs", "Jobs dieser Sitzung.", ICONS.info, [
          element("div", { id: "hub-jobs", class: "hub-jobs" }, [
            ...(data.jobs || []).length
              ? (data.jobs || []).map(hubJobRow)
              : [element("p", { class: "muted", text: "Noch kein Sync in dieser Sitzung." })],
          ]),
        ]),
      ])
    );

    const paintSourcePicks = () => {
      const holder = $("sync-source-picks");
      if (!holder) return;
      holder.replaceChildren(syncPickList("sync-names", unionPlaylistNames(catalog), (data.mirror || {}).playlists || ["all"]));
    };
    const holder = $("sync-backends");
    if (holder) {
      const chosen = new Set((data.mirror || {}).backends || ["musicplay", "navidrome", "jellyfin"]);
      const ndOn = Boolean((status.navidrome || {}).configured);
      const jfOn = Boolean(jf.configured);
      holder.replaceChildren(
        ...[
          { value: "musicplay", label: "Music Play", ready: true },
          { value: "navidrome", label: "Navidrome", ready: ndOn },
          { value: "jellyfin", label: "Jellyfin", ready: jfOn },
        ].map((row) =>
          element("label", { class: row.ready ? "sync-backend" : "sync-backend is-off" }, [
            element("input", {
              type: "checkbox",
              value: row.value,
              checked: chosen.has(row.value) && row.ready ? "checked" : null,
              disabled: row.ready ? null : "disabled",
            }),
            element("span", { text: row.ready ? row.label : `${row.label} (nicht verbunden)` }),
          ])
        )
      );
    }
    paintSourcePicks();
    if ([...(data.jobs || []), ...(repair.jobs || [])].some((job) => job.status === "queued" || job.status === "running")) {
      setTimeout(refreshJobs, 2000);
    }
  }

  async function renderSettings() {
    const gen = renderGen;
    setTitle("Mehr");
    loading(gen);
    const status = await api("/api/status");
    if (stale(gen)) return;
    status.cache = status.cache || { tracks: 0, bytes: 0 };
    state.status = status;
    const nd = status.navidrome || {};
    const ms = status.mediasync || {};

    showView(gen,
      pageHead("Mehr", "Wiedergabe, Verbindungen und Konto."),
      element("div", { class: "more-list" }, [
        moreRow(
          "Sync",
          "Playlists zwischen Music Play, Navidrome und Jellyfin",
          ICONS.sync,
          () => navigate({ name: "sync" })
        ),
        moreRow(
          "Konfiguration",
          [status.passwordRequired ? "Zugang aktiv" : "Zugang einrichten", linkStatus(nd), linkStatus(ms)].join(" · "),
          ICONS.gear,
          () => navigate({ name: "config" })
        ),
        moreRow("Wiedergabe", "Equalizer, Crossfade und Sleep-Timer", ICONS.eq, openEqualizerSheet),
        moreRow("Sleep-Timer", "Wiedergabe nach einer Zeit beenden", ICONS.sleep, openSleepSheet),
        moreRow(
          "Status",
          `Version ${status.version} · ${status.libraryTracks} Titel`,
          ICONS.info,
          () => navigate({ name: "config" })
        ),
        moreRow(
          "Abmelden",
          state.user ? `Angemeldet als ${state.user}` : "Sitzung beenden und Login testen",
          ICONS.logout,
          () => signOut(),
          "more-row-danger"
        ),
      ])
    );
  }

  async function renderConfig() {
    const gen = renderGen;
    setTitle("Konfiguration");
    loading(gen);
    const [status, hub] = await Promise.all([
      api("/api/status"),
      api("/api/hub").catch(() => ({})),
    ]);
    if (stale(gen)) return;
    status.cache = status.cache || { tracks: 0, bytes: 0 };
    state.status = status;
    const usage = await Offline.usage();
    if (stale(gen)) return;
    const nd = status.navidrome || {};
    const ms = status.mediasync || {};
    const users = status.isAdmin ? await api("/api/users").catch(() => ({ users: [] })) : { users: [] };
    if (stale(gen)) return;

    showView(gen,
      pageHead("Konfiguration", "Dein Zugang, dein Navidrome. Admins legen weitere Benutzer an."),
      element("div", { class: "config-summary" }, [
        connectionPill(
          Boolean(status.loginRequired !== false && !status.needsSetup),
          status.needsSetup ? "Zugang einrichten" : status.loginRequired === false ? "Proxy-Auth" : "Zugang"
        ),
        connectionPill(Boolean(nd.configured && nd.reachable), nd.configured && nd.reachable ? "Navidrome" : "Navidrome aus"),
        connectionPill(Boolean(ms.configured && ms.reachable), ms.configured && ms.reachable ? "MediaSync" : "MediaSync aus"),
        connectionPill(Boolean((status.musikat || {}).configured && (status.musikat || {}).reachable), (status.musikat || {}).configured && (status.musikat || {}).reachable ? "MusiKat" : "MusiKat aus"),
        status.isAdmin
          ? connectionPill(Boolean((status.usenet || {}).configured && (status.usenet || {}).reachable), (status.usenet || {}).configured && (status.usenet || {}).reachable ? "Usenet" : "Usenet aus")
          : null,
        connectionPill(Boolean((status.oidc || {}).enabled), (status.oidc || {}).enabled ? "OIDC" : "OIDC aus"),
      ]),
      element("div", { class: "config-grid" }, [
        accountSettings(status),
        status.isAdmin ? loginGateSettings(status) : null,
        status.isAdmin ? oidcSettings(status) : null,
        navidromeSettings(status),
        status.isAdmin ? usersAdminSettings(users.users) : null,
        musikatSettings(status),
        status.isAdmin ? usenetSettings(status) : null,
        mediasyncSettings(status),
        amperfySettings(status),
        shazamSettings(hub || {}),
        configCard("System", "Speicher, Dienste und App-Version.", ICONS.info, [
          element("dl", { class: "info" }, [
            element("dt", { text: "Version" }),
            element("dd", { text: status.version }),
            element("dt", { text: "Titel in Bibliothek" }),
            element("dd", { text: String(status.libraryTracks) }),
            element("dt", { text: "Server-Zwischenspeicher" }),
            element("dd", { text: `${status.cache.tracks} Titel · ${formatBytes(status.cache.bytes)}` }),
            element("dt", { text: "Offline auf diesem Gerät" }),
            element("dd", { text: `${Offline.tracks().length} Titel · ${formatBytes(usage.usage)}` }),
            element("dt", { text: "Songtext-Übersetzung" }),
            element("dd", {
              text: status.translation.enabled
                ? `${status.translation.provider} → ${status.translation.language}`
                : "nicht konfiguriert",
            }),
            element("dt", { text: "SponsorBlock" }),
            element("dd", { text: status.sponsorblock ? "aktiv" : "aus" }),
            element("dt", { text: "YouTube-Music-Konto" }),
            element("dd", { text: status.ytmAccount ? "verbunden" : "nicht verbunden" }),
            element("dt", { text: "Navidrome" }),
            element("dd", { text: linkStatus(nd) }),
            element("dt", { text: "MediaSync" }),
            element("dd", { text: linkStatus(ms) }),
          ]),
          element("div", { class: "row-buttons" }, [
            element("button", {
              class: "chip",
              text: "Zwischenspeicher leeren",
              onclick: async () => {
                await api("/api/cache/clear", { method: "POST" });
                toast("Geleert");
                render(state.route, true);
              },
            }),
          ]),
        ]),
      ])
    );
  }

  // -------------------------------------------------------- track actions

  async function waitForJobs(jobs, button, options = {}) {
    const pending = (jobs || []).filter((job) => job.status === "queued" || job.status === "running");
    let remaining = pending.slice();
    const timeoutMs = Number(options.timeoutMs) > 0 ? Number(options.timeoutMs) : 5 * 60 * 1000;
    const timeoutMessage = options.timeoutMessage || "Der Auftrag dauert zu lange. Status im Hub oder unter Navidrome prüfen.";
    const deadline = Date.now() + timeoutMs;
    let misses = 0;
    while (remaining.length) {
      if (Date.now() > deadline) throw new Error(timeoutMessage);
      if (button) button.textContent = `↓ ${jobs.length - remaining.length}/${jobs.length}`;
      await new Promise((resolve) => setTimeout(resolve, 1500));
      const updates = await Promise.all(
        remaining.map(async (job) => {
          try {
            const current = await api(`/api/navidrome/job/${job.id}`, { timeout: 12000 });
            misses = 0;
            if (options.onStatus) options.onStatus(current);
            return current;
          } catch (error) {
            misses += 1;
            if (misses >= 5) throw error;
            return job;
          }
        })
      );
      remaining = updates.filter((job) => job.status === "queued" || job.status === "running");
      const failed = updates.find((job) => job.status === "error");
      if (failed) throw new Error(failed.error || failed.message || "Auftrag fehlgeschlagen");
    }
    return Promise.all(
      (jobs || []).map((job) => api(`/api/navidrome/job/${job.id}`, { timeout: 12000 }).catch(() => job))
    );
  }

  const QUALITY_JOB_KEY = "music_play_quality_job";

  async function watchQualityJob(job, track, option) {
    const label = option ? formatQualityLabel(option) : "neue Qualität";
    const title = (track && track.title) || job.title || "Titel";
    setJobBanner(`${title}: Download läuft · ${label}`);
    try {
      sessionStorage.setItem(
        QUALITY_JOB_KEY,
        JSON.stringify({
          id: job.id,
          title,
          trackId: track && track.id,
          bitrate: (option && option.bitrate) || 0,
        })
      );
    } catch (error) {
      /* private mode */
    }
    try {
      const jobs = await waitForJobs([job], null, {
        timeoutMs: (option && option.source === "usenet" ? 40 : 16) * 60 * 1000,
        timeoutMessage:
          option && option.source === "usenet"
            ? "Usenet-Auftrag dauert zu lange. In SABnzbd und Navidrome prüfen, ob Download und Import fertig sind."
            : "Ersetzen dauert zu lange. Im Hub prüfen, ob der Download noch läuft.",
        onStatus: (current) => {
          const msg = current.message || (current.status === "running" ? "Download läuft …" : "Warte …");
          setJobBanner(`${title}: ${msg}`);
        },
      });
      const done = jobs[0] || {};
      if (done.status === "error") throw new Error(done.error || done.message || "Ersetzen fehlgeschlagen");
      if (done.status !== "done") throw new Error("Download ohne Ergebnis beendet");
      const shown = Number(done.bitrate) || 0;
      if (track && shown) applyTrackBitrate(track, shown);
      if (typeof refreshOfflineBadges === "function") refreshOfflineBadges();
      const bitrateText = formatBitrate(shown || (track && track.bitrate));
      const wanted = Number(option && option.bitrate) || 0;
      const detail =
        wanted && shown && shown + 24 < wanted
          ? `„${title}“ wurde ersetzt, aber nur mit ${bitrateText} statt ${formatBitrate(wanted)}.`
          : `„${title}“ wurde erfolgreich ersetzt (${bitrateText}).`;
      setJobBanner(`Ersetzt · ${bitrateText}`, "done");
      toast(`Quelle ersetzt · ${bitrateText}`, 6000);
      showNotice("Ersetzen abgeschlossen", detail);
      setTimeout(() => setJobBanner(""), 6000);
    } catch (error) {
      const message = error.message || "Ersetzen fehlgeschlagen";
      setJobBanner(message, "error");
      toast(message, 8000);
      showNotice("Ersetzen fehlgeschlagen", message, { tone: "error" });
      setTimeout(() => setJobBanner(""), 14000);
    } finally {
      try {
        sessionStorage.removeItem(QUALITY_JOB_KEY);
      } catch (error) {
        /* ignore */
      }
    }
  }

  function resumeQualityJob() {
    let saved;
    try {
      saved = JSON.parse(sessionStorage.getItem(QUALITY_JOB_KEY) || "null");
    } catch (error) {
      return;
    }
    if (!saved || !saved.id) return;
    api(`/api/navidrome/job/${saved.id}`, { timeout: 8000 })
      .then((job) => {
        if (!job) return;
        if (job.status === "queued" || job.status === "running") {
          watchQualityJob(job, { id: saved.trackId, title: saved.title, bitrate: 0 }, { bitrate: saved.bitrate });
        } else if (job.status === "done") {
          toast(`Quelle ersetzt · ${formatBitrate(job.bitrate || saved.bitrate)}`, 6000);
          sessionStorage.removeItem(QUALITY_JOB_KEY);
        } else if (job.status === "error") {
          toast(job.error || "Ersetzen fehlgeschlagen", 8000);
          sessionStorage.removeItem(QUALITY_JOB_KEY);
        }
      })
      .catch(() => {});
  }

  function watchReplaceJob(track, option, jobs) {
    const job = (jobs || [])[0];
    if (job) watchQualityJob(job, track, option);
  }

  async function importToNavidrome(tracks, button) {
    const list = asTrackList(tracks);
    const pending = list.filter((track) => track.id && !isLocalTrack(track) && !String(track.id).startsWith("nd:"));
    let jobs = [];
    if (pending.length) {
      if (button) button.disabled = true;
      const result = await api("/api/navidrome/import", {
        method: "POST",
        body: { videoIds: pending.map((track) => track.id) },
      });
      jobs = await waitForJobs(result.jobs, button);
      const byVideo = {};
      (jobs || []).forEach((job) => {
        if (job.videoId && job.navidromeId) byVideo[job.videoId] = job.navidromeId;
      });
      pending.forEach((track) => {
        track.inLibrary = true;
        track.source = "both";
        if (byVideo[track.id]) track.navidromeId = byVideo[track.id];
      });
    }
    if (button) {
      button.disabled = false;
      button.textContent = mediasyncReady() ? "↓ Download" : navidromeReady() ? "↓ Nach Navidrome" : "↓ Alle offline";
    }
    if (pending.length) {
      toast(pending.length === 1 ? "In Navidrome gespeichert" : `${pending.length} Titel in Navidrome`);
    } else {
      toast("Bereits in Navidrome");
    }
    refreshOfflineBadges();
    return jobs || [];
  }

  function navidromeSongIds(tracks, jobs) {
    const fromJobs = (jobs || []).map((job) => job.navidromeId).filter(Boolean);
    const fromTracks = asTrackList(tracks)
      .map((track) => track.navidromeId || (String(track.id || "").startsWith("nd:") ? String(track.id).slice(3) : ""))
      .filter(Boolean);
    return [...new Set([...fromJobs, ...fromTracks])];
  }

  async function sendToNavidrome(tracks, playlistId, playlistName, button) {
    const jobs = await importToNavidrome(tracks, button);
    const songIds = navidromeSongIds(tracks, jobs);
    if (playlistName && !playlistId) {
      await api("/api/navidrome/playlists", { method: "POST", body: { name: playlistName, songIds } });
      toast(`In Navidrome-Playlist „${playlistName}“`);
      return;
    }
    if (playlistId && playlistId !== "library") {
      if (!songIds.length) {
        throw new Error("Titel ist noch nicht in Navidrome. Import abwarten oder unter Konfig den Musik-Pfad prüfen.");
      }
      await api(`/api/navidrome/playlist/${encodeURIComponent(playlistId)}/tracks`, {
        method: "POST",
        body: { songIds },
      });
      toast("Zur Navidrome-Playlist hinzugefügt");
    }
  }

  async function downloadAll(tracks, button) {
    await ensureLibraryTargets();
    if (mediasyncReady() || navidromeReady()) {
      openDownloadSheet(tracks);
      return;
    }
    const pending = tracks.filter((track) => !Offline.has(track.id));
    if (!pending.length) {
      toast("Bereits alle offline verfügbar");
      return;
    }
    await Offline.requestPersistence();
    if (button) button.disabled = true;

    const result = await Offline.downloadMany(pending, (done, total) => {
      if (button) button.textContent = `↓ ${done}/${total}`;
    });

    if (button) {
      button.disabled = false;
      button.textContent = "↓ Alle offline";
    }
    toast(result.failed ? `${result.failed} Titel fehlgeschlagen` : "Offline gespeichert");
    refreshOfflineBadges();
  }

  function refreshOfflineBadges() {
    document.querySelectorAll("#view .track").forEach((row) => {
      const videoId = row.dataset.videoId;
      const already = row.querySelector(".pill");
      const local = already && already.textContent === "Navidrome";
      const cached = Offline.has(videoId);
      if (local) return;
      if (cached && !already) row.insertBefore(element("span", { class: "pill", text: "Offline" }), row.lastChild);
      if (!cached && already && already.textContent === "Offline") already.remove();
    });
  }

  function openTrackSheet(track, options = {}) {
    const cached = Offline.has(track.id);
    const local = isLocalTrack(track);
    const playlistCtx = options.playlist;
    const actions = [
      element("button", {
        class: "action",
        text: "Als Nächstes abspielen",
        onclick: () => {
          Player.enqueueNext(track);
          closeSheet();
          toast("Zur Warteschlange hinzugefügt");
        },
      }),
      element("button", {
        class: "action",
        text: track.starred ? "Aus Favoriten entfernen" : "Zu Favoriten hinzufügen",
        onclick: async () => {
          await toggleFavorite(track.sid, null, !track.starred);
          track.starred = !track.starred;
          closeSheet();
        },
      }),
    ];

    if (playlistCtx && (playlistCtx.source === "local" || playlistCtx.source === "navidrome")) {
      actions.push(
        element("button", {
          class: "action",
          text: "Aus Playlist entfernen",
          onclick: async () => {
            try {
              if (playlistCtx.source === "navidrome") {
                const songId = track.navidromeId || String(track.id || "").replace(/^nd:/, "");
                await api(`/api/navidrome/playlist/${encodeURIComponent(playlistCtx.id)}/remove-tracks`, {
                  method: "POST",
                  body: {
                    index: options.position,
                    indexes: options.position != null ? [options.position] : [],
                    songIds: songId ? [songId] : [],
                  },
                });
              } else {
                await api(`/api/playlist/${playlistCtx.id}/remove-tracks`, {
                  method: "POST",
                  body: { index: options.position, trackId: track.id, sid: track.sid },
                });
              }
              closeSheet();
              toast("Aus der Playlist entfernt");
              if (state.route) render(state.route, true);
            } catch (error) {
              toast(error.message);
            }
          },
        })
      );
    }

    if (mediasyncReady() || navidromeReady()) {
      actions.push(
        element("button", {
          class: "action",
          text: "Herunterladen …",
          onclick: () => {
            closeSheet();
            openDownloadSheet(track);
          },
        })
      );
    }

    actions.push(
      element("button", {
        class: "action",
        text: "Titelinfo",
        onclick: () => {
          closeSheet();
          openTrackInfoSheet(track);
        },
      })
    );

    if (navidromeReady()) {
      actions.push(
        element("button", {
          class: "action",
          text: "Albumcover wählen …",
          onclick: () => {
            closeSheet();
            openCoverSheet(track);
          },
        })
      );
      actions.push(
        element("button", {
          class: "action",
          text: track.bitrate ? `Qualität (${formatBitrate(track.bitrate)}) …` : "Qualität wählen …",
          onclick: () => {
            closeSheet();
            openQualitySheet(track);
          },
        })
      );
    }

    actions.push(
      element("button", {
        class: "action",
        text: cached ? "Offline-Kopie löschen" : "Aufs Gerät speichern",
        onclick: async (event) => {
          const button = event.currentTarget;
          if (cached) {
            await Offline.remove(track.id);
            toast("Gelöscht");
          } else {
            button.textContent = "Wird geladen …";
            await Offline.requestPersistence();
            try {
              await Offline.download(track);
              toast("Offline gespeichert");
            } catch (error) {
              toast(error.message);
            }
          }
          closeSheet();
          refreshOfflineBadges();
        },
      })
    );

    if (!String(track.id || "").startsWith("nd:")) {
      actions.push(
        element("button", {
          class: "action",
          text: "Radio starten",
          onclick: () => {
            closeSheet();
            startRadio(track);
          },
        })
      );
    }

    if (track.album_id) {
      actions.push(
        element("button", {
          class: "action",
          text: "Zum Album",
          onclick: () => {
            closeSheet();
            navigate({ name: "album", id: track.album_id });
          },
        })
      );
    }
    if (track.artist_id) {
      actions.push(
        element("button", {
          class: "action",
          text: "Zum Interpreten",
          onclick: () => {
            closeSheet();
            navigate({ name: "artist", id: track.artist_id });
          },
        })
      );
    }
    if (track.podcast_id) {
      actions.push(
        element("button", {
          class: "action",
          text: "Zum Podcast",
          onclick: () => {
            closeSheet();
            navigate({ name: "podcast", id: track.podcast_id });
          },
        })
      );
    }

    for (const playlist of state.playlists) {
      actions.push(
        element("button", {
          class: "action",
          text: `Zu "${playlist.name}" hinzufügen`,
          onclick: async () => {
            await api(`/api/playlist/${playlist.id}/tracks`, { method: "POST", body: { tracks: [track.sid] } });
            closeSheet();
            toast("Hinzugefügt");
          },
        })
      );
    }

    openSheet(`${track.title} · ${track.artist}`, actions);
  }

  function infoRows(pairs) {
    const nodes = [];
    for (const [label, value] of pairs) {
      const text = value == null || value === "" ? "" : String(value);
      if (!text) continue;
      nodes.push(element("dt", { text: label }), element("dd", { text }));
    }
    return nodes;
  }

  async function copyText(value) {
    const text = String(value || "");
    if (!text) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const field = document.createElement("textarea");
        field.value = text;
        field.setAttribute("readonly", "");
        field.style.position = "fixed";
        field.style.left = "-9999px";
        document.body.append(field);
        field.select();
        document.execCommand("copy");
        field.remove();
      }
      toast("Kopiert");
    } catch (error) {
      toast(text, 8000);
    }
  }

  function paintTrackInfo(track, extra = {}) {
    const info = { ...track, ...extra };
    const ndPath = info.filePath || info.path || "";
    const relative = info.relativePath || "";
    const localPath = info.localPath || "";
    const storage = relative || ndPath || localPath;
    const heading = "Titelinfo";
    const nodes = [
      element("dl", { class: "info track-info" }, infoRows([
        ["Titel", info.title],
        ["Interpret", info.artist],
        ["Album", info.album],
        ["Jahr", info.year],
        ["Dauer", info.duration ? formatTime(info.duration) : ""],
        ["Bitrate", info.bitrate ? formatBitrate(info.bitrate) : ""],
        ["Genre", info.genre],
        ["Titel-Nr.", info.track_no || info.trackNo],
        ["Navidrome-ID", info.navidromeId || navidromeTrackId(info)],
        ["Speicherpfad", storage],
        ["Navidrome-Pfad", ndPath && ndPath !== storage ? ndPath : ""],
        ["Im Musikordner", info.localFound === true ? localPath || "ja" : info.localFound === false ? "nicht gefunden" : ""],
      ])),
    ];
    if (storage) {
      nodes.push(
        element("button", {
          class: "action",
          text: "Pfad kopieren",
          onclick: () => copyText(storage),
        })
      );
    }
    if (navidromeTrackId(info) && navidromeReady()) {
      nodes.push(
        element("p", {
          class: "muted",
          text: extra.musicRoot
            ? `Navidrome-Quelle: ${extra.musicRoot}`
            : "Pfad kommt aus Navidrome (Report Real Path).",
        })
      );
    }
    openSheet(heading, nodes);
  }

  async function openTrackInfoSheet(track) {
    paintTrackInfo(track);
    const ndId = navidromeTrackId(track);
    if (!ndId || !navidromeReady()) return;
    try {
      const info = await api(`/api/navidrome/song/${encodeURIComponent(ndId)}`, { timeout: 12000 });
      paintTrackInfo(track, info);
    } catch (error) {
      toast(networkErrorMessage(error));
    }
  }

  async function toggleFavorite(sid, button, forced) {
    const starred = forced !== undefined ? forced : !(button && button.classList.contains("active"));
    await api("/api/favorite", { method: "POST", body: { sid, starred } });
    if (button) {
      button.classList.toggle("active", starred);
      button.textContent = starred ? "♥ Favorit" : "♡ Favorit";
    }
    toast(starred ? "Zu Favoriten hinzugefügt" : "Aus Favoriten entfernt");
  }

  async function startRadio(track) {
    toast("Radio wird geladen …");
    const data = await api(`/api/radio/${encodeURIComponent(track.id)}`);
    Player.play([track, ...data.tracks.filter((item) => item.id !== track.id)], 0);
  }

  // ------------------------------------------------- equaliser & sleep UI

  async function saveSettings(section, value) {
    await api(`/api/settings/${section}`, { method: "PUT", body: value });
  }

  function persistPlayer() {
    saveSettings("player", {
      crossfade: Player.settings.crossfade,
      sponsorblock: Player.settings.sponsorblock,
      volume: Player.settings.volume,
      muted: Player.settings.muted,
      rate: Player.settings.rate,
    });
  }

  function openEqualizerSheet() {
    const settings = Player.settings;
    const nodes = [];

    const enable = element("label", { class: "switch" }, [
      element("input", {
        type: "checkbox",
        checked: settings.eqEnabled ? "checked" : null,
        onchange: (event) => {
          Player.updateSettings({ eqEnabled: event.target.checked });
          persistEqualizer();
        },
      }),
      element("span", { text: "Equalizer aktiv" }),
    ]);
    nodes.push(enable);

    const presetSelect = element(
      "select",
      {
        class: "select",
        onchange: (event) => {
          const gains = EQ.PRESETS[event.target.value];
          if (!gains) return;
          Player.updateSettings({
            eqPreset: event.target.value,
            mode: "graphic",
            gains: gains.slice(),
            filters: null,
          });
          persistEqualizer();
          openEqualizerSheet();
        },
      },
      Object.keys(EQ.PRESETS).map((name) =>
        element("option", { value: name, text: name, selected: settings.eqPreset === name ? "selected" : null })
      )
    );
    nodes.push(element("div", { class: "field" }, [element("label", { text: "Profil" }), presetSelect]));

    if (settings.mode === "parametric") {
      nodes.push(
        element("p", {
          class: "muted",
          text: `AutoEq-Profil aktiv (${(settings.filters || []).length} Filter, Preamp ${settings.preamp} dB). Wähle ein Profil, um zurückzuwechseln.`,
        })
      );
    } else {
      const sliders = EQ.BANDS.map((band, position) =>
        element("div", { class: "eq-band" }, [
          element("span", { class: "eq-value", text: `${(settings.gains[position] || 0).toFixed(1)}` }),
          element("input", {
            type: "range",
            min: "-12",
            max: "12",
            step: "0.5",
            value: String(settings.gains[position] || 0),
            oninput: (event) => {
              const gains = Player.settings.gains.slice();
              gains[position] = parseFloat(event.target.value);
              Player.updateSettings({ gains, eqPreset: "Eigen" });
              event.target.parentElement.querySelector(".eq-value").textContent = gains[position].toFixed(1);
            },
            onchange: persistEqualizer,
          }),
          element("span", { class: "eq-label", text: band >= 1000 ? `${band / 1000}k` : String(band) }),
        ])
      );
      nodes.push(element("div", { class: "eq-grid" }, sliders));
    }

    const autoeq = element("textarea", {
      class: "textarea",
      rows: "4",
      placeholder: "AutoEq-Text einfügen (ParametricEQ.txt oder GraphicEQ.txt)",
    });
    nodes.push(
      element("div", { class: "field" }, [
        element("label", { text: "AutoEq-Profil importieren" }),
        autoeq,
        element("button", {
          class: "chip solid",
          text: "Importieren",
          onclick: () => {
            const parsed = EQ.parseAutoEq(autoeq.value);
            if (!parsed) {
              toast("Format nicht erkannt");
              return;
            }
            Player.updateSettings({
              eqEnabled: true,
              eqPreset: "AutoEq",
              mode: parsed.mode,
              preamp: parsed.preamp,
              gains: parsed.gains || Player.settings.gains,
              filters: parsed.filters || null,
            });
            persistEqualizer();
            toast(parsed.mode === "parametric" ? "AutoEq-Filter übernommen" : "AutoEq-Kurve übernommen");
            openEqualizerSheet();
          },
        }),
      ])
    );

    const crossfade = element("input", {
      type: "range",
      min: "0",
      max: "12",
      step: "1",
      value: String(settings.crossfade),
      oninput: (event) => {
        event.target.nextElementSibling.textContent = `${event.target.value} s`;
      },
      onchange: (event) => {
        Player.updateSettings({ crossfade: parseInt(event.target.value, 10) });
        persistPlayer();
      },
    });
    nodes.push(
      element("div", { class: "field" }, [
        element("label", { text: "Crossfade" }),
        crossfade,
        element("span", { class: "muted", text: `${settings.crossfade} s` }),
      ])
    );

    nodes.push(
      element("label", { class: "switch" }, [
        element("input", {
          type: "checkbox",
          checked: settings.sponsorblock ? "checked" : null,
          onchange: (event) => {
            Player.updateSettings({ sponsorblock: event.target.checked });
            persistPlayer();
          },
        }),
        element("span", { text: "SponsorBlock: Nicht-Musik überspringen" }),
      ])
    );

    nodes.push(
      element("p", {
        class: "muted",
        text: "Equalizer und Crossfade leiten den Ton über Web Audio. Auf dem iPhone kann das die Wiedergabe bei gesperrtem Bildschirm stören – bei Problemen beides ausschalten und die Seite neu laden.",
      })
    );

    openSheet("Equalizer & Crossfade", nodes);
  }

  function persistEqualizer() {
    const { eqEnabled, eqPreset, gains, preamp, mode, filters } = Player.settings;
    saveSettings("equalizer", { eqEnabled, eqPreset, gains, preamp, mode, filters });
  }

  function openSleepSheet() {
    const options = [15, 30, 45, 60, 90].map((minutes) =>
      element("button", {
        class: "action",
        text: `In ${minutes} Minuten`,
        onclick: () => {
          Player.setSleepTimer("minutes", minutes);
          closeSheet();
          toast(`Sleep-Timer: ${minutes} Minuten`);
        },
      })
    );

    options.push(
      element("button", {
        class: "action",
        text: "Am Ende des Titels",
        onclick: () => {
          Player.setSleepTimer("track");
          closeSheet();
          toast("Stoppt nach diesem Titel");
        },
      }),
      element("button", {
        class: "action",
        text: "Timer ausschalten",
        onclick: () => {
          Player.clearSleepTimer();
          closeSheet();
          toast("Sleep-Timer aus");
        },
      })
    );

    openSheet("Sleep-Timer", options);
  }

  // ---------------------------------------------------------- player wiring

  Player.init([$("audio-a"), $("audio-b")]);
  syncVolumeUi();
  syncRateButton();
  syncTransportUi();

  Player.on("track", async (track) => {
    $("mini-player").hidden = false;
    document.body.classList.add("has-player");
    $("mini-cover").src = coverUrl(track.thumbnail, 128);
    $("mini-title").textContent = track.title;
    $("mini-artist").textContent = track.artist;

    $("np-cover").src = coverUrl(track.thumbnail, 640);
    $("np-title").textContent = track.title;
    $("np-artist").textContent = track.artist;
    $("np-duration").textContent = formatTime(track.duration);
    setFavoriteButton(track);
    setLibraryButtons(track);
    syncRateButton();
    renderQueue();
    highlightPlaying(track);

    state.lyrics = null;
    state.translation = null;
    state.lyricsTranslated = false;
    $("np-lyrics").replaceChildren();
    $("np-votes").hidden = true;

    loadVotes(track);
    if (!$("np-lyrics-panel").hidden) loadLyrics(track);
  });

  Player.on("state", (playing) => {
    $("mini-toggle").classList.toggle("is-playing", playing);
    $("np-toggle").classList.toggle("is-playing", playing);
    $("mini-toggle").setAttribute("aria-label", playing ? "Pause" : "Abspielen");
    $("np-toggle").setAttribute("aria-label", playing ? "Pause" : "Abspielen");
  });

  Player.on("time", ({ position, duration }) => {
    if (!progressDragging && duration > 0) {
      const value = String(Math.round((position / duration) * 1000));
      $("np-progress").value = value;
      $("np-progress").style.setProperty("--value", `${(position / duration) * 100}%`);
      if ($("mini-progress")) {
        $("mini-progress").value = value;
        $("mini-progress").style.setProperty("--value", `${(position / duration) * 100}%`);
      }
    }
    $("np-elapsed").textContent = formatTime(position);
    $("np-duration").textContent = formatTime(duration);
    if ($("mini-elapsed")) $("mini-elapsed").textContent = formatTime(position);
    if ($("mini-duration")) $("mini-duration").textContent = formatTime(duration);
    if ($("mini-line-fill")) {
      $("mini-line-fill").style.width = duration > 0 ? `${(position / duration) * 100}%` : "0%";
    }
    syncLyrics(position * 1000);
  });

  Player.on("skip", () => toast("Nicht-Musik übersprungen"));
  Player.on("error", (message) => toast(message));

  Player.on("sleep", (sleep) => {
    const badge = $("np-sleep-info");
    if (!sleep || !sleep.mode) {
      badge.hidden = true;
      return;
    }
    badge.hidden = false;
    badge.textContent =
      sleep.mode === "track"
        ? "Stoppt nach dem Titel"
        : `Stoppt um ${new Date(sleep.deadline).toLocaleTimeString("de-CH", { hour: "2-digit", minute: "2-digit" })}`;
  });

  function highlightPlaying(track) {
    document.querySelectorAll("#view .track").forEach((row) => {
      row.classList.toggle("playing", row.dataset.videoId === track.id);
    });
  }

  function setFavoriteButton(track) {
    $("np-star").textContent = track.starred ? "In Favoriten" : "Favorit";
    $("np-star").classList.toggle("active", !!track.starred);
  }

  function setLibraryButtons(track) {
    const local = isLocalTrack(track);
    const cached = Offline.has(track.id);
    if (mediasyncReady()) {
      $("np-navidrome").textContent = "Download";
      $("np-navidrome").classList.remove("active");
    } else {
      $("np-navidrome").textContent = local ? "In Navidrome" : "Nach Navidrome";
      $("np-navidrome").classList.toggle("active", local);
    }
    $("np-offline").textContent = cached ? "Offline gespeichert" : "Offline";
    $("np-offline").classList.toggle("active", cached);
  }

  function formatRate(rate) {
    return rate === 1 ? "1×" : `${rate}×`;
  }

  function syncRateButton() {
    $("np-rate").textContent = formatRate(Player.settings.rate || 1);
    $("np-rate").classList.toggle("active", (Player.settings.rate || 1) !== 1);
  }

  function syncTransportUi() {
    $("np-shuffle")?.classList.toggle("active", !!Player.shuffle);
    $("mini-shuffle")?.classList.toggle("active", !!Player.shuffle);
    const repeat = Player.repeat || "off";
    ["np-repeat", "mini-repeat"].forEach((id) => {
      const node = $(id);
      if (!node) return;
      node.classList.toggle("active", repeat !== "off");
      node.classList.toggle("repeat-one-on", repeat === "one");
    });
  }

  function syncVolumeUi() {
    const stored = Math.round((Player.settings.volume ?? 1) * 100);
    const muted = !!Player.settings.muted || stored === 0;
    $("np-volume").value = String(stored);
    $("np-volume-label").textContent = muted ? "Stumm" : `${stored}%`;
    $("np-mute").classList.toggle("is-muted", muted);
    $("np-mute").classList.toggle("active", muted);
    if ($("mini-volume")) {
      $("mini-volume").value = String(stored);
      $("mini-volume").style.setProperty("--value", `${stored}%`);
    }
    $("mini-mute")?.classList.toggle("is-muted", muted);
    $("np-volume").style.setProperty("--value", `${stored}%`);
  }

  async function openAddToPlaylistSheet(track) {
    if (!state.playlists.length) {
      const data = await api("/api/playlists").catch(() => ({ playlists: [] }));
      state.playlists = data.playlists || [];
    }
    const actions = [
      element("button", {
        class: "action",
        text: "+ Neue Playlist",
        onclick: async () => {
          const name = prompt("Name der Playlist");
          if (!name) return;
          await api("/api/playlists", { method: "POST", body: { name, tracks: [track.sid] } });
          const data = await api("/api/playlists").catch(() => ({ playlists: [] }));
          state.playlists = data.playlists || [];
          closeSheet();
          toast(`In „${name}“ gespeichert`);
        },
      }),
      ...state.playlists.map((playlist) =>
        element("button", {
          class: "action",
          text: playlist.name,
          onclick: async () => {
            await api(`/api/playlist/${playlist.id}/tracks`, { method: "POST", body: { tracks: [track.sid] } });
            closeSheet();
            toast(`Zu „${playlist.name}“ hinzugefügt`);
          },
        })
      ),
    ];
    if (actions.length === 1) {
      actions.push(element("p", { class: "muted", text: "Noch keine Playlists – oben eine anlegen." }));
    }
    openSheet("Zur Playlist hinzufügen", actions);
  }

  const MEDIASYNC_TARGET_KEY = "mp.mediasync.target";
  const mediasyncTargetsCache = { at: 0, items: [] };

  function asTrackList(tracks) {
    return (Array.isArray(tracks) ? tracks : [tracks]).filter(Boolean);
  }

  async function loadMediaSyncTargets(force) {
    if (!force && Date.now() - mediasyncTargetsCache.at < 30000 && mediasyncTargetsCache.items.length) {
      return mediasyncTargetsCache.items;
    }
    const data = await api("/api/mediasync/targets");
    mediasyncTargetsCache.at = Date.now();
    mediasyncTargetsCache.items = data.targets || [];
    return mediasyncTargetsCache.items;
  }

  async function sendToMediaSync(tracks, playlistId, playlistName) {
    const list = asTrackList(tracks);
    const result = await api("/api/mediasync/send", {
      method: "POST",
      body: {
        tracks: list.map((track) => ({
          videoId: track.id,
          title: track.title,
          artist: track.artist,
          album: track.album || "",
        })),
        playlistId: playlistId || "",
        playlistName: playlistName || "",
      },
    });
    try {
      localStorage.setItem(
        MEDIASYNC_TARGET_KEY,
        JSON.stringify({ playlistId: playlistId || "", playlistName: playlistName || "" })
      );
    } catch (error) {
      /* ignore */
    }
    const dest = playlistName || (playlistId && playlistId !== "library" ? "Playlist" : "Bibliothek");
    const count = list.length;
    toast(
      count === 1
        ? `Download gestartet (${dest})`
        : `${count} Titel an MediaSync übergeben (${dest})`
    );
    return result;
  }

  function targetKey(target) {
    return `${target.source || "navidrome"}:${target.id}`;
  }

  function rememberDownloadTarget(target) {
    try {
      localStorage.setItem(
        MEDIASYNC_TARGET_KEY,
        JSON.stringify({ playlistId: target.id || "", playlistName: target.name || "", source: target.source || "" })
      );
    } catch (error) {
      /* ignore */
    }
  }

  async function runDownload(tracks, selected, button) {
    const list = asTrackList(tracks);
    const ndTargets = selected.filter((item) => item.source === "navidrome");
    const msTargets = selected.filter((item) => item.source === "mediasync");
    if (navidromeReady() && (ndTargets.length || !msTargets.length)) {
      const jobs = await importToNavidrome(list, button);
      const songIds = navidromeSongIds(list, jobs);
      for (const target of ndTargets) {
        if (!songIds.length) {
          throw new Error("Titel ist noch nicht in Navidrome. Import abwarten oder unter Konfig den Musik-Pfad prüfen.");
        }
        await api(`/api/navidrome/playlist/${encodeURIComponent(target.id)}/tracks`, {
          method: "POST",
          body: { songIds },
        });
      }
    }
    for (const target of msTargets) {
      await sendToMediaSync(list, target.id);
    }
    if (selected[0]) rememberDownloadTarget(selected[0]);
    if (ndTargets.length || msTargets.length) {
      const names = selected.map((item) => item.name).join(", ");
      toast(selected.length === 1 ? `Heruntergeladen und zu „${names}“ hinzugefügt` : `Heruntergeladen und zu ${selected.length} Playlists hinzugefügt`);
    }
  }

  function applyTrackBitrate(track, bitrate) {
    const value = Number(bitrate) || 0;
    if (value > 0) track.bitrate = value;
    const id = String(track.id || "");
    document.querySelectorAll(".track").forEach((row) => {
      if (row.dataset.videoId !== id) return;
      const chip = row.querySelector(".track-bitrate");
      if (chip) chip.textContent = formatBitrate(track.bitrate);
    });
    try {
      const current = Player.current && Player.current();
      if (current && current.id === track.id && value > 0) current.bitrate = value;
    } catch {
      /* queue shape is optional */
    }
  }

  async function openQualitySheet(track) {
    const heading = "Bessere Qualität";
    openSheet(heading, [
      element("p", {
        class: "muted",
        text: `Aktuell ${formatBitrate(track.bitrate)}. Suche nach diesem Titel …`,
      }),
    ]);
    let data;
    try {
      data = await api("/api/navidrome/quality/search", {
        method: "POST",
        timeout: 60000,
        body: {
          videoId: String(track.id || "").startsWith("nd:") ? "" : track.id,
          title: track.title,
          artist: track.artist,
          album: track.album || "",
          duration: track.duration || 0,
          bitrate: track.bitrate || 0,
          navidromeId: navidromeTrackId(track),
          path: track.path || "",
        },
      });
    } catch (error) {
      openSheet(heading, [element("p", { class: "muted", text: error.message })]);
      return;
    }
    const options = data.options || [];
    const ndId = data.navidromeId || navidromeTrackId(track);
    const libraryBitrate = Number(data.bitrate || track.bitrate) || 0;
    if (libraryBitrate) applyTrackBitrate(track, libraryBitrate);
    if (!options.length) {
      openSheet(heading, [
        qualityCurrentCard(data, track, libraryBitrate),
        element("p", {
          class: "muted",
          text: data.query
            ? `Keine passende Version für „${data.query}“ gefunden.`
            : "Keine passende Version gefunden.",
        }),
      ]);
      return;
    }

    const pick = async (option) => {
      if (!ndId || !navidromeReady()) {
        toast("Nur Titel in Navidrome können ersetzt werden");
        return;
      }
      const current = {
        title: data.title || track.title,
        artist: data.artist || track.artist,
        album: data.album || track.album || "",
      };
      if (option.sameTitle === false || qualityAlbumStatus(option) === "other") {
        const confirmed = window.confirm(
          [
            "Bitte prüfen, ob das wirklich derselbe Titel ist.",
            `Aktuell: ${qualityIdentity(current)}${current.album ? ` · ${current.album}` : ""}`,
            `Treffer: ${qualityIdentity(option)}${option.album ? ` · ${option.album}` : ""}`,
            "Trotzdem ersetzen?",
          ].join("\n")
        );
        if (!confirmed) return;
      }
      closeSheet();
      toast(
        option.source === "usenet"
          ? `Übergebe an SABnzbd · ${formatQualityLabel(option)}`
          : `Download gestartet · ${formatQualityLabel(option)}`,
        5000
      );
      try {
        const result = await api("/api/navidrome/quality/replace", {
          method: "POST",
          timeout: 20000,
          body: {
            navidromeId: ndId,
            videoId: option.videoId || "",
            formatId: option.formatId || "",
            source: option.source || "ytm",
            candidate: option.candidate || null,
            path: data.path || track.path || "",
            title: track.title,
            artist: track.artist,
          },
        });
        const job = result.job || (result.jobs || [])[0];
        if (!job || !job.id) throw new Error("Auftrag wurde nicht gestartet");
        watchQualityJob(job, track, option);
      } catch (error) {
        toast(error.message || "Ersetzen fehlgeschlagen", 4200);
        showNotice("Ersetzen fehlgeschlagen", error.message || "Unbekannter Fehler", { tone: "error" });
      }
    };

    openSheet(heading, [
      qualityCurrentCard(data, track, libraryBitrate),
      element("p", {
        class: "muted",
        text: ndId
          ? "YouTube-Audio ersetzt den Titel direkt. Usenet geht an SABnzbd; danach prüft Music Play Download und neue Qualität in Navidrome. 128 kbit/s AAC steht immer zur Auswahl."
          : "Zum Ersetzen den Titel zuerst nach Navidrome legen.",
      }),
      ...options.map((option) => {
        const match = qualityMatchLabel(option);
        const kind = qualityMatchKind(option);
        return element(
          "button",
          {
            type: "button",
            class: "action quality-option",
            onclick: () => pick(option),
          },
          [
            element("span", { class: "quality-option-text" }, [
              element("strong", { text: formatQualityLabel(option) }),
              element("span", { text: qualityIdentity(option) }),
              element("span", {
                text: [
                  option.album ? `Album: ${option.album}` : "Album unbekannt",
                  option.duration ? formatTime(option.duration) : "",
                  option.sourceLabel,
                ]
                  .filter(Boolean)
                  .join(" · "),
              }),
              match
                ? element("span", {
                    class: `quality-option-match${kind ? ` is-${kind}` : ""}`,
                    text: match,
                  })
                : null,
              option.detail
                ? element("span", { class: "quality-option-detail", text: option.detail })
                : null,
            ]),
            option.current
              ? element("span", { class: "quality-option-badge", text: "aktuell" })
              : option.better
                ? element("span", { class: "quality-option-badge", text: "besser" })
                : null,
          ]
        );
      }),
    ]);
  }

  async function openCoverSheet(track) {
    const heading = "Albumcover wählen";
    openSheet(heading, [element("p", { class: "muted", text: "Suche passende Cover …" })]);
    let data;
    try {
      data = await api("/api/covers/search", {
        method: "POST",
        body: {
          videoId: String(track.id || "").startsWith("nd:") ? "" : track.id,
          title: track.title,
          artist: track.artist,
          album: track.album || "",
          albumId: track.album_id,
          thumbnail: track.thumbnail,
          navidromeId: track.navidromeId || (String(track.id || "").startsWith("nd:") ? String(track.id).slice(3) : ""),
          path: track.path || "",
        },
      });
    } catch (error) {
      openSheet(heading, [element("p", { class: "muted", text: error.message })]);
      return;
    }
    const candidates = data.candidates || [];
    if (!candidates.length) {
      const canImport = navidromeReady() && track.id && !String(track.id).startsWith("nd:");
      openSheet(heading, [
        element("p", {
          class: "muted",
          text: data.query
            ? `Keine Original-Cover im Netz für „${data.query}“. Interpret/Album in Navidrome prüfen.`
            : "Keine Original-Cover im Netz gefunden.",
        }),
        canImport
          ? element("button", {
              type: "button",
              class: "action primary",
              text: "Nach Navidrome herunterladen …",
              onclick: () => {
                closeSheet();
                openDownloadSheet(track);
              },
            })
          : element("p", {
              class: "muted",
              text: "Unter Konfig Navidrome verbinden, dann den Titel über Herunterladen in die Bibliothek legen.",
            }),
      ]);
      return;
    }
    let chosen = candidates[0];
    let applying = false;
    const grid = element("div", { class: "cover-picker" });
    const markSelected = () => {
      grid.querySelectorAll(".cover-option").forEach((button) => {
        const selected = button.dataset.coverId === String(chosen?.id || "");
        button.classList.toggle("selected", selected);
        button.setAttribute("aria-pressed", selected ? "true" : "false");
      });
    };
    const selectCover = (item, event) => {
      if (event) {
        event.preventDefault();
        event.stopPropagation();
      }
      chosen = item;
      markSelected();
    };
    candidates.forEach((item) => {
      const image = element("img", {
        src: coverUrl(item.url, 400),
        alt: item.label || "Cover",
        draggable: "false",
      });
      image.addEventListener("error", () => (image.src = PLACEHOLDER));
      const button = element(
        "button",
        {
          type: "button",
          class: `cover-option${chosen && chosen.id === item.id ? " selected" : ""}`,
          "data-cover-id": String(item.id || ""),
          "aria-pressed": chosen && chosen.id === item.id ? "true" : "false",
        },
        [
          image,
          element("span", {
            text: `${item.original === false ? "Video · " : ""}${item.source}: ${item.label}`,
          }),
        ]
      );
      // iOS Safari: nested <img> clicks are flaky; CSS sets pointer-events:none on children.
      button.addEventListener("click", (event) => selectCover(item, event));
      grid.append(button);
    });
    const saveAlbum = element("button", {
      type: "button",
      class: "action secondary",
      text: data.fileFound ? "Für das ganze Album" : "Speichern nicht möglich",
      disabled: data.fileFound ? null : true,
    });
    const saveFile = element("button", {
      type: "button",
      class: "action primary",
      text: "Nur diese Datei",
      disabled: data.fileFound ? null : true,
    });
    const setBusy = (busy) => {
      applying = busy;
      saveAlbum.disabled = busy || !data.fileFound;
      saveFile.disabled = busy || !data.fileFound;
      saveFile.textContent = busy ? "Speichert …" : "Nur diese Datei";
      saveAlbum.textContent = busy
        ? "Speichert …"
        : data.fileFound
          ? "Für das ganze Album"
          : "Speichern nicht möglich";
    };
    const apply = async (album) => {
      if (!chosen || applying) return;
      if (!data.fileFound) {
        showNotice(
          "Audiodatei fehlt",
          "Cover gefunden, aber die Datei liegt nicht unter dem Musikordner. Unraid-/Navidrome-Pfad prüfen.",
          { tone: "error" }
        );
        return;
      }
      setBusy(true);
      try {
        const result = await api("/api/covers/embed", {
          method: "POST",
          body: {
            url: chosen.url,
            albumWide: !!album,
            videoId: String(track.id || "").startsWith("nd:") ? "" : track.id,
            title: data.title || track.title,
            artist: data.artist || track.artist,
            album: data.album || track.album || "",
            navidromeId:
              data.navidromeId ||
              track.navidromeId ||
              (String(track.id || "").startsWith("nd:") ? String(track.id).slice(3) : ""),
            path: data.path || track.path || "",
          },
        });
        state.coverEpoch = Number(result.coverVersion) || Date.now();
        const ndId =
          data.navidromeId ||
          track.navidromeId ||
          (String(track.id || "").startsWith("nd:") ? String(track.id).slice(3) : "");
        if (result.thumbnail) track.thumbnail = result.thumbnail;
        else if (ndId) track.thumbnail = `/api/navidrome/cover/${ndId}`;
        else if (chosen.url) track.thumbnail = chosen.url;
        const playing = Player.current && Player.current();
        if (playing && (playing.id === track.id || playing.navidromeId === track.navidromeId || playing.navidromeId === ndId)) {
          playing.thumbnail = track.thumbnail;
          if ($("mini-cover")) $("mini-cover").src = coverUrl(track.thumbnail, 128);
          if ($("np-cover")) $("np-cover").src = coverUrl(track.thumbnail, 640);
        }
        closeSheet();
        showNotice(
          "Cover gespeichert",
          album
            ? `Cover in ${result.files} Dateien und den Albumordner geschrieben.`
            : "Cover in die Datei geschrieben."
        );
        if (state.route) render(state.route, true);
      } catch (error) {
        setBusy(false);
        showNotice("Cover nicht gespeichert", error.message || "Unbekannter Fehler", {
          tone: "error",
        });
      }
    };
    const bindSave = (button, album) => {
      let touchArmed = false;
      button.addEventListener(
        "touchstart",
        () => {
          touchArmed = true;
        },
        { passive: true }
      );
      button.addEventListener(
        "touchmove",
        () => {
          touchArmed = false;
        },
        { passive: true }
      );
      button.addEventListener(
        "touchend",
        (event) => {
          if (!touchArmed || applying) return;
          touchArmed = false;
          event.preventDefault();
          event.stopPropagation();
          apply(album);
        },
        { passive: false }
      );
      button.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        apply(album);
      });
    };
    bindSave(saveAlbum, true);
    bindSave(saveFile, false);
    openSheet(heading, [
      element("p", {
        class: "muted",
        text: data.fileFound
          ? `Original-Cover für ${data.query || "diesen Titel"}. Cover antippen, dann speichern.`
          : "Cover gefunden, aber die Audiodatei auf dem NAS fehlt. Unraid-Musik-Pfad prüfen.",
      }),
      grid,
      element("div", { class: "sheet-footer" }, [saveFile, saveAlbum]),
    ]);
  }

  async function ensureLibraryTargets() {
    if (!state.navidrome) {
      state.navidrome = await api("/api/navidrome").catch(() => state.navidrome);
    }
    if (!state.mediasync) {
      state.mediasync = await api("/api/mediasync").catch(() => state.mediasync);
    }
  }

  async function openDownloadSheet(tracks) {
    const list = asTrackList(tracks);
    if (!list.length) return;
    await ensureLibraryTargets();
    if (!mediasyncReady() && !navidromeReady()) {
      toast("Navidrome oder MediaSync unter Konfig verbinden");
      $("now-playing").hidden = true;
      navigate({ name: "config" });
      return;
    }
    const heading = list.length === 1 ? "Download – Playlist wählen" : `Download – ${list.length} Titel`;
    openSheet(heading, [element("p", { class: "muted", text: "Lade Playlists …" })]);

    let mediaTargets = [];
    let navidromeLists = [];
    const pending = [];
    if (mediasyncReady()) {
      pending.push(
        loadMediaSyncTargets(true)
          .then((items) => {
            mediaTargets = items;
          })
          .catch((error) => toast(networkErrorMessage(error)))
      );
    }
    if (navidromeReady()) {
      pending.push(
        api("/api/navidrome/playlists")
          .then((library) => {
            if (library.error) toast(library.error);
            navidromeLists = (library.playlists || [])
              .map((playlist) => ({
                id: String(playlist.navidromeId || playlist.id || "").replace(/^nd:/, ""),
                name: playlist.name,
                source: "navidrome",
                kind: "playlist",
              }))
              .filter((playlist) => playlist.id && playlist.name);
          })
          .catch((error) => toast(networkErrorMessage(error)))
      );
    }
    await Promise.all(pending);

    let last = {};
    try {
      last = JSON.parse(localStorage.getItem(MEDIASYNC_TARGET_KEY) || "{}");
    } catch (error) {
      last = {};
    }

    const mediaPlaylists = mediaTargets
      .filter((target) => target.kind !== "library" && target.id)
      .map((target) => ({ ...target, source: "mediasync" }));
    const playlists = [...navidromeLists, ...mediaPlaylists].sort((a, b) => {
      if (a.id === last.playlistId && a.source === (last.source || a.source)) return -1;
      if (b.id === last.playlistId && b.source === (last.source || b.source)) return 1;
      return String(a.name || "").localeCompare(String(b.name || ""), "de");
    });

    const summary =
      list.length === 1
        ? `${list[0].artist} – ${list[0].title}. Der Titel wird in die Bibliothek geladen und optional einer Playlist zugeordnet.`
        : `${list.length} Titel werden geladen und optional einer Playlist zugeordnet.`;

    const selected = new Map();
    const lastKey = last.playlistId ? `${last.source || "navidrome"}:${last.playlistId}` : "";
    const preselected = playlists.find((item) => targetKey(item) === lastKey) || null;
    if (preselected) selected.set(targetKey(preselected), preselected);
    const preferNavidrome = navidromeReady();

    const listBox = element("div", { class: "sheet-list" });
    const confirm = element("button", {
      type: "button",
      class: "action primary",
      text: "Herunterladen",
    });

    const selectedTargets = () => [...selected.values()];
    const refreshConfirm = () => {
      const count = selected.size;
      confirm.textContent = count
        ? count === 1
          ? `Herunterladen und zu „${selectedTargets()[0].name}“ hinzufügen`
          : `Herunterladen und zu ${count} Playlists hinzufügen`
        : "Herunterladen (nur Bibliothek)";
    };

    const paint = (query) => {
      const needle = (query || "").trim().toLowerCase();
      const shown = playlists.filter((item) => !needle || String(item.name || "").toLowerCase().includes(needle));
      const children = shown.map((item) => {
        const on = selected.has(targetKey(item));
        const label = item.source === "navidrome" ? `Navidrome · ${item.name}` : item.name;
        return element("button", {
          type: "button",
          class: `action${on ? " active" : ""}`,
          text: on ? `✓ ${label}` : label,
          onclick: (event) => {
            event.preventDefault();
            event.stopPropagation();
            const key = targetKey(item);
            if (selected.has(key)) selected.delete(key);
            else selected.set(key, item);
            paint(query);
            refreshConfirm();
          },
        });
      });
      if (!shown.length) {
        children.push(
          element("p", {
            class: "muted",
            text: needle
              ? "Keine Playlist zu diesem Namen."
              : navidromeReady()
                ? "Keine Navidrome-Playlists gefunden. Unter Playlists prüfen, ob die Verbindung steht."
                : "Noch keine Playlists vorhanden.",
          })
        );
      }
      listBox.replaceChildren(...children);
    };

    paint("");
    refreshConfirm();

    const busy = async (work) => {
      confirm.disabled = true;
      try {
        await work();
        closeSheet();
      } catch (error) {
        toast(error.message);
        confirm.disabled = false;
        refreshConfirm();
      }
    };

    confirm.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      busy(() => runDownload(list, selectedTargets(), confirm));
    });

    const nodes = [
      element("p", { class: "muted", text: `${summary} Playlist antippen zum Auswählen, danach Herunterladen.` }),
      playlists.length > 6
        ? element("input", {
            type: "search",
            placeholder: "Playlist suchen",
            autocomplete: "off",
            oninput: (event) => paint(event.target.value),
          })
        : null,
      playlists.length ? element("p", { class: "sheet-title", text: "Playlists antippen (Häkchen = gewählt)" }) : null,
      listBox,
      element("div", { class: "sheet-footer" }, [
        confirm,
        element("button", {
          type: "button",
          class: "action",
          text: preferNavidrome ? "+ Neue Navidrome-Playlist" : "+ Neue Playlist",
          onclick: async (event) => {
            event.preventDefault();
            const name = prompt(preferNavidrome ? "Name der Playlist in Navidrome" : "Name der Playlist in MediaSync");
            if (!name) return;
            busy(async () => {
              if (preferNavidrome) await sendToNavidrome(list, "", name, confirm);
              else await sendToMediaSync(list, "", name);
            });
          },
        }),
      ]),
    ];
    openSheet(heading, nodes.filter(Boolean));
  }

  function queueItems() {
    const upcoming = Player.queue.slice(Player.index + 1, Player.index + 21);
    return [
      element("h3", { text: upcoming.length ? "Als Nächstes" : "Warteschlange leer" }),
      ...upcoming.map((track, offset) =>
        element("button", { class: "track", onclick: () => Player.jumpTo(Player.index + 1 + offset) }, [
          cover(track.thumbnail, 48),
          element("div", { class: "track-text" }, [
            element("strong", { text: track.title }),
            element("span", { text: track.artist }),
          ]),
        ])
      ),
    ];
  }

  function renderQueue() {
    $("np-queue").replaceChildren(...queueItems());
    if ($("queue-list")) $("queue-list").replaceChildren(...queueItems());
  }

  async function loadVotes(track) {
    try {
      const votes = await api(`/api/votes/${encodeURIComponent(track.id)}`);
      if (!votes || votes.likes === undefined) return;
      $("np-votes").textContent = `👍 ${votes.likes.toLocaleString("de-CH")} · 👎 ${votes.dislikes.toLocaleString(
        "de-CH"
      )}`;
      $("np-votes").hidden = false;
    } catch (error) {
      /* optional */
    }
  }

  async function loadLyrics(track, translate) {
    const container = $("np-lyrics");
    container.replaceChildren(element("p", { class: "muted", text: "Songtext wird geladen …" }));

    const query = translate ? `?translate=true` : "";
    const data = await api(`/api/lyrics/${encodeURIComponent(track.id)}${query}`).catch(() => null);

    if (!data || !data.text) {
      container.replaceChildren(element("p", { class: "muted", text: "Kein Songtext gefunden." }));
      $("lyrics-translate").hidden = true;
      return;
    }

    state.lyrics = data;
    state.translation = data.translation;
    $("lyrics-source").textContent = data.source || "";
    $("lyrics-translate").hidden = !data.translationAvailable && !data.translation;
    renderLyrics();
  }

  function renderLyrics() {
    const container = $("np-lyrics");
    const data = state.lyrics;
    if (!data) return;

    const translated = state.lyricsTranslated && state.translation ? state.translation.lines : null;

    if (data.synced) {
      container.replaceChildren(
        ...data.synced.map((line, position) =>
          element("div", { class: "line", "data-start": line.start ?? 0 }, [
            element("span", { text: line.text }),
            translated && translated[position]
              ? element("em", { class: "line-translation", text: translated[position] })
              : null,
          ])
        )
      );
      return;
    }

    const originals = data.text.split("\n");
    container.replaceChildren(
      ...originals.map((line, position) =>
        element("div", { class: "line" }, [
          element("span", { text: line }),
          translated && translated[position]
            ? element("em", { class: "line-translation", text: translated[position] })
            : null,
        ])
      )
    );
  }

  function syncLyrics(currentMs) {
    if (!state.lyrics || !state.lyrics.synced || $("np-lyrics-panel").hidden) return;
    const lines = $("np-lyrics").querySelectorAll(".line");
    let activeIndex = -1;
    lines.forEach((line, position) => {
      if (Number(line.dataset.start) <= currentMs) activeIndex = position;
      line.classList.remove("active");
    });
    if (activeIndex >= 0) {
      lines[activeIndex].classList.add("active");
      lines[activeIndex].scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  // ------------------------------------------------------------- controls

  let progressDragging = false;
  function bindSeek(node) {
    if (!node) return;
    node.addEventListener("click", (event) => event.stopPropagation());
    node.addEventListener("input", () => (progressDragging = true));
    node.addEventListener("change", (event) => {
      progressDragging = false;
      const duration = Player.duration();
      if (duration > 0) Player.seek((event.target.value / 1000) * duration);
    });
  }
  bindSeek($("np-progress"));
  bindSeek($("mini-progress"));

  $("mini-toggle").addEventListener("click", (event) => {
    event.stopPropagation();
    Player.toggle();
  });
  $("mini-prev").addEventListener("click", (event) => {
    event.stopPropagation();
    Player.previous();
  });
  $("mini-next").addEventListener("click", (event) => {
    event.stopPropagation();
    Player.next(false);
  });
  $("mini-player").addEventListener("click", () => ($("now-playing").hidden = false));
  $("collapse-player").addEventListener("click", () => ($("now-playing").hidden = true));
  $("np-more").addEventListener("click", () => Player.current() && openTrackSheet(Player.current()));

  $("np-toggle").addEventListener("click", () => Player.toggle());
  $("np-next").addEventListener("click", () => Player.next(false));
  $("np-prev").addEventListener("click", () => Player.previous());

  function toggleShuffle() {
    Player.shuffle = !Player.shuffle;
    syncTransportUi();
    toast(Player.shuffle ? "Zufallswiedergabe an" : "Zufallswiedergabe aus");
  }

  function cycleRepeat() {
    Player.repeat = Player.repeat === "off" ? "all" : Player.repeat === "all" ? "one" : "off";
    syncTransportUi();
    toast({ off: "Wiederholung aus", all: "Alle wiederholen", one: "Titel wiederholen" }[Player.repeat]);
  }

  $("np-shuffle").addEventListener("click", toggleShuffle);
  $("np-repeat").addEventListener("click", cycleRepeat);
  $("mini-shuffle")?.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleShuffle();
  });
  $("mini-repeat")?.addEventListener("click", (event) => {
    event.stopPropagation();
    cycleRepeat();
  });

  $("np-star").addEventListener("click", async () => {
    const track = Player.current();
    if (!track) return;
    await toggleFavorite(track.sid, null, !track.starred);
    track.starred = !track.starred;
    setFavoriteButton(track);
  });

  $("np-navidrome").addEventListener("click", () => {
    const track = Player.current();
    if (!track) return;
    if (mediasyncReady() || navidromeReady()) {
      openDownloadSheet(track);
      return;
    }
    toast("Navidrome oder MediaSync unter Konfig verbinden");
    navigate({ name: "config" });
    $("now-playing").hidden = true;
  });

  $("np-offline").addEventListener("click", async () => {
    const track = Player.current();
    if (!track) return;
    if (Offline.has(track.id)) {
      await Offline.remove(track.id);
      toast("Offline-Kopie gelöscht");
    } else {
      $("np-offline").textContent = "…";
      await Offline.requestPersistence();
      try {
        await Offline.download(track);
        toast("Offline auf diesem Gerät gespeichert");
      } catch (error) {
        toast(error.message);
      }
    }
    setLibraryButtons(track);
    refreshOfflineBadges();
  });

  $("np-playlist").addEventListener("click", () => {
    const track = Player.current();
    if (track) openAddToPlaylistSheet(track);
  });

  $("np-skip-back").addEventListener("click", () => Player.skipBy(-10));
  $("np-skip-fwd").addEventListener("click", () => Player.skipBy(10));

  $("np-mute").addEventListener("click", () => {
    Player.toggleMute();
    syncVolumeUi();
    persistPlayer();
  });
  $("np-volume").addEventListener("input", (event) => {
    Player.setVolume(Number(event.target.value) / 100);
    syncVolumeUi();
  });
  $("np-volume").addEventListener("change", () => persistPlayer());
  $("mini-mute")?.addEventListener("click", (event) => {
    event.stopPropagation();
    Player.toggleMute();
    syncVolumeUi();
    persistPlayer();
  });
  $("mini-volume")?.addEventListener("click", (event) => event.stopPropagation());
  $("mini-volume")?.addEventListener("input", (event) => {
    event.stopPropagation();
    Player.setVolume(Number(event.target.value) / 100);
    syncVolumeUi();
  });
  $("mini-volume")?.addEventListener("change", (event) => {
    event.stopPropagation();
    persistPlayer();
  });

  function toggleQueuePanel() {
    const panel = $("queue-panel");
    panel.hidden = !panel.hidden;
    if (!panel.hidden) renderQueue();
  }

  $("mini-queue")?.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleQueuePanel();
  });
  $("queue-close")?.addEventListener("click", () => ($("queue-panel").hidden = true));
  $("mini-lyrics")?.addEventListener("click", (event) => {
    event.stopPropagation();
    $("now-playing").hidden = false;
    const panel = $("np-lyrics-panel");
    panel.hidden = false;
    if (Player.current()) loadLyrics(Player.current());
  });

  const PLAYBACK_RATES = [1, 1.25, 1.5, 0.75];
  $("np-rate").addEventListener("click", () => {
    const current = Player.settings.rate || 1;
    const next = PLAYBACK_RATES[(PLAYBACK_RATES.indexOf(current) + 1) % PLAYBACK_RATES.length] || 1;
    Player.setRate(next);
    syncRateButton();
    persistPlayer();
    toast(`Tempo ${formatRate(next)}`);
  });

  $("np-radio").addEventListener("click", () => Player.current() && startRadio(Player.current()));
  $("np-sleep").addEventListener("click", openSleepSheet);
  $("np-eq").addEventListener("click", openEqualizerSheet);

  $("np-lyrics-toggle").addEventListener("click", () => {
    const panel = $("np-lyrics-panel");
    panel.hidden = !panel.hidden;
    if (!panel.hidden && Player.current()) loadLyrics(Player.current());
  });

  $("lyrics-translate").addEventListener("click", async () => {
    const track = Player.current();
    if (!track) return;

    if (state.translation) {
      state.lyricsTranslated = !state.lyricsTranslated;
      renderLyrics();
      return;
    }

    $("lyrics-translate").textContent = "Übersetzt …";
    await loadLyrics(track, true);
    $("lyrics-translate").textContent = "Übersetzen";

    if (state.translation) {
      state.lyricsTranslated = true;
      renderLyrics();
    } else {
      toast("Übersetzung nicht konfiguriert (TRANSLATE_PROVIDER)");
    }
  });

  // ------------------------------------------------------------------- boot

  window.addEventListener("online", () => {
    state.online = true;
    $("offline-badge").hidden = true;
  });
  window.addEventListener("offline", () => {
    state.online = false;
    $("offline-badge").hidden = false;
    toast("Offline – gespeicherte Titel bleiben abspielbar");
  });

  async function signOut() {
    try {
      await api("/auth/logout", { method: "POST" }).catch(() => api("/api/logout", { method: "POST" }));
    } catch (error) {
      /* still drop the local session */
    }
    await clearToken();
    location.replace("/?loggedout=1");
  }

  function applyLoginMethods(methods, mode) {
    const setup = mode === "setup";
    const passwordOn = setup || methods?.passwordLogin !== false;
    const oidcOn = !setup && !!methods?.oidcLogin;
    const passwordBox = $("login-password-fields");
    const oidcBox = $("login-oidc-box");
    const oidcButton = $("login-oidc-button");
    const oidcDivider = $("login-oidc-divider");
    if (passwordBox) passwordBox.hidden = !passwordOn;
    if (oidcBox) oidcBox.hidden = !oidcOn;
    if (oidcDivider) oidcDivider.hidden = !(passwordOn && oidcOn);
    if (oidcButton) {
      const label = methods?.oidcLabel || "OIDC";
      const caption = $("login-oidc-label") || oidcButton;
      caption.textContent = `Mit ${label} anmelden`;
      oidcButton.href = methods?.oidcStartUrl || "/auth/oidc/start";
    }
    if ($("login-lead") && !setup) {
      if (passwordOn && oidcOn) {
        $("login-lead").textContent = methods?.internalAccess
          ? `Passwort oder ${methods?.oidcLabel || "OIDC"} – im internen Netz beides möglich.`
          : `Anmelden mit Passwort oder ${methods?.oidcLabel || "OIDC"}.`;
      } else if (oidcOn) {
        $("login-lead").textContent = `Weiter mit ${methods?.oidcLabel || "OIDC"}.`;
      } else {
        $("login-lead").textContent = "Melde dich mit deinem Music-Play-Konto an.";
      }
    }
  }

  function showAuthScreen(mode, message, methods) {
    const setup = mode === "setup";
    const overlay = $("login");
    const form = $("login-form");
    const pass2 = $("login-pass2");
    if (!overlay) return;
    overlay.hidden = false;
    $("app").hidden = true;
    $("login-lead").textContent = setup
      ? "Lege den ersten Administrator an (mindestens 8 Zeichen)."
      : "Melde dich mit deinem Music-Play-Konto an.";
    if ($("login-pass")) $("login-pass").autocomplete = setup ? "new-password" : "current-password";
    if ($("login-submit")) $("login-submit").textContent = setup ? "Zugang speichern" : "Anmelden";
    if (pass2 && form) {
      if (setup) {
        pass2.hidden = false;
        pass2.disabled = false;
        const passwordBox = $("login-password-fields");
        if (passwordBox) passwordBox.insertBefore(pass2, $("login-submit"));
        else form.insertBefore(pass2, $("login-error"));
      } else {
        pass2.hidden = true;
        pass2.disabled = true;
        pass2.value = "";
        overlay.appendChild(pass2);
      }
    }
    applyLoginMethods(methods || { passwordLogin: true, oidcLogin: false }, mode);
    if (message) {
      $("login-error").hidden = false;
      $("login-error").textContent = message;
    } else {
      $("login-error").hidden = true;
    }
  }

  $("login-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const setup = $("login-pass2") && !$("login-pass2").hidden && !$("login-pass2").disabled;
    $("login-error").hidden = true;
    const submit = $("login-submit");
    if (submit) submit.disabled = true;
    try {
      const payload = {
        username: $("login-user").value.trim(),
        password: $("login-pass").value,
      };
      if (!payload.username || !payload.password) {
        throw new Error("Benutzername und Passwort eingeben.");
      }
      if (setup && payload.password.length < 8) {
        throw new Error("Passwort mindestens 8 Zeichen");
      }
      const data = setup
        ? await api("/api/account", {
            method: "POST",
            body: { ...payload, passwordConfirm: $("login-pass2").value },
          })
        : await api("/auth/login", { method: "POST", body: payload }).catch(() =>
            api("/api/login", { method: "POST", body: payload })
          );
      if (data.token) persistToken(data.token);
      await boot();
    } catch (error) {
      $("login-error").hidden = false;
      $("login-error").textContent = error.message;
    } finally {
      if (submit) submit.disabled = false;
    }
  });

  let keepAlive = null;

  async function boot() {
    const params = new URLSearchParams(location.search);
    if (params.has("loggedout")) {
      await clearToken();
      history.replaceState({}, "", "/");
    }
    await restoreTokenFromIdb();
    const failed = params.get("login") === "fail";
    const session = await api("/me")
      .catch(() => api("/api/session"))
      .catch(() => ({ authenticated: false, user: null, passwordRequired: false }));
    state.passwordRequired = !!session.passwordRequired;
    state.user = session.user;
    state.isAdmin = !!session.isAdmin;
    if (!session.authenticated) {
      const hint = await api("/auth/hint").catch(() => api("/api/login-hint")).catch(() => ({ username: "musicplay" }));
      if ($("login-user") && !$("login-user").value) $("login-user").value = hint.username || "";
      const oidcFailed = params.get("login") === "oidc";
      showAuthScreen(
        session.needsSetup || (!session.passwordRequired && !hint.oidcLogin) ? "setup" : "login",
        failed
          ? "Benutzername oder Passwort falsch."
          : oidcFailed
            ? "OIDC-Anmeldung fehlgeschlagen. Erneut versuchen oder Passwort nutzen (falls freigeschaltet)."
            : undefined,
        hint
      );
      return;
    }
    $("login").hidden = true;
    $("app").hidden = false;
    $("offline-badge").hidden = navigator.onLine;

    try {
      const stored = await api("/api/settings");
      state.home = normalizeHome(stored.home);
      Player.updateSettings({ ...stored.player, ...stored.equalizer });
      syncVolumeUi();
      syncRateButton();
    } catch (error) {
      state.home = normalizeHome(state.home);
    }

    await Promise.all([
      Promise.all([
        api("/api/playlists").catch(() => ({ playlists: [], account: [] })),
        api("/api/navidrome/playlists").catch(() => ({ playlists: [] })),
        api("/api/jellyfin/playlists").catch(() => ({ playlists: [] })),
        api("/api/sync").catch(() => ({ visibility: { show: {}, playlists: {} } })),
      ]).then(([data, nd, jf, sync]) => {
        state.playlists = data.playlists || [];
        const vis = (sync && sync.visibility) || { show: {}, playlists: {} };
        const own = (data.playlists || []).map(localPlaylistEntry).filter((item) => playlistVisible(vis, "local", item.id));
        const navidrome = (nd.playlists || []).map(navidromePlaylistEntry).filter((item) => playlistVisible(vis, "navidrome", item.id));
        const jellyfin = (jf.playlists || []).map(jellyfinPlaylistEntry).filter((item) => playlistVisible(vis, "jellyfin", item.id));
        const youtube = (data.account || []).map(youtubePlaylistEntry).filter((item) => playlistVisible(vis, "youtube", item.id));
        fillSidebarPlaylists([...own, ...navidrome, ...jellyfin, ...youtube]);
      }),
      api("/api/navidrome")
        .then((data) => (state.navidrome = data))
        .catch(() => {}),
      api("/api/mediasync")
        .then((data) => {
          state.mediasync = data;
          if (data && data.configured) loadMediaSyncTargets().catch(() => {});
        })
        .catch(() => {}),
    ]);

    state.route = { name: "home" };
    render(state.route);
    resumeQualityJob();
    if (!keepAlive) {
      keepAlive = setInterval(() => {
        if (document.visibilityState === "visible") api("/me").catch(() => api("/api/session")).catch(() => {});
      }, 6 * 60 * 60 * 1000);
    }
  }

  if ("serviceWorker" in navigator) {
    const swUrl = "/sw.js?v=" + encodeURIComponent(document.body.dataset.version || "1");
    navigator.serviceWorker
      .getRegistrations()
      .then((regs) => Promise.all(regs.map((reg) => reg.unregister())))
      .finally(() => navigator.serviceWorker.register(swUrl).catch(() => {}));
  }

  boot().catch((error) => {
    showAuthScreen("login", friendlyHttpError(0, error && error.message));
  });
})();
