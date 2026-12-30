/* Audio engine: queue, crossfade, 10-band equaliser, sleep timer,
   SponsorBlock skipping and listening statistics.

   Two <audio> elements alternate so one track can fade into the next. The Web
   Audio graph is built lazily, because on iOS routing an element through Web
   Audio can interfere with background playback - users who never touch the
   equaliser or crossfade never pay that price. */

(() => {
  "use strict";

  const BANDS = window.SM.EQ.BANDS;
  const SCROBBLE_THRESHOLD = 15;

  const Player = {
    queue: [],
    index: -1,
    shuffle: false,
    repeat: "off",
    upcoming: -1,

    elements: [],
    active: 0,
    crossfading: false,
    switching: false,
    lastMediaTime: 0,
    manualSeekUntil: 0,

    audioCtx: null,
    sources: [],
    elementGains: [],
    filterNodes: [],
    preampNode: null,

    settings: {
      crossfade: 0,
      eqEnabled: false,
      eqPreset: "Neutral",
      gains: BANDS.map(() => 0),
      preamp: 0,
      mode: "graphic",
      filters: null,
      sponsorblock: true,
      skipSilence: false,
      volume: 1,
      muted: false,
      rate: 1,
    },

    segments: [],
    listened: 0,
    lastTick: 0,
    sleep: { mode: null, deadline: 0, timer: null },
    handlers: {},

    // ------------------------------------------------------------ plumbing

    on(event, handler) {
      (this.handlers[event] = this.handlers[event] || []).push(handler);
    },

    emit(event, payload) {
      (this.handlers[event] || []).forEach((handler) => handler(payload));
    },

    init(elements) {
      this.elements = elements;
      this.claimPlaybackSession();
      elements.forEach((element, position) => {
        element.preload = "auto";
        element.setAttribute("playsinline", "");
        element.setAttribute("webkit-playsinline", "");
        element.addEventListener("timeupdate", () => {
          this.onLoopWrap(position);
          this.onTimeUpdate(position);
        });
        element.addEventListener("seeking", () => this.onLoopWrap(position));
        element.addEventListener("ended", () => this.onEnded(position));
        element.addEventListener("play", () => position === this.active && this.emit("state", true));
        element.addEventListener("playing", () => {
          if (position !== this.active) return;
          this.resumeGraph();
          this.bindMediaSessionActions();
          this.setPlaybackState("playing");
        });
        element.addEventListener("pause", () => {
          if (this.switching) return;
          if (position === this.active) {
            this.setPlaybackState("paused");
            this.emit("state", false);
          }
        });
        element.addEventListener("error", () => {
          if (position !== this.active || !element.src) return;
          if (element.error && element.error.code === 1) return;
          this.emit("error", "Titel konnte nicht geladen werden");
        });
      });

      window.addEventListener("pagehide", () => this.flushScrobble(true));
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "hidden") {
          this.flushScrobble(true);
          return;
        }
        this.resumeGraph();
        const element = this.el();
        if (this.current() && element && element.paused && this.wasPlayingBeforeHide) {
          element.play().catch((error) => this.playError(error));
        }
      });
      this.applyOutput();
    },

    claimPlaybackSession() {
      try {
        if (navigator.audioSession) navigator.audioSession.type = "playback";
      } catch (error) {
        /* Safari without Audio Session API */
      }
    },

    isAppleMobile() {
      return (
        /iP(hone|ad|od)/.test(navigator.userAgent) ||
        (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
      );
    },

    el(offset = 0) {
      return this.elements[(this.active + offset) % this.elements.length];
    },

    current() {
      return this.queue[this.index] || null;
    },

    isPlaying() {
      return !this.el().paused;
    },

    // ----------------------------------------------------------- Web Audio

    needsGraph() {
      return this.settings.eqEnabled || this.settings.crossfade > 0;
    },

    ensureGraph() {
      if (this.audioCtx || !this.needsGraph()) return this.audioCtx;

      const AudioContextClass = window.AudioContext || window.webkitAudioContext;
      if (!AudioContextClass) return null;

      this.audioCtx = new AudioContextClass();
      this.preampNode = this.audioCtx.createGain();

      this.filterNodes = BANDS.map((frequency) => {
        const filter = this.audioCtx.createBiquadFilter();
        filter.type = "peaking";
        filter.frequency.value = frequency;
        filter.Q.value = 1.1;
        filter.gain.value = 0;
        return filter;
      });

      let node = this.preampNode;
      for (const filter of this.filterNodes) {
        node.connect(filter);
        node = filter;
      }
      node.connect(this.audioCtx.destination);

      this.elements.forEach((element) => {
        const source = this.audioCtx.createMediaElementSource(element);
        const gain = this.audioCtx.createGain();
        gain.gain.value = 1;
        source.connect(gain);
        gain.connect(this.preampNode);
        this.sources.push(source);
        this.elementGains.push(gain);
      });

      this.applyEqualizer();
      this.applyOutput();
      return this.audioCtx;
    },

    resumeGraph() {
      if (this.audioCtx && this.audioCtx.state === "suspended") this.audioCtx.resume();
    },

    applyEqualizer() {
      if (!this.audioCtx) return;

      const { eqEnabled, mode, gains, preamp, filters } = this.settings;
      const dbToGain = (db) => Math.pow(10, db / 20);

      this.preampNode.gain.value = eqEnabled ? dbToGain(preamp || 0) : 1;

      if (!eqEnabled) {
        this.filterNodes.forEach((filter) => {
          filter.type = "peaking";
          filter.gain.value = 0;
        });
        return;
      }

      if (mode === "parametric" && Array.isArray(filters)) {
        this.filterNodes.forEach((node, position) => {
          const definition = filters[position];
          if (definition) {
            node.type = definition.type;
            node.frequency.value = definition.frequency;
            node.Q.value = definition.q || 1;
            node.gain.value = definition.gain;
          } else {
            node.type = "peaking";
            node.gain.value = 0;
          }
        });
        return;
      }

      this.filterNodes.forEach((node, position) => {
        node.type = "peaking";
        node.frequency.value = BANDS[position];
        node.Q.value = 1.1;
        node.gain.value = gains[position] || 0;
      });
    },

    updateSettings(patch) {
      Object.assign(this.settings, patch);
      if (this.needsGraph()) {
        this.ensureGraph();
        this.resumeGraph();
      }
      this.applyEqualizer();
      this.applyOutput();
      this.emit("settings", this.settings);
    },

    applyOutput() {
      const volume = this.settings.muted ? 0 : Math.min(1, Math.max(0, this.settings.volume ?? 1));
      const rate = this.settings.rate || 1;
      this.elements.forEach((element) => {
        element.volume = volume;
        element.playbackRate = rate;
      });
      if (this.preampNode) {
        const dbToGain = (db) => Math.pow(10, db / 20);
        const eqPre = this.settings.eqEnabled ? dbToGain(this.settings.preamp || 0) : 1;
        this.preampNode.gain.value = eqPre * volume;
      }
    },

    setVolume(value) {
      this.settings.volume = Math.min(1, Math.max(0, Number(value)));
      if (this.settings.volume > 0) this.settings.muted = false;
      this.applyOutput();
      this.emit("volume", this.settings);
    },

    toggleMute() {
      this.settings.muted = !this.settings.muted;
      this.applyOutput();
      this.emit("volume", this.settings);
    },

    skipBy(seconds) {
      const next = this.el().currentTime + seconds;
      this.seek(Math.min(this.duration(), Math.max(0, next)));
    },

    setRate(rate) {
      this.settings.rate = rate;
      this.applyOutput();
      this.emit("rate", rate);
    },

    setGain(elementIndex, value, seconds) {
      const gain = this.elementGains[elementIndex];
      if (!gain) {
        // Without Web Audio there is nothing to fade: iOS ignores
        // HTMLMediaElement.volume entirely.
        return;
      }
      const now = this.audioCtx.currentTime;
      gain.gain.cancelScheduledValues(now);
      gain.gain.setValueAtTime(gain.gain.value, now);
      gain.gain.linearRampToValueAtTime(value, now + (seconds || 0.01));
    },

    // ------------------------------------------------------------ playback

    streamUrl(track) {
      return `/api/stream/${encodeURIComponent(track.id)}`;
    },

    load(element, track) {
      const id = track && track.id;
      if (!id) {
        this.emit("error", "Titel konnte nicht geladen werden");
        return;
      }
      element.src = this.streamUrl(track);
      element.dataset.trackId = String(id);
      element.load();
    },

    shouldLoop() {
      if (this.repeat === "one") return true;
      const duration = this.duration();
      if (duration && duration < 4) return false;
      return this.peekNextIndex() >= 0;
    },

    isLoopWrap(from, to, duration) {
      if (!Number.isFinite(duration) || duration < 4) return false;
      return from >= Math.max(3, duration - 8) && to < 1.5 && from - to > 2;
    },

    onLoopWrap(position) {
      if (position !== this.active || this.crossfading || this.switching) return;
      const element = this.el();
      if (!element.loop) return;
      if (Date.now() < this.manualSeekUntil) return;
      if (!this.isLoopWrap(this.lastMediaTime, element.currentTime, element.duration)) return;
      this.lastMediaTime = element.currentTime;
      if (this.repeat === "one") return;
      this.next(true);
    },

    preloadNext() {
      const idle = this.el(1);
      const target = this.peekNextIndex();
      if (target < 0) {
        idle.pause();
        idle.removeAttribute("src");
        idle.dataset.trackId = "";
        return;
      }
      const track = this.queue[target];
      if (!track || !track.id) return;
      if (idle.dataset.trackId === String(track.id) && idle.getAttribute("src")) return;
      idle.preload = "auto";
      idle.src = this.streamUrl(track);
      idle.dataset.trackId = String(track.id);
      idle.load();
    },

    playError(error) {
      const message = String((error && error.message) || "");
      if (/no supported sources|not supported|failed to load/i.test(message)) {
        this.emit("error", "Titel konnte nicht geladen werden");
        return;
      }
      this.emit("error", message || "Wiedergabe fehlgeschlagen");
    },

    play(tracks, position) {
      this.flushScrobble();
      this.queue = tracks.slice();
      this.index = position;
      this.upcoming = -1;
      this.startCurrent();
    },

    enqueueNext(track) {
      this.queue.splice(this.index + 1, 0, track);
      this.upcoming = -1;
      this.emit("queue", this.queue);
      this.preloadNext();
    },

    startCurrent() {
      const track = this.current();
      if (!track) return;

      this.crossfading = false;
      this.listened = 0;
      this.lastTick = 0;
      this.segments = [];

      if (this.needsGraph()) {
        this.ensureGraph();
        this.resumeGraph();
      }
      this.setGain(this.active, 1, 0.01);
      this.setGain((this.active + 1) % 2, 0, 0.01);

      const element = this.el();
      this.switching = true;
      this.wasPlayingBeforeHide = true;
      element.pause();
      this.elements.forEach((other) => {
        if (other !== element) other.pause();
      });

      this.lastMediaTime = 0;
      this.load(element, track);
      element.loop = this.shouldLoop();
      this.applyOutput();
      element
        .play()
        .catch((error) => this.playError(error))
        .finally(() => {
          this.switching = false;
        });

      this.emit("track", track);
      this.loadSegments(track);
      this.updateMediaSession(track);
      this.preloadNext();
    },

    toggle() {
      if (!this.current()) return;
      const element = this.el();
      if (element.paused) {
        this.wasPlayingBeforeHide = true;
        this.resumeGraph();
        element.play().catch((error) => this.playError(error));
      } else {
        this.wasPlayingBeforeHide = false;
        element.pause();
      }
    },

    computeNextIndex() {
      if (this.shuffle && this.queue.length > 1) {
        let candidate = this.index;
        while (candidate === this.index) candidate = Math.floor(Math.random() * this.queue.length);
        return candidate;
      }
      if (this.index + 1 < this.queue.length) return this.index + 1;
      if (this.repeat === "all") return 0;
      return -1;
    },

    peekNextIndex() {
      if (this.shuffle && this.queue.length > 1) {
        if (this.upcoming < 0 || this.upcoming === this.index || this.upcoming >= this.queue.length) {
          this.upcoming = this.computeNextIndex();
        }
        return this.upcoming;
      }
      this.upcoming = this.computeNextIndex();
      return this.upcoming;
    },

    nextIndex() {
      const target = this.peekNextIndex();
      this.upcoming = -1;
      return target;
    },

    next(auto) {
      if (auto && this.sleep.mode === "track") {
        this.clearSleepTimer();
        this.el().loop = false;
        this.el().pause();
        this.emit("sleep", null);
        return;
      }
      if (auto && this.repeat === "one") {
        this.manualSeekUntil = Date.now() + 800;
        this.el().currentTime = 0;
        this.el().play();
        return;
      }

      const target = this.nextIndex();
      if (target < 0) return;

      this.flushScrobble();
      this.index = target;
      this.startCurrent();
    },

    previous() {
      const element = this.el();
      if (element.currentTime > 4) {
        this.manualSeekUntil = Date.now() + 800;
        element.currentTime = 0;
        this.lastMediaTime = 0;
        return;
      }
      if (this.index > 0) {
        this.flushScrobble();
        this.index -= 1;
        this.upcoming = -1;
        this.startCurrent();
      }
    },

    jumpTo(position) {
      if (position < 0 || position >= this.queue.length) return;
      this.flushScrobble();
      this.index = position;
      this.upcoming = -1;
      this.startCurrent();
    },

    duration() {
      const element = this.el();
      if (Number.isFinite(element.duration) && element.duration > 0) return element.duration;
      return (this.current() || {}).duration || 0;
    },

    seek(seconds) {
      const element = this.el();
      if (!Number.isFinite(seconds)) return;
      this.manualSeekUntil = Date.now() + 800;
      element.currentTime = seconds;
      this.lastMediaTime = seconds;
    },

    // ----------------------------------------------------------- crossfade

    beginCrossfade() {
      const target = this.nextIndex();
      if (target < 0 || this.repeat === "one") return;

      const seconds = this.settings.crossfade;
      const graph = this.ensureGraph();
      if (!graph) return;

      this.crossfading = true;
      const outgoing = this.active;
      const incoming = (this.active + 1) % 2;
      const element = this.elements[incoming];

      this.load(element, this.queue[target]);
      this.setGain(incoming, 0, 0.01);
      element
        .play()
        .then(() => {
          this.setGain(outgoing, 0, seconds);
          this.setGain(incoming, 1, seconds);
        })
        .catch(() => {
          this.crossfading = false;
        });

      window.setTimeout(() => {
        this.elements[outgoing].pause();
        this.elements[outgoing].removeAttribute("src");
        this.flushScrobble();
        this.active = incoming;
        this.index = target;
        this.upcoming = -1;
        this.crossfading = false;
        this.lastMediaTime = this.el().currentTime || 0;
        this.el().loop = this.shouldLoop();
        const track = this.current();
        this.emit("track", track);
        this.loadSegments(track);
        this.updateMediaSession(track);
        this.preloadNext();
      }, seconds * 1000);
    },

    // -------------------------------------------------------------- events

    onTimeUpdate(position) {
      if (position !== this.active) return;

      const element = this.el();
      const duration = this.duration();

      if (this.lastTick) {
        const delta = element.currentTime - this.lastTick;
        if (delta > 0 && delta < 2) this.listened += delta;
      }
      this.lastTick = element.currentTime;
      this.lastMediaTime = element.currentTime;
      if (this.audioCtx && this.audioCtx.state !== "running" && !element.paused) this.resumeGraph();

      for (const segment of this.segments) {
        if (element.currentTime >= segment.start && element.currentTime < segment.end - 0.5) {
          this.manualSeekUntil = Date.now() + 800;
          element.currentTime = segment.end;
          this.lastMediaTime = segment.end;
          this.emit("skip", segment);
          break;
        }
      }

      if (
        this.settings.crossfade > 0 &&
        document.visibilityState === "visible" &&
        !this.crossfading &&
        duration > this.settings.crossfade * 2 &&
        duration - element.currentTime <= this.settings.crossfade
      ) {
        this.beginCrossfade();
      }

      if (!this.crossfading) this.preloadNext();
      element.loop = this.shouldLoop();

      this.emit("time", { position: element.currentTime, duration });
      this.updatePositionState(element.currentTime, duration);
    },

    onEnded(position) {
      if (position !== this.active || this.crossfading) return;
      this.next(true);
    },

    // ------------------------------------------------------- sleep timer

    setSleepTimer(mode, minutes) {
      this.clearSleepTimer();

      if (mode === "track") {
        this.sleep = { mode: "track", deadline: 0, timer: null };
        this.emit("sleep", this.sleep);
        return;
      }
      if (mode !== "minutes" || !minutes) return;

      const deadline = Date.now() + minutes * 60000;
      const timer = window.setTimeout(() => this.fadeOutAndPause(), minutes * 60000);
      this.sleep = { mode: "minutes", deadline, timer };
      this.emit("sleep", this.sleep);
    },

    clearSleepTimer() {
      if (this.sleep.timer) window.clearTimeout(this.sleep.timer);
      this.sleep = { mode: null, deadline: 0, timer: null };
      this.emit("sleep", null);
    },

    fadeOutAndPause() {
      const element = this.el();
      if (this.elementGains[this.active]) {
        this.setGain(this.active, 0, 8);
        window.setTimeout(() => {
          element.pause();
          this.setGain(this.active, 1, 0.01);
        }, 8200);
      } else {
        element.pause();
      }
      this.clearSleepTimer();
    },

    // -------------------------------------------------------------- extras

    async loadSegments(track) {
      this.segments = [];
      if (!this.settings.sponsorblock || !track) return;
      try {
        const response = await fetch(`/api/sponsorblock/${encodeURIComponent(track.id)}`, {
          credentials: "same-origin",
        });
        if (response.ok) this.segments = (await response.json()).segments || [];
      } catch (error) {
        this.segments = [];
      }
    },

    flushScrobble(useBeacon) {
      const track = this.current();
      const seconds = Math.round(this.listened);
      this.listened = 0;
      this.lastTick = 0;

      if (!track || seconds < SCROBBLE_THRESHOLD) return;

      const body = JSON.stringify({ videoId: track.id, seconds });
      if (useBeacon && navigator.sendBeacon) {
        navigator.sendBeacon("/api/scrobble", new Blob([body], { type: "application/json" }));
        return;
      }
      fetch("/api/scrobble", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body,
      }).catch(() => {});
    },

    updateMediaSession(track) {
      if (!("mediaSession" in navigator) || !track) return;

      const artwork = track.thumbnail
        ? [96, 192, 512].map((size) => {
            const thumb = track.thumbnail;
            const src = thumb.startsWith("/")
              ? `${thumb}${thumb.includes("?") ? "&" : "?"}size=${size}`
              : `/api/cover?u=${encodeURIComponent(thumb)}&size=${size}`;
            return { src, sizes: `${size}x${size}`, type: "image/jpeg" };
          })
        : [];

      navigator.mediaSession.metadata = new MediaMetadata({
        title: track.title,
        artist: track.artist,
        album: track.album || "",
        artwork,
      });

      this.bindMediaSessionActions();
      this.setPlaybackState(this.isPlaying() ? "playing" : "paused");
    },

    bindMediaSessionActions() {
      if (!("mediaSession" in navigator)) return;
      navigator.mediaSession.setActionHandler("play", () => this.toggle());
      navigator.mediaSession.setActionHandler("pause", () => this.toggle());
      navigator.mediaSession.setActionHandler("previoustrack", () => this.previous());
      navigator.mediaSession.setActionHandler("nexttrack", () => this.next(false));
      navigator.mediaSession.setActionHandler("seekto", (details) => this.seek(details.seekTime));
      if (this.isAppleMobile()) {
        navigator.mediaSession.setActionHandler("seekbackward", null);
        navigator.mediaSession.setActionHandler("seekforward", null);
      } else {
        navigator.mediaSession.setActionHandler("seekbackward", () =>
          this.seek(Math.max(0, this.el().currentTime - 10))
        );
        navigator.mediaSession.setActionHandler("seekforward", () =>
          this.seek(Math.min(this.duration(), this.el().currentTime + 30))
        );
      }
    },

    setPlaybackState(state) {
      if (!("mediaSession" in navigator)) return;
      try {
        navigator.mediaSession.playbackState = state;
      } catch (error) {
        /* older Safari */
      }
    },

    updatePositionState(position, duration) {
      if (!("mediaSession" in navigator) || !navigator.mediaSession.setPositionState) return;
      if (!Number.isFinite(duration) || duration <= 0) return;
      try {
        navigator.mediaSession.setPositionState({
          duration,
          playbackRate: this.el().playbackRate || 1,
          position: Math.min(position, duration),
        });
      } catch (error) {
        /* Safari throws when the values briefly disagree; harmless. */
      }
    },
  };

  window.SM = window.SM || {};
  window.SM.Player = Player;
})();
