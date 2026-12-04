"""中文热词提取：不装 jieba，用 n-gram + 停用词 + 包含去重。

够用就行——弹幕和评论都很短，n-gram 的召回比正经分词还高一点，
代价是会冒出一些「的词」这种碎渣，靠停用词和最小频次挡掉。
"""
from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Tuple

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_LATIN = re.compile(r"[A-Za-z]{2,}")
_EMOJI = re.compile(r"\[[^\[\]]{1,8}\]")
_NOISE = re.compile(r"https?://\S+|@\S+|#\S+#|\d{4,}")

# 高频但没信息量的词（虚词、代词、套话）
STOPWORDS = {
    "我们", "你们", "他们", "她们", "这个", "那个", "哪个", "什么", "怎么", "为什么",
    "就是", "不是", "可以", "一个", "一下", "一样", "一起", "但是", "因为", "所以",
    "如果", "已经", "现在", "时候", "自己", "这样", "那样", "还是", "还有", "没有",
    "知道", "觉得", "真的", "我的", "你的", "他的", "她的", "不会", "不能", "不要",
    "哈哈", "哈哈哈", "哈哈哈哈", "呵呵", "嘿嘿", "呜呜", "嘤嘤", "啊啊", "233", "2333",
    "第一次", "有没有", "是不是", "有没有人", "有人", "这个视频", "视频", "up主", "up",
    "up猪", "作者", "楼主", "前排", "沙发", "打卡", "路过", "来了", "来了来了",
    "谢谢", "感谢", "支持", "牛逼", "牛批", "厉害", "好看", "好听", "不错", "可以可以",
    "笑死", "笑死我", "太好", "太好了", "好家伙", "绝了", "确实", "实在", "其实",
    "然后", "而且", "虽然", "不过", "只是", "这样啊", "是吧", "对吧", "好的", "行吧",
    "一键三连", "三连", "投币", "收藏", "关注", "点赞", "转发", "评论", "弹幕",
}

# 全是这些字组成的词，基本是语法碎片
_JUNK_CHARS = set("的了着过吗呢吧啊呀哇哦嗯么是在和与及或者就都也还很太更最不没要有会能可这那哪个些一")


def _clean(text: str) -> str:
    text = _NOISE.sub(" ", text or "")
    return text.strip()


def _ngrams(segment: str, min_n: int = 2, max_n: int = 4) -> Iterable[str]:
    length = len(segment)
    for n in range(min_n, max_n + 1):
        for i in range(0, length - n + 1):
            yield segment[i:i + n]


def _is_junk(word: str) -> bool:
    if word in STOPWORDS:
        return True
    if word.isdigit():
        return True
    # 全是「的了着过」这类语法字
    if all(ch in _JUNK_CHARS for ch in word):
        return True
    # 叠字（哈哈哈哈、啊啊啊）超过两个字就没意义，统一归到「哈哈哈」
    if len(set(word)) == 1 and len(word) > 3:
        return True
    # 「骗了」「来了」这种以语气词收尾的碎片，去掉更干净
    if len(word) <= 3 and word[-1] in "了的着过呢吧啊呀哦嘛哈":
        return True
    return False


def tokens(text: str) -> List[str]:
    """一句话切成候选词：中文 n-gram + 英文词 + [表情] token。"""
    text = _clean(text)
    out: List[str] = []
    out.extend(_EMOJI.findall(text))
    for segment in _CJK.findall(text):
        if len(segment) < 2:
            continue
        out.extend(_ngrams(segment))
    out.extend(match.lower() for match in _LATIN.findall(text))
    return [t for t in out if not _is_junk(t)]


def top_words(texts: List[str], limit: int = 12, min_count: int = 3) -> List[Dict]:
    """按「多少人提到过」排序（同一句话里重复多次只算一次）。"""
    counter: Counter = Counter()
    for text in texts:
        counter.update(set(tokens(text)))

    candidates: List[Tuple[str, int]] = [
        (word, count) for word, count in counter.items() if count >= min_count
    ]
    # 长的优先：先按频次，再按长度
    candidates.sort(key=lambda item: (item[1], len(item[0])), reverse=True)
    candidates = _prune_fragments(candidates)

    picked: List[Tuple[str, int]] = []
    for word, count in candidates:
        # 同一个意思的变体只留一个：「被骗」「你被骗了」「骗了」别占三行
        if any(_same_phrase(word, count, chosen, chosen_count) for chosen, chosen_count in picked):
            continue
        picked.append((word, count))
        if len(picked) >= limit:
            break

    return [{"word": word, "count": count} for word, count in picked]


def _prune_fragments(candidates: List[Tuple[str, int]], window: int = 200) -> List[Tuple[str, int]]:
    """砍掉被更长候选覆盖的碎片：「你被」被「你被骗了」覆盖、「亿播」被「一亿播放」覆盖。"""
    head = candidates[:window]
    kept: List[Tuple[str, int]] = []
    for word, count in head:
        covered = False
        for other, other_count in head:
            if other != word and word in other and other_count >= count * 0.5:
                covered = True
                break
        if not covered:
            kept.append((word, count))
    return kept or head[:1]


def _same_phrase(word: str, count: int, chosen: str, chosen_count: int) -> bool:
    if word == chosen:
        return True
    # 包含关系：短的让位给长的（频次接近时）
    if word in chosen and count <= chosen_count * 1.3:
        return True
    if chosen in word and chosen_count <= count * 1.3:
        return True
    # 共享一段连续两个字、频次又接近 → 认为是同一句话的不同切法
    if min(count, chosen_count) / max(count, chosen_count) < 0.4:
        return False
    match = SequenceMatcher(None, word, chosen).find_longest_match(0, len(word), 0, len(chosen))
    return match.size >= 2


def summarize(comments: List[str], danmaku: List[str], limit: int = 10) -> Dict:
    """评论和弹幕各出一份热词，再给一份合并的。"""
    merged = list(comments) + list(danmaku)
    return {
        "comments_n": len(comments),
        "danmaku_n": len(danmaku),
        "comments": top_words(comments, limit=limit, min_count=2) if comments else [],
        "danmaku": top_words(danmaku, limit=limit, min_count=3) if danmaku else [],
        "merged": top_words(merged, limit=limit, min_count=3) if merged else [],
    }
