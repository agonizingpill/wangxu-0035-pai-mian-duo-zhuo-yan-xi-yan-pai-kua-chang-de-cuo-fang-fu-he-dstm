"""Label stability for the hall text model under very lopsided corpora.

These tests are pure: no database and no worker.  They reproduce the reported
failure -- 4 old notes per hall, then 292 late notes all filed to 青玉厅 --
and assert that the suggestion for the wedding/证婚 card stays on 青玉厅 and
that old cross-hall samples keep their original hall.
"""
import random
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from domain.hall_text_model import classify  # noqa: E402

JADE = [
    "迎宾主桌婚礼证婚长辈亲友迎宾主桌前列",
    "婚礼证婚长辈进场，安排迎宾主桌与亲友长辈",
    "本轮迎宾主桌由证婚代表、长辈亲友共同入席",
    "婚礼迎宾仪式的主桌代表和证婚老师在前排",
]
PINE = [
    "志愿后勤工具台服务伙伴补给协作者",
    "服务伙伴和志愿组在后勤工具台领取补给牌",
    "后台补给、志愿后勤和工具台协调人先入席",
    "宴席后勤支持的器材志愿代表与服务伙伴先到",
]


def corpus(jade, pine):
    return (
        [{"reference": f"JADE-{i:03d}", "hall": "JADE", "dispatch_text": text}
         for i, text in enumerate(jade, 1)]
        + [{"reference": f"PINE-{i:03d}", "hall": "PINE", "dispatch_text": text}
           for i, text in enumerate(pine, 1)]
    )


def late_records(count=292, seed=42):
    """Late notes spliced from 青玉厅's own archive, the realistic duplicate style."""
    rng = random.Random(seed)
    notes = []
    for i in range(count):
        first, second = rng.choice(JADE), rng.choice(JADE)
        cut = rng.randint(len(first) // 3, len(first) - 2)
        notes.append(first[:cut] + second[len(second) // 3:] + f"（第{i + 100}号晚到）")
    return notes


def cross_samples(count=20, seed=7, borrow=0.25):
    """An old 青玉厅 note followed by a fragment of an old 松宴厅 note, and vice versa."""
    rng = random.Random(seed)
    samples = []
    for i in range(count):
        jade = i % 2 == 0
        own = rng.choice(JADE if jade else PINE)
        other = rng.choice(PINE if jade else JADE)
        fragment = other[: max(1, int(len(other) * borrow))]
        samples.append(("JADE" if jade else "PINE", f"{own}，{fragment}"))
    return samples


def top(corpus_rows, text):
    return classify(corpus_rows, text)["candidate_halls"][0]["hall"]


def test_wedding_card_stays_in_jade_after_late_import():
    before = corpus(JADE, PINE)
    after = corpus(JADE + late_records(), PINE)
    assert top(before, "婚礼证婚工具台") == "JADE"
    assert top(after, "婚礼证婚工具台") == "JADE"


def test_old_cross_samples_keep_their_hall_after_late_import():
    before = corpus(JADE, PINE)
    after = corpus(JADE + late_records(), PINE)
    samples = cross_samples()
    hits_before = sum(top(before, text) == expected for expected, text in samples)
    hits_after = sum(top(after, text) == expected for expected, text in samples)
    assert hits_before >= 18, hits_before
    assert hits_after >= 18, hits_after
    assert hits_after == hits_before


def test_rule_of_three_per_hall_is_enforced():
    from core.errors import DomainError
    import pytest

    with pytest.raises(DomainError) as raised:
        classify(corpus(JADE[:2], PINE[:4]), "婚礼证婚工具台")
    assert raised.value.status == 409
