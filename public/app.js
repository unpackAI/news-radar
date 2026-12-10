"use strict";

const pageSize = 40;
const translationBatchSize = 20;
const feedPollInterval = 30_000;
const activeFeedPollInterval = 2_000;
const feedRequestTimeout = 15_000;
const storyContainer = document.querySelector("#stories");
const storyTemplate = document.querySelector("#article-template");
const sourceList = document.querySelector("#sources");
const sourceSelect = document.querySelector("#source-select");
const sourceCredit = document.querySelector("#source-credit");
const viewOptions = [...document.querySelectorAll(".view-option")];
const viewSwitcher = document.querySelector(".view-switch");
const feedHeading = document.querySelector("#feed-heading");
const feedCount = document.querySelector("#feed-count");
const statusLine = document.querySelector("#feed-status");
const translationStatus = document.querySelector("#translation-status");
const refreshButton = document.querySelector("#refresh");
const refreshTime = document.querySelector("#refresh-time");
const languageSelect = document.querySelector("#language-select");
const showMore = document.querySelector("#show-more");

let language = resolveLanguage();
let ui = locales[language];
let formats = localeFormats(ui.tag);
let storiesByView = { latest: [], top: [], weekly: [] };
let sources = [];
let sourceNames = new Map();
let sourceFilter = "all";
let view = "latest";
let displayedCount = 0;
let hasFeed = false;
let checkedAt = null;
let feedNotice = "loading";
let refreshing = false;
let requestingRefresh = false;
let scheduledSnapshots = true;
let feedRequest = null;
let feedPollTimer;
let snapshotTag = null;
let storiesSignature = null;

const translationCache = new Map();
const translationQueue = new Map();
const storyTranslations = new WeakMap();
let translationRequest = null;
let translationIncomplete = false;

const translationObserver = typeof IntersectionObserver === "function"
  ? new IntersectionObserver(entries => {
      const fields = [];
      for (const entry of entries) {
        if (!entry.isIntersecting || !entry.target.isConnected) continue;
        translationObserver.unobserve(entry.target);
        fields.push(...storyTranslations.get(entry.target));
      }
      queueTranslations(fields);
    }, { rootMargin: "320px 0px" })
  : null;

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function countLabel(count, forms) {
  const word = forms[formats.plural.select(count)] ?? forms.other;
  return `${formats.number.format(count)}${language === "zh" ? "" : " "}${word}`;
}

function sourceLabel(source) {
  return ui.sourceLabels[source.id] ?? source.name;
}

function sourceButton(id, name, count, status, lastSuccess) {
  const button = element("button", "source-option");
  button.type = "button";
  button.dataset.source = id;
  button.setAttribute("aria-pressed", String(sourceFilter === id));

  const dot = element("span", "signal-dot");
  if (["ok", "partial", "error", "all"].includes(status)) dot.classList.add(status);
  dot.setAttribute("aria-hidden", "true");

  const statusText = ui.sourceStatus[status];
  button.setAttribute("aria-label", [name, countLabel(count, ui.storyCount), statusText].filter(Boolean).join(", "));
  if (statusText && lastSuccess && Number.isFinite(Date.parse(lastSuccess))) {
    button.title = ui.lastSuccess(new Date(lastSuccess).toLocaleString(ui.tag));
  }
  button.append(dot, element("span", "source-name", name), element("span", "source-count", formats.number.format(count)));
  return button;
}

function showSources() {
  const stories = storiesByView[view];
  const counts = new Map();
  for (const item of stories) {
    for (const id of item.source_ids) counts.set(id, (counts.get(id) ?? 0) + 1);
  }

  sourceNames = new Map(sources.map(source => [source.id, sourceLabel(source)]));
  const options = [{ id: "all", name: ui.all, status: "all" }, ...sources];
  sourceList.replaceChildren();
  sourceSelect.replaceChildren();
  for (const source of options) {
    const count = source.id === "all" ? stories.length : counts.get(source.id) ?? 0;
    const name = sourceNames.get(source.id) ?? source.name;
    sourceList.append(sourceButton(source.id, name, count, source.status, source.last_success));
    sourceSelect.add(new Option(`${name} · ${formats.number.format(count)}`, source.id));
  }
  sourceSelect.value = sourceFilter;
}

function selectedStories() {
  const stories = storiesByView[view];
  return sourceFilter === "all" ? stories : stories.filter(item => item.source_ids.includes(sourceFilter));
}

function safeLink(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password) return value;
  } catch {
    // Unusable links leave the story headline as plain text.
  }
  return null;
}

function showTranslationStatus() {
  const message = translationRequest ? ui.translating : translationIncomplete ? ui.untranslated : "";
  translationStatus.hidden = !message;
  translationStatus.textContent = message;
}

function resetTranslationQueue() {
  translationObserver?.disconnect();
  translationRequest?.abort();
  translationRequest = null;
  translationQueue.clear();
  translationIncomplete = false;
  showTranslationStatus();
}

function putTranslatable(target, text, publishedAt, fields) {
  const cache = translationCache.get(language);
  target.textContent = cache?.get(text) ?? text;
  if (!cache?.has(text)) fields.push({ target, text, published_at: publishedAt });
}

function queueTranslations(fields) {
  const cache = translationCache.get(language);
  for (const { target, text, published_at } of fields) {
    if (cache?.has(text)) {
      target.textContent = cache.get(text);
    } else if (text.length > 800) {
      translationIncomplete = true;
    } else {
      if (!translationQueue.has(text)) translationQueue.set(text, { text, published_at, nodes: new Set() });
      translationQueue.get(text).nodes.add(target);
    }
  }

  if (translationQueue.size && !translationRequest) void translateQueued();
  else showTranslationStatus();
}

async function translateQueued() {
  const controller = new AbortController();
  const requestLanguage = language;
  const requestCache = translationCache.get(requestLanguage) ?? new Map();
  translationCache.set(requestLanguage, requestCache);
  translationRequest = controller;
  showTranslationStatus();

  try {
    while (translationQueue.size) {
      const batch = Array.from(translationQueue.values()).slice(0, translationBatchSize);
      const items = batch.map(({ text, published_at }) => ({ text, published_at }));
      const response = await fetch("/api/translate", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ language: requestLanguage, items }),
        signal: controller.signal,
      });
      if (!response.ok) throw new Error("Translation request failed");
      const { translations } = await response.json();
      if (translationRequest !== controller) return;
      if (!Array.isArray(translations) || translations.length !== batch.length) throw new Error("Incomplete translation response");

      batch.forEach(({ text, nodes }, index) => {
        translationQueue.delete(text);
        const translated = translations[index];
        if (typeof translated !== "string" || !translated.trim()) {
          translationIncomplete = true;
          return;
        }
        requestCache.set(text, translated);
        for (const node of nodes) node.textContent = translated;
      });
    }
  } catch {
    if (translationRequest === controller) {
      translationQueue.clear();
      translationIncomplete = true;
    }
  } finally {
    if (translationRequest === controller) {
      translationRequest = null;
      showTranslationStatus();
    }
  }
}

function showRelatedReports(node, item, mainUrl) {
  const digest = item.kind === "digest";
  const reports = digest ? item.discovery_links : item.reports;
  if (!Array.isArray(reports)) return;
  const details = node.querySelector(".story-reports");
  const list = node.querySelector(".report-list");
  const fields = [];
  const seen = new Set(mainUrl ? [new URL(mainUrl).href] : []);
  for (const report of reports) {
    const href = safeLink(report?.url);
    if (!href) continue;
    const url = new URL(href);
    if (seen.has(url.href)) continue;
    seen.add(url.href);

    const title = report.title || report.publisher || url.hostname;
    const label = title === item.title && report.publisher ? report.publisher : title;

    const row = element("li", "");
    const link = element("a", "", label);
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    if (report.title && label !== report.publisher) {
      const timestamp = Number.isFinite(Date.parse(report.published_at)) ? report.published_at : item.published_at;
      putTranslatable(link, label, timestamp, fields);
    }
    row.append(link);
    if (report.publisher && report.publisher !== label) row.append(` · ${report.publisher}`);
    list.append(row);
  }
  const total = list.childElementCount;
  if (!total) return;
  details.hidden = false;
  details.querySelector("summary span").textContent = countLabel(total, digest ? ui.originalCount : ui.reportCount);
  details.addEventListener("toggle", () => {
    if (details.open && details.isConnected) queueTranslations(fields);
  });
}

function storyNode(item, published) {
  const node = storyTemplate.content.firstElementChild.cloneNode(true);
  const fields = [];
  const time = node.querySelector(".story-time");
  time.dateTime = item.published_at;
  if (view !== "latest") {
    const rank = node.querySelector(".story-rank");
    rank.textContent = `#${formats.number.format(item.rank)}`;
    rank.hidden = false;
    time.textContent = formats.rankCalendar.format(published);
    if (item.time_precision !== "day") time.append(element("span", "time-of-day", formats.clock.format(published)));
    const oldTitle = node.querySelector(".story-title");
    const title = element("h3", "story-title");
    title.append(...oldTitle.childNodes);
    oldTitle.replaceWith(title);
  } else {
    time.textContent = item.time_precision === "day" ? ui.dateOnly : formats.clock.format(published);
  }
  time.title = item.time_precision === "day" ? ui.dateOnlyHelp : published.toLocaleString(ui.tag);
  const timeBasis = node.querySelector(".time-basis");
  timeBasis.textContent = ui.observed;
  timeBasis.hidden = item.time_basis !== "observed";

  const link = node.querySelector(".story-link");
  const headline = link.querySelector(".story-headline");
  putTranslatable(headline, item.title, item.published_at, fields);
  const href = safeLink(item.url);
  if (href) {
    link.href = href;
  } else {
    link.replaceWith(headline);
  }

  node.querySelector(".publisher").textContent = item.publisher || "";
  node.querySelector(".radars").textContent = item.source_ids.map(id => sourceNames.get(id)).filter(Boolean).join(" / ");
  node.querySelector(".story-kind").textContent = Object.hasOwn(ui.kinds, item.kind) ? ui.kinds[item.kind] : "";

  if (typeof item.summary === "string") {
    const summary = item.summary.trim();
    if (summary && summary !== item.title && summary.length <= 240) {
      const summaryNode = node.querySelector(".story-summary");
      putTranslatable(summaryNode, summary, item.published_at, fields);
      summaryNode.hidden = false;
    }
  }

  showRelatedReports(node, item, href);
  storyTranslations.set(node, fields);
  if (fields.length) translationObserver?.observe(node);
  return node;
}

function renderStories(append = false, visibleCount = pageSize) {
  const selection = selectedStories();
  const fragment = document.createDocumentFragment();
  if (!append) {
    resetTranslationQueue();
    displayedCount = 0;
    storyContainer.replaceChildren();
    const count = countLabel(selection.length, ui.storyCount);
    feedCount.textContent = view === "weekly" ? `${count} · ${ui.weeklyWindow}` : count;
  }
  const endIndex = Math.min(displayedCount + visibleCount, selection.length);
  showMore.hidden = selection.length <= endIndex;

  if (!selection.length) fragment.append(element("p", "notice", ui.views[view].empty));

  const today = new Date().toDateString();
  let dayList = append ? storyContainer.lastElementChild : null;
  let lastDay = dayList?.dataset.day;
  let firstNewStory;
  const fieldsWithoutObserver = [];
  for (const item of selection.slice(displayedCount, endIndex)) {
    const published = new Date(item.published_at);
    const day = view === "latest" ? published.toDateString() : "ranked";
    if (day !== lastDay) {
      if (view === "latest") {
        const label = day === today ? `${ui.today} · ${formats.smallCalendar.format(published)}` : formats.calendar.format(published);
        fragment.append(element("h3", "day-heading", label));
      }
      dayList = element("ol", view === "latest" ? "day-list" : "day-list ranked-list");
      dayList.dataset.day = day;
      fragment.append(dayList);
      lastDay = day;
    }
    const story = storyNode(item, published);
    dayList.append(story);
    firstNewStory ??= story;
    if (!translationObserver) fieldsWithoutObserver.push(...storyTranslations.get(story));
  }
  storyContainer.append(fragment);
  displayedCount = endIndex;
  if (fieldsWithoutObserver.length) queueTranslations(fieldsWithoutObserver);
  return firstNewStory;
}

function showFeedState() {
  const busy = refreshing || requestingRefresh;
  const hasStories = storiesByView.latest.length > 0;
  const checking = feedNotice === "unavailable" && !hasStories && busy;
  const recovery = hasStories ? ui.previous : ui.retry;
  const messages = {
    loading: ui.loading,
    partial: hasStories ? `${ui.partial} ${ui.available}` : ui.partial,
    cached: ui.cached,
    unavailable: checking ? ui.checking : `${ui.unavailable} ${recovery}`,
    unreachable: `${ui.feedFailed} ${recovery}`,
    refresh_failed: `${ui.refreshFailed} ${recovery}`,
  };
  const message = messages[feedNotice] ?? "";
  statusLine.hidden = !message;
  if (statusLine.textContent !== message) statusLine.textContent = message;
  statusLine.dataset.tone = message && feedNotice !== "loading" && !checking ? "warning" : "";
  storyContainer.setAttribute("aria-busy", String(feedNotice === "loading" || checking));
  refreshButton.disabled = busy || feedNotice === "loading";
  refreshButton.querySelector("span").textContent = busy ? ui.refreshing : ui.refresh;
  refreshTime.hidden = !checkedAt;
  if (checkedAt) {
    refreshTime.dateTime = checkedAt.toISOString();
    const time = formats.clock.format(checkedAt);
    const today = checkedAt.toDateString() === new Date().toDateString();
    refreshTime.textContent = ui.checked(today ? time : `${formats.rankCalendar.format(checkedAt)}, ${time}`);
    refreshTime.title = checkedAt.toLocaleString(ui.tag);
  }
}

function validStories(items) {
  return items.filter(item => item
    && typeof item.title === "string"
    && item.title.trim()
    && Number.isFinite(Date.parse(item.published_at))
    && Array.isArray(item.source_ids));
}

function rankedStories(items) {
  if (!Array.isArray(items)) return [];
  return validStories(items).map((item, index) => ({ ...item, rank: index + 1 }));
}

function showUnavailableSnapshot(cutoff, sourcesChanged) {
  const hadFeed = hasFeed;
  let storiesExpired = false;
  if (hadFeed && Number.isFinite(cutoff)) {
    const previous = storiesByView;
    const recent = items => items.filter(item => Date.parse(item.published_at) >= cutoff);
    storiesByView = {
      latest: recent(previous.latest),
      top: rankedStories(recent(previous.top)),
      weekly: rankedStories(recent(previous.weekly)),
    };
    storiesExpired = Object.keys(previous).some(key => previous[key].length !== storiesByView[key].length);
  }
  hasFeed = storiesByView.latest.length > 0;
  if (storiesExpired || !hasFeed) storiesSignature = null;

  if (sourcesChanged || storiesExpired) showSources();
  if (hasFeed) {
    if (storiesExpired) renderStories(false, Math.max(pageSize, displayedCount));
  } else {
    storyContainer.replaceChildren();
    if (hadFeed) {
      resetTranslationQueue();
      feedCount.textContent = "";
      displayedCount = 0;
      showMore.hidden = true;
      for (const option of viewOptions) option.disabled = option.dataset.view !== "latest";
      setView("latest");
    }
  }
}

function showSnapshot(payload) {
  const timestamp = Date.parse(payload.refreshed_at);
  if (Number.isFinite(timestamp)) checkedAt = new Date(timestamp);
  scheduledSnapshots = typeof payload.refreshing === "boolean";
  refreshing = payload.refreshing === true;

  const nextSources = payload.sources
    .filter(source => source && typeof source.id === "string" && source.id !== "all")
    .map(({ id, name, status, last_success }) => ({ id, name: name || id, status, last_success }));
  const sourcesChanged = JSON.stringify(sources) !== JSON.stringify(nextSources);
  sources = nextSources;
  const status = payload.status ?? (sources.some(source => ["error", "partial"].includes(source.status)) ? "partial" : "ok");
  feedNotice = status === "ok" ? null : status;

  if (status === "unavailable") {
    showUnavailableSnapshot(Date.parse(payload.cutoff), sourcesChanged);
    return;
  }

  const nextStories = {
    latest: validStories(payload.items),
    top: rankedStories(payload.top_stories),
    weekly: rankedStories(payload.top_weekly_stories),
  };
  const signature = JSON.stringify(nextStories, (field, value) => field === "rank_score" ? undefined : value);
  const storiesChanged = signature !== storiesSignature;
  if (storiesChanged) {
    storiesSignature = signature;
    storiesByView = nextStories;
    const upcurrent = storiesByView.latest.find(item => item.credit?.name === "Upcurrent");
    const creditUrl = safeLink(upcurrent?.credit?.url);
    sourceCredit.hidden = !creditUrl;
    if (creditUrl) sourceCredit.querySelector("a").href = creditUrl;
  }
  viewSwitcher.querySelector('[data-view="top"]').disabled = !Array.isArray(payload.top_stories);
  viewSwitcher.querySelector('[data-view="weekly"]').disabled = !Array.isArray(payload.top_weekly_stories);
  const filterMissing = sourceFilter !== "all" && !sources.some(source => source.id === sourceFilter);
  if (filterMissing) sourceFilter = "all";
  const viewMissing = viewOptions.some(option => option.dataset.view === view && option.disabled);
  if (viewMissing) setView("latest");
  hasFeed = true;
  if (storiesChanged || sourcesChanged) showSources();
  if (storiesChanged || filterMissing || viewMissing) {
    if (storiesChanged) translationCache.clear();
    renderStories(false, Math.max(pageSize, displayedCount));
  }
}

function scheduleFeedRead() {
  clearTimeout(feedPollTimer);
  if (scheduledSnapshots && !requestingRefresh && !document.hidden) {
    feedPollTimer = setTimeout(loadFeed, refreshing ? activeFeedPollInterval : feedPollInterval);
  }
}

async function readSnapshot() {
  try {
    const headers = { Accept: "application/json" };
    if (snapshotTag) headers["If-None-Match"] = snapshotTag;
    const response = await fetch("/api/feed", { cache: "no-store", headers, signal: AbortSignal.timeout(feedRequestTimeout) });
    if (response.status === 304 && snapshotTag) return;
    if (!response.ok && response.status !== 503) throw new Error("Feed request failed");
    const payload = await response.json();
    if (!Array.isArray(payload.items) || !Array.isArray(payload.sources)
        || (response.status === 503 && payload.status !== "unavailable")) throw new Error("Feed response was incomplete");
    showSnapshot(payload);
    snapshotTag = response.headers.get("ETag");
  } catch {
    if (!hasFeed) storyContainer.replaceChildren();
    feedNotice = "unreachable";
    refreshing = false;
    snapshotTag = null;
  }
}

function loadFeed() {
  if (!feedRequest) {
    feedRequest = readSnapshot().finally(() => {
      feedRequest = null;
      showFeedState();
      scheduleFeedRead();
    });
  }
  return feedRequest;
}

async function requestFeedRefresh() {
  if (refreshButton.disabled) return;
  requestingRefresh = true;
  showFeedState();
  clearTimeout(feedPollTimer);
  try {
    if (feedRequest) await feedRequest;
    if (scheduledSnapshots) {
      const response = await fetch("/api/feed/refresh", { method: "POST", signal: AbortSignal.timeout(feedRequestTimeout) });
      if (response.status !== 202) throw new Error("Refresh request failed");
    }
    await loadFeed();
  } catch {
    feedNotice = "refresh_failed";
    snapshotTag = null;
  } finally {
    requestingRefresh = false;
    showFeedState();
    scheduleFeedRead();
  }
}

function setView(next) {
  view = next;
  for (const option of viewOptions) option.setAttribute("aria-pressed", String(option.dataset.view === view));
  feedHeading.textContent = ui.views[view].heading;
}

function applyLanguage() {
  ui = locales[language];
  formats = localeFormats(ui.tag);
  document.documentElement.lang = ui.tag;
  document.title = `${ui.title} · unpackAI`;
  languageSelect.value = language;

  for (const label of document.querySelectorAll("[data-label]")) label.textContent = ui[label.dataset.label];
  sourceList.setAttribute("aria-label", ui.filter);
  viewSwitcher.setAttribute("aria-label", ui.viewPicker);
  for (const option of viewOptions) {
    const { label, period } = ui.views[option.dataset.view];
    option.setAttribute("aria-label", period ? `${label} (${period})` : label);
    if (period) {
      option.querySelector("strong").textContent = label;
      option.querySelector("span").textContent = period;
    } else {
      option.textContent = label;
    }
  }
  setView(view);
  showFeedState();
  showSources();
  if (hasFeed) renderStories();
}

function filterBySource(id) {
  if (id === sourceFilter || !hasFeed) return;
  sourceFilter = id;
  sourceSelect.value = id;
  for (const option of sourceList.querySelectorAll("button")) {
    option.setAttribute("aria-pressed", String(option.dataset.source === id));
  }
  renderStories();
}

sourceList.addEventListener("click", event => {
  const button = event.target.closest("button[data-source]");
  if (button) filterBySource(button.dataset.source);
});
sourceSelect.addEventListener("change", () => filterBySource(sourceSelect.value));
languageSelect.addEventListener("change", () => {
  language = languageSelect.value;
  rememberLanguage(language);
  applyLanguage();
});

for (const option of viewOptions) {
  option.addEventListener("click", () => {
    if (!hasFeed || option.dataset.view === view) return;
    setView(option.dataset.view);
    showSources();
    renderStories();
  });
}

showMore.addEventListener("click", () => {
  renderStories(true)?.querySelector("a[href]")?.focus();
});

refreshButton.addEventListener("click", requestFeedRefresh);
document.addEventListener("visibilitychange", () => {
  clearTimeout(feedPollTimer);
  if (!document.hidden && scheduledSnapshots && !requestingRefresh) void loadFeed();
});
applyLanguage();
void loadFeed();
