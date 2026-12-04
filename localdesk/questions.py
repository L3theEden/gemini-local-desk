"""Validated local questions and answers. A question never invokes the tool engine."""

from dataclasses import dataclass

from .chat import RequestError


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    options: tuple
    multiple: bool


def _string(value, field, limit, *, allow_empty=False, multiline=False):
    if not isinstance(value, str) or len(value) > limit or (not allow_empty and not value.strip()):
        raise RequestError(400, f"{field} 需要 {limit} 字以内的文本。")
    allowed = "\r\n\t" if multiline else ""
    if any((ord(c) < 32 and c not in allowed) or 0x7f <= ord(c) <= 0x9f
           or 0xd800 <= ord(c) <= 0xdfff for c in value):
        raise RequestError(400, f"{field} 含有无效字符。")
    return value


def prepare(args):
    if not isinstance(args, dict) or set(args) != {"questions"}:
        raise RequestError(400, "ask_user 需要 questions 数组。")
    items = args["questions"]
    if not isinstance(items, list) or not 1 <= len(items) <= 4:
        raise RequestError(400, "每次可提 1 至 4 个问题。")
    questions = []
    for item in items:
        if not isinstance(item, dict) or set(item) - {"multiple"} != {"id", "question", "options"}:
            raise RequestError(400, "每题需要 id、question、options，可选 multiple。")
        key = _string(item["id"], "问题 ID", 64)
        if key != key.strip() or key in {"__proto__", "constructor", "prototype"}:
            raise RequestError(400, "问题 ID 无效，请换用简短的唯一标识。")
        if any(q.id == key for q in questions):
            raise RequestError(400, "问题 ID 不能重复。")
        prompt = _string(item["question"], "问题", 500, multiline=True)
        options = item["options"]
        if not isinstance(options, list) or not 2 <= len(options) <= 5:
            raise RequestError(400, "每题需要 2 至 5 个选项。")
        labels = tuple(_string(label, "选项", 160) for label in options)
        if len({label.strip() for label in labels}) != len(labels):
            raise RequestError(400, "同一题的选项不能重复。")
        multiple = item.get("multiple", False)
        if type(multiple) is not bool:
            raise RequestError(400, "multiple 只能是 true 或 false。")
        questions.append(Question(key, prompt, labels, multiple))
    return tuple(questions)


def preview(questions):
    return {"title": "回答 Gemini 的提问", "detail": "\n".join(q.question for q in questions),
            "questions": [{"id": q.id, "question": q.question, "options": list(q.options),
                           "multiple": q.multiple} for q in questions]}


def result(questions, answers):
    if not isinstance(answers, dict) or set(answers) != {q.id for q in questions}:
        raise RequestError(400, "请回答本次提问中的每一道题。")
    completed = {}
    for q in questions:
        answer = answers[q.id]
        if not isinstance(answer, dict) or set(answer) != {"selected", "text"}:
            raise RequestError(400, "每题答案需要 selected 数组和 text 文本。")
        selected = answer["selected"]
        if not isinstance(selected, list) or len(selected) > (len(q.options) if q.multiple else 1):
            raise RequestError(400, "所选数量不符合本题的单选或多选要求。")
        if any(not isinstance(label, str) or label not in q.options for label in selected):
            raise RequestError(400, "答案含有本题未提供的选项。")
        if len(selected) != len(set(selected)):
            raise RequestError(400, "同一选项不能重复提交。")
        text = _string(answer["text"], "自定义答案", 2000, allow_empty=True, multiline=True)
        if not selected and not text.strip():
            raise RequestError(400, "每题请至少选择一个选项，或填写自定义答案。")
        completed[q.id] = {"question": q.question, "selected": list(selected), "text": text}
    return {"tool": "ask_user", "question_ids": [q.id for q in questions], "answers": completed}
