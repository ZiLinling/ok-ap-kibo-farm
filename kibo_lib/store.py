from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

# 规范化主属性键（统一采用简体中文作为内部键，OCR 匹配时自动同时兼容国服简中与日服汉字）
ALL_ELEMENTS: tuple[str, ...] = (
    "火属性",
    "风属性",
    "地属性",
    "木属性",
    "冰属性",
    "水属性",
    "雷属性",
    "光属性",
    "暗属性",
)

ELEMENT_OCR_VARIANTS: dict[str, tuple[str, ...]] = {
    "火属性": ("火属性",),
    "风属性": ("风属性", "風属性"),
    "地属性": ("地属性",),
    "木属性": ("木属性",),
    "冰属性": ("冰属性", "氷属性"),
    "水属性": ("水属性",),
    "雷属性": ("雷属性",),
    "光属性": ("光属性",),
    "暗属性": ("暗属性", "闇属性"),
    "无属性": ("无属性", "無属性"),
}

_ELEMENT_ALIASES = {
    "火": "火属性",
    "风": "风属性",
    "風": "风属性",
    "地": "地属性",
    "木": "木属性",
    "冰": "冰属性",
    "氷": "冰属性",
    "水": "水属性",
    "雷": "雷属性",
    "光": "光属性",
    "暗": "暗属性",
    "闇": "暗属性",
    "无": "无属性",
    "無": "无属性",
}

_PREFIX_RE = re.compile(r"^(?:異彩の|翼彩の|异彩の|星彩の|異彩|翼彩|异彩|星彩|闪光|色違いの)")
_DASH_RE = re.compile(r"[ー―−‐\-~〜]")
_SPACE_RE = re.compile(r"[\s·・•‧。,.、!！?？「」『』()（）\[\]【】_'\":：;；“”]+")
_NO_RE = re.compile(r"N[O0Q]\.?\s*0*(\d+)\s*([A-Za-z]?)", re.IGNORECASE)
_SMALL_KANA_TRANS = str.maketrans({
    "ァ": "ア", "ィ": "イ", "ゥ": "ウ", "ェ": "エ", "ォ": "オ",
    "ャ": "ヤ", "ュ": "ユ", "ョ": "ヨ", "ッ": "ツ", "ヮ": "ワ",
    "ぁ": "あ", "ぃ": "い", "ぅ": "う", "ぇ": "え", "ぉ": "お",
    "ゃ": "や", "ゅ": "ゆ", "ょ": "よ", "っ": "つ",
    "口": "ロ", "力": "カ", "工": "エ", "夕": "タ", "二": "ニ", "一": "ー",
})
# 常见日文新字体 / 繁体 → 简体统一表，抵消 PaddleOCR 简繁日混认（如 蒜絨/蒜绒、青華の幼狐/青华の幼狐）
_KANJI_VARIANT_TRANS = str.maketrans({
    "黒": "黑", "絨": "绒", "鳥": "鸟", "憤": "愤", "華": "华",
    "霊": "灵", "靈": "灵", "無": "无", "獄": "狱", "夢": "梦",
    "龍": "龙", "竜": "龙", "風": "风", "氷": "冰", "闇": "暗",
    "獸": "兽", "獣": "兽", "櫻": "樱", "桜": "樱", "劍": "剑",
    "剣": "剑", "鐵": "铁", "鉄": "铁", "圓": "圆", "円": "圆",
    "雙": "双", "鳳": "凤", "鳴": "鸣", "鶴": "鹤", "龜": "龟",
    "亀": "龟", "貓": "猫", "螢": "萤", "蛍": "萤", "電": "电",
    "雲": "云", "霧": "雾", "嵐": "岚", "焔": "焰", "凍": "冻",
    "蒼": "苍", "紅": "红", "銀": "银", "聖": "圣", "姫": "姬",
    "綺": "绮", "異": "异", "陽": "阳", "陰": "阴", "葉": "叶",
    "藍": "蓝", "緑": "绿", "綠": "绿", "黃": "黄", "萬": "万",
    "寶": "宝", "國": "国", "頭": "头", "飛": "飞", "馬": "马",
    "魚": "鱼", "貝": "贝", "蟲": "虫", "齒": "齿",
})


def get_state_file_path() -> Path:
    """持久化进度存放在 ok-ap 工作目录的 user_data/ 下，插件升级覆盖时不会丢失进度。"""
    cwd = Path.cwd()
    user_data_path = cwd / "user_data" / "kibo_farm_state.json"
    legacy_path = cwd / "ok_tasks" / "kibo_farm_state.json"
    if not user_data_path.is_file() and legacy_path.is_file():
        try:
            user_data_path.parent.mkdir(parents=True, exist_ok=True)
            user_data_path.write_text(legacy_path.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            return legacy_path
    return user_data_path


def normalize_element(raw: str) -> str:
    text = str(raw or "").strip()
    if text in ELEMENT_OCR_VARIANTS:
        return text
    for canonical, variants in ELEMENT_OCR_VARIANTS.items():
        if text in variants:
            return canonical
    key = text.replace("属性", "").strip()
    return _ELEMENT_ALIASES.get(key, text)


def element_matches_text(element: str, ocr_text: str) -> bool:
    """判断筛选弹窗中的 OCR 文本是否匹配目标属性（自动同时兼容国服简中与日服）。"""
    canonical = normalize_element(element)
    text = str(ocr_text or "").strip()
    if not text:
        return False
    variants = ELEMENT_OCR_VARIANTS.get(canonical, (canonical,))
    if any(v in text for v in variants):
        return True
    shorts = {v.replace("属性", "") for v in variants}
    return "属" in text and any(s and s in text for s in shorts)


def parse_element_list(raw: str, default: tuple[str, ...] = ALL_ELEMENTS) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return list(default)
    result: list[str] = []
    for token in re.split(r"[,，、;\s]+", text):
        token = normalize_element(token)
        if token and token not in result:
            result.append(token)
    return result or list(default)


def normalize_kibo_no(raw: str) -> str:
    m = _NO_RE.search(str(raw or ""))
    if not m:
        return ""
    return f"NO.{int(m.group(1))}{m.group(2).upper()}"


def kibo_no_sort_key(no: str) -> tuple[int, str]:
    m = _NO_RE.search(str(no or ""))
    if not m:
        return (999999, str(no))
    return (int(m.group(1)), m.group(2).upper())


def normalize_kibo_name(raw: str) -> str:
    """规范化奇波中/日文名：去空白与异色前缀、统一简繁日汉字与长音、剥离日文浊点/半浊点与大小假名差异。"""
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    text = _SPACE_RE.sub("", text)
    text = _PREFIX_RE.sub("", text)
    text = _DASH_RE.sub("ー", text)
    decomposed = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in decomposed if ch not in ("\u3099", "\u309a"))
    text = text.translate(_KANJI_VARIANT_TRANS)
    # 仅对含日文假名的字符串做片假名相似字归一，避免影响纯中文奇波名（如「一口」「大力」等）
    has_kana = any("\u3040" <= ch <= "\u30ff" for ch in text)
    return text.translate(_SMALL_KANA_TRANS) if has_kana else text


def match_name_in_box(candidate: str, target: str, allow_merged: bool = False) -> tuple[float, float]:
    """比较编队 OCR 名牌与目标奇波名，返回 (匹配分 [0..1], 目标在框内的水平相对中心 [0..1])。

    仅当 allow_merged=True（宽文本框粘连了两个相邻名牌）或候选极长时启用子串定位，
    防止短名幼体（如 クック / 菜鸡）误匹配到进化体长名。
    """
    a = normalize_kibo_name(candidate)
    b = normalize_kibo_name(target)
    if not a or not b:
        return 0.0, 0.5
    if a == b:
        return 1.0, 0.5

    has_kana = any("\u3040" <= ch <= "\u30ff" for ch in b)
    min_merged_len = 9 if has_kana else 6
    min_sub_len = 3 if has_kana else 2

    if (allow_merged or len(a) >= min_merged_len) and len(b) >= min_sub_len and b in a:
        idx = a.find(b)
        center_ratio = (idx + len(b) * 0.5) / len(a)
        score = 0.96 if len(b) / len(a) >= 0.35 else 0.90
        return score, max(0.12, min(0.88, center_ratio))

    if len(a) >= 3 and a in b and len(a) / len(b) >= 0.78:
        return 0.88, 0.5

    ratio = SequenceMatcher(None, a, b).ratio()
    if len(b) <= 2:
        return (1.0, 0.5) if a == b else (0.0, 0.5)
    if len(b) == 3:
        return (ratio, 0.5) if ratio >= 0.82 else (0.0, 0.5)
    return (ratio, 0.5) if ratio >= 0.78 else (0.0, 0.5)


def names_match(candidate: str, target: str) -> float:
    return match_name_in_box(candidate, target)[0]


def is_claimed_by_other_entry(
    candidate: str,
    target_entry: KiboEntry,
    target_score: float,
    all_entries: dict[str, KiboEntry],
    *,
    allow_merged: bool = False,
) -> tuple[bool, str, float]:
    """全图鉴最优归属校验：防止进化链短名串台（例如把 クックルク 误认成 クックル）。"""
    if allow_merged or target_score >= 0.99 or not all_entries:
        return False, "", 0.0
    target_norm = normalize_kibo_name(target_entry.name)
    best_other_label = ""
    best_other_score = 0.0
    for other in all_entries.values():
        if other.no == target_entry.no:
            continue
        if normalize_kibo_name(other.name) == target_norm:
            continue
        s, _ = match_name_in_box(candidate, other.name, allow_merged=False)
        if s > best_other_score:
            best_other_score = s
            best_other_label = f"{other.no} {other.name}"
    if best_other_score >= max(0.90, target_score + 0.05):
        return True, best_other_label, best_other_score
    return False, "", best_other_score


@dataclass
class KiboEntry:
    no: str
    name: str
    element: str
    skill_current: int = 0
    skill_target: int = 0
    skill_done: bool = False
    farmed: bool = False
    missing_in_box: bool = False
    raw_task_text: str = ""
    updated_at: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> KiboEntry:
        return cls(
            no=str(data.get("no", "")),
            name=str(data.get("name", "")),
            element=normalize_element(str(data.get("element", ""))),
            skill_current=int(data.get("skill_current", 0) or 0),
            skill_target=int(data.get("skill_target", 0) or 0),
            skill_done=bool(data.get("skill_done", False)),
            farmed=bool(data.get("farmed", False)),
            missing_in_box=bool(data.get("missing_in_box", False)),
            raw_task_text=str(data.get("raw_task_text", "")),
            updated_at=str(data.get("updated_at", "")),
        )


class KiboFarmStore:
    """持久化图鉴扫描结果与深渊已刷进度，支持中/日服通用与断点续刷。"""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else get_state_file_path()
        self.entries: dict[str, KiboEntry] = {}
        self.load()

    def load(self) -> None:
        self.entries = {}
        if not self.path.is_file():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        raw_entries = payload.get("entries", {}) if isinstance(payload, dict) else {}
        if isinstance(raw_entries, dict):
            for key, item in raw_entries.items():
                if isinstance(item, dict):
                    entry = KiboEntry.from_dict(item)
                    if not entry.no:
                        entry.no = str(key)
                    self.entries[entry.no] = entry

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ordered = {
            no: asdict(self.entries[no])
            for no in sorted(self.entries.keys(), key=kibo_no_sort_key)
        }
        payload = {
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total_entries": len(ordered),
            "entries": ordered,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def upsert_scan(
        self,
        *,
        no: str,
        name: str,
        element: str,
        skill_current: int,
        skill_target: int,
        skill_done: bool,
        raw_task_text: str = "",
        preserve_farmed: bool = True,
    ) -> KiboEntry:
        norm_no = normalize_kibo_no(no) or no.strip()
        existing = self.entries.get(norm_no)
        # 图鉴实时进度为真值来源：明确读到未完成 (N/M, N < M) 时自动清除旧的 farmed 假阳性标记
        if skill_done:
            farmed = True
        elif not preserve_farmed:
            farmed = False
        else:
            farmed = bool(existing.farmed) if (existing and skill_target <= 0) else False
        entry = KiboEntry(
            no=norm_no,
            name=name.strip(),
            element=normalize_element(element),
            skill_current=skill_current,
            skill_target=skill_target,
            skill_done=skill_done,
            farmed=farmed,
            missing_in_box=False,
            raw_task_text=raw_task_text.strip(),
            updated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.entries[norm_no] = entry
        return entry

    def mark_farmed(self, nos: list[str]) -> None:
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        for no in nos:
            if no in self.entries:
                self.entries[no].farmed = True
                self.entries[no].updated_at = now
        self.save()

    def mark_missing(self, no: str) -> None:
        if no in self.entries:
            self.entries[no].missing_in_box = True
            self.entries[no].updated_at = time.strftime("%Y-%m-%d %H:%M:%S")
            self.save()

    def reset_missing_flags(self) -> None:
        for entry in self.entries.values():
            entry.missing_in_box = False
        self.save()

    def get_pending(
        self,
        *,
        max_target: int = 25,
        elements: list[str] | None = None,
        include_missing: bool = False,
    ) -> list[KiboEntry]:
        norm_elems = [normalize_element(e) for e in elements] if elements else None
        elem_order = {e: i for i, e in enumerate(norm_elems or ALL_ELEMENTS)}
        allowed = set(norm_elems) if norm_elems else None
        pending: list[KiboEntry] = []
        for entry in self.entries.values():
            if not entry.name:
                continue
            if entry.skill_done or entry.farmed:
                continue
            if not include_missing and entry.missing_in_box:
                continue
            if entry.skill_target > 0 and entry.skill_target > max_target:
                continue
            if allowed is not None and normalize_element(entry.element) not in allowed:
                continue
            pending.append(entry)

        pending.sort(key=lambda e: (elem_order.get(normalize_element(e.element), 999), kibo_no_sort_key(e.no)))
        return pending
