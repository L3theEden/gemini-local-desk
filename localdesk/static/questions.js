"use strict";

const QuestionForm = (() => {
  const form = document.getElementById("question-form");
  const heading = document.getElementById("question-title");
  const body = document.getElementById("question-fields");
  const previous = document.getElementById("question-back");
  const next = document.getElementById("question-next");
  const storageKey = "gemini-local-desk.question-draft.";
  let ticket = null, page = 0, answers = new Map(), locked = false;
  let onSubmit, onCancel;

  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  function textError(text) {
    if ([...text].length > 2000) return "请将自定义回答缩短至 2,000 个字符以内。";
    if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\ud800-\udfff]/u.test(text)) {
      return "自定义回答含有无效字符，请删去控制字符或重新输入。";
    }
    return "";
  }
  function answered(q) {
    const value = answers.get(q.id);
    return (value.selected.length > 0 || !!value.text.trim()) && !textError(value.text);
  }
  function update() {
    if (!ticket) return;
    form.disabled = locked;
    previous.hidden = page === 0;
    next.disabled = locked || (page === ticket.questions.length && !ticket.questions.every(answered));
  }
  function save() {
    try {
      sessionStorage.setItem(storageKey + ticket.id,JSON.stringify({page,answers:Object.fromEntries(answers)}));
    } catch { /* The active page retains the draft when tab storage is unavailable. */ }
  }
  function go(index) {
    page = index; save(); render(); heading.focus();
  }
  function answerList(items, edit) {
    const list = element("ol",undefined,"answer-list");
    for (const [index,item] of items.entries()) {
      const row = element("li"), title = element("div",undefined,"answer-heading");
      title.append(element("strong",item.question));
      if (edit) {
        const change = element("button","修改","quiet");
        change.type = "button"; change.setAttribute("aria-label",`修改第 ${index + 1} 题`);
        change.onclick = () => edit(index); title.append(change);
      }
      row.append(title);
      for (const choice of item.selected) row.append(element("p",choice,"answer-choice"));
      if (item.text.trim()) row.append(element("p",item.text,"answer-custom"));
      if (!item.selected.length && !item.text.trim()) row.append(element("p","未回答","question-error"));
      const error = edit && textError(item.text);
      if (error) row.append(element("p",error,"question-error"));
      list.append(row);
    }
    return list;
  }
  function render() {
    body.replaceChildren();
    const questions = ticket.questions, review = page === questions.length;
    document.getElementById("question-step").textContent = review ? `共 ${questions.length} 题` : `第 ${page + 1} / ${questions.length} 题`;
    heading.textContent = review ? "复核全部回答" : questions[page].question;
    next.textContent = review ? "确认提交" : page === questions.length - 1 ? "复核回答" : "下一题";
    if (review) {
      body.append(answerList(questions.map(q => ({question:q.question,...answers.get(q.id)})),go));
      update(); return;
    }
    const q = questions[page], answer = answers.get(q.id);
    const options = element("fieldset",undefined,"question-options");
    options.append(element("legend",q.multiple ? "可多选，也可填写自己的回答" : "可单选，也可填写自己的回答"));
    for (const value of q.options) {
      const label = element("label"), input = element("input");
      input.type = q.multiple ? "checkbox" : "radio"; input.name = "question-option"; input.value = value;
      input.checked = answer.selected.includes(value);
      input.onchange = () => {
        answer.selected = [...options.querySelectorAll("input:checked")].map(el => el.value);
        save(); update();
      };
      label.append(input,element("span",value)); options.append(label);
    }
    const customLabel = element("label","自定义回答","question-text-label"), custom = element("textarea");
    custom.id = "question-custom"; custom.rows = 2; custom.maxLength = 4000; custom.dir = "auto"; custom.value = answer.text;
    custom.placeholder = "填写自己的回答，或补充所选项"; customLabel.htmlFor = custom.id;
    const error = element("p",textError(answer.text),"question-error");
    error.id = "question-length-error"; error.setAttribute("role","status");
    custom.setAttribute("aria-describedby",error.id);
    custom.oninput = () => {
      answer.text = custom.value; error.textContent = textError(answer.text); error.hidden = !error.textContent;
      custom.setAttribute("aria-invalid",String(!error.hidden)); save(); update();
    };
    error.hidden = !error.textContent;
    body.append(options);
    if (!q.multiple && q.options.length) {
      const clear = element("button","清除选项","quiet clear-answer-choice"); clear.type = "button";
      clear.onclick = () => {
        answer.selected = []; options.querySelectorAll("input").forEach(el => {el.checked = false;});
        save(); update(); custom.focus();
      };
      body.append(clear);
    }
    body.append(customLabel,custom,error); update();
  }

  function open(nextTicket) {
    if (ticket?.id === nextTicket?.id) return;
    if (ticket) forget(ticket.id);
    ticket = nextTicket; form.hidden = !ticket; body.replaceChildren();
    if (!ticket) return;
    let saved;
    try {saved = JSON.parse(sessionStorage.getItem(storageKey + ticket.id));} catch { /* Start with empty answers. */ }
    answers = new Map(ticket.questions.map(q => {
      const old = Object.hasOwn(saved?.answers || {},q.id) ? saved.answers[q.id] : null;
      const selected = q.options.filter(value => Array.isArray(old?.selected) && old.selected.includes(value));
      return [q.id,{selected:q.multiple ? selected : selected.slice(0,1),text:typeof old?.text === "string" ? old.text : ""}];
    }));
    const validIndex = Number.isInteger(saved?.page) && saved.page >= 0 && saved.page <= ticket.questions.length;
    page = validIndex ? saved.page : 0;
    render();
  }
  previous.onclick = () => {if (ticket && !locked && page > 0) go(page - 1);};
  next.onclick = () => {
    if (!ticket || locked) return;
    if (page < ticket.questions.length) go(page + 1);
    else if (ticket.questions.every(answered)) onSubmit(Object.fromEntries(answers));
  };
  document.getElementById("question-cancel").onclick = () => {if (ticket && !locked) onCancel();};
  function forget(id) {
    try {sessionStorage.removeItem(storageKey + id);} catch { /* Optional storage. */ }
  }
  return {
    open, forget,
    retain(ids) {
      const keep = new Set(ids.filter(Boolean).map(id => storageKey + id));
      try {
        for (let index = sessionStorage.length - 1; index >= 0; index--) {
          const key = sessionStorage.key(index);
          if (key?.startsWith(storageKey) && !keep.has(key)) sessionStorage.removeItem(key);
        }
      } catch { /* Storage may be unavailable. */ }
    },
    resultView(result) {
      const ids = result.question_ids || Object.keys(result.answers);
      return answerList(ids.filter(id => Object.hasOwn(result.answers,id)).map(id => result.answers[id]));
    },
    lock(value) {locked = value; update();},
    actions(submit,cancel) {onSubmit = submit; onCancel = cancel;}
  };
})();
