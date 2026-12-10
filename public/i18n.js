"use strict";

const locales = {
  en: {
    tag: "en",
    title: "AI News Radar",
    intro: "The past seven days of AI news.",
    language: "Language",
    refresh: "Refresh",
    refreshing: "Refreshing…",
    loading: "Loading saved stories…",
    checking: "Checking news sources…",
    checked: time => `Last checked ${time}`,
    lastSuccess: time => `Last successful fetch at ${time}`,
    feedFailed: "Couldn’t reach the Radar.",
    refreshFailed: "Couldn’t start a refresh.",
    partial: "Some sources are delayed.",
    cached: "Showing saved stories. Sources are temporarily unavailable.",
    unavailable: "News sources are temporarily unavailable.",
    available: "Showing available stories.",
    previous: "Showing the previous results.",
    retry: "Try refreshing again.",
    translating: "Translating stories…",
    untranslated: "Some text is shown in its original language.",
    sources: "Sources",
    filter: "Filter by source",
    all: "All sources",
    sourceLabels: {},
    sourceStatus: { ok: "updated", partial: "partly updated", error: "refresh failed" },
    upcurrentCredit: "Upcurrent data",
    viewPicker: "Story view",
    views: {
      latest: { label: "Latest", heading: "Latest stories", empty: "No stories in the past seven days." },
      top: { label: "Top stories", period: "24h", heading: "Top stories in the last 24 hours", empty: "No ranked stories in the last 24 hours." },
      weekly: { label: "Top Weekly News", heading: "Top Weekly News from the past seven days", empty: "No ranked stories in the past seven days." },
    },
    weeklyWindow: "Past 7 days",
    more: "Show more stories",
    today: "Today",
    dateOnly: "Day only",
    dateOnlyHelp: "Source gave the publication date only",
    observed: "Detected",
    storyCount: { one: "story", other: "stories" },
    originalCount: { one: "original link", other: "original links" },
    reportCount: { one: "related report", other: "related reports" },
    kinds: { paper: "Research", release: "Release", trend: "Trend", digest: "Roundup" },
  },
  zh: {
    tag: "zh-CN",
    title: "AI 新闻雷达",
    intro: "过去七天的 AI 新闻。",
    language: "语言",
    refresh: "刷新",
    refreshing: "正在刷新…",
    loading: "正在加载已保存的新闻…",
    checking: "正在检查新闻来源…",
    checked: time => `上次检查 ${time}`,
    lastSuccess: time => `上次成功更新于 ${time}`,
    feedFailed: "无法连接新闻雷达。",
    refreshFailed: "无法开始刷新。",
    partial: "部分新闻来源更新延迟。",
    cached: "正在显示已保存的新闻。新闻来源暂不可用。",
    unavailable: "新闻来源暂不可用。",
    available: "显示已获取的新闻。",
    previous: "显示上次获取的新闻。",
    retry: "请尝试再次刷新。",
    translating: "正在翻译新闻…",
    untranslated: "部分内容以原文显示。",
    sources: "来源",
    filter: "按来源筛选",
    all: "全部来源",
    sourceLabels: { huggingface: "Hugging Face 论文", releases: "官方发布" },
    sourceStatus: { ok: "已更新", partial: "已部分更新", error: "更新失败" },
    upcurrentCredit: "Upcurrent 数据",
    viewPicker: "新闻视图",
    views: {
      latest: { label: "最新", heading: "最新新闻", empty: "过去七天暂无新闻。" },
      top: { label: "热门", period: "24小时", heading: "过去 24 小时热门新闻", empty: "过去 24 小时暂无热门新闻。" },
      weekly: { label: "一周热点", heading: "过去七天的热点新闻", empty: "过去七天暂无热门新闻。" },
    },
    weeklyWindow: "过去 7 天",
    more: "查看更多新闻",
    today: "今天",
    dateOnly: "仅日期",
    dateOnlyHelp: "来源仅提供了发布日期",
    observed: "收录时间",
    storyCount: { other: "条新闻" },
    originalCount: { other: "个原文链接" },
    reportCount: { other: "篇相关报道" },
    kinds: { paper: "研究", release: "发布", trend: "趋势", digest: "综述" },
  },
  ru: {
    tag: "ru",
    title: "Радар новостей об ИИ",
    intro: "Новости об ИИ за последние семь дней.",
    language: "Язык",
    refresh: "Обновить",
    refreshing: "Обновляем…",
    loading: "Загружаем сохранённые новости…",
    checking: "Проверяем источники новостей…",
    checked: time => `Проверено в ${time}`,
    lastSuccess: time => `Последнее успешное обновление — ${time}`,
    feedFailed: "Не удалось подключиться к радару новостей.",
    refreshFailed: "Не удалось запустить обновление.",
    partial: "Некоторые источники обновляются с задержкой.",
    cached: "Показаны сохранённые новости. Источники временно недоступны.",
    unavailable: "Источники новостей временно недоступны.",
    available: "Показаны доступные новости.",
    previous: "Показаны новости из предыдущей загрузки.",
    retry: "Попробуйте обновить ленту ещё раз.",
    translating: "Переводим новости…",
    untranslated: "Часть текста показана на языке оригинала.",
    sources: "Источники",
    filter: "Фильтр по источнику",
    all: "Все источники",
    sourceLabels: { huggingface: "Статьи Hugging Face", releases: "Официальные релизы" },
    sourceStatus: { ok: "обновлено", partial: "частично обновлено", error: "ошибка обновления" },
    upcurrentCredit: "Данные Upcurrent",
    viewPicker: "Режим просмотра",
    views: {
      latest: { label: "Последние", heading: "Последние новости", empty: "За последние семь дней новостей нет." },
      top: { label: "Топ", period: "24 ч", heading: "Главное за последние 24 часа", empty: "За последние 24 часа новостей в рейтинге нет." },
      weekly: { label: "Главное за неделю", heading: "Главные новости за последние семь дней", empty: "За последние семь дней новостей в рейтинге нет." },
    },
    weeklyWindow: "Последние 7 дней",
    more: "Показать ещё",
    today: "Сегодня",
    dateOnly: "Только дата",
    dateOnlyHelp: "Источник указал только дату публикации",
    observed: "Обнаружено",
    storyCount: { one: "новость", few: "новости", many: "новостей", other: "новости" },
    originalCount: { one: "ссылка на оригинал", few: "ссылки на оригиналы", many: "ссылок на оригиналы", other: "ссылки на оригинал" },
    reportCount: { one: "публикация по теме", few: "публикации по теме", many: "публикаций по теме", other: "публикации по теме" },
    kinds: { paper: "Исследования", release: "Релиз", trend: "Тренд", digest: "Дайджест" },
  },
};

function resolveLanguage() {
  const param = new URLSearchParams(location.search).get("lang");
  if (Object.hasOwn(locales, param)) return param;
  try {
    const stored = localStorage.getItem("unpackai-radar-language");
    if (Object.hasOwn(locales, stored)) return stored;
  } catch {
    // This document can still choose a language when local storage is unavailable.
  }
  return "en";
}

function rememberLanguage(language) {
  try {
    localStorage.setItem("unpackai-radar-language", language);
    const url = new URL(location.href);
    url.searchParams.set("lang", language);
    history.replaceState(null, "", url);
  } catch {
    // The selected language remains active in the current document.
  }
}

function localeFormats(tag) {
  return {
    clock: new Intl.DateTimeFormat(tag, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }),
    calendar: new Intl.DateTimeFormat(tag, { weekday: "long", month: "long", day: "numeric" }),
    smallCalendar: new Intl.DateTimeFormat(tag, { month: "long", day: "numeric" }),
    rankCalendar: new Intl.DateTimeFormat(tag, { month: "short", day: "numeric" }),
    number: new Intl.NumberFormat(tag),
    plural: new Intl.PluralRules(tag),
  };
}
