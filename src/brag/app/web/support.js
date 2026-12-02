"use strict";

const icons = {
  printer: '<path d="M6 9V3h12v6M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><path d="M6 14h12v7H6zM17 12h2"/>',
  setup: '<path d="M2 8a16 16 0 0 1 20 0M5 12a11 11 0 0 1 14 0M8 16a6 6 0 0 1 8 0"/><circle cx="12" cy="20" r="1"/>',
  print: '<rect x="7" y="7" width="13" height="14" rx="2"/><path d="M16 7V5a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h1m4-5h5m-5 4h5"/>',
  scan: '<path d="M8 4H5a1 1 0 0 0-1 1v3m12-4h3a1 1 0 0 1 1 1v3M4 16v3a1 1 0 0 0 1 1h3m8 0h3a1 1 0 0 0 1-1v-3M3 12h18"/>',
  care: '<path d="M14.7 6.3a4.5 4.5 0 0 0-6 5.8l-5 5a2.2 2.2 0 0 0 3.2 3.2l5-5a4.5 4.5 0 0 0 5.8-6L15 12l-3-3z"/>',
  error: '<path d="M10.2 4.3 2.7 18a1.5 1.5 0 0 0 1.3 2.2h16a1.5 1.5 0 0 0 1.3-2.2L13.8 4.3a2 2 0 0 0-3.6 0ZM12 9v4m0 3h.01"/>',
  spec: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  spark: '<path d="M12 2 9 9l-7 3 7 3 3 7 3-7 7-3-7-3-3-7Z"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 1.5-1.8 2-2.5 2.8a1.7 1.7 0 0 0-.4 1.2m0 3h.01"/>',
  book: '<path d="M12 6c-2.5-2-5-2.5-9-2v14c4-.5 6.5 0 9 2 2.5-2 5-2.5 9-2V4c-4-.5-6.5 0-9 2Zm0 0v14"/>',
  arrow: '<path d="m9 6 6 6-6 6"/>',
  send: '<path d="m22 2-7 20-4-9-9-4 20-7Zm0 0L11 13"/>',
  menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
};

const $ = (id) => document.getElementById(id);
const conversation = $("conversation");
const questionInput = $("question");
const modelSelect = $("model");
let categories = [];
let models = [];
let selectedCategory = "";
let selectedTopic = "";
let busy = false;

function icon(container, name) {
  container.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + icons[name] + "</svg>";
}

function element(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;
  return el;
}

function panel(type, text) {
  const message = element("div", "message " + type);
  const bubble = element("div", "bubble", text);
  if (type !== "user") {
    const avatar = element("div", "avatar");
    icon(avatar, "spark");
    message.append(avatar);
  }
  message.append(bubble);
  conversation.append(message);
  $("hero").hidden = true;
  $("browse").hidden = true;
  return {message, bubble};
}

function reveal(message) {
  message.scrollIntoView({block: "nearest"});
}

function selectCategory(id, topic = "") {
  selectedCategory = id;
  selectedTopic = topic;
  const label = categories.find((entry) => entry.id === id)?.label;
  $("context-label").textContent = [label, topic].filter(Boolean).join(" / ") || "공식 문서 기준 답변";
  document.querySelectorAll("[data-category]").forEach((button) => {
    button.setAttribute("aria-pressed", String(id === button.dataset.category));
  });
}

function setMenu(open) {
  document.querySelector(".sidebar").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", String(open));
}

function browseCategory(category) {
  if (busy) return;
  setMenu(false);
  selectCategory(category.id);
  offerTopics(category, "", null);
}

function choose(bubble, options, onSelect) {
  const row = element("div", "options");
  for (const option of options) {
    const button = element("button", "chip", option.label);
    button.type = "button";
    button.addEventListener("click", () => {
      if (busy) return;
      row.replaceChildren(element("span", "meta", "선택 · " + option.label));
      onSelect(option.value);
    });
    row.append(button);
  }
  bubble.append(row);
}

function offerTopics(category, question, context) {
  const {bubble, message} = panel("assistant", category.label + "에서 어떤 항목을 도와드릴까요?");
  choose(bubble, category.topics.map((topic) => ({label: topic, value: topic})), (topic) => {
    selectCategory(category.id, topic);
    if (question) {
      sendQuestion(question, {...context, category: category.id, topic, refined: true}, false);
    } else {
      questionInput.value ||= topic + " 방법을 알려주세요.";
      questionInput.focus();
    }
  });
  reveal(message);
}

function offerCategories(question, context, text) {
  const {bubble, message} = panel("assistant", text);
  choose(bubble, categories.map(({id, label}) => ({label, value: id})), (id) => {
    selectCategory(id);
    offerTopics(categories.find((item) => item.id === id), question, context);
  });
  reveal(message);
}

function offerModels(question, context) {
  const {bubble, message} = panel("assistant", "제품마다 절차가 달라요. 사용 중인 모델을 선택해 주세요.");
  choose(bubble, models.map(({code}) => ({label: code, value: code})), (code) => {
    modelSelect.value = code;
    sendQuestion(question, {...context, model: code}, false);
  });
  reveal(message);
}

function renderAnswer(bubble, data) {
  const response = data.response;
  if (response.abstained || !response.evidence.length) {
    bubble.append(element("div", "notice", "공식 근거를 확인하지 못했습니다."));
  }
  if (response.abstained || response.evidence.length) {
    const answer = element("p", "answer");
    response.answer.split(/(\*\*[^*\n]+\*\*)/g).forEach((part, index) => {
      answer.append(index % 2 ? element("strong", "", part.slice(2, -2)) : document.createTextNode(part));
    });
    bubble.append(answer);
  }
  if (response.evidence.length) {
    const details = element("details");
    details.open = true;
    details.append(element("summary", "", "공식 문서 근거 " + response.evidence.length + "개"));
    const list = element("ol", "sources");
    response.evidence.forEach((source, index) => {
      const name = "[" + (index + 1) + "] " + (source.title || source.document_id);
      const label = name + (source.pdf_page ? " · PDF " + source.pdf_page + "쪽" : "");
      const item = element("li");
      if (/^https?:\/\//i.test(source.url || "")) {
        const link = element("a", "", label);
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        item.append(link);
      } else {
        item.append(document.createTextNode(label));
      }
      if (source.section) item.append(element("small", "", source.section));
      list.append(item);
    });
    details.append(list);
    bubble.append(details);
  }
  const usage = response.usage ? " · " + response.usage.total_tokens.toLocaleString("ko-KR") + "토큰" : "";
  bubble.append(element("div", "meta", data.elapsed.toFixed(1) + "초" + usage));
}

async function sendQuestion(question, context, showQuestion = true) {
  if (busy || !question.trim()) return;
  busy = true;
  $("send").disabled = true;
  $("reset").disabled = true;
  if (showQuestion) panel("user", question);
  const pending = panel("assistant", "공식 문서에서 근거를 찾고 있습니다…");
  reveal(pending.message);
  let data;
  try {
    const response = await fetch("/chat/ask", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({question, ...context}),
    });
    if (!response.ok) throw new Error("Chat request failed");
    data = await response.json();
  } catch {
    data = {kind: "error", message: "연결이 끊겼습니다. 잠시 후 다시 시도해 주세요."};
  } finally {
    busy = false;
    $("send").disabled = false;
    $("reset").disabled = false;
    pending.message.remove();
  }
  if (data.kind === "clarify") {
    if (data.reason === "model") {
      offerModels(question, context);
    } else if (data.reason === "topic") {
      const category = categories.find((item) => item.id === context.category);
      offerTopics(category, question, context);
    } else {
      offerCategories(question, context, "어떤 도움을 원하시는지 선택해 주시면 더 정확하게 찾아볼게요.");
    }
  } else if (data.kind === "answer") {
    const {bubble, message} = panel("assistant");
    renderAnswer(bubble, data);
    reveal(message);
    if (data.offer_clarification) {
      offerCategories(question, context, "검색 범위를 좁혀 다시 찾아볼까요? 문의 유형을 선택해 주세요.");
    } else if (!data.response.evidence.length) {
      bubble.append(element("p", "meta", "화면에 표시된 오류 코드나 원하는 작업을 질문에 추가해 보세요."));
    }
  } else {
    const {bubble, message} = panel("assistant", data.message);
    choose(bubble, [{label: "다시 시도", value: ""}], () => sendQuestion(question, context, false));
    reveal(message);
  }
}

document.querySelectorAll("[data-icon]").forEach((el) => icon(el, el.dataset.icon));
$("menu").addEventListener("click", () => setMenu($("menu").getAttribute("aria-expanded") !== "true"));
$("reset").addEventListener("click", () => {
  if (busy) return;
  conversation.replaceChildren();
  $("hero").hidden = false;
  $("browse").hidden = false;
  questionInput.value = "";
  selectCategory("");
  setMenu(false);
  window.scrollTo(0, 0);
  questionInput.focus();
});
document.querySelectorAll("[data-question]").forEach((button) => button.addEventListener("click", () => {
  selectCategory("");
  questionInput.value = button.dataset.question;
  questionInput.focus();
}));
$("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  const question = questionInput.value.trim();
  if (!question || busy) return;
  questionInput.value = "";
  const context = {
    model: modelSelect.value,
    category: selectedCategory,
    topic: selectedTopic,
    refined: false,
  };
  selectCategory("");
  sendQuestion(question, context);
});
questionInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
});

fetch("/chat/catalog").then((response) => {
  if (!response.ok) throw new Error("Catalog unavailable");
  return response.json();
}).then((catalog) => {
  models = catalog.models;
  categories = catalog.categories;
  for (const family of new Set(models.map((model) => model.family))) {
    const group = element("optgroup");
    group.label = family;
    for (const model of models.filter((item) => item.family === family)) {
      const option = element("option", "", model.code);
      option.value = model.code;
      group.append(option);
    }
    modelSelect.append(group);
  }
  for (const category of categories) {
    const nav = element("button", "nav-item");
    const tile = element("button", "tile");
    for (const button of [nav, tile]) {
      button.type = "button";
      button.dataset.category = category.id;
      button.setAttribute("aria-pressed", "false");
      const symbol = element("span", button === tile ? "tile-icon" : "");
      icon(symbol, category.id);
      button.append(symbol, document.createTextNode(category.label));
      button.addEventListener("click", () => browseCategory(category));
    }
    const arrow = element("span");
    icon(arrow, "arrow");
    tile.append(arrow);
    $("categories").append(nav);
    $("tiles").append(tile);
  }
}).catch(() => {
  $("tiles").textContent = "지원 목록을 불러오지 못했습니다. 페이지를 새로고침해 주세요.";
});

fetch("/chat/status").then((response) => response.json()).catch(() => ({online: false})).then(({online}) => {
  $("status").textContent = online ? "상담 서버 연결됨" : "상담 서버 연결 확인 필요";
  $("status-dot").classList.add(online ? "online" : "offline");
});
