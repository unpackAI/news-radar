"use strict";

const pageSize = 40;
const initialStoryCount = 12;
const summaryPreviewLength = 240;
const feedPath = "/api/feed?compact=1";
const feedPollInterval = 30_000;
const activeFeedPollInterval = 2_000;
const feedRequestTimeout = 15_000;
const languageChoices = [
  ["en", "gb", "English"],
  ["zh", "cn", "简体中文"],
  ["ru", "ru", "Русский"],
  ["es", "es", "Español"],
  ["fr", "fr", "Français"],
  ["de", "de", "Deutsch"],
  ["ar", "sa", "العربية"],
  ["hi", "in", "हिन्दी"],
  ["bn", "bd", "বাংলা"],
  ["pt", "br", "Português"],
];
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
const refreshTime = document.querySelector("#refresh-time");
const languageSwitcher = document.querySelector("#language-switcher");
const languageTrigger = document.querySelector("#language-trigger");
const languageList = document.querySelector("#language-list");
const languageName = document.querySelector("#language-name");
const languageFlag = languageTrigger.querySelector("img");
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
let scheduledSnapshots = true;
let feedRequest = null;
let feedPollTimer;
let snapshotTag = null;
let storiesSignature = null;
let initialStoryFrame = 0;

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function countLabel(count, forms, numberFormat = formats.number) {
  const word = forms[formats.plural.select(count)] ?? forms.other;
  return `${numberFormat.format(count)}${ui.countSeparator}${word}`;
}

function sourceLabel(source) {
  return ui.sourceLabels[source.id] ?? source.name;
}

function sourceLabelInList(name) {
  // Keep mixed-script source names together next to separators and counts in RTL.
  return ui.dir === "rtl" ? `\u2068${name}\u2069` : name;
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
    sourceSelect.add(new Option(`${sourceLabelInList(name)} · ${formats.number.format(count)}`, source.id));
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

function showRelatedReports(node, item, mainUrl) {
  const digest = item.kind === "digest";
  const reports = digest ? item.discovery_links : item.reports;
  if (!Array.isArray(reports)) return;
  const details = node.querySelector(".story-reports");
  const list = node.querySelector(".report-list");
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
    link.dir = "auto";
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    row.append(link);
    if (report.publisher && report.publisher !== label) row.append(` · ${report.publisher}`);
    list.append(row);
  }
  const total = list.childElementCount;
  if (!total) return;
  details.hidden = false;
  details.querySelector("summary span").textContent = countLabel(total, digest ? ui.originalCount : ui.reportCount);
}

function showGitHubStarGrowth(node, item) {
  const weeklyGain = item.github_stars_gained_7d;
  const showWeeklyGain = view === "weekly" && Number.isSafeInteger(weeklyGain) && weeklyGain > 0;
  const gain = showWeeklyGain ? weeklyGain : item.github_stars_gained_24h;
  if (!Number.isSafeInteger(gain) || gain <= 0) return;

  const count = countLabel(gain, ui.starCount, formats.signedNumber);
  const period = showWeeklyGain ? ui.starPeriods.week : ui.starPeriods.day;
  node.querySelector(".story-meta").append(element("span", "story-stars", `${count} / ${period}`));
}

function storyNode(item, published) {
  const node = storyTemplate.content.firstElementChild.cloneNode(true);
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
  headline.textContent = item.title;
  const href = safeLink(item.url);
  if (href) {
    link.href = href;
  } else {
    link.replaceWith(headline);
  }

  node.querySelector(".publisher").textContent = item.publisher || "";
  node.querySelector(".radars").textContent = item.source_ids
    .map(id => sourceNames.get(id)).filter(Boolean).map(sourceLabelInList).join(" / ");
  node.querySelector(".story-kind").textContent = Object.hasOwn(ui.kinds, item.kind) ? ui.kinds[item.kind] : "";
  showGitHubStarGrowth(node, item);

  if (typeof item.summary === "string") {
    const summary = item.summary.trim();
    if (summary && summary !== item.title) {
      const summaryNode = node.querySelector(".story-summary");
      const characters = Array.from(summary);
      summaryNode.textContent = characters.length > summaryPreviewLength
        ? `${characters.slice(0, summaryPreviewLength - 1).join("").trimEnd()}…`
        : summary;
      summaryNode.hidden = false;
    }
  }

  showRelatedReports(node, item, href);
  return node;
}

function renderStories(append = false, visibleCount = pageSize) {
  const selection = selectedStories();
  const fragment = document.createDocumentFragment();
  if (!append) {
    cancelAnimationFrame(initialStoryFrame);
    initialStoryFrame = 0;
    displayedCount = 0;
    storyContainer.replaceChildren();
    feedCount.textContent = countLabel(selection.length, ui.storyCount);
  }
  const endIndex = Math.min(displayedCount + visibleCount, selection.length);
  showMore.hidden = selection.length <= endIndex;

  if (!selection.length) fragment.append(element("p", "notice", ui.views[view].empty));

  const today = new Date().toDateString();
  let dayList = append ? storyContainer.lastElementChild : null;
  let lastDay = dayList?.dataset.day;
  let firstNewStory;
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
  }
  storyContainer.append(fragment);
  displayedCount = endIndex;
  return firstNewStory;
}

function renderInitialStories() {
  renderStories(false, initialStoryCount);
  const remaining = Math.min(pageSize, selectedStories().length) - displayedCount;
  if (remaining <= 0) return;

  showMore.hidden = true;
  // Let the first stories paint before building the rest of the first page.
  initialStoryFrame = requestAnimationFrame(() => {
    initialStoryFrame = requestAnimationFrame(() => {
      initialStoryFrame = 0;
      renderStories(true, remaining);
    });
  });
}

function showFeedState() {
  const hasStories = storiesByView.latest.length > 0;
  const checking = feedNotice === "unavailable" && !hasStories && refreshing;
  const recovery = hasStories ? ui.previous : ui.retry;
  const messages = {
    loading: ui.loading,
    partial: hasStories ? "" : ui.partial,
    cached: ui.cached,
    unavailable: checking ? ui.checking : `${ui.unavailable} ${recovery}`,
    unreachable: `${ui.feedFailed} ${recovery}`,
  };
  const message = messages[feedNotice] ?? "";
  statusLine.hidden = !message;
  if (statusLine.textContent !== message) statusLine.textContent = message;
  statusLine.dataset.tone = message && feedNotice !== "loading" && !checking ? "warning" : "";
  storyContainer.setAttribute("aria-busy", String(feedNotice === "loading" || checking));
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

function rankedStories(items, latest = []) {
  if (!Array.isArray(items)) return [];
  const expanded = items.map(entry => {
    if (!Array.isArray(entry)) return entry;
    const [index, rankScore] = entry;
    if (entry.length !== 2 || !Number.isInteger(index) || index < 0 || index >= latest.length
        || !Number.isFinite(rankScore) || !latest[index]) return null;
    return { ...latest[index], rank_score: rankScore };
  });
  return validStories(expanded).map((item, index) => ({ ...item, rank: index + 1 }));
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
    cancelAnimationFrame(initialStoryFrame);
    initialStoryFrame = 0;
    storyContainer.replaceChildren();
    if (hadFeed) {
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
    top: rankedStories(payload.top_stories, payload.items),
    weekly: rankedStories(payload.top_weekly_stories, payload.items),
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
  const firstSnapshot = !hasFeed;
  hasFeed = true;
  if (storiesChanged || sourcesChanged) showSources();
  if (storiesChanged || filterMissing || viewMissing) {
    if (firstSnapshot) renderInitialStories();
    else renderStories(false, Math.max(pageSize, displayedCount));
  }
}

function scheduleFeedRead() {
  clearTimeout(feedPollTimer);
  if (scheduledSnapshots && !document.hidden) {
    feedPollTimer = setTimeout(loadFeed, refreshing ? activeFeedPollInterval : feedPollInterval);
  }
}

async function readSnapshot(request) {
  const { controller, locale } = request;
  const timeout = setTimeout(() => controller.abort(), feedRequestTimeout);
  try {
    const headers = { Accept: "application/json" };
    if (snapshotTag) headers["If-None-Match"] = snapshotTag;
    const response = await fetch(`${feedPath}&lang=${locale}`, { cache: "no-store", headers, signal: controller.signal });
    if (feedRequest !== request) return;
    if (response.status === 304 && snapshotTag) return;
    if (!response.ok && response.status !== 503) throw new Error("Feed request failed");
    const payload = await response.json();
    if (feedRequest !== request) return;
    if (!Array.isArray(payload.items) || !Array.isArray(payload.sources)
        || (response.status === 503 && payload.status !== "unavailable")) throw new Error("Feed response was incomplete");
    showSnapshot(payload);
    snapshotTag = response.headers.get("ETag");
  } catch {
    if (feedRequest !== request) return;
    if (!hasFeed) storyContainer.replaceChildren();
    feedNotice = "unreachable";
    refreshing = false;
    snapshotTag = null;
  } finally {
    clearTimeout(timeout);
  }
}

function loadFeed() {
  if (feedRequest) return;
  const request = { controller: new AbortController(), locale: language };
  feedRequest = request;
  void readSnapshot(request).finally(() => {
    if (feedRequest !== request) return;
    feedRequest = null;
    showFeedState();
    scheduleFeedRead();
  });
}

function setView(next) {
  view = next;
  for (const option of viewOptions) option.setAttribute("aria-pressed", String(option.dataset.view === view));
  feedHeading.textContent = ui.views[view].heading;
}

function buildLanguageMenu() {
  for (const [code, flag, name] of languageChoices) {
    const option = element("button", "language-option");
    option.type = "button";
    option.tabIndex = -1;
    option.dataset.language = code;
    option.setAttribute("role", "option");
    const picture = element("img", "locale-flag");
    picture.src = `/assets/flags/${flag}.svg`;
    picture.alt = "";
    picture.loading = "lazy";
    picture.width = 20;
    picture.height = 15;
    const nativeName = element("bdi", "", name);
    nativeName.lang = locales[code].tag;
    option.append(picture, nativeName);
    languageList.append(option);
  }
}

function toggleLanguageMenu(open, focusTrigger = false) {
  languageList.hidden = !open;
  languageTrigger.setAttribute("aria-expanded", String(open));
  if (open) languageList.querySelector('[aria-selected="true"]').focus();
  else if (focusTrigger) languageTrigger.focus();
}

function applyLanguage() {
  ui = locales[language];
  formats = localeFormats(ui.tag);
  document.documentElement.lang = ui.tag;
  document.documentElement.dir = ui.dir;
  document.title = `${ui.title} · unpackAI`;
  const [, flag, name] = languageChoices.find(([code]) => code === language);
  languageTrigger.setAttribute("aria-label", `${ui.language}: ${name}`);
  languageList.setAttribute("aria-label", ui.language);
  languageName.textContent = name;
  languageName.lang = ui.tag;
  languageFlag.src = `/assets/flags/${flag}.svg`;
  for (const option of languageList.children) {
    option.setAttribute("aria-selected", String(option.dataset.language === language));
  }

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
  if (hasFeed) renderStories(false, Math.max(pageSize, displayedCount));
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
languageTrigger.addEventListener("click", () => toggleLanguageMenu(languageList.hidden));
languageTrigger.addEventListener("keydown", event => {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    toggleLanguageMenu(true);
  }
});
languageList.addEventListener("click", event => {
  const option = event.target.closest("button[data-language]");
  if (!option) return;
  const next = option.dataset.language;
  rememberLanguage(next);
  if (next !== language) {
    language = next;
    clearTimeout(feedPollTimer);
    feedRequest?.controller.abort();
    feedRequest = null;
    snapshotTag = null;
    applyLanguage();
    loadFeed();
  }
  toggleLanguageMenu(false, true);
});
languageList.addEventListener("keydown", event => {
  const options = [...languageList.children];
  const current = options.indexOf(document.activeElement);
  let next;
  switch (event.key) {
    case "ArrowDown": next = (current + 1) % options.length; break;
    case "ArrowUp": next = (current - 1 + options.length) % options.length; break;
    case "Home": next = 0; break;
    case "End": next = options.length - 1; break;
    case "Escape":
      event.preventDefault();
      toggleLanguageMenu(false, true);
      return;
    case "Tab":
      toggleLanguageMenu(false, true);
      return;
    default: return;
  }
  event.preventDefault();
  options[next].focus();
});
languageSwitcher.addEventListener("focusout", event => {
  if (!languageSwitcher.contains(event.relatedTarget)) toggleLanguageMenu(false);
});
document.addEventListener("pointerdown", event => {
  if (!languageList.hidden && !languageSwitcher.contains(event.target)) toggleLanguageMenu(false);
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

document.addEventListener("visibilitychange", () => {
  clearTimeout(feedPollTimer);
  if (!document.hidden && scheduledSnapshots) void loadFeed();
});
buildLanguageMenu();
applyLanguage();
void loadFeed();
