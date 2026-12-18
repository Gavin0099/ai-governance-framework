#!/usr/bin/env python3
"""
task_level_detector.py

L0/L1/L2 自動偵測邏輯。
當 CLI 未明確傳入 --task-level 時，依 task_description 關鍵字推斷。

使用優先序：
    1. 明確傳入（--task-level CLI arg）→ 直接使用，不推斷
    2. 自動偵測（task_description keyword matching）
    3. 預設 L1（保守策略）

apply_upgrade_triggers 以既有升級結果為基準，再套用操作風險底線。

Step 5: L0 Payload Short-Circuit
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from unicodedata import normalize


# ── L0 關鍵字（任何一個命中 → 候選 L0）
L0_KEYWORDS: list[str] = [
    # UI / 視覺
    "ui", "layout", "style", "css", "color", "colour", "font",
    "button", "icon", "spacing", "padding", "margin", "alignment",
    "responsive", "dark mode", "light mode", "theme", "tailwind",
    "component", "visual", "display", "render",
    # 文件 / 說明
    "readme", "comment", "docstring", "typo", "wording",
    "documentation", "doc update", "description",
    # 輕量修正
    "rename variable", "rename function", "rename file",
    "copy", "paste", "duplicate",
]

# ── L0 否決關鍵字（命中任何一個 → 強制升級為 L1，即使有 L0 關鍵字）
L0_VETO_KEYWORDS: list[str] = [
    # Schema / DB
    "schema", "migration", "database", "supabase", "postgres",
    "table", "column", "index", "foreign key",
    # API / 後端邏輯
    "api", "endpoint", "route", "middleware", "auth", "authentication",
    "authorization", "permission", "rls", "policy",
    # 架構 / 設計
    "architecture", "refactor", "restructure", "design pattern",
    "dependency", "interface", "contract",
    # Domain 相關
    "isr", "interrupt", "irql", "dpc", "kernel", "driver",
    "firmware", "embedded", "hardware",
    # 安全 / 風險
    "security", "vulnerability", "cve", "injection", "xss", "csrf",
    "secret", "key", "token", "password", "credential",
    # 發版
    "release", "deploy", "version", "changelog", "tag", "publish",
]

# ── 資料破壞關鍵字（不需要資料受詞就足以升級）
# 這一組詞沒有常見的非破壞性「動作」語境，所以不要求受詞。
# 但「提到一個破壞性動作」不等於「正在執行它」：`fix typo in wipe button
# label` 只是在改文字。那種用法由 UI_ELEMENT_NOUNS 的守衛排除，見
# _names_a_ui_element。
DESTRUCTIVE_OPERATION_KEYWORDS: list[str] = [
    "erase", "wipe", "purge", "shred", "destroy",
    "unlink", "rm", "rmdir", "rmtree", "mkfs",
    "抹除", "銷毀",
]

# ── 語義含糊的移除動詞（必須與資料物件共現才否決 L0）
# "remove the button from the toolbar" 是 UI 工作；
# "remove the save files" 不是。差別在受詞，不在動詞，
# 所以這一組不能單獨否決，否則每個 UI 刪除動作都會升級。
AMBIGUOUS_REMOVAL_KEYWORDS: list[str] = [
    "delete", "remove", "discard", "clear", "drop",
    "truncate", "format", "reset", "overwrite", "overwritten",
    "刪除", "刪掉", "砍掉", "移除", "清空", "清除", "格式化", "覆寫",
]

# ── 資料物件（AMBIGUOUS_REMOVAL_KEYWORDS 的升級條件）
# 刻意不收 row / volume / drive / path：這些在 CSS grid、音量、SVG
# 語境裡是 UI 名詞，收進來會把純視覺任務誤升級。
# 也刻意不收裸的 log：`remove the console log statement` 是例行清理，
# 把它升級成 L1 是拿真實的開發成本去換一個想像中的風險。審計用的日誌
# 用 audit log 指名，刪日誌檔則由 file 接住。
# table / column / database 已在 L0_VETO_KEYWORDS，不重複列入。
DATA_OBJECT_KEYWORDS: list[str] = [
    "file", "directory", "folder",
    "data", "dataset", "record",
    "save", "savegame", "backup", "snapshot",
    "artifact", "audit log", "history", "profile", "account",
    "disk", "partition", "bucket", "repository", "repo",
    "存檔", "檔案", "資料", "備份", "紀錄", "記錄", "目錄", "磁碟", "帳號",
]

# ── UI 元件名詞（破壞性動詞只是元件名稱時的守衛）
# `wipe button`、`delete 標籤`：這裡的動詞是被「提到」，不是被「執行」。
UI_ELEMENT_NOUNS: list[str] = [
    "button", "label", "icon", "menu", "tab", "dialog", "modal",
    "tooltip", "placeholder", "text", "string", "title", "caption",
    "link", "toggle", "checkbox", "badge", "banner",
    "按鈕", "標籤", "文字", "選單", "對話框",
]

# ── L2 關鍵字（命中 → 最高風險，強制 L2）
L2_KEYWORDS: list[str] = [
    "breaking change", "breaking-change",
    "major refactor", "architectural change",
    "cross-repo", "multi-repo",
    "domain contract change", "contract update",
    "external api change",
]

_VALID_LEVELS = frozenset({"L0", "L1", "L2"})


_VOWELS = "aeiou"

# `\b` 用的是 Unicode `\w`，而中日韓文字也算 word character，所以
# 「按鈕delete存檔」裡的 delete 兩側都沒有詞界，會整句漏判。改成只看
# ASCII 英數的左右界，就能同時擋掉 form 裡的 rm 和放行中英相接。
_ASCII_LEFT = r"(?<![a-z0-9])"
_ASCII_RIGHT = r"(?![a-z0-9])"


def _inflections(word: str) -> list[str]:
    """一個英文關鍵字的詞形變化。

    只處理規則變化，因為關鍵字清單本身就是人工維護的；需要不規則變化時
    直接把該詞形加進清單，比在這裡放一張例外表好追。
    """
    forms = {word, word + "s", word + "es", word + "d", word + "ed", word + "ing"}
    if word.endswith("e"):
        forms.update({word[:-1] + "ed", word[:-1] + "ing"})
    if word.endswith("y"):
        forms.add(word[:-1] + "ies")
    # 子音-母音-子音結尾會疊尾字母：drop -> dropping、reset -> resetting。
    # 少了這條，`dropping saved game files` 就會漏判。
    if (len(word) >= 3
            and word[-1] not in _VOWELS + "wxy"
            and word[-2] in _VOWELS
            and word[-3] not in _VOWELS):
        forms.update({word + word[-1] + "ed", word + word[-1] + "ing"})
    return sorted(forms, key=len, reverse=True)


def _contains_keyword(
    desc_lower: str, keyword: str, *, substring_compatible: bool = False,
) -> bool:
    """英文走詞界比對，CJK 走子字串。

    ASCII 英數詞界排除 form 裡的 rm、continuity 裡的 ui 等嵌入字串。
    L0 保留原片語空白與仍以原字為前綴的詞形，避免新增降級命中；其他
    呼叫預設保留全部既有詞形。CJK 沒有詞界也沒有字尾變化，子字串就夠。
    """
    if not keyword.isascii():
        return keyword in desc_lower
    words = keyword.split()
    separator = " " if substring_compatible else r"\s+"
    head = separator.join(re.escape(w) for w in words[:-1])
    forms = _inflections(words[-1])
    if substring_compatible:
        forms = [form for form in forms if form.startswith(words[-1])]
    tail = "|".join(re.escape(form) for form in forms)
    pattern = (_ASCII_LEFT + (head + separator if head else "")
               + "(?:" + tail + ")" + _ASCII_RIGHT)
    return re.search(pattern, desc_lower) is not None


def _names_a_ui_element(desc_lower: str, keyword: str) -> bool:
    """keyword 是不是只是某個 UI 元件的名字。

    `fix typo in wipe button label` 裡的 wipe 是按鈕的名稱，不是要執行的
    動作。少了這個守衛，改一行文字的任務會因為文字內容而升級。
    """
    if not keyword.isascii():
        return False
    nouns = "|".join(re.escape(n) for n in UI_ELEMENT_NOUNS)
    for form in _inflections(keyword):
        pattern = (_ASCII_LEFT + re.escape(form) + r"[\s\-_]*(?:" + nouns + ")"
                   + _ASCII_RIGHT)
        if re.search(pattern, desc_lower):
            return True
    return False


def destructive_data_veto(task_description: str) -> list[str]:
    """回傳命中的資料破壞訊號；空 list 表示沒有命中。

    回傳的是訊號而不是 bool，所以判級依據可以被查詢。注意
    detect_task_level() 目前只把它當真假值用，回傳的仍然只有 "L1"：
    訊號可查詢，但 runtime 還沒有把升級理由呈現出來。

    漏判危險工作是錯誤；把普通工作判成需要完整檢查的工作也是錯誤。兩者
    後果不同，但後者不是沒有成本——每一次誤升級都讓真實的開發變慢。所以
    這裡的設計目標是判得更準，不是判得更重：破壞性動詞必須指向資料，
    或至少不是在指某個 UI 元件的名字。
    """
    desc_lower = task_description.lower()

    objects = [kw for kw in DATA_OBJECT_KEYWORDS
               if _contains_keyword(desc_lower, kw)]

    explicit = [kw for kw in DESTRUCTIVE_OPERATION_KEYWORDS
                if _contains_keyword(desc_lower, kw)]
    if explicit:
        if objects:
            return explicit + objects
        # 沒有任何資料受詞時，只有「真的在講這個動作」才算。
        acting = [kw for kw in explicit
                  if not _names_a_ui_element(desc_lower, kw)]
        return acting

    verbs = [kw for kw in AMBIGUOUS_REMOVAL_KEYWORDS
             if _contains_keyword(desc_lower, kw)]
    if not verbs or not objects:
        return []
    return verbs + objects


def detect_task_level(
    task_description: str,
    explicit_level: str | None = None,
) -> str:
    """
    偵測任務的 level。

    Args:
        task_description: 任務描述文字
        explicit_level:   CLI 或 caller 明確傳入的 level（優先）

    Returns:
        "L0" | "L1" | "L2"
    """
    # 明確傳入優先
    if explicit_level and explicit_level.upper() in _VALID_LEVELS:
        return explicit_level.upper()

    desc_lower = task_description.lower()

    # L2 檢查（最優先否決）
    if any(kw in desc_lower for kw in L2_KEYWORDS):
        return "L2"

    # 資料破壞檢查（否決 L0 降級）
    # 與 L0_VETO_KEYWORDS 分開處理，因為這一類的比對規則不同，見
    # _contains_keyword。
    if destructive_data_veto(task_description):
        return "L1"

    # Veto 檢查（否決 L0 降級）
    if any(kw in desc_lower for kw in L0_VETO_KEYWORDS):
        return "L1"

    # L0 關鍵字檢查
    if any(_contains_keyword(desc_lower, kw, substring_compatible=True)
           for kw in L0_KEYWORDS):
        return "L0"

    # 預設 L1（保守策略）
    return "L1"


def get_l0_context_limits() -> dict:
    """
    回傳 L0 任務的 context 限制規格。
    session_start.py 讀取此規格決定哪些文件可以/不可以載入。

    Returns:
        {
            "always_load": [...],      # 永遠載入（不可省略）
            "forbidden_load": [...],   # 永遠不載入
            "upgrade_triggers": [...]  # 這些條件命中時升級為 L1
        }
    """
    return {
        "always_load": [
            "governance/SYSTEM_PROMPT.md",
            "governance/AGENT.md",
            "PLAN.md",
        ],
        "forbidden_load": [
            "governance/ARCHITECTURE.md",
            "governance/REVIEW_CRITERIA.md",
            "governance/HUMAN-OVERSIGHT.md",
            "governance/NATIVE-INTEROP.md",
        ],
        "upgrade_triggers": [
            {
                "condition": "task touches schema or migration",
                "keywords": ["schema", "migration", "table", "column"],
                "escalate_to": "L1",
                "load_addition": ["governance/ARCHITECTURE.md"],
            },
            {
                "condition": "task touches external domain contract",
                "keywords": ["kdc", "kernel", "driver", "isr", "irql"],
                "escalate_to": "L1",
                "load_addition": ["domain_summary"],
            },
            {
                "condition": "risk_level is high or critical",
                "risk_threshold": "high",
                "escalate_to": "L1",
                "load_addition": ["governance/ARCHITECTURE.md"],
            },
        ],
    }


_EN_EDIT_ACTION = (
    r"fix|correct|edit|revise|update|change|adjust|add|translate|rename|reword|rewrite|clarify|"
    r"restyle|recolor|resize|hide|move|make|format|show|display|document"
)
_ZH_EDIT_ACTION = r"修改|修正|修復|更正|調整|更新|翻譯|新增|隱藏|移動|顯示|加大|增加|縮小|減少|放大|改"
_EN_ACTION = (
    _EN_EDIT_ACTION + "|"
    r"run|rerun|execute|invoke|apply|implement|deploy|migrate|ship|release|publish|"
    r"sync|enable|propagate|install|upgrade|replace|remove|delete|drop|truncate|wipe|purge|clear|"
    r"erase|reset|destroy|discard|verify|validate|skip|bypass|disable|enforce|grant|revoke|rotate|"
    r"invalidate|renew|generate|regenerate|program|flash|reflash|write|save|overwrite|prevent|"
    r"do|set|test|close|check|read|inspect|review|push|launch|perform|activate|create|"
    r"shred|unlink|rm|rmdir|rmtree|mkfs"
)


def _gerunds(actions: str) -> str:
    return "|".join(
        form for action in actions.split("|") for form in _inflections(action)
        if form.endswith("ing")
    )


_PREDICATE = (
    rf"(?:{_EN_ACTION}|roll(?:\s+(?:it|this|that))?\s+out|"
    rf"audit(?=\s+(?:it|them|the|those|these|all|each|an?)\b)){_ASCII_RIGHT}|"
    rf"(?:{_ZH_EDIT_ACTION}|執行|運行|跑|套用|應用|實作|實施|部署|上線|遷移|發佈|發布|同步|推送|"
    r"安裝|升級|替換|更換|刪除|刪掉|移除|清空|清除|抹除|銷毀|重設|驗證|檢查|停用|略過|"
    r"跳過|繞過|輪替|撤銷|授予|寫入|覆寫|儲存|燒錄|刷寫|防止|關閉|格式化|砍掉|刪光|清掉)"
)
_INTRO = r"(?:also|please|only)\s+|[請只僅也]\s*"
_SUBJECT = (
    r"(?:can|could|would)\s+you\s+|"
    r"(?:i|we|you|they|it)\s+(?:(?:will|should|must|can)\s+|(?:need|needs|have|has)\s+to\s+)?"
)
_ADVERB = r"[a-z]+ly\s+|(?:先|再|立即|定期|全部)\s*"
# Intro words cannot begin the predicate. In particular, there is no need to
# retry each division of repeated "only" between the intro and adverb runs.
_COMMAND_PREFIX = rf"\s*(?:{_INTRO})*(?!(?:{_INTRO}))(?:{_SUBJECT})?(?:{_ADVERB})*"
_FRONTED_PREFIX = r"(?:[將把](?!來)[^,，、;；。!?！？\n]{0,24}?)?"
_PREDICATE_PREFIX = _COMMAND_PREFIX + _FRONTED_PREFIX
_ACTION_START = rf"(?:{_PREDICATE}|(?:{_gerunds(_EN_ACTION)}|rolling\s+out){_ASCII_RIGHT})"
_CLAUSE_PUNCTUATION = re.compile(r"[;；。!?！？\n]|\.(?=\s)")
_SEQUENCE_CONNECTOR = re.compile(r"(?:[,，、]\s*)?\b(?:before|after|while)\b")
_ADDITIVE_CONNECTOR = re.compile(
    r"(?:[,，、]\s*)?(?:\b(?:and\s+then|and|then|but|plus|as\s+well\s+as|along\s+with|also)\b|"
    r"(?:同時)?並(?![行發])且?|以及|另外|然後|接著|再|後(?!台|端)|但(?:是)?|[,，、]|\s[+&]\s)"
)
_CLAUSE_COMMA = re.compile(r"[,，、]")
_CLAUSE_CANDIDATE = re.compile(
    rf"(?={_CLAUSE_PUNCTUATION.pattern}|{_SEQUENCE_CONNECTOR.pattern}|{_ADDITIVE_CONNECTOR.pattern})"
)
_ACTION_TAIL = re.compile(_FRONTED_PREFIX + _ACTION_START)
_ADDITIVE_TAIL = re.compile(rf"{_FRONTED_PREFIX}(?:{_ACTION_START}|no\s|不(?:改|變更|修改))")
_INTRO_PATTERN = re.compile(_INTRO)
_SUBJECT_PATTERN = re.compile(_SUBJECT)
_ADVERB_PATTERN = re.compile(_ADVERB)
_SPACES = re.compile(r"\s*")


def _clause_parts(text: str) -> list[str]:
    """Reuse predicate lookaheads when connector candidates share a prefix."""
    intro_results = {tail: {} for tail in (_ACTION_TAIL, _ADDITIVE_TAIL)}
    adverb_results = {tail: {} for tail in (_ACTION_TAIL, _ADDITIVE_TAIL)}

    def follows_prefix(pos, prefix, results, followed_by):
        visited = []
        while pos not in results:
            if followed_by(pos):
                results[pos] = True
                break
            match = prefix.match(text, pos)
            if not match:
                results[pos] = False
                break
            visited.append(pos)
            pos = match.end()
        result = results[pos]
        results.update(dict.fromkeys(visited, result))
        return result

    def starts_action(offset: int, tail: re.Pattern[str]) -> bool:
        def after_adverbs(pos: int) -> bool:
            return follows_prefix(pos, _ADVERB_PATTERN, adverb_results[tail],
                                  lambda end: tail.match(text, end) is not None)

        def after_intro(pos: int) -> bool:
            subject = _SUBJECT_PATTERN.match(text, pos)
            return after_adverbs(pos) or (subject is not None and after_adverbs(subject.end()))

        return follows_prefix(_SPACES.match(text, offset).end(), _INTRO_PATTERN,
                              intro_results[tail], after_intro)

    parts = []
    last = 0
    for candidate in _CLAUSE_CANDIDATE.finditer(text):
        start = candidate.start()
        if start < last:
            continue
        separator = _CLAUSE_PUNCTUATION.match(text, start)
        if not separator:
            for connector, tail in ((_SEQUENCE_CONNECTOR, _ACTION_TAIL),
                                    (_ADDITIVE_CONNECTOR, _ADDITIVE_TAIL),
                                    (_CLAUSE_COMMA, _ADDITIVE_TAIL)):
                match = connector.match(text, start)
                if match and starts_action(match.end(), tail):
                    separator = match
                    break
        if separator:
            parts.append(text[last:start])
            last = separator.end()
    parts.append(text[last:])
    return parts


_EDIT_VERB = re.compile(
    r"(?:(?:also|please|only)\s+)*(?:(?:we|you|they)\s+(?:will|should|must|can)\s+)?"
    rf"(?P<english>{_EN_EDIT_ACTION}|{_gerunds(_EN_EDIT_ACTION)})"
    r"\s+(?:(?:an?|the)\s+)?|"
    rf"[請只僅]*(?:{_ZH_EDIT_ACTION})\s*"
)
_TEXT_NOUN = (
    r"(?:typos?|spelling|grammar|punctuation|documentation|docs?|readme(?:\.md)?|help text|wording)"
    r"(?![a-z0-9])|錯字|拼字|標點|文案|說明文字|文件"
)
_TEXT_SUBJECT = re.compile(
    rf"(?:{_TEXT_NOUN})(?:\s*(?:(?:[,、]|\band\b|與|及)\s*)?(?:{_TEXT_NOUN}))*"
)
_TEXT_DETAIL = re.compile(
    r"$|[.!?:：](?:\s|$)|\s+(?:about|in|on|for|of|with|regarding|"
    r"describing|explaining|mentioning)\b|\s*(?:[中內裡](?:的|描述|提到)|的)"
)
_PURPOSE = re.compile(r"\b(?:to|by|via|using)\b|以|用來")
_TEXT_PURPOSE = re.compile(
    r"\s+(?:describe|document|explain|mention|summarize|reflect|clarify|"
    r"describing|documenting|explaining|mentioning|summarizing|reflecting|clarifying)\b"
    r"|\s*(?:描述|說明|記載)"
)


def _is_presentation_edit(clause: str) -> bool:
    """文件須為編輯對象。修補文件中提報的漏洞，或先驗證再改文案，仍有操作風險。"""
    edit = _EDIT_VERB.match(clause)
    if not edit:
        return False
    target = clause[edit.end():]
    purpose = _PURPOSE.search(target)
    if purpose:
        if not _TEXT_PURPOSE.match(target, purpose.end()):
            # A presentation target can take a value or location as complement.
            # An infinitive describing an operation still needs risk matching.
            return (
                not re.match(rf"{_PREDICATE_PREFIX}(?:{_PREDICATE})", target[purpose.end():])
                and _has_presentation_head(target[:purpose.start()], coordinated=True)
            )
        target = target[:purpose.start()].rstrip()

    subject = _TEXT_SUBJECT.match(target)
    if subject:
        return bool(_TEXT_DETAIL.match(target, subject.end()))

    if edit.group("english") in ("document", "documenting"):
        return True
    return not purpose and _has_presentation_head(target, coordinated=True)


# 每列為同一類風險的兩種角色。任一側可用英文或中文。
_CREDENTIALS = (
    "token", "jwt", "secret", "credential", "password", "api key", "signing key",
    "private key", "encryption key", "signature", "certificate",
    "權杖", "密碼", "憑證", "密鑰", "金鑰", "私鑰", "簽章", "簽名",
)
_ACCESS_CONTROLS = (
    "auth", "authentication", "authorization", "permission", "access control",
    "login", "session", "cookie", "oauth", "認證", "授權", "權限", "存取控制", "工作階段", "登入",
)
_FIRMWARE = (
    "firmware", "bootloader", "boot loader", "boot image", "eeprom", "bios",
    "韌體", "開機程式", "引導程式", "開機映像",
)
_CONTEXT_WORDS = (
    r"to|by|via|using|from|for|in|on|during|with|that|which|against|about|of|regarding|"
    r"matches|equals|before|after|when|while|if|unless|until|at|into|onto|above|below|"
    r"under|beside|behind|near|inside|outside|between|without"
)
_CONTEXT_PHRASES = r"so\s+that|next\s+to"
_CONTEXT_MARKS = r"[:：]|以|用來|造成"
_CONTEXT_AT_START = re.compile(rf"(?:{_CONTEXT_WORDS}|{_CONTEXT_PHRASES})\b|{_CONTEXT_MARKS}")
_RISK_CONTEXT_BREAK = re.compile(rf"\b(?:{_CONTEXT_WORDS}|{_CONTEXT_PHRASES})\b|{_CONTEXT_MARKS}")
_OVERLAPPING_CONTEXT_BREAK = re.compile(rf"(?={_RISK_CONTEXT_BREAK.pattern})")
_PRESENTATION_HEAD = re.compile(
    r"(?:(?<![a-z0-9])(?:"
    + "|".join(noun for noun in UI_ELEMENT_NOUNS if noun.isascii())
    + r"|menu\s+item|option|animation|shortcut|field|input|color|colour|style|padding|spacing|layout|size|"
    r"opacity|alignment|mockup|preview(?: image)?|"
    r"message|display|count|heading|warning|zone|wording)s?(?![a-z0-9])"
    r"|按鈕|標籤|文字|選單|選項|動畫|對話框|間距|排版|圖示|文案|顏色|說明圖|標題|警告|提示|錯字|拼字|錯誤訊息)"
    r"(?=(?:\s+copy\b)?\s*(?:[.!?]?$|(?:改成|變成|換成|調成|設為|設成|縮小|放大|隱藏|移到)|"
    r"\b(?:(?:[a-z]+ly|much|a little|\d+(?:\s*(?:px|pixels?|%))?)\s+)?"
    r"(?:smaller|larger|bigger|wider|narrower|shorter|taller|lighter|darker|"
    r"grey|gray|red|blue|green|white|black|yellow|hidden|visible|bold)\b|"
    r"\b(?:[a-z]+ly|only)\s*[.!?]?$))"
)
_UI_CACHE = re.compile(r"\bcached data\s+from\s+[\w\s-]{0,48}\b(?:component|dropdown) state\b")
_COORDINATED_TARGET = re.compile(r"(?<!\s)\s+\b(?:and|or)\s+(?=(?:the|an?|this|these|those|another)\b)")
_LIST_SEPARATOR = re.compile(r"\s*[,、]\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+")
_LIST_WORD = re.compile(r"[\w.]+")
_TEST_END = r"tests?[.!?]?$"
_TEST_TARGET = re.compile(r"\b" + _TEST_END)
_BARE_TEST_TARGET = re.compile(_TEST_END)
_OVERLAPPING_PRESENTATION_HEAD = re.compile(rf"(?={_PRESENTATION_HEAD.pattern})")


def _has_presentation_head(
    text: str, *, coordinated: bool = False, include_test_targets: bool = False,
) -> bool:
    target = _RISK_CONTEXT_BREAK.split(text, maxsplit=1)[0].rstrip()
    members = _COORDINATED_TARGET.split(target)
    if not coordinated:
        members = members[:1]
    return all(
        _PRESENTATION_HEAD.search(member) or (include_test_targets and _TEST_TARGET.search(member))
        for member in members
    )


def _risk_keyword_pattern(term: str) -> str:
    if not term.isascii():
        return re.escape(term)
    *head, last = term.split()
    tail = "|".join(re.escape(form) for form in _inflections(last))
    phrase = r"\s+".join([*map(re.escape, head), f"(?:{tail})"])
    return _ASCII_LEFT + phrase + _ASCII_RIGHT


def _risk_pattern(terms: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(_risk_keyword_pattern(term) for term in terms))


_DESTRUCTIVE_ACTION = _risk_pattern((
    *DESTRUCTIVE_OPERATION_KEYWORDS, *AMBIGUOUS_REMOVAL_KEYWORDS, "刪光", "清掉",
))
_EN_FINITE_VERBS = "|".join(
    form for verb in _EN_ACTION.split("|") for form in _inflections(verb)
    if form != verb and form.endswith("s")
)
_SUBJECT_PREDICATE = re.compile(
    r"(?:the|a|an|our|this|that|each|every)\s+(?:[a-z][a-z0-9]*\s+)+?"
    rf"(?P<verb>{_EN_FINITE_VERBS}){_ASCII_RIGHT}"
)
_DATA_TARGET = _risk_pattern((
    *(term for term in DATA_OBJECT_KEYWORDS if term != "save"),
    "saves", "saved game", "database", "db", "game progress", "遊戲進度",
))
_SCHEMA_TARGET = _risk_pattern(("table", "row", "schema", "column"))
_SCHEMA_DESTRUCTION = _risk_pattern((
    *DESTRUCTIVE_OPERATION_KEYWORDS, "drop", "truncate", "delete", "clear", "清空", "刪除",
))
_FORMAT_ACTION = _risk_pattern(("format", "格式化"))
_STORAGE_HEAD = re.compile(
    rf"{_ASCII_LEFT}(?:disk|drive|partition|device|(?:boot|logical|disk|storage)\s+volume|ssd|hdd)s?"
    r"(?:\s+(?:[a-z]|\d+))?[.!]?$|\bstorage(?:\s+(?:medium|media))?[.!]?$|"
    r"(?:磁碟|硬碟|分割區|裝置|儲存體)[.!]?$"
)
_FRONTED_TARGET = re.compile(r"[把將](?!來)\s*")
_DESTRUCTIVE_COMPLEMENT = re.compile(
    r"(?:add|create|fix|implement|enable)\b.+?\b(?:to|that)\s+(?:(?:will|can|should)\s+)?"
    r"|(?:新增|實作|實施|修正)(?:.+?(?:以|用來))?\s*"
)
_TARGET_LEAD = re.compile(
    r"^\s*(?:(?:it|them|this|that|these|those)\s*[:：]\s*|"
    r"(?:(?:all|any|both|each|most|one|some)|"
    r"(?:(?:the|an?|one|\d+)\s+)?(?:copies|copy|contents|subset|batch|portion))\s+of\s+)"
)
_TARGET_CONTEXT_BREAK = re.compile(_RISK_CONTEXT_BREAK.pattern + r"|\b(?:as|every)\b")
_TARGET_SEPARATOR = re.compile(r"\s*[,、]\s*|" + _COORDINATED_TARGET.pattern)
_EXAMPLE_HEAD = re.compile(r"\b(?:examples?|snippets?)[.!]?$|(?:範例|示例)[.!]?$")
_TEST_AUTHORING = re.compile(
    _COMMAND_PREFIX + r"(?:write|add|create|update|fix)\s+(?:(?:an?|the|some)\s+)?"
    r"(?:(?:new|existing|unit|integration|regression|automated|smoke|acceptance)\s+)*tests?\b"
    r"|[請只僅]*(?:撰寫|編寫|新增|修改)(?:單元|回歸|整合)?測試"
)


def _destructive_operation(clause: str) -> tuple[str, str] | None:
    """Find a destructive predicate and its target, including explicit purpose clauses."""
    command = clause[re.match(_COMMAND_PREFIX, clause).end():]
    action = _DESTRUCTIVE_ACTION.match(command)
    if action:
        return action[0], command[action.end():]

    statement = _SUBJECT_PREDICATE.match(command)
    if statement and _DESTRUCTIVE_ACTION.fullmatch(statement["verb"]):
        return statement["verb"], command[statement.end():]

    # 把/將 moves the target before the verb. Elsewhere the verb must begin
    # the command or an explicit implementation/purpose clause.
    fronted = _FRONTED_TARGET.match(command)
    if fronted:
        action = _DESTRUCTIVE_ACTION.search(command, fronted.end())
        if action:
            return action[0], command[fronted.end():action.start()]

    complement = _DESTRUCTIVE_COMPLEMENT.match(command)
    if complement:
        action = _DESTRUCTIVE_ACTION.match(command, complement.end())
        if action:
            return action[0], command[action.end():]
    return None


def _direct_targets(text: str) -> list[str]:
    return [_TARGET_CONTEXT_BREAK.split(_TARGET_LEAD.sub("", member, count=1), maxsplit=1)[0].strip()
            for member in _TARGET_SEPARATOR.split(text)]


def _destroys_data(clause: str) -> bool:
    operation = _destructive_operation(clause)
    if not operation:
        return False
    action, text = operation
    for target in _direct_targets(text):
        if (_PRESENTATION_HEAD.search(target) or _TEST_TARGET.search(target)
                or _EXAMPLE_HEAD.search(target)):
            continue
        if _FORMAT_ACTION.fullmatch(action):
            if _STORAGE_HEAD.search(target):
                return True
        elif _DATA_TARGET.search(target) or (
            _SCHEMA_DESTRUCTION.fullmatch(action) and _SCHEMA_TARGET.search(target)
        ):
            return True
    return False


_L2_RISK_PAIRS = (
    (
        (*_CREDENTIALS, *_ACCESS_CONTROLS),
        ("verify", "verification", "validate", "validation", "logic", "bypass", "skip", "disable",
         "enforce", "grant", "revoke", "rotate", "invalidate", "驗證", "驗簽",
         "邏輯", "略過", "跳過", "繞過", "停用", "關閉", "授予", "撤銷", "輪替", "輪換"),
    ),
    # 單獨的 check／檢查只用於明確的驗權或驗簽對象。
    (
        ("permission", "authorization", "access control", "signature",
         "權限", "授權", "存取控制", "簽章", "簽名"),
        ("check", "檢查"),
    ),
    (_CREDENTIALS, ("rotation", "renew", "regenerate", "換發", "作廢")),
    (
        ("concurrent", "concurrency", "concurrently", "race", "parallel", "simultaneous",
         "simultaneously", "two workers", "two threads", "two clients", "two processes",
         "each other", "同時", "並行", "併發", "並發", "競速", "競態", "多執行緒", "兩個執行緒", "互相"),
        ("write", "update", "edit", "overwrite", "overwritten", "clobber", "save", "persist",
         "寫入", "更新", "修改", "覆寫", "覆蓋", "儲存", "存檔"),
    ),
    # flash memory 裡的 flash 是物件的一部分，不能同時充當燒錄動詞。
    (
        (*_FIRMWARE, "flash memory", "快閃記憶體"),
        ("update", "upgrade", "install", "replace", "program", "reprogram", "burn", "reflash", "write",
         "更新", "升級", "安裝", "替換", "燒錄", "燒入", "刷寫", "寫入"),
    ),
    ((*_FIRMWARE, "hardware", "硬體"), ("flash", "reflash", "program", "燒錄")),
)
_RISK_PATTERNS = tuple(
    (_risk_pattern(objects), _risk_pattern(actions)) for objects, actions in _L2_RISK_PAIRS
)
_CREDENTIAL_OBJECT = _risk_pattern(_CREDENTIALS)
_CREDENTIAL_EDIT = _risk_pattern((
    "replace", "update", "change", "reset", "generate",
    "替換", "更換", "更新", "重設", "產生",
))
_CREDENTIAL_PREDICATE = re.compile(_COMMAND_PREFIX + rf"(?:{_CREDENTIAL_EDIT.pattern})")


def _operation_matches(
    clause: str, pattern: re.Pattern[str], *, action: bool = False,
) -> list[re.Match[str]]:
    matches = list(pattern.finditer(clause))
    if len(matches) <= 1:
        return [match for match in matches if not _has_presentation_head(
            clause[match.end():], coordinated=action, include_test_targets=True,
        )]

    # Suffixes ending at the same context break share the same target members.
    breaks = [match.start() for match in _OVERLAPPING_CONTEXT_BREAK.finditer(clause)]
    breaks.append(len(clause))
    index = 0
    operations = []
    for start, end in zip([0, *(pos + 1 for pos in breaks[:-1])], breaks):
        group = []
        while index < len(matches) and matches[index].end() <= end:
            match = matches[index]
            index += 1
            # Cutting after the keyword can expose a new word boundary.
            if _CONTEXT_AT_START.match(clause, match.end()):
                operations.append(match)
            else:
                group.append(match)
        if not group:
            continue

        target = clause[start:end].rstrip()
        separators = list(_COORDINATED_TARGET.finditer(target))
        member_ends = [sep.start() for sep in separators] + [len(target)]
        member_starts = [0] + [sep.end() for sep in separators]
        last_heads = []
        bare_tests = []
        last_missing = -1
        for member, (left, right) in enumerate(zip(member_starts, member_ends)):
            # Use the original left boundary of the member for the lookbehind.
            text = target[left:right]
            head = max((hit.start() for hit in _OVERLAPPING_PRESENTATION_HEAD.finditer(text)), default=-1)
            test = _BARE_TEST_TARGET.search(text)
            bare_tests.append(left + test.start() if test else -1)
            if test and _TEST_TARGET.match(text, test.start()):
                head = max(head, test.start())
            last_heads.append(left + head if head >= 0 else -1)
            if head < 0:
                last_missing = member
        for match in group:
            offset = match.end() - start
            member = bisect_left(member_ends, offset)
            if (member == len(member_ends)
                    or (action and last_missing > member)
                    or (offset > last_heads[member] and offset != bare_tests[member])):
                operations.append(match)
    # The cut-boundary cases and the target cases were collected separately.
    return sorted(operations, key=lambda match: match.start())


# The multiword context breaks already contain a standalone break at their end.
# List gaps only test for presence. The presentation rule still uses the full pattern.
_LIST_CONTEXT_AT_START = re.compile(rf"(?:{_CONTEXT_WORDS})\b|{_CONTEXT_MARKS}")
_LIST_CONTEXT_BREAK = re.compile(rf"\b(?:{_CONTEXT_WORDS})\b|{_CONTEXT_MARKS}")
_LIST_CONTEXT_WIDTH = max(map(len, _CONTEXT_WORDS.split("|")))


def _has_list_pair(clause: str, starts: list[int], ends: list[int]) -> bool:
    """Follow the same greedy separators as split, sharing each remaining list."""
    separators = [
        separator for position in re.finditer(r"\s+|[,、]", clause)
        if (separator := _LIST_SEPARATOR.match(clause, position.start()))
    ]
    if not separators:
        return False
    sep_starts = [sep.start() for sep in separators]
    separator_at = dict(zip(sep_starts, separators))
    words = list(_LIST_WORD.finditer(clause))
    word_ends = [word.end() for word in words]
    bad_chars = [hit.start() for hit in re.finditer(r"[^\w.\s]", clause)]
    breaks = list(_LIST_CONTEXT_BREAK.finditer(clause))
    break_starts = [hit.start() for hit in breaks]

    def item(left: int, right: int) -> bool:
        if left >= right:
            return False
        first = bisect_right(word_ends, left)
        last = bisect_left(word_ends, right)
        if last >= len(words) or last - first >= 6:
            return False
        bad = bisect_left(bad_chars, left)
        if bad < len(bad_chars) and bad_chars[bad] < right:
            return False
        context = bisect_left(break_starts, left)
        return (
            (context == len(breaks) or breaks[context].end() > right)
            and not _LIST_CONTEXT_AT_START.match(clause, left, right)
            and not _LIST_CONTEXT_BREAK.search(clause, max(left, right - _LIST_CONTEXT_WIDTH), right)
        )

    def skip_space(offset: int) -> int:
        while offset < len(clause) and clause[offset].isspace():
            offset += 1
        return offset

    trimmed_ends = []
    for end in ends:
        while end and clause[end - 1].isspace():
            end -= 1
        trimmed_ends.append(end)

    # If the gap cuts a comma separator before the space following and/or,
    # split still consumes the comma but leaves the partial conjunction as an item.
    through_separator = {}
    suffix_starts = {sep.end() for sep in separators}
    suffix_reaches_object = {}
    for left in sorted(suffix_starts | set(sep_starts), reverse=True):
        if left in suffix_starts:
            index = bisect_left(sep_starts, left)
            separator = separators[index] if index < len(separators) else None
            # Only a terminal item can end here. An object farther away must
            # be reached through the next separator's already computed result.
            limit = separator.end() if separator else len(clause) + 1
            first = bisect_right(trimmed_ends, left)
            stop = bisect_left(trimmed_ends, limit)
            suffix_reaches_object[left] = (
                any(item(left, trimmed_ends[pos]) for pos in range(first, stop))
                or (separator is not None and item(left, separator.start())
                    and through_separator[separator.start()])
            )
        if left in separator_at:
            sep = separator_at[left]
            comma = re.match(r"\s*[,、]\s*", sep[0])
            reaches_object = suffix_reaches_object[sep.end()]
            if comma and not reaches_object:
                rest = left + comma.end()
                first = bisect_right(trimmed_ends, rest)
                stop = bisect_left(trimmed_ends, sep.end())
                reaches_object = any(item(rest, trimmed_ends[pos]) for pos in range(first, stop))
            through_separator[left] = reaches_object

    for start in starts:
        left = skip_space(start)
        index = bisect_left(sep_starts, left)
        if index < len(separators):
            sep = separators[index]
            if through_separator[sep.start()] and item(left, sep.start()):
                return True
    return False


def _has_risk_pair(clause: str, objects: re.Pattern[str], actions: re.Pattern[str]) -> bool:
    object_matches = _operation_matches(clause, objects)
    if not object_matches:
        return False
    action_matches = _operation_matches(clause, actions, action=True)
    if not action_matches:
        return False
    object_starts = [match.start() for match in object_matches]
    object_ends = [match.end() for match in object_matches]
    for action in action_matches:
        # On each side, extending the nearest non-overlapping gap can only
        # increase its length and word count.
        following = bisect_left(object_starts, action.end())
        preceding = bisect_right(object_ends, action.start()) - 1
        if (following < len(object_starts) and object_starts[following] - action.end() <= 40
                and len(clause[action.end():object_starts[following]].split()) <= 6):
            return True
        if (preceding >= 0 and action.start() - object_ends[preceding] <= 40
                and len(clause[object_ends[preceding]:action.start()].split()) <= 6):
            return True
    return _has_list_pair(clause, [match.end() for match in action_matches], object_starts)


def _edits_credential(clause: str) -> bool:
    # 一般編輯動詞須直接指向憑證，不把同句提到的憑證當成它的受詞。
    action = _CREDENTIAL_PREDICATE.match(clause)
    if action:
        for target in _direct_targets(clause[action.end():]):
            if (_PRESENTATION_HEAD.search(target) or _TEST_TARGET.search(target)
                    or target.rstrip(".!").endswith("欄位")):
                continue
            obj = _CREDENTIAL_OBJECT.search(target)
            if obj and obj.start() <= 24 and len(target[:obj.start()].split()) <= 3:
                return True
    return False


_LEVEL_ORDER = {"L0": 0, "L1": 1, "L2": 2}
_RISK_TEXT_LIMIT = 4096
_DESTRUCTIVE_COMMAND = re.compile(
    rf"{_ASCII_LEFT}(?:rm\s+(?:-[a-z]*[rf][a-z]*|--recursive|--force)|delete\s+from){_ASCII_RIGHT}"
    rf"""|[`"'“‘「『]\s*(?:drop\s+(?:database|schema|table)|truncate\s+table){_ASCII_RIGHT}"""
)


def _risk_floor(text: str) -> str:
    """只對有界的描述前段計算底線，保留引號內容及換行的子句邊界。"""
    prefix = normalize("NFKC", text[:_RISK_TEXT_LIMIT]).lower()[:_RISK_TEXT_LIMIT]
    text = re.sub(
        r"\s+", lambda match: "\n" if any(char in match[0] for char in "\r\n") else " ", prefix,
    )
    # 字面 L2 訊號即使出現在文件範例或引號內，也能提高底線。
    if any(kw in text for kw in L2_KEYWORDS) or _DESTRUCTIVE_COMMAND.search(text):
        return "L2"

    actions: list[str] = []
    for part in _clause_parts(text):
        clause = part.strip()
        if not clause or _is_presentation_edit(clause):
            continue
        clause = re.sub(r"[ _-]+", " ", clause)
        actions.append(clause)
        clause = _UI_CACHE.sub("", clause)
        if _TEST_AUTHORING.match(clause):
            continue
        if _destroys_data(clause) or _edits_credential(clause) or any(
            _has_risk_pair(clause, objects, predicates) for objects, predicates in _RISK_PATTERNS
        ):
            return "L2"

    if destructive_data_veto(text) or any(
        _contains_keyword(clause, term)
        for clause in actions
        for term in ("handler", "sort order", "index", "點擊事件", "排序", "索引")
    ):
        return "L1"
    return "L0"


def _base_upgrade_result(
    task_level: str,
    task_description: str,
    risk_level: str,
) -> tuple[str, list[str]]:
    if task_level != "L0":
        return task_level, []

    limits = get_l0_context_limits()
    desc_lower = task_description.lower()
    additional_loads: list[str] = []
    escalated = False

    _risk_order = {"low": 0, "medium": 1, "high": 2, "critical": 3}

    for trigger in limits["upgrade_triggers"]:
        triggered = False

        keywords = trigger.get("keywords", [])
        if keywords and any(kw in desc_lower for kw in keywords):
            triggered = True

        risk_threshold = trigger.get("risk_threshold")
        if risk_threshold:
            if _risk_order.get(risk_level, 0) >= _risk_order.get(risk_threshold, 99):
                triggered = True

        if triggered:
            escalate_to = trigger.get("escalate_to", "L1")
            if escalate_to == "L1":
                escalated = True
            additional_loads.extend(trigger.get("load_addition", []))

    final_level = "L1" if escalated else "L0"
    return final_level, list(dict.fromkeys(additional_loads))  # deduplicate preserving order


def apply_upgrade_triggers(
    task_level: str,
    task_description: str,
    risk_level: str = "low",
) -> tuple[str, list[str]]:
    """套用既有升級條件和風險底線，保留既有條件要求載入的文件。"""
    base_level, additional_loads = _base_upgrade_result(task_level, task_description, risk_level)
    if base_level not in ("L0", "L1") or not isinstance(task_description, str):
        return base_level, additional_loads

    final_level = max(base_level, _risk_floor(task_description), key=_LEVEL_ORDER.__getitem__)
    return final_level, additional_loads
